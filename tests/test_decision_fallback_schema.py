"""The local text-model fallback for decisions gets the full context and a strict answer shape."""

from __future__ import annotations

import json

import pytest

from subllm import proxy
from subllm.proxy_decide import _build_system_one_messages, _system_one_answer_schema

QUESTIONS = [
    {"id": "route", "type": "choice", "options": {"run": "Start it", "wait": "Hold it"}},
    {"id": "safe", "type": "noul"},
    {"id": "risk", "type": "score", "options": ["1", "2", "3", "4"]},
]


def test_fallback_request_limits_answers_and_probabilities_to_the_options():
    body = proxy._ollama_system_one_body("qwen3.5:4b", [], 0.2, {"questions": QUESTIONS})
    schema = body["format"]
    assert schema["required"] == ["answers"]
    answers = schema["properties"]["answers"]
    assert answers["required"] == ["route", "safe", "risk"]
    assert {name: rule["enum"] for name, rule in answers["properties"].items()} == {
        "route": ["run", "wait"], "safe": ["true", "false"], "risk": ["1", "2", "3", "4"]}
    route = schema["properties"]["probabilities"]["properties"]["route"]
    assert route["type"] == "object" and route["required"] == ["run", "wait"]
    json.dumps(body)


@pytest.mark.parametrize("questions", [None, [], "route", [{"type": "choice", "options": ["a"]}],
                                       [{"id": "route", "type": "choice"}]])
def test_unusable_questions_keep_the_plain_json_format(questions):
    assert _system_one_answer_schema(questions) is None
    assert proxy._ollama_system_one_body("qwen3.5:4b", [], 0.2, {"questions": questions})["format"] == "json"


def test_request_without_a_payload_keeps_the_plain_json_format():
    assert proxy._ollama_system_one_body("qwen3.5:4b", [], 0.2, None)["format"] == "json"


@pytest.mark.parametrize("payload,expected", [
    ({"state": "Tests passed."}, "Tests passed."),
    ({"state": {"query": "status"}}, {"query": "status"}),
    ({"state": ["first", "second"]}, ["first", "second"]),
    ({"state": None}, {}),
    ({}, {}),
])
def test_fallback_messages_keep_the_decision_state(payload, expected):
    messages = _build_system_one_messages({**payload, "questions": QUESTIONS})
    assert json.loads(messages[1]["content"])["state"] == expected
