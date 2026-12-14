"""OpenAI-compatible stream terminal shapes accepted by NativeStream."""
from __future__ import annotations

import json

import pytest

from subllm.stream_protocol import NativeStream, StreamProtocolError

USAGE = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}


def _feed(state, *frames):
    events = []
    for frame in frames:
        events.extend(state.feed("", frame if isinstance(frame, str) else json.dumps(frame)))
    return events


def test_usage_in_the_finish_chunk_is_final_usage():
    # DeepSeek/CometAPI: the last chunk carries finish_reason and usage together.
    state = NativeStream("openai-compatible")
    events = _feed(
        state,
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "OK"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"content": "."}, "finish_reason": None}], "usage": None},
        {"choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": "stop"}], "usage": USAGE},
        "[DONE]",
    )
    result = state.finish()
    assert result["content"] == "OK."
    assert result["finish_reason"] == "stop"
    assert state.final_usage is True
    assert state.usage["completion_tokens"] == 2
    assert [kind for kind, _, _ in events].count("usage") == 1


def test_usage_in_a_separate_empty_choices_chunk_still_works():
    state = NativeStream("openai-compatible")
    _feed(
        state,
        {"choices": [{"delta": {"content": "hi"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": USAGE},
        "[DONE]",
    )
    assert state.finish()["content"] == "hi"
    assert state.final_usage is True


@pytest.mark.parametrize("frame", [
    {"choices": [{"delta": {"content": "x"}, "finish_reason": None}], "usage": USAGE},
    {"choices": [], "usage": USAGE},
])
def test_usage_before_any_finish_is_rejected(frame):
    with pytest.raises(StreamProtocolError, match="usage before finish"):
        _feed(NativeStream("openai-compatible"), frame)


def test_delta_after_finish_is_still_rejected():
    state = NativeStream("openai-compatible")
    _feed(state, {"choices": [{"delta": {"content": "a"}, "finish_reason": "stop"}], "usage": USAGE})
    with pytest.raises(StreamProtocolError, match="delta after finish"):
        _feed(state, {"choices": [{"delta": {"content": "b"}}]})


def test_cometapi_empty_finish_reason_reasoning_and_trailing_empty_choice_usage():
    state = NativeStream("openai-compatible")
    events = _feed(
        state,
        {"choices": [{"index": 0, "delta": {"reasoning_content": "think"}, "finish_reason": ""}]},
        {"choices": [{"index": 0, "delta": {"content": "OK"}, "finish_reason": ""}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": None}], "usage": USAGE},
        "[DONE]",
    )
    result = state.finish()
    assert result["content"] == "OK"
    assert result["finish_reason"] == "stop"
    assert state.final_usage is True
    assert state.usage["completion_tokens"] == 2
    assert [kind for kind, _, _ in events] == ["text_delta", "usage"]


def test_openai_usage_chunk_with_omitted_choices():
    state = NativeStream("openai-compatible")
    _feed(
        state,
        {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": "stop"}]},
        {"usage": USAGE},
        "[DONE]",
    )
    assert state.finish()["content"] == "hi"
    assert state.final_usage is True
