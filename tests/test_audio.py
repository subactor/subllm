"""Provider compatibility tests for the existing OQLLM speech API contract."""

import base64
import io
import json
import wave
from urllib.error import HTTPError

import pytest

from subllm import audio


def test_openrouter_stt_uses_json_and_returns_existing_envelope(monkeypatch):
    monkeypatch.setenv("SUBLLM_STT_URL", "https://openrouter.ai/api/v1/audio/transcriptions")

    def request(role, body, content_type, timeout):
        assert (role, content_type, timeout) == ("stt", "application/json", 12)
        assert json.loads(body) == {
            "model": "qwen/qwen3-asr-0.6b",
            "language": "pl",
            "input_audio": {"data": base64.b64encode(b"fixture").decode(), "format": "webm"},
        }
        return '{"text":"Pokaż urządzenia."}'.encode()

    monkeypatch.setattr(audio, "_remote_request", request)
    result = audio._remote_transcribe(
        "qwen/qwen3-asr-0.6b",
        b"fixture",
        "audio/webm",
        {"language": "pl-PL", "initial_prompt": "Subactor, Willmux"},
        12,
    )
    assert result["schema"] == "subllm.speech-transcription/v1"
    assert result["text"] == "Pokaż urządzenia."


def test_openrouter_tts_uses_mp3_and_returns_mono_wav(monkeypatch):
    monkeypatch.setenv("SUBLLM_TTS_URL", "https://openrouter.ai/api/v1/audio/speech")

    def request(role, body, content_type, timeout):
        assert (role, content_type, timeout) == ("tts", "application/json", 120)
        assert json.loads(body) == {
            "model": "fish-audio/s3-pro:free", "input": "Urządzenia.", "response_format": "mp3",
        }
        return b"fixture"

    def decode(raw, container, *, rate=16000):
        assert (raw, container, rate) == (b"fixture", "mp3", 24000)
        return b"\0\0" * 2400

    monkeypatch.setattr(audio, "_remote_request", request)
    monkeypatch.setattr(audio, "_decode_speech_pcm", decode)
    result = audio.synthesize({"model": "fish-audio/s3-pro:free", "text": "Urządzenia.", "engine": "openai"})
    assert result["media_type"] == "audio/wav"
    with wave.open(io.BytesIO(base64.b64decode(result["audio_base64"]))) as output:
        assert (output.getnchannels(), output.getsampwidth(), output.getframerate(), output.getnframes()) == (
            1, 2, 24000, 2400,
        )


@pytest.mark.parametrize(("http", "code", "status"), [
    (401, "SPEECH_PROVIDER_AUTH_FAILED", 503),
    (402, "SPEECH_PROVIDER_BUDGET_REQUIRED", 503),
    (403, "SPEECH_PROVIDER_ACCESS_DENIED", 503),
    (429, "SPEECH_PROVIDER_RATE_LIMITED", 429),
])
def test_openrouter_provider_failure_is_reported_without_body(monkeypatch, http, code, status):
    url = "https://openrouter.ai/api/v1/audio/transcriptions"
    monkeypatch.setenv("SUBLLM_STT_URL", url)

    class Opener:
        def open(self, request, timeout):
            raise HTTPError(url, http, "private provider detail", {}, io.BytesIO(b"private body"))

    monkeypatch.setattr(audio, "build_opener", lambda *_: Opener())
    with pytest.raises(audio.SpeechError) as failure:
        audio._remote_request("stt", b"{}", "application/json", 1)
    assert (failure.value.code, failure.value.status) == (code, status)
    assert "private" not in str(failure.value)

def test_configured_vosk_default_routes_a_legacy_client_model(monkeypatch):
    monkeypatch.setenv("SUBLLM_STT_ENGINE", "vosk")
    monkeypatch.setenv("SUBLLM_STT_MODEL", "vosk-model-small-pl-0.22")
    configured = audio._select_engine("stt", {"model": "whisper-1"}, {})
    explicit = audio._select_engine("stt", {"model": "my-vosk"}, {"engine": "vosk"})
    assert configured == ("vosk", "vosk-model-small-pl-0.22", {})
    assert explicit == ("vosk", "my-vosk", {})
