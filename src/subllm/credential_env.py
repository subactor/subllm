from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping
from contextlib import suppress
from pathlib import Path

from .errors import CredentialFileError, MissingCredentialError
from .policy import CURSOR_API_KEY_ENV, EXTRA_CREDENTIAL_ENV, PROVIDERS, SUBLLM_PROVIDER_ORDER

SUBLLM_ENV_FILE = "SUBLLM_ENV_FILE"
SUBLLM_LOCKERLESS_CREDENTIALS_FILE = "SUBLLM_LOCKERLESS_CREDENTIALS_FILE"
SUBLLM_LOCKERLESS_BASE_URL = "SUBLLM_LOCKERLESS_BASE_URL"
SUBLLM_LOCKERLESS_LEASE_TTL = "SUBLLM_LOCKERLESS_LEASE_TTL"
SUBLLM_LOCKERLESS_PURPOSE = "SUBLLM_LOCKERLESS_PURPOSE"

DEFAULT_LOCKERLESS_BASE_URL = "https://lockerless.com"
DEFAULT_LOCKERLESS_LEASE_TTL = 60
DEFAULT_LOCKERLESS_PURPOSE = "subllm-provider-routing"

POLICY_ENV_NAMES = (
    SUBLLM_PROVIDER_ORDER,
    "SUBLLM_CREDENTIAL_SOURCE",
    SUBLLM_LOCKERLESS_CREDENTIALS_FILE,
    SUBLLM_LOCKERLESS_BASE_URL,
    "SUBLLM_LOCKERLESS_TOKEN",
    SUBLLM_LOCKERLESS_LEASE_TTL,
    SUBLLM_LOCKERLESS_PURPOSE,
    "SUBLLM_POSTGRES_DSN",
    "SUBLLM_DATABASE_URL",
    "SUBLLM_GATEWAY_DATABASE_URL",
    "SUBLLM_USAGE_DB",
    "SUBLLM_ATTEMPT_TIMEOUT_SECONDS",
    "SUBLLM_SLOW_RESPONSE_SECONDS",
    "SUBLLM_TIMEOUT_DEFAULT",
    "SUBLLM_TIMEOUT_SECONDS",
    "SUBLLM_FAILURE_THRESHOLD",
    "SUBLLM_UNCREDITED_COOLDOWN_SECONDS",
)
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_LOCKERLESS_PROVIDER_LEASES: tuple[tuple[str, str, str], ...] = (
    ("ZAI_API_KEY", "api.z.ai", "https://api.z.ai"),
    ("GEMINI_API_KEY", "generativelanguage.googleapis.com", "https://generativelanguage.googleapis.com"),
    ("OPENAI_API_KEY", "api.openai.com", "https://api.openai.com"),
    ("ANTHROPIC_API_KEY", "api.anthropic.com", "https://api.anthropic.com"),
    ("CURSOR_API_KEY", "api.cursor.com", "https://api.cursor.com"),
    ("OPENROUTER_API_KEY", "openrouter.ai", "https://openrouter.ai"),
)
_LOCKERLESS_MANAGED_CREDENTIAL_NAMES: tuple[str, ...] = tuple(
    env_name for env_name, _, _ in _LOCKERLESS_PROVIDER_LEASES
)
_LOCKERLESS_CACHE_LOCK = threading.Lock()
_LOCKERLESS_CACHE: dict[tuple[str, str, int, str], tuple[float, dict[str, str]]] = {}
_PLACEHOLDER_PARTS = (
    "ADD_SIGNATURE_SECRET",
    "SIGNATURE_SECRET",
    "CHANGEME",
    "PLACEHOLDER",
    "<",
    ">",
)


def credential_names() -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            (
                *(provider.api_key_env for provider in PROVIDERS.values() if provider.api_key_env),
                *EXTRA_CREDENTIAL_ENV,
            )
        )
    )


def allowed_env_names() -> tuple[str, ...]:
    return tuple(dict.fromkeys((*credential_names(), *POLICY_ENV_NAMES)))


def is_allowed_env_name(name: str) -> bool:
    return name in set(allowed_env_names()) or name.startswith("SUBLLM_TIMEOUT_")


def credential_is_valid(provider: str, value: str | None) -> bool:
    candidate = (value or "").strip()
    if not candidate or any(part in candidate.upper() for part in _PLACEHOLDER_PARTS):
        return False
    if provider == "zai":
        if candidate.count(".") != 1:
            return False
        key_id, signature_secret = candidate.split(".", 1)
        return bool(key_id and signature_secret)
    return True


