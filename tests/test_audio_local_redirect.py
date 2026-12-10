"""Host redirect of explicit local speech engines (faster-whisper/vosk, piper) to a non-local engine."""
import base64
import io
import wave

import pytest

from subllm import audio


def wav_b64():
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(16000)
        clip.writeframes(b"\x01\x00" * 3200)
    return base64.b64encode(out.getvalue()).decode()


@pytest.fixture
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(audio, "_node_transcribe", lambda *a: seen.append(("stt",) + a) or {"engine": "remote"})
    monkeypatch.setattr(audio, "_node_synthesize", lambda *a: seen.append(("tts",) + a) or {"engine": "remote"})
    monkeypatch.setattr(audio, "_WHISPER_MODEL", None)
    return seen


@pytest.mark.parametrize("engine", ["faster-whisper", "vosk"])
def test_explicit_local_stt_is_redirected_with_portable_options_only(monkeypatch, calls, engine):
    monkeypatch.setenv("SUBLLM_STT_LOCAL_REDIRECT", "remote")
    result = audio.transcribe({"model": "faster-whisper-large-v3-turbo-local", "engine": engine, "language": "pl",
                               "device": "cuda", "compute_type": "int8", "audio_base64": wav_b64()})
    assert result == {"engine": "remote"}
    role, model, _raw, media_type, options, _timeout = calls[0]
    assert (role, model, media_type) == ("stt", "faster-whisper-large-v3-turbo-local", "audio/wav")
    assert options == {"language": "pl"}
    assert audio._WHISPER_MODEL is None


def test_explicit_piper_is_redirected(monkeypatch, calls):
    monkeypatch.setenv("SUBLLM_TTS_LOCAL_REDIRECT", "remote")
    audio.synthesize({"model": "piper:default", "engine": "piper", "text": "Dzień dobry", "speaker": 0, "speed": 1.0})
    role, model, text, options, _timeout = calls[0]
    assert (role, model, text, options) == ("tts", "piper:default", "Dzień dobry", {"speed": 1.0})


def test_without_redirect_explicit_local_engine_stays_local(monkeypatch, calls):
    monkeypatch.delenv("SUBLLM_STT_LOCAL_REDIRECT", raising=False)
    monkeypatch.setattr(audio, "_validated_model_path", lambda *a, **k: (_ for _ in ()).throw(
        audio.SpeechError("SPEECH_MODEL_UNAVAILABLE", "local path reached", 503)), raising=False)
    with pytest.raises(audio.SpeechError):
        audio.transcribe({"model": "m", "engine": "faster-whisper", "audio_base64": wav_b64()})
    assert calls == []


def test_explicit_remote_engines_are_not_rewritten(monkeypatch, calls):
    monkeypatch.setenv("SUBLLM_STT_LOCAL_REDIRECT", "remote")
    monkeypatch.setattr(audio, "_remote_transcribe", lambda *a: {"engine": "openai"})
    assert audio.transcribe({"model": "m", "engine": "openai", "audio_base64": wav_b64()}) == {"engine": "openai"}
    assert calls == []


@pytest.mark.parametrize("value", ["piper", "faster-whisper", "vosk", "bogus"])
def test_invalid_redirect_fails_closed(monkeypatch, calls, value):
    monkeypatch.setenv("SUBLLM_STT_LOCAL_REDIRECT", value)
    with pytest.raises(audio.SpeechError) as error:
        audio.transcribe({"model": "m", "engine": "faster-whisper", "audio_base64": wav_b64()})
    assert error.value.code == "SPEECH_BACKEND_UNAVAILABLE" and error.value.status == 503
    assert calls == []


def test_capabilities_report_redirect(monkeypatch):
    monkeypatch.setenv("SUBLLM_STT_LOCAL_REDIRECT", "remote")
    monkeypatch.setenv("SUBLLM_TTS_LOCAL_REDIRECT", "nope")
    assert audio.speech_capabilities()["local_redirect"] == {"stt": "remote", "tts": "invalid"}
