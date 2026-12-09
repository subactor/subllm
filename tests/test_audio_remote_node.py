"""Fleet speech node engine ("remote"): SubLLM protocol forwarding, e.g. to the Jetson Orin bridge."""
import base64
import io
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from subllm import audio


def wav_bytes(rate=16000, seconds=0.2):
    output = io.BytesIO()
    with wave.open(output, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(b"\x01\x00" * int(rate * seconds))
    return output.getvalue()


@pytest.fixture
def node(tmp_path, monkeypatch):
    seen = []
    replies = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), body))
            status, payload = replies.get(self.path, (404, {"error": "not_found"}))
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    for role in ("stt", "tts"):
        token = tmp_path / f"{role}.token"
        token.write_text(f"secret-{role}\n")
        monkeypatch.setenv(f"SUBLLM_{role.upper()}_ENGINE", "remote")
        monkeypatch.setenv(f"SUBLLM_{role.upper()}_REMOTE_URL", url + "/")
        monkeypatch.setenv(f"SUBLLM_{role.upper()}_REMOTE_TOKEN_FILE", str(token))
    monkeypatch.setattr(audio, "_WHISPER_MODEL", None)
    yield seen, replies
    server.shutdown()


def test_host_default_stt_goes_to_node_with_token_and_pcm(node):
    seen, replies = node
    replies["/v1/speech/transcribe"] = (200, {"ok": True, "text": "dzień dobry", "engine": "sherpa-onnx-nemotron-pl",
                                               "language": "pl"})
    result = audio.transcribe({"model": "faster-whisper-large-v3-turbo-local", "language": "pl", "device": "cuda",
                               "compute_type": "int8", "audio_base64": base64.b64encode(wav_bytes()).decode()})

    assert result == {"schema": "subllm.speech-transcription/v1", "ok": True, "text": "dzień dobry",
                      "engine": "remote", "model": "faster-whisper-large-v3-turbo-local", "language": "pl"}
    path, auth, body = seen[0]
    assert path == "/v1/speech/transcribe" and auth == "Bearer secret-stt"
    assert body["media_type"] == "audio/wav" and body["language"] == "pl"
    assert "device" not in body and "compute_type" not in body
    with wave.open(io.BytesIO(base64.b64decode(body["audio_base64"]))) as clip:
        assert clip.getframerate() == body["sample_rate"]
    assert audio._WHISPER_MODEL is None


def test_host_default_tts_goes_to_node_and_returns_local_schema(node):
    seen, replies = node
    speech = wav_bytes(rate=22050)
    replies["/v1/speech/synthesize"] = (200, {"ok": True, "audio_base64": base64.b64encode(speech).decode(),
                                               "content_type": "audio/wav", "engine": "piper-pl-gosia"})
    result = audio.synthesize({"model": "piper:default", "text": "Dzień dobry", "speaker": 0, "speed": 1.1})

    assert result["schema"] == "subllm.speech-synthesis/v1" and result["engine"] == "remote"
    assert result["media_type"] == "audio/wav" and base64.b64decode(result["audio_base64"]) == speech
    path, auth, body = seen[0]
    assert auth == "Bearer secret-tts" and body == {"text": "Dzień dobry", "speed": 1.1}


@pytest.mark.parametrize("status,payload", [(400, {"error": "invalid_audio"}), (503, {"error": "busy"})])
def test_node_failure_is_backend_unavailable_without_local_fallback(node, status, payload):
    seen, replies = node
    replies["/v1/speech/transcribe"] = (status, payload)
    with pytest.raises(audio.SpeechError) as error:
        audio.transcribe({"model": "m", "audio_base64": base64.b64encode(wav_bytes()).decode()})
    assert error.value.code == "SPEECH_BACKEND_UNAVAILABLE" and error.value.status == 503
    assert audio._WHISPER_MODEL is None


def test_node_returning_non_wav_is_rejected(node):
    _seen, replies = node
    replies["/v1/speech/synthesize"] = (200, {"ok": True, "audio_base64": base64.b64encode(b"not audio").decode()})
    with pytest.raises(audio.SpeechError) as error:
        audio.synthesize({"model": "piper:default", "text": "test"})
    assert error.value.code == "SPEECH_RESPONSE_INVALID"


@pytest.mark.parametrize("url", ["", "ftp://127.0.0.1/x", "http://192.168.188.13:11437"])
def test_node_requires_https_or_loopback_tunnel(monkeypatch, url):
    monkeypatch.setenv("SUBLLM_TTS_ENGINE", "remote")
    monkeypatch.setenv("SUBLLM_TTS_REMOTE_URL", url)
    monkeypatch.setattr(audio, "_node_post", audio._node_post)
    with pytest.raises(audio.SpeechError) as error:
        audio.synthesize({"model": "piper:default", "text": "test"})
    assert error.value.code == "SPEECH_BACKEND_UNAVAILABLE"


def test_compressed_audio_is_converted_to_16k_wav_for_the_node(node):
    av = pytest.importorskip("av")
    seen, replies = node
    replies["/v1/speech/transcribe"] = (200, {"ok": True, "text": "ok"})
    source = io.BytesIO()
    with av.open(source, mode="w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=48000)
        stream.layout = "mono"
        frame = av.AudioFrame(format="s16", layout="mono", samples=48000 // 5)
        frame.planes[0].update(b"\x01\x00" * (48000 // 5))
        frame.sample_rate = 48000
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            container.mux(packet)
    audio.transcribe({"model": "m", "audio_base64": base64.b64encode(source.getvalue()).decode()})
    body = seen[0][2]
    with wave.open(io.BytesIO(base64.b64decode(body["audio_base64"]))) as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) == (16000, 1, 2)
        assert clip.getnframes() > 0
    assert body["sample_rate"] == 16000


def test_capabilities_report_remote_node(node):
    caps = audio.speech_capabilities()
    assert caps["backends"]["stt-remote"] is True and caps["default_engines"] == {"stt": "remote", "tts": "remote"}
