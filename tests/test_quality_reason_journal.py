"""The attempt journal keeps the fixed quality-rejection reason, never content."""
import os
import sqlite3

import pytest

from subllm import client_routes, complete
from subllm.client_types import CompletionResponse, _RetryableAttemptError
from subllm.quality import QUALITY_REASONS, validate_response
from subllm.usage import record_attempt

ENV = {"ZAI_API_KEY": "id.secret", "SUBLLM_PROVIDER_ORDER": "zai"}
MESSAGES = [{"role": "user", "content": "Return a JSON object."}]


@pytest.mark.parametrize(("content", "finish", "fmt", "reason"), (
    ("", "stop", None, "empty"),
    ('{"a":1}', "length", {"type": "json_object"}, "incomplete"),
    ("SECRET-PROSE", "stop", {"type": "json_object"}, "invalid_json"),
    ("[]", "stop", {"type": "json_object"}, "not_json_object"),
))
def test_rejection_carries_a_fixed_reason(content, finish, fmt, reason):
    with pytest.raises(_RetryableAttemptError) as raised:
        validate_response(CompletionResponse(content, "zai", "glm-5.3", finish_reason=finish), fmt)
    assert raised.value.reason == reason
    assert raised.value.reason in QUALITY_REASONS


def _rows():
    with sqlite3.connect(os.environ["SUBLLM_USAGE_DB"]) as db:
        return db.execute("select model,status,diagnostic_code,diagnostic_reason from attempts order by id").fetchall()


def test_journal_records_reason_for_rejected_attempt_only(monkeypatch):
    answers = iter(["SECRET-PROSE", '{"ok": true}'])

    def invoke(route, *args, **kwargs):
        return CompletionResponse(next(answers), route.provider, route.wire_model,
                                  usage={"prompt_tokens": 5, "completion_tokens": 3}, finish_reason="stop")

    monkeypatch.setattr(client_routes, "_invoke_route", invoke)
    result = complete("todo2code", "semantic", MESSAGES, environ=ENV, response_format={"type": "json_object"})
    assert result.content == '{"ok": true}'
    rows = _rows()
    assert [(status, code, reason) for _, status, code, reason in rows] == [
        ("error", "SUBLLM-RESPONSE-QUALITY-REJECTED", "invalid_json"),
        ("success", None, None),
    ]
    with open(os.environ["SUBLLM_USAGE_DB"], "rb") as handle:
        assert b"SECRET-PROSE" not in handle.read()


def test_existing_journal_without_the_column_is_migrated(tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE attempts (
 id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, request_id TEXT NOT NULL,
 application TEXT NOT NULL, function TEXT NOT NULL, provider TEXT NOT NULL,
 model TEXT NOT NULL, status TEXT NOT NULL, diagnostic_code TEXT,
 duration_ms INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
 event_key TEXT, archive_id TEXT, archive_day TEXT)""")
    monkeypatch.setenv("SUBLLM_USAGE_DB", str(path))
    assert record_attempt(request_id="r1", application="app", function="fn", provider="cometapi",
                          model="deepseek-v4.1-flash-1017", status="error",
                          diagnostic_code="SUBLLM-RESPONSE-QUALITY-REJECTED", diagnostic_reason="empty",
                          duration_ms=10, usage={}) is True
    assert _rows() == [("deepseek-v4.1-flash-1017", "error", "SUBLLM-RESPONSE-QUALITY-REJECTED", "empty")]
