"""Private interaction archive. Never copy payloads into public operational logs."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import uuid
import weakref
from collections import deque
from collections.abc import Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .interaction_events import canonical, make_event

DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
IDENT = re.compile(r"[a-f0-9]{32}\Z")
DEFAULT_LOCAL_POSTGRES_PORT = 15439
DEFAULT_LOCAL_POSTGRES_DSN = (
    "postgresql://subllm:JmOTxQvLA2uhUrN-IMsjAkoIOGVr3nN4lQgDMlEAtkuWXKRy@127.0.0.1:15439/subllm"
)


def default_postgres_dsn(environ: Mapping[str, str] | None = None) -> str | None:
    from .request_scope import request_environment
    env = request_environment() if environ is None else environ
    candidates = ("SUBLLM_POSTGRES_DSN", "SUBLLM_DATABASE_URL", "SUBLLM_GATEWAY_DATABASE_URL")
    for name in candidates:
        val = env.get(name, "").strip()
        if val:
            return val
    if env.get("SUBLLM_CREDENTIAL_SOURCE", "process").strip() != "lockerless":
        try:
            from .credential_env import merged_environment

            merged = merged_environment(environ=env)
            for name in candidates:
                val = merged.get(name, "").strip()
                if val:
                    return val
        except Exception:
            pass
    local_dev = env.get("SUBLLM_USE_LOCAL_POSTGRES", "1").strip().lower()
    if local_dev not in {"0", "false", "no"}:
        try:
            import socket

            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(0.05)
            result = sock.connect_ex(("127.0.0.1", DEFAULT_LOCAL_POSTGRES_PORT))
            sock.close()
            if result == 0:
                return DEFAULT_LOCAL_POSTGRES_DSN
        except Exception:
            pass
    return None


_DEFAULT_STORE: InteractionStore | None = None
_CACHED_STORE = None


def get_default_interaction_store(environ: Mapping[str, str] | None = None) -> InteractionStore | None:
    global _DEFAULT_STORE, _CACHED_STORE
    from .request_scope import current_scope
    scope = current_scope()
    if scope is not None and scope.audit is not None:
        return scope.audit.store
    if _DEFAULT_STORE is not None and (scope is None or _DEFAULT_STORE is not _CACHED_STORE):
        return _DEFAULT_STORE
    if scope is not None:
        if "archive" in scope._stores:
            return scope._stores["archive"]
        environ = scope.environment if environ is None else environ
    dsn = default_postgres_dsn(environ=environ)
    env = os.environ if environ is None else environ
    archive_dir = env.get("SUBLLM_ARCHIVE_DIR")
    if not dsn and not archive_dir:
        return None
    root = Path(env.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser().absolute()
    directory = Path(archive_dir).expanduser().absolute() if archive_dir else root / "subllm" / "archive"
    store = InteractionStore(directory=directory, postgres_dsn=dsn)
    if scope is not None:
        scope._stores["archive"] = store
        return store
    _DEFAULT_STORE = _CACHED_STORE = store
    return store


def set_default_interaction_store(store: InteractionStore | None) -> None:
    global _DEFAULT_STORE
    _DEFAULT_STORE = store


def utc_now():
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def checked_day(day):
    if not isinstance(day, str) or not DAY.fullmatch(day):
        raise ValueError("Expected UTC day YYYY-MM-DD")
    datetime.strptime(day, "%Y-%m-%d")
    return day


def archive_cursor(value: str) -> tuple[str, str | None]:
    if not isinstance(value, str) or len(value) > 100:
        raise ValueError("Invalid archive cursor")
    timestamp, separator, identifier = value.partition("~")
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None or (separator and not IDENT.fullmatch(identifier)):
        raise ValueError("Invalid archive cursor")
    return parsed.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"), identifier or None


class _SQLiteWriteGate:
    def __init__(self):
        self.condition = threading.Condition()
        self.queue = deque()
        self.busy = False

    def acquire(self, timeout):
        marker = object()
        with self.condition:
            self.queue.append(marker)
            admitted = self.condition.wait_for(lambda: not self.busy and self.queue[0] is marker, timeout)
            if not admitted:
                self.queue.remove(marker)
                self.condition.notify_all()
                return False
            self.queue.popleft()
            self.busy = True
            return True

    def release(self):
        with self.condition:
            self.busy = False
            self.condition.notify_all()


_SQLITE_WRITE_GATES = weakref.WeakValueDictionary()
_SQLITE_WRITE_GUARD = threading.Lock()


def _reset_sqlite_write_gates():
    global _SQLITE_WRITE_GATES, _SQLITE_WRITE_GUARD
    _SQLITE_WRITE_GATES = weakref.WeakValueDictionary()
    _SQLITE_WRITE_GUARD = threading.Lock()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reset_sqlite_write_gates)


@contextmanager
def _sqlite_write_slot(path: Path, write: bool, *, budget_seconds: float = 5):
    if type(budget_seconds) not in (int, float) or not 0 < budget_seconds <= 5:
        raise ValueError('SQLite admission budget must be positive and at most five seconds')
    if not write:
        yield budget_seconds
        return
    identity = path.stat()
    key = (identity.st_dev, identity.st_ino)
    with _SQLITE_WRITE_GUARD:
        gate = _SQLITE_WRITE_GATES.get(key)
        if gate is None:
            gate = _SQLiteWriteGate()
            _SQLITE_WRITE_GATES[key] = gate
    started = time.monotonic()
    if not gate.acquire(timeout=budget_seconds):
        raise sqlite3.OperationalError('database is locked')
    try:
        # Queueing and the SQLite busy wait share one existing caller budget.
        # Strong local references retain the weak gate while waiting.
        yield max(0, budget_seconds - (time.monotonic() - started))
    finally:
        gate.release()


class InteractionStore:
    def __init__(self, directory: Path, postgres_dsn: str | None = None):
        self.directory = directory
        self.dsn = postgres_dsn

    @contextmanager
    def connect(self, day, write=False):
        checked_day(day)
        if self.dsn:
            import psycopg

            with psycopg.connect(self.dsn, connect_timeout=5) as db:
                if not write:
                    db.read_only = True
                if write:
                    # Serialize first-use DDL across service processes.
                    db.execute("SELECT pg_advisory_xact_lock(861940)")
                    if db.execute("SELECT to_regclass(format('%%I.%%I',current_schema(),%s::text))",
                                  ('interactions',)).fetchone()[0] is None:
                        db.execute(
                            "CREATE TABLE IF NOT EXISTS interactions "
                            "(day date NOT NULL, id text NOT NULL, document text NOT NULL, "
                            "PRIMARY KEY(day,id)) PARTITION BY RANGE(day)"
                        )
                    from datetime import timedelta

                    following = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
                    table = "interactions_" + day.replace("-", "")
                    existed = db.execute("SELECT to_regclass(format('%%I.%%I',current_schema(),%s::text))",
                                         (table,)).fetchone()[0] is not None
                    if not existed:
                        db.execute(
                            f"CREATE TABLE IF NOT EXISTS {table} PARTITION OF interactions "
                            f"FOR VALUES FROM ('{day}') TO ('{following}')"
                        )
                        from .usage_indexes import create_empty_partition_index
                        create_empty_partition_index(db, table)
                if write and db.execute("SELECT to_regclass(format('%%I.%%I',current_schema(),%s::text))",
                                        ('operational_events',)).fetchone()[0] is None:
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS operational_events "
                        "(day TEXT, sequence INTEGER, event TEXT NOT NULL, PRIMARY KEY(day,sequence))"
                    )
                if write and db.execute(
                    "SELECT 1 FROM pg_class i JOIN pg_class t ON i.relnamespace=t.relnamespace "
                    "WHERE t.oid=to_regclass('interactions') AND i.relname='interaction_started'"
                ).fetchone() is None:
                    # Even IF NOT EXISTS recursively locks archive partitions.
                    # Observe the actual parent namespace under the first-use
                    # advisory lock; existing indexes need no recurring DDL.
                    db.execute(
                        "CREATE INDEX IF NOT EXISTS interaction_started ON interactions "
                        "(day, ((document::jsonb->>'started_at')),id)"
                    )
                yield db
            return
        path = self.directory / f"{day}.sqlite3"
        if write:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.directory.is_symlink() or path.is_symlink():
                raise OSError("Archive symlinks are forbidden")
            if self.directory.stat().st_mode & 0o077:
                raise OSError("Archive directory must be private (0700)")
            # Closing any descriptor of an existing database drops this process's SQLite locks.
            with suppress(FileExistsError):
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600))
            if path.stat().st_mode & 0o077:
                raise OSError("Archive file must be private (0600)")
        elif not path.exists():
            yield None
            return
        elif path.is_symlink():
            raise OSError("Archive symlinks are forbidden")
        with _sqlite_write_slot(path, write) as timeout:
            db = sqlite3.connect(path if write else path.as_uri() + "?mode=ro", uri=not write, timeout=timeout)
            try:
                with db:
                    if write:
                        db.execute("BEGIN IMMEDIATE")
                        db.execute(
                            "CREATE TABLE IF NOT EXISTS interactions "
                            "(day TEXT NOT NULL, id TEXT NOT NULL, document TEXT NOT NULL, PRIMARY KEY(day,id))"
                        )
                        db.execute(
                            "CREATE TABLE IF NOT EXISTS operational_events "
                            "(day TEXT, sequence INTEGER, event TEXT NOT NULL, PRIMARY KEY(day,sequence))"
                        )
                        db.execute(
                            "CREATE INDEX IF NOT EXISTS interaction_started ON interactions "
                            "(json_extract(document,'$.started_at'),id)"
                        )
                    yield db
            finally:
                db.close()

    def sql(self, db, query, args=()):
        return db.execute(query.replace("?", "%s") if self.dsn else query, args)

    def append_event(self, db, record):
        row = self.sql(
            db,
            "SELECT sequence,event FROM operational_events WHERE day=? ORDER BY sequence DESC LIMIT 1",
            (record["day"],),
        ).fetchone()
        sequence, previous = (row[0] + 1, json.loads(row[1])["eventHash"]) if row else (1, "0" * 64)
        event = make_event(record, sequence, previous)
        self.sql(
            db,
            "INSERT INTO operational_events(day,sequence,event) VALUES(?,?,?)",
            (record["day"], sequence, canonical(event)),
        )

    def begin(self, *, kind, caller, target, request, direction="client_to_server", correlation_id=None):
        stamp = utc_now()
        record = dict(
            id=uuid.uuid4().hex,
            day=stamp[:10],
            started_at=stamp,
            finished_at=None,
            duration_ms=None,
            kind=kind,
            caller=caller,
            target=target,
            direction=direction,
            correlation_id=correlation_id or uuid.uuid4().hex,
            status="pending",
            request=request,
            response=None,
            diagnostic=None,
        )
        with self.connect(record["day"], True) as db:
            self.sql(
                db,
                "INSERT INTO interactions(day,id,document) VALUES(?,?,?)",
                (record["day"], record["id"], json.dumps(record, ensure_ascii=False)),
            )
            self.append_event(db, record)
        return record

    def finish(self, record, response, *, duration_ms=0, diagnostic=None, metadata=None):
        record = {
            **record,
            "finished_at": utc_now(),
            "duration_ms": max(0, int(duration_ms)),
            "status": "error" if diagnostic else "success",
            "response": response,
            "diagnostic": diagnostic,
            "metadata": metadata or {},
        }
        with self.connect(record["day"], True) as db:
            updated = self.sql(
                db,
                "UPDATE interactions SET document=? WHERE day=? AND id=?",
                (json.dumps(record, ensure_ascii=False), record["day"], record["id"]),
            )
            if updated.rowcount != 1:
                raise ValueError("Interaction finish did not persist exactly one record")
            self.append_event(db, record)
        return record

    def query(
        self,
        day,
        record_id=None,
        *,
        kind=None,
        caller=None,
        status=None,
        limit=100,
        before=None,
        include_payloads: bool = False,
    ):
        checked_day(day)
        if record_id is not None and not IDENT.fullmatch(record_id):
            raise ValueError("Invalid interaction id")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("Limit must be between 1 and 500")
        with self.connect(day) as db:
            if db is None:
                return None if record_id else []
            # Use indexed exact lookup for payloads; bounded SQL metadata projection for lists.
            if record_id:
                row = self.sql(
                    db, "SELECT document FROM interactions WHERE day=? AND id=?", (day, record_id)
                ).fetchone()
                return json.loads(row[0]) if row else None

            def expr(field):
                return f"document::jsonb->>'{field}'" if self.dsn else f"json_extract(document,'$.{field}')"

            clauses, args = ["day=?"], [day]
            for key, val in (("kind", kind), ("caller", caller), ("status", status)):
                if val:
                    clauses.append(expr(key) + "=?")
                    args.append(val)
            if before:
                clauses.append(expr("started_at") + " < ?")
                args.append(before)
            args.append(limit)
            if include_payloads:
                projection = "document"
            else:
                projection = (
                    "(document::jsonb - 'request' - 'response')::text"
                    if self.dsn
                    else "json_remove(document,'$.request','$.response')"
                )
            rows = self.sql(
                db,
                "SELECT "
                + projection
                + " FROM interactions WHERE "
                + " AND ".join(clauses)
                + " ORDER BY "
                + expr("started_at")
                + " DESC,id DESC LIMIT ?",
                args,
            ).fetchall()
            if include_payloads:
                return [json.loads(row[0]) for row in rows]
            return [{k: v for k, v in json.loads(row[0]).items() if k not in ("request", "response")} for row in rows]

    def get_interaction(self, record_id: str, day: str | None = None) -> dict[str, Any] | None:
        if not IDENT.fullmatch(record_id):
            raise ValueError("Invalid interaction id")
        if day:
            checked_day(day)
            with self.connect(day) as db:
                if db is None:
                    return None
                row = self.sql(
                    db, "SELECT document FROM interactions WHERE day=? AND id=?", (day, record_id)
                ).fetchone()
                return json.loads(row[0]) if row else None
        if self.dsn:
            import psycopg

            with psycopg.connect(self.dsn, connect_timeout=5) as db:
                db.read_only = True
                row = db.execute("SELECT document FROM interactions WHERE id = %s LIMIT 1", (record_id,)).fetchone()
                return json.loads(row[0]) if row else None
        if self.directory.exists():
            for candidate in sorted(self.directory.glob("????-??-??.sqlite3"), reverse=True)[:30]:
                doc = self.query(candidate.stem, record_id)
                if doc:
                    return doc
        return None

    def query_attempts(
        self,
        *,
        application: str | None = None,
        provider: str | None = None,
        status: str | None = None,
        since: str | None = None,
        until: str | None = None,
        before: str | None = None,
        limit: int = 100,
        include_payloads: bool = True,
        search: str | None = None,
    ) -> dict[str, Any]:
        if not 1 <= limit <= 500:
            raise ValueError("Limit must be between 1 and 500")
        if self.dsn:
            import psycopg

            with psycopg.connect(self.dsn, connect_timeout=5, options="-c statement_timeout=5000") as db:
                db.read_only = True
                db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                clauses = ["document::jsonb->>'kind' IN ('llm', 'llm_attempt')"]
                args: list[Any] = []
                if application:
                    clauses.append("document::jsonb->>'caller' = %s")
                    args.append(application)
                if status:
                    clauses.append("document::jsonb->>'status' = %s")
                    args.append(status)
                if provider:
                    clauses.append(
                        "(document::jsonb->'metadata'->>'provider' = %s OR document::jsonb->>'target' LIKE %s)"
                    )
                    args.append(provider)
                    args.append(f"{provider}/%")
                if since:
                    since, _ = archive_cursor(since)
                    clauses.append("day >= %s")
                    args.append(since[:10])
                    clauses.append("document::jsonb->>'started_at' >= %s")
                    args.append(since)
                if until:
                    until, _ = archive_cursor(until)
                    clauses.append("day <= %s")
                    args.append(until[:10])
                    clauses.append("document::jsonb->>'started_at' <= %s")
                    args.append(until)
                summary_clauses, summary_args = list(clauses), list(args)
                if search:
                    summary_clauses.append("document::text ILIKE %s")
                    summary_args.append(f"%{search}%")
                if before:
                    timestamp, identifier = archive_cursor(before)
                    clauses.append("day <= %s")
                    args.append(timestamp[:10])
                    if identifier:
                        clauses.append("(document::jsonb->>'started_at',id) < (%s,%s)")
                        args.extend((timestamp, identifier))
                    else:
                        clauses.append("document::jsonb->>'started_at' < %s")
                        args.append(timestamp)
                if search:
                    clauses.append("document::text ILIKE %s")
                    args.append(f"%{search}%")
                where_clause = " WHERE " + " AND ".join(clauses)
                summary_where = " WHERE " + " AND ".join(summary_clauses)

                sum_sql = (
                    "SELECT "
                    "COUNT(*) as attempts, "
                    "COUNT(DISTINCT document::jsonb->>'correlation_id') as requests, "
                    "COALESCE(SUM(CASE WHEN document::jsonb->>'status' = 'error' THEN 1 ELSE 0 END), 0) as errors, "
                    "SUM(COALESCE((document::jsonb->'metadata'->>'input_tokens')::numeric, "
                    "(document::jsonb->'response'->'usage'->>'prompt_tokens')::numeric, "
                    "(document::jsonb->'response'->'usage'->>'input_tokens')::numeric)) as input_tokens, "
                    "SUM(COALESCE((document::jsonb->'metadata'->>'output_tokens')::numeric, "
                    "(document::jsonb->'response'->'usage'->>'completion_tokens')::numeric, "
                    "(document::jsonb->'response'->'usage'->>'output_tokens')::numeric)) as output_tokens, "
                    "ROUND(AVG((document::jsonb->>'duration_ms')::numeric)) as average_ms, "
                    "COALESCE(SUM(CASE WHEN (document::jsonb->'metadata'->>'input_tokens' IS NOT NULL "
                    "OR document::jsonb->'response'->'usage'->>'prompt_tokens' IS NOT NULL "
                    "OR document::jsonb->'response'->'usage'->>'input_tokens' IS NOT NULL) "
                    "AND (document::jsonb->'metadata'->>'output_tokens' IS NOT NULL "
                    "OR document::jsonb->'response'->'usage'->>'completion_tokens' IS NOT NULL "
                    "OR document::jsonb->'response'->'usage'->>'output_tokens' IS NOT NULL) "
                    "THEN 1 ELSE 0 END), 0) as usage_known "
                    f"FROM interactions {summary_where}"
                )
                sum_row = db.execute(sum_sql, summary_args).fetchone()

                apps_provs_sql = f"""
                    SELECT DISTINCT
                        document::jsonb->>'caller',
                        COALESCE(
                            document::jsonb->'metadata'->>'provider',
                            split_part(document::jsonb->>'target', '/', 1)
                        )
                    FROM (
                        SELECT document FROM interactions {summary_where}
                        ORDER BY (document::jsonb->>'started_at') DESC, id DESC LIMIT 500
                    ) sub
                """
                app_prov_rows = db.execute(apps_provs_sql, summary_args).fetchall()
                apps = sorted({r[0] for r in app_prov_rows if r[0]})
                provs = sorted({r[1] for r in app_prov_rows if r[1]})

                proj = "document" if include_payloads else (
                    "((document::jsonb - 'request' - 'response') || jsonb_build_object('usage_counts', "
                    "jsonb_build_object('input_tokens',document::jsonb#>'{response,usage,input_tokens}', "
                    "'prompt_tokens',document::jsonb#>'{response,usage,prompt_tokens}', "
                    "'output_tokens',document::jsonb#>'{response,usage,output_tokens}', "
                    "'completion_tokens',document::jsonb#>'{response,usage,completion_tokens}', "
                    "'cached_input_tokens',document::jsonb#>'{response,usage,cached_input_tokens}', "
                    "'prompt_tokens_details',jsonb_build_object('cached_tokens', "
                    "document::jsonb#>'{response,usage,prompt_tokens_details,cached_tokens}'))))::text"
                )
                rows_sql = (
                    f"SELECT id, day, {proj} FROM interactions {where_clause} "
                    "ORDER BY (document::jsonb->>'started_at') DESC, id DESC LIMIT %s"
                )
                rows = db.execute(rows_sql, [*args, limit + 1]).fetchall()
                attempts_list = []
                for row in rows[:limit]:
                    doc = json.loads(row[2])
                    meta = doc.get("metadata") or {}
                    resp = doc.get("response") or {}
                    usage_info = resp.get("usage") or doc.get("usage_counts") or {}
                    def count(*values):
                        return next((v for v in values if type(v) is int and 0 <= v <= 10**12), None)
                    inp_tok = count(meta.get("input_tokens"), usage_info.get("prompt_tokens"),
                                    usage_info.get("input_tokens"))
                    out_tok = count(meta.get("output_tokens"), usage_info.get("completion_tokens"),
                                    usage_info.get("output_tokens"))
                    details = usage_info.get("prompt_tokens_details") or {}
                    cached = count(usage_info.get("cached_input_tokens"),
                                   details.get("cached_tokens") if isinstance(details, dict) else None)
                    target = doc.get("target") or ""
                    prov = meta.get("provider") or (target.split("/")[0] if "/" in target else "unknown")
                    model = meta.get("model") or (target.split("/", 1)[1] if "/" in target else target)
                    diag = doc.get("diagnostic") or {}
                    diag_code = (
                        diag.get("code")
                        if isinstance(diag, dict)
                        else (diag if isinstance(diag, str) else None)
                    )

                    item: dict[str, Any] = {
                        "id": doc.get("id", row[0]),
                        "day": str(row[1]),
                        "timestamp": doc.get("started_at", ""),
                        "request_id": doc.get("correlation_id", doc.get("id", "")),
                        "application": doc.get("caller", "unknown"),
                        "function": meta.get("function", "chat"),
                        "provider": prov,
                        "model": model,
                        "status": doc.get("status", "success"),
                        "diagnostic_code": diag_code,
                        "duration_ms": doc.get("duration_ms"),
                        "input_tokens": int(inp_tok) if inp_tok is not None else None,
                        "output_tokens": int(out_tok) if out_tok is not None else None,
                        "cached_input_tokens": cached if inp_tok is not None and cached is not None
                        and cached <= inp_tok else None,
                        "payload_capture": {"state": "stored", "source": "private-archive"},
                    }
                    if include_payloads:
                        item["request"] = doc.get("request")
                        item["response"] = doc.get("response")
                    attempts_list.append(item)

                next_before = (attempts_list[-1]["timestamp"] + "~" + attempts_list[-1]["id"]
                               if len(rows) > limit else None)
                s_attempts, s_requests, s_errors, s_inp, s_out, s_avg, s_known = sum_row
                return {
                    "schema": "subllm.usage/v1",
                    "storage": "postgres",
                    "attempts": attempts_list,
                    "next_before": next_before,
                    "summary": {
                        "attempts": int(s_attempts or 0),
                        "requests": int(s_requests or 0),
                        "errors": int(s_errors or 0),
                        "input_tokens": int(s_inp) if s_inp is not None else None,
                        "output_tokens": int(s_out) if s_out is not None else None,
                        "usage_known": int(s_known or 0),
                        "average_ms": int(s_avg) if s_avg is not None else None,
                    },
                    "applications": [a for a in apps if a],
                    "providers": [p for p in provs if p],
                    "coverage": "Private archive: details contain captured requests and replies. Multiple layers may "
                    "record the same call; totals count archive records, not consolidated billable usage.",
                }
        return {
            "schema": "subllm.usage/v1",
            "storage": "empty",
            "attempts": [],
            "next_before": None,
            "summary": {
                "attempts": 0,
                "requests": 0,
                "errors": 0,
                "input_tokens": None,
                "output_tokens": None,
                "usage_known": 0,
                "average_ms": None,
            },
            "applications": [],
            "providers": [],
            "coverage": "Interaction store is not configured with PostgreSQL.",
        }

    def export_day(self, day, destination):
        """Consistent private SQLite snapshot. Never overwrite an existing archive."""
        checked_day(day)
        destination = Path(destination).absolute()
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if destination.parent.stat().st_mode & 0o077:
            raise OSError("Export directory must be private")
        fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        target = sqlite3.connect(destination)
        try:
            with self.connect(day) as source, target:
                if source is None:
                    raise ValueError("No archive for this day")
                if self.dsn:
                    source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                else:
                    source.execute("BEGIN")
                target.execute("CREATE TABLE interactions(day TEXT,id TEXT,document TEXT,PRIMARY KEY(day,id))")
                target.execute(
                    "CREATE TABLE operational_events(day TEXT,sequence INTEGER,event TEXT,PRIMARY KEY(day,sequence))"
                )
                for table, columns in (
                    ("interactions", "day,id,document"),
                    ("operational_events", "day,sequence,event"),
                ):
                    cursor = self.sql(source, f"SELECT {columns} FROM {table} WHERE day=?", (day,))
                    while rows := cursor.fetchmany(500):
                        target.executemany(
                            f"INSERT INTO {table} VALUES(?,?,?)", [(str(row[0]), *row[1:]) for row in rows]
                        )
        except BaseException:
            target.close()
            destination.unlink(missing_ok=True)
            raise
        finally:
            target.close()