def credential_value(
    name: str,
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> str | None:
    if name not in credential_names():
        raise CredentialFileError(f"unsupported variable {name}")
    value = merged_environment(environ=environ, cwd=cwd).get(name, "").strip()
    return value or None


def cursor_api_key(
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> str:
    value = credential_value(CURSOR_API_KEY_ENV, environ=environ, cwd=cwd)
    if value is None:
        raise MissingCredentialError(f"no valid credential; configure {CURSOR_API_KEY_ENV}")
    return value


def find_env_file(
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Path | None:
    environment = os.environ if environ is None else environ
    try:
        working_directory = (cwd or Path.cwd()).resolve()
    except Exception:
        working_directory = (cwd or Path.home()).resolve()
    configured = environment.get(SUBLLM_ENV_FILE, "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = working_directory / path
        return path.absolute()

    for root in (working_directory, *working_directory.parents):
        candidates = [
            root / "subllm" / ".env",
            root / "subactor" / "subllm" / ".env",
        ]
        if root.name == "subllm":
            candidates.insert(0, root / ".env")
        for candidate in candidates:
            if candidate.is_file():
                return candidate

    user_env = Path.home() / ".config" / "subllm" / ".env"
    if user_env.is_file():
        return user_env

    return None


def _validate_file(path: Path) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError as exc:
        raise CredentialFileError(f"SubLLM credential file does not exist: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode):
        raise CredentialFileError(f"SubLLM credential file must not be a symbolic link: {path}")
    if not stat.S_ISREG(metadata.st_mode):
        raise CredentialFileError(f"SubLLM credential path is not a regular file: {path}")
    if os.name == "posix" and stat.S_IMODE(metadata.st_mode) & 0o077:
        raise CredentialFileError(f"SubLLM credential file must have mode 0600: {path}")


def _unquote(value: str, *, path: Path, line_number: int) -> str:
    if not value or value[0] not in {'"', "'"}:
        return value
    if len(value) < 2 or value[-1] != value[0]:
        raise CredentialFileError(f"unterminated quoted value in {path} at line {line_number}")
    return value[1:-1]


def load_env_file(path: Path, *, allow_other_names: bool = False) -> dict[str, str]:
    path = path.absolute()
    _validate_file(path)
    credentials: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise CredentialFileError(f"cannot read SubLLM credential file: {path}") from exc
    for line_number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").lstrip()
        name, separator, raw_value = line.partition("=")
        name = name.strip()
        if not separator or not _ENV_NAME.fullmatch(name):
            raise CredentialFileError(f"invalid assignment in {path} at line {line_number}")
        if not is_allowed_env_name(name):
            if allow_other_names:
                continue
            raise CredentialFileError(f"unsupported variable {name} in SubLLM credential file: {path}")
        if name in credentials:
            raise CredentialFileError(f"duplicate variable {name} in SubLLM credential file: {path}")
        credentials[name] = _unquote(raw_value.strip(), path=path, line_number=line_number)
    return credentials


def load_shared_environment(
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> dict[str, str]:
    path = find_env_file(environ=environ, cwd=cwd)
    if path is None:
        return {}
    return load_env_file(path)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so Lockerless bearer tokens are never forwarded."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise CredentialFileError(f"lockerless request refused HTTP redirect ({code})")


def clear_lockerless_cache() -> None:
    """Clear the in-memory Lockerless credential lease cache."""
    with _LOCKERLESS_CACHE_LOCK:
        _LOCKERLESS_CACHE.clear()


def _validate_lockerless_base(raw_base: str) -> str:
    """Validate and normalize a Lockerless API base URL (HTTPS required except loopback)."""
    base = raw_base.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    if not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise CredentialFileError("SUBLLM_LOCKERLESS_BASE_URL must be a clean http(s) origin URL")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https":
        return base
    if parsed.scheme == "http" and host in _LOOPBACK_HOSTS:
        return base
    raise CredentialFileError("SUBLLM_LOCKERLESS_BASE_URL must use https for non-loopback hosts")


def _lockerless_config(environ: Mapping[str, str]) -> tuple[str, str, int, str]:
    """Resolve and fail-closed validate Lockerless base URL, bearer token, TTL, and purpose."""
    token = environ.get("SUBLLM_LOCKERLESS_TOKEN", "").strip()
    raw_base = environ.get(SUBLLM_LOCKERLESS_BASE_URL, "").strip()
    cred_data: Mapping[str, object] | None = None

    cred_path_raw = environ.get(SUBLLM_LOCKERLESS_CREDENTIALS_FILE, "").strip()
    if not token or cred_path_raw:
        cred_path = (
            Path(cred_path_raw).expanduser()
            if cred_path_raw
            else Path.home() / ".config" / "lockerless" / "credentials.json"
        )
        if not cred_path.exists():
            raise CredentialFileError(f"lockerless credentials file not found: {cred_path}")
        _validate_file(cred_path)
        try:
            loaded = json.loads(cred_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CredentialFileError(f"invalid lockerless credentials file {cred_path}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise CredentialFileError(f"lockerless credentials file {cred_path} must contain a JSON object")
        cred_data = loaded
        if not token:
            file_token = loaded.get("token")
            if not isinstance(file_token, str) or not file_token.strip():
                raise CredentialFileError(f"lockerless credentials file {cred_path} is missing a token")
            token = file_token.strip()

    if not raw_base and cred_data is not None:
        file_base = cred_data.get("base")
        if isinstance(file_base, str) and file_base.strip():
            raw_base = file_base.strip()

    base_url = _validate_lockerless_base(raw_base or DEFAULT_LOCKERLESS_BASE_URL)

    ttl_raw = environ.get(SUBLLM_LOCKERLESS_LEASE_TTL, "").strip()
    if ttl_raw:
        try:
            ttl = int(ttl_raw)
        except ValueError as exc:
            raise CredentialFileError("SUBLLM_LOCKERLESS_LEASE_TTL must be a positive integer") from exc
        if ttl <= 0:
            raise CredentialFileError("SUBLLM_LOCKERLESS_LEASE_TTL must be a positive integer")
    else:
        ttl = DEFAULT_LOCKERLESS_LEASE_TTL

    purpose = environ.get(SUBLLM_LOCKERLESS_PURPOSE, DEFAULT_LOCKERLESS_PURPOSE).strip()
    if not purpose:
        raise CredentialFileError("SUBLLM_LOCKERLESS_PURPOSE must not be empty")

    return base_url, token, ttl, purpose


def _lockerless_request_json(
    opener: urllib.request.OpenerDirector,
    base_url: str,
    token: str,
    method: str,
    path: str,
    payload: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Execute one authenticated Lockerless API call and decode a JSON object or fail closed."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    try:
        with opener.open(request, timeout=5.0) as response:
            status = getattr(response, "status", 200)
            body = response.read().decode("utf-8")
    except CredentialFileError:
        raise
    except urllib.error.HTTPError as exc:
        raise CredentialFileError(f"lockerless API {method} {path} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError) as exc:
        raise CredentialFileError(f"lockerless API {method} {path} failed: {exc}") from exc

    if status != 200:
        raise CredentialFileError(f"lockerless API {method} {path} returned HTTP {status}")
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise CredentialFileError(f"lockerless API {method} {path} returned invalid JSON") from exc
    if not isinstance(parsed, dict):
        raise CredentialFileError(f"lockerless API {method} {path} must return a JSON object")
    return parsed


def load_lockerless_environment(
    *,
    environ: Mapping[str, str] | None = None,
    now: float | None = None,
) -> dict[str, str]:
    """Lease configured LLM provider API keys from Lockerless, caching until shortly before expiry."""
    environment = os.environ if environ is None else environ
    base_url, token, ttl, purpose = _lockerless_config(environment)
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cache_key = (base_url, token_digest, ttl, purpose)
    current_time = time.monotonic() if now is None else now

    with _LOCKERLESS_CACHE_LOCK:
        cached = _LOCKERLESS_CACHE.get(cache_key)
        if cached is not None:
            expires_at, values = cached
            if current_time < expires_at:
                return dict(values)

    opener = urllib.request.build_opener(_NoRedirect())
    inventory = _lockerless_request_json(opener, base_url, token, "GET", "/api/v1/secrets")
    if inventory.get("ok") is not True:
        raise CredentialFileError("lockerless secret inventory did not succeed")

    available: set[str] = set()
    for group_key in ("secrets", "granted"):
        entries = inventory.get(group_key)
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise CredentialFileError(f"lockerless inventory field {group_key!r} must be a list")
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            fields = entry.get("fields")
            if fields is not None and (not isinstance(fields, list) or "api_key" not in fields):
                continue
            available.add(name.strip())

    leased: dict[str, str] = {}
    min_ttl = float(ttl)
    for env_name, secret_name, origin in _LOCKERLESS_PROVIDER_LEASES:
        if secret_name not in available:
            continue
        encoded_name = urllib.parse.quote(secret_name, safe="")
        lease_data = _lockerless_request_json(
            opener,
            base_url,
            token,
            "POST",
            f"/api/v1/secrets/{encoded_name}/lease",
            payload={
                "origin": origin,
                "field": "api_key",
                "purpose": purpose,
                "ttl": ttl,
            },
        )
        if lease_data.get("ok") is not True:
            raise CredentialFileError(f"lockerless lease failed for {secret_name}")
        secret_value = lease_data.get("secret")
        if not isinstance(secret_value, str) or not secret_value.strip():
            raise CredentialFileError(f"lockerless lease returned empty secret for {secret_name}")
        leased[env_name] = secret_value.strip()
        expires_in = lease_data.get("expires_in_seconds")
        if not isinstance(expires_in, bool) and isinstance(expires_in, (int, float)) and expires_in > 0:
            min_ttl = min(min_ttl, float(expires_in))

    refresh_margin = min(5.0, min_ttl * 0.5)
    expires_at = current_time + max(0.0, min_ttl - refresh_margin)
    with _LOCKERLESS_CACHE_LOCK:
        _LOCKERLESS_CACHE[cache_key] = (expires_at, dict(leased))
    return leased


def _overlay_authoritative_credentials(
    base: Mapping[str, str],
    authoritative: Mapping[str, str],
    *,
    managed_names: Iterable[str] | None = None,
) -> dict[str, str]:
    """Replace every managed provider credential in base solely from authoritative entries."""
    merged = dict(base)
    names = credential_names() if managed_names is None else managed_names
    for name in names:
        merged.pop(name, None)
        if name in authoritative:
            merged[name] = authoritative[name]
    return merged


def merged_environment(
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Mapping[str, str]:
    environment = os.environ if environ is None else environ
    source = environment.get("SUBLLM_CREDENTIAL_SOURCE", "process").strip()
    if source not in {"process", "shared", "lockerless"}:
        raise CredentialFileError("SUBLLM_CREDENTIAL_SOURCE must be process, shared, or lockerless")
    if source == "shared":
        # Explicit operator ownership, never key rotation following a refusal.
        # Requiring a file pin avoids ambient discovery crossing service scopes.
        if not environment.get(SUBLLM_ENV_FILE, "").strip():
            raise CredentialFileError("shared credential source requires SUBLLM_ENV_FILE")
        shared = load_shared_environment(environ=environment, cwd=cwd)
        return _overlay_authoritative_credentials({**shared, **environment}, shared)
    if source == "lockerless":
        leased = load_lockerless_environment(environ=environment)
        return _overlay_authoritative_credentials(
            environment,
            leased,
            managed_names=_LOCKERLESS_MANAGED_CREDENTIAL_NAMES,
        )
    if environ is not None:
        return environ
    merged = load_shared_environment(cwd=cwd)
    merged.update(os.environ)
    return merged


def import_credentials(source_paths: Iterable[Path], target: Path) -> tuple[str, ...]:
    target = target.absolute()
    imported: dict[str, str] = {}
    if target.exists():
        imported.update(load_env_file(target))
    for source in source_paths:
        for name, value in load_env_file(source, allow_other_names=True).items():
            if not value:
                continue
            current = imported.get(name)
            if current is not None and current != value:
                raise CredentialFileError(f"conflicting values for {name}; source credentials were not changed")
            imported[name] = value
    if not any(name in imported for name in credential_names()):
        raise CredentialFileError("no provider credentials found in the source files")

    target.parent.mkdir(parents=True, exist_ok=True)
    timeout_names = sorted(name for name in imported if name.startswith('SUBLLM_TIMEOUT_'))
    names = tuple(dict.fromkeys((*allowed_env_names(), *timeout_names)))
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=".subllm-env-",
            delete=False,
        ) as temporary:
            temporary_name = temporary.name
            os.fchmod(temporary.fileno(), 0o600)
            temporary.write("# Local provider credentials. Never commit this file.\n")
            for name in names:
                if name in imported:
                    temporary.write(f"{name}={imported[name]}\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_name, target)
        temporary_name = None
        os.chmod(target, 0o600)
    except OSError as exc:
        raise CredentialFileError(f"cannot write SubLLM credential file: {target}") from exc
    finally:
        if temporary_name is not None:
            with suppress(FileNotFoundError):
                Path(temporary_name).unlink()
    return tuple(name for name in names if name in imported)
