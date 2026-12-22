"""Speech inference adapters behind the SubLLM gateway, never in UI clients."""

from __future__ import annotations

import base64
import importlib.util
import inspect
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
import wave
from fractions import Fraction
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .runtime_profile import PARAMETERS, ProfileError, capabilities, validate_parameters

MAX_AUDIO_BYTES = 7 * 1024 * 1024
MAX_AUDIO_SECONDS = 120
_OPENROUTER_SPEECH_URLS = {
    "stt": "https://openrouter.ai/api/v1/audio/transcriptions",
    "tts": "https://openrouter.ai/api/v1/audio/speech",
}
_OPENROUTER_SPEECH_ERRORS = {
    401: "SPEECH_PROVIDER_AUTH_FAILED",
    402: "SPEECH_PROVIDER_BUDGET_REQUIRED",
    403: "SPEECH_PROVIDER_ACCESS_DENIED",
    429: "SPEECH_PROVIDER_RATE_LIMITED",
}
_MODEL_LOCK = threading.RLock()
_WHISPER_MODEL = None
_WHISPER_KEY = None
_VOSK_MODEL = None
_VOSK_PATH = None


class SpeechError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.status = code, status


def _roots():
    configured = os.environ.get("SUBLLM_SPEECH_MODEL_ROOTS")
    if configured:
        return [Path(value).expanduser().resolve() for value in configured.split(os.pathsep) if value]
    return [
        Path("/usr/share/heyasa-speech"),
        Path("/usr/share/piper"),
        Path.home() / ".config/stts-python/models/piper",
        Path.home() / ".config/stts-python/models/vosk",
        Path.home() / ".local/share/heyasa/models",
    ]


def _piper_bin():
    explicit = os.environ.get("SUBLLM_PIPER_BIN")
    candidates = (
        [explicit] if explicit else [shutil.which("piper"), str(Path.home() / ".config/stts-python/bin/piper/piper")]
    )
    return next((str(Path(p).resolve()) for p in candidates if p and Path(p).is_file() and os.access(p, os.X_OK)), None)


def _is_vosk_model(path):
    for name in ("am/final.mdl", "conf/mfcc.conf"):
        marker = path / name
        if not marker.is_file() or not marker.resolve().is_relative_to(path):
            return False
    return True


def _model_path(model, role):
    if not isinstance(model, str) or not model or len(model) > 2048 or "\x00" in model:
        raise SpeechError("SPEECH_MODEL_INVALID", "A model identifier is required")
    if model == "piper:default":
        model = (
            os.environ.get("SUBLLM_PIPER_MODEL")
            or os.environ.get("HEYASA_PIPER_MODEL")
            or os.environ.get("WILLMUX_PIPER_MODEL")
            or ""
        )
        if not model:
            models = _installed_models()
            model = next((m["id"] for m in models if m["role"] == "tts"), "")
    candidates = [Path(model).expanduser()] if Path(model).is_absolute() else []
    for root in _roots():
        candidates.append(root / model)
        if role == "stt":
            candidates.append(root / ("faster-whisper-" + model))
    for candidate in candidates:
        path = candidate.resolve()
        if not any(path.is_relative_to(root.resolve()) for root in _roots()):
            continue
        if role == "stt" and path.is_dir() and (path / "model.bin").is_file():
            return path
        if role == "vosk" and _is_vosk_model(path):
            return path
        if role == "tts" and path.is_file() and path.suffix == ".onnx" and Path(str(path) + ".json").is_file():
            return path
    raise SpeechError(
        "SPEECH_MODEL_UNAVAILABLE", "Configured speech model is not installed in an allowed model root", 503
    )


def _installed_models():
    result = []
    for root in _roots():
        if not root.is_dir():
            continue
        # Bound discovery to the declared model roots, without downloading.
        for path in root.rglob("model.bin"):
            if len(result) >= 100:
                break
            result.append({"id": str(path.parent), "role": "stt", "engine": "faster-whisper"})
        for marker in root.rglob("am/final.mdl"):
            if len(result) >= 100:
                break
            directory = marker.parent.parent.resolve()
            if directory.is_relative_to(root.resolve()) and _is_vosk_model(directory):
                result.append({"id": str(directory), "role": "stt", "engine": "vosk"})
        for path in root.rglob("*.onnx"):
            if len(result) >= 100:
                break
            if Path(str(path) + ".json").is_file():
                result.append({"id": str(path), "role": "tts", "engine": "piper"})
    return result


# Options the OpenAI-compatible remote speech API accepts; local-only tuning
# (device, compute_type, cpu_threads, piper speaker ...) is dropped only when the
# remote engine was selected by the host default, never for an explicit request.
_REMOTE_OPTIONS = {"stt": frozenset({"language", "temperature", "initial_prompt"}),
                   "tts": frozenset({"voice", "speed", "format", "language"})}
# A fleet speech node (engine "remote", e.g. the Jetson Orin bridge) speaks the
# SubLLM speech protocol itself and accepts only these portable options.
_NODE_OPTIONS = {"stt": frozenset({"language"}), "tts": frozenset({"language", "speed"})}
_NODE_SAMPLE_RATE = 16000
_LOCAL_ENGINES = {"stt": "faster-whisper", "tts": "piper"}
_LOCAL_FAMILY = {"stt": frozenset({"faster-whisper", "vosk"}), "tts": frozenset({"piper"})}


def local_redirect(role):
    """Engine that serves explicit local-engine requests on a host without local voice, or None.

    ``SUBLLM_STT_LOCAL_REDIRECT``/``SUBLLM_TTS_LOCAL_REDIRECT`` name a non-local engine (``remote``
    or ``openai``); unset keeps explicit local engines local. Invalid values fail closed.
    """
    value = os.environ.get("SUBLLM_" + role.upper() + "_LOCAL_REDIRECT", "").strip()
    if not value:
        return None
    if value not in PARAMETERS[role]["engine"] or value in _LOCAL_FAMILY[role]:
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "The configured local speech redirect is not supported", 503)
    return value


def default_engine(role):
    """Host default speech engine from ``SUBLLM_STT_ENGINE``/``SUBLLM_TTS_ENGINE`` (fail closed)."""
    value = os.environ.get("SUBLLM_" + role.upper() + "_ENGINE", "").strip()
    if not value:
        return _LOCAL_ENGINES[role]
    if value not in PARAMETERS[role]["engine"]:
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "The configured default speech engine is not supported", 503)
    return value


def _select_engine(role, payload, options):
    """Return (engine, model, options); host-defaulted remote calls get remote model and options."""
    explicit = options.pop("engine", None)
    redirect = local_redirect(role) if explicit in _LOCAL_FAMILY[role] else None
    if redirect:
        # The host serves no local voice: the request is handled like a host-defaulted one.
        explicit = None
    engine = redirect or explicit or default_engine(role)
    model = payload.get("model")
    if engine == "openai" and explicit is None:
        options = {k: v for k, v in options.items() if k in _REMOTE_OPTIONS[role] or k == "timeout"}
        model = os.environ.get("SUBLLM_" + role.upper() + "_MODEL", "").strip() or model
    elif engine == "remote":
        options = {k: v for k, v in options.items() if k in _NODE_OPTIONS[role] or k == "timeout"}
        model = os.environ.get("SUBLLM_" + role.upper() + "_MODEL", "").strip() or model
    elif engine == "vosk" and explicit is None:
        model = os.environ.get("SUBLLM_STT_MODEL", "").strip() or model
    return engine, model, options


def speech_capabilities():
    result = capabilities()
    result["models"] = _installed_models()
    result["backends"] = {
        "faster-whisper": importlib.util.find_spec("faster_whisper") is not None,
        "vosk": all(importlib.util.find_spec(module) is not None for module in ("vosk", "av")),
        "piper": _piper_bin() is not None,
        "stt-openai": bool(os.environ.get("SUBLLM_STT_URL")),
        "tts-openai": bool(os.environ.get("SUBLLM_TTS_URL")),
        "stt-remote": bool(os.environ.get("SUBLLM_STT_REMOTE_URL")),
        "tts-remote": bool(os.environ.get("SUBLLM_TTS_REMOTE_URL")),
    }
    defaults = {}
    for role in ("stt", "tts"):
        try:
            defaults[role] = default_engine(role)
        except SpeechError:
            defaults[role] = "invalid"
    result["default_engines"] = defaults
    redirects = {}
    for role in ("stt", "tts"):
        try:
            redirects[role] = local_redirect(role)
        except SpeechError:
            redirects[role] = "invalid"
    result["local_redirect"] = redirects
    return result


def _parameters(payload, role, input_name):
    if not isinstance(payload, dict):
        raise SpeechError("SPEECH_REQUEST_INVALID", "A JSON object is required")
    allowed = set(PARAMETERS[role]) | {"model", input_name, "media_type"}
    if set(payload) - allowed:
        raise SpeechError("SPEECH_PARAMETER_INVALID", "Unsupported speech request fields")
    model = payload.get("model")
    if not isinstance(model, str) or not model or len(model) > 2048 or any(ord(c) < 32 for c in model):
        raise SpeechError("SPEECH_MODEL_INVALID", "A model identifier is required")
    try:
        return validate_parameters(role, {k: v for k, v in payload.items() if k in PARAMETERS[role]})
    except ProfileError as error:
        raise SpeechError("SPEECH_PARAMETER_INVALID", str(error)) from None


def _compressed_audio(raw, media_type):
    try:
        import av
    except ImportError:
        raise SpeechError(
            "SPEECH_BACKEND_UNAVAILABLE", "Compressed audio validation requires the speech decoder", 503
        ) from None
    try:
        container = "ogg" if media_type == "audio/ogg" else "matroska"
        with av.open(io.BytesIO(raw), mode="r", format=container) as clip:
            if len(clip.streams.audio) != 1:
                raise ValueError("A single audio stream is required")
            duration = Fraction()
            frames = 0
            for frame in clip.decode(audio=0):
                if (
                    not 0 < frame.sample_rate <= 192000
                    or len(frame.layout.channels) not in {1, 2}
                    or frame.samples <= 0
                ):
                    raise ValueError("Invalid decoded audio shape")
                frames += 1
                duration += Fraction(frame.samples, frame.sample_rate)
                if duration > MAX_AUDIO_SECONDS:
                    raise ValueError("Excessive decoded audio duration")
            if not frames:
                raise ValueError("Empty audio stream")
    except Exception:
        raise SpeechError("SPEECH_AUDIO_INVALID", "Invalid or excessive compressed audio") from None


def _audio(payload):
    encoded = payload.get("audio_base64")
    if not isinstance(encoded, str) or len(encoded) > (MAX_AUDIO_BYTES * 4 // 3 + 8):
        raise SpeechError("SPEECH_AUDIO_INVALID", "A bounded base64 audio clip is required", 413)
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise SpeechError("SPEECH_AUDIO_INVALID", "Invalid audio encoding") from None
    if not 44 <= len(raw) <= MAX_AUDIO_BYTES:
        raise SpeechError("SPEECH_AUDIO_INVALID", "Audio size is outside supported bounds", 413)
    detected = None
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        detected = "audio/wav"
    elif raw[:4] == b"OggS":
        detected = "audio/ogg"
    elif raw[:4] == b"\x1aE\xdf\xa3":
        detected = "audio/webm"
    declared = payload.get("media_type", detected)
    media_type = declared.split(";", 1)[0].strip().lower() if isinstance(declared, str) else None
    canonical = "audio/wav" if media_type == "audio/x-wav" else media_type
    if detected is None or canonical != detected:
        raise SpeechError("SPEECH_AUDIO_INVALID", "Unsupported audio media type", 415)
    if media_type in {"audio/wav", "audio/x-wav"}:
        try:
            with wave.open(io.BytesIO(raw)) as clip:
                if (
                    not 0 < clip.getframerate() <= 192000
                    or clip.getnchannels() not in {1, 2}
                    or clip.getnframes() / clip.getframerate() > MAX_AUDIO_SECONDS
                ):
                    raise ValueError
        except (wave.Error, EOFError, ValueError):
            raise SpeechError("SPEECH_AUDIO_INVALID", "Invalid or excessive PCM WAV duration") from None
    else:
        _compressed_audio(raw, media_type)
    return raw, media_type


def _vosk_pcm(raw, media_type):
    container = {"audio/wav": "wav", "audio/x-wav": "wav", "audio/ogg": "ogg", "audio/webm": "matroska"}[media_type]
    return _decode_speech_pcm(raw, container)


def _decode_speech_pcm(raw, container, *, rate=16000):
    try:
        import av
    except ImportError:
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Speech audio conversion requires PyAV", 503) from None

    pcm = bytearray()
    try:
        with av.open(io.BytesIO(raw), mode="r", format=container) as clip:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)

            def append(frames):
                for frame in frames:
                    size = frame.samples * 2
                    if len(pcm) + size > MAX_AUDIO_SECONDS * rate * 2:
                        raise ValueError
                    pcm.extend(memoryview(frame.planes[0])[:size])

            for frame in clip.decode(audio=0):
                append(resampler.resample(frame))
            append(resampler.resample(None))
        if not pcm:
            raise ValueError
    except Exception:
        raise SpeechError("SPEECH_AUDIO_INVALID", "Could not convert bounded audio to mono PCM") from None
    return pcm


def _vosk_transcribe(model, raw, media_type, options):
    language = options.pop("language", None)
    if options:
        raise SpeechError("SPEECH_PARAMETER_INVALID", "Vosk accepts only the language hint and the model directory")
    path = _model_path(model, "vosk")
    try:
        from vosk import KaldiRecognizer, Model
    except (ImportError, OSError):
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Local Vosk runtime is unavailable", 503) from None

    pcm = _vosk_pcm(raw, media_type)
    global _VOSK_MODEL, _VOSK_PATH
    try:
        with _MODEL_LOCK:
            if path != _VOSK_PATH:
                _VOSK_MODEL = Model(str(path))
                _VOSK_PATH = path
            recognizer = KaldiRecognizer(_VOSK_MODEL, 16000)
        segments = []
        for offset in range(0, len(pcm), 8000):
            if recognizer.AcceptWaveform(bytes(pcm[offset : offset + 8000])):
                segments.append(json.loads(recognizer.Result())["text"])
        segments.append(json.loads(recognizer.FinalResult())["text"])
        text = " ".join(segment.strip() for segment in segments if segment.strip())
    except Exception:
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Local Vosk recognition could not be completed", 503) from None
    return {
        "schema": "subllm.speech-transcription/v1",
        "ok": True,
        "engine": "vosk",
        "model": model,
        "language": language,
        "text": text,
    }


def transcribe(payload):
    options = _parameters(payload, "stt", "audio_base64")
    raw, media_type = _audio(payload)
    engine, model, options = _select_engine("stt", payload, options)
    timeout = options.pop("timeout", 120)
    if engine == "openai":
        return _remote_transcribe(model, raw, media_type, options, timeout)
    if engine == "remote":
        return _node_transcribe(model, raw, media_type, options, timeout)
    if engine == "vosk":
        return _vosk_transcribe(model, raw, media_type, options)
    path = _model_path(payload.get("model"), "stt")
    device = options.pop("device", "auto")
    compute = options.pop("compute_type", "int8")
    threads = options.pop("cpu_threads", min(8, os.cpu_count() or 1))
    extra = options.pop("backend_options", {})
    if set(extra) & set(PARAMETERS["stt"]):
        raise SpeechError("SPEECH_PARAMETER_INVALID", "Use named controls for declared STT parameters")
    options.update(extra)
    if options.get("language"):
        options["language"] = options["language"].split("-")[0].split("_")[0]
    elif "language" in options:
        options["language"] = None
    global _WHISPER_MODEL, _WHISPER_KEY
    try:
        from faster_whisper import WhisperModel

        with _MODEL_LOCK:
            key = (str(path), device, compute, threads)
            if key != _WHISPER_KEY:
                model = WhisperModel(
                    str(path), device=device, compute_type=compute, cpu_threads=threads, local_files_only=True
                )
                _WHISPER_MODEL, _WHISPER_KEY = model, key
            inspect.signature(_WHISPER_MODEL.transcribe).bind(io.BytesIO(raw), **options)
            segments, info = _WHISPER_MODEL.transcribe(io.BytesIO(raw), **options)
            text = " ".join(segment.text.strip() for segment in segments).strip()
    except (TypeError, ValueError):
        raise SpeechError("SPEECH_PARAMETER_INVALID", "The speech backend rejected model parameters") from None
    except Exception:
        raise SpeechError(
            "SPEECH_BACKEND_UNAVAILABLE", "Local speech recognition could not be completed", 503
        ) from None
    return {
        "schema": "subllm.speech-transcription/v1",
        "ok": True,
        "text": text,
        "engine": "faster-whisper",
        "model": payload["model"],
        "language": info.language,
    }


def synthesize(payload):
    options = _parameters(payload, "tts", "text")
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        raise SpeechError("SPEECH_TEXT_INVALID", "Speech text must contain 1 to 4096 characters")
    engine, model, options = _select_engine("tts", payload, options)
    timeout = options.pop("timeout", 120)
    if engine == "openai":
        return _remote_synthesize(model, text, options, timeout)
    if engine == "remote":
        return _node_synthesize(model, text, options, timeout)
    path = _model_path(payload.get("model"), "tts")
    binary = _piper_bin()
    if not binary:
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Native Piper is not installed", 503)
    if options.pop("voice", ""):
        raise SpeechError("SPEECH_PARAMETER_INVALID", "Select the Piper voice with the model control")
    options.pop("language", None)
    options.pop("format", None)
    if "speed" in options:
        if "length_scale" in options:
            raise SpeechError("SPEECH_PARAMETER_INVALID", "Choose speed or length_scale")
        options["length_scale"] = 1 / options.pop("speed")
    args = [binary, "--model", str(path)]
    for name, value in options.items():
        args.extend(["--" + name, str(value)])
    environment = dict(os.environ)
    environment["LD_LIBRARY_PATH"] = str(Path(binary).parent) + os.pathsep + environment.get("LD_LIBRARY_PATH", "")
    try:
        with tempfile.TemporaryDirectory(prefix="subllm-tts-") as directory:
            output = Path(directory) / "speech.wav"
            result = subprocess.run(
                [*args, "--output_file", str(output)],
                input=text,
                text=True,
                capture_output=True,
                timeout=timeout,
                env=environment,
                check=False,
            )
            if result.returncode or not output.is_file() or not 44 < output.stat().st_size <= MAX_AUDIO_BYTES:
                raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Piper did not produce a supported audio clip", 503)
            raw = output.read_bytes()
            try:
                with wave.open(io.BytesIO(raw)) as clip:
                    if not clip.getnframes():
                        raise ValueError
            except (wave.Error, EOFError, ValueError):
                raise SpeechError("SPEECH_RESPONSE_INVALID", "Piper did not return PCM WAV", 502) from None
    except (OSError, subprocess.TimeoutExpired):
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Local speech synthesis could not be completed", 503) from None
    return {
        "schema": "subllm.speech-synthesis/v1",
        "ok": True,
        "engine": "piper",
        "model": payload["model"],
        "media_type": "audio/wav",
        "audio_base64": base64.b64encode(raw).decode(),
    }


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args):
        raise URLError("Speech provider redirects are forbidden")


def _speech_url(role):
    return os.environ.get("SUBLLM_" + role.upper() + "_URL", "").strip()


def _remote_request(role, data, content_type, timeout):
    url = _speech_url(role)
    if not url:
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Remote speech provider is not configured", 503)
    headers = {"Content-Type": content_type}
    key = os.environ.get("SUBLLM_" + role.upper() + "_API_KEY", "")
    if key:
        headers["Authorization"] = "Bearer " + key
    request = Request(url, data=data, headers=headers, method="POST")
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout) as response:
            raw = response.read(MAX_AUDIO_BYTES + 1)
    except HTTPError as error:
        with error:
            code = _OPENROUTER_SPEECH_ERRORS.get(error.code) if url == _OPENROUTER_SPEECH_URLS[role] else None
            if code:
                status = 429 if error.code == 429 else 503
                raise SpeechError(code, "OpenRouter refused speech inference", status) from None
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Remote speech inference could not be confirmed", 503) from None
    except (URLError, OSError, TimeoutError):
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Remote speech inference could not be confirmed", 503) from None
    if len(raw) > MAX_AUDIO_BYTES:
        raise SpeechError("SPEECH_RESPONSE_INVALID", "Remote speech response exceeds the size limit", 502)
    return raw


def _remote_transcribe(model, audio, media_type, options, timeout):
    if set(options) - {"language", "temperature", "initial_prompt"}:
        raise SpeechError("SPEECH_PARAMETER_INVALID", "Unsupported remote STT parameters")
    extension = {"audio/webm": "webm", "audio/ogg": "ogg"}.get(media_type, "wav")
    if _speech_url("stt") == _OPENROUTER_SPEECH_URLS["stt"]:
        # OpenRouter JSON audio transcriptions do not accept a portable initial_prompt field;
        # drop it instead of breaking existing desktop clients that send name hints.
        options.pop("initial_prompt", None)
        if options.get("language"):
            options["language"] = options["language"].replace("_", "-").split("-", 1)[0].lower()
        body = {"model": model, "input_audio": {"data": base64.b64encode(audio).decode(), "format": extension},
                **options}
        raw = _remote_request("stt", json.dumps(body).encode(), "application/json", timeout)
        return _transcription_response(model, raw)

    boundary = "subllm-" + uuid.uuid4().hex
    fields = {"model": model, **options}
    if "initial_prompt" in fields:
        fields["prompt"] = fields.pop("initial_prompt")
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.{extension}"\r\n'
            f"Content-Type: {media_type}\r\n\r\n"
        ).encode()
        + audio
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    raw = _remote_request("stt", b"".join(parts), "multipart/form-data; boundary=" + boundary, timeout)
    return _transcription_response(model, raw)


def _transcription_response(model, raw):
    try:
        result = json.loads(raw)
        if not isinstance(result.get("text"), str):
            raise ValueError
    except (ValueError, AttributeError):
        raise SpeechError("SPEECH_RESPONSE_INVALID", "Remote STT returned invalid text", 502) from None
    return {
        "schema": "subllm.speech-transcription/v1",
        "ok": True,
        "text": result["text"],
        "engine": "openai",
        "model": model,
    }


def _remote_synthesize(model, text, options, timeout):
    if set(options) - {"voice", "speed", "format", "language"}:
        raise SpeechError("SPEECH_PARAMETER_INVALID", "Unsupported remote TTS parameters")
    options.pop("language", None)
    options.pop("format", None)
    openrouter = _speech_url("tts") == _OPENROUTER_SPEECH_URLS["tts"]
    body = {"model": model, "input": text, "response_format": "mp3" if openrouter else "wav", **options}
    raw = _remote_request("tts", json.dumps(body).encode(), "application/json", timeout)
    if openrouter:
        raw = _openrouter_wav(raw)
    try:
        with wave.open(io.BytesIO(raw)) as clip:
            if not clip.getnframes():
                raise ValueError
    except (wave.Error, EOFError, ValueError):
        raise SpeechError("SPEECH_RESPONSE_INVALID", "Remote TTS did not return PCM WAV", 502) from None
    return {
        "schema": "subllm.speech-synthesis/v1",
        "ok": True,
        "engine": "openai",
        "model": model,
        "media_type": "audio/wav",
        "audio_base64": base64.b64encode(raw).decode(),
    }


def _openrouter_wav(raw):
    try:
        pcm = _decode_speech_pcm(raw, "mp3", rate=24000)
    except SpeechError as error:
        if error.code == "SPEECH_BACKEND_UNAVAILABLE":
            raise
        raise SpeechError("SPEECH_RESPONSE_INVALID", "OpenRouter TTS did not return valid MP3", 502) from None
    output = io.BytesIO()
    with wave.open(output, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(24000)
        clip.writeframes(pcm)
    return output.getvalue()


def _node_endpoint(role):
    """Fleet speech node URL and bearer token: HTTPS, or plain HTTP only to a loopback tunnel."""
    prefix = "SUBLLM_" + role.upper() + "_REMOTE_"
    url = os.environ.get(prefix + "URL", "").strip().rstrip("/")
    parsed = urlparse(url)
    loopback = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or (parsed.scheme == "http" and not loopback):
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Remote speech node is not configured", 503)
    token_file = os.environ.get(prefix + "TOKEN_FILE", "").strip()
    try:
        token = Path(token_file).read_text(encoding="utf-8").strip() if token_file else ""
    except OSError:
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Remote speech node credential is unavailable", 503) from None
    return url, token


def _node_post(role, path, body, timeout):
    url, token = _node_endpoint(role)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = Request(url + path, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout) as response:
            raw = response.read(MAX_AUDIO_BYTES * 2 + 1)
    except (HTTPError, URLError, OSError, TimeoutError):
        raise SpeechError("SPEECH_BACKEND_UNAVAILABLE", "Remote speech node could not be confirmed", 503) from None
    try:
        if len(raw) > MAX_AUDIO_BYTES * 2:
            raise ValueError
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError
    except ValueError:
        raise SpeechError("SPEECH_RESPONSE_INVALID", "Remote speech node returned an invalid response", 502) from None
    return result


def _node_wav(raw, media_type):
    """16 kHz mono PCM WAV for fleet nodes that only accept WAV; compressed input needs av."""
    try:
        import av
        from av.audio.resampler import AudioResampler
    except ImportError:
        if media_type == "audio/wav":
            return raw
        raise SpeechError(
            "SPEECH_BACKEND_UNAVAILABLE", "Compressed audio conversion requires the speech decoder", 503
        ) from None
    container = {"audio/wav": "wav", "audio/ogg": "ogg"}.get(media_type, "matroska")
    output = io.BytesIO()
    try:
        resampler = AudioResampler(format="s16", layout="mono", rate=_NODE_SAMPLE_RATE)
        with av.open(io.BytesIO(raw), mode="r", format=container) as clip, wave.open(output, "wb") as pcm:
            pcm.setnchannels(1)
            pcm.setsampwidth(2)
            pcm.setframerate(_NODE_SAMPLE_RATE)
            frames = [*(out for frame in clip.decode(audio=0) for out in resampler.resample(frame)),
                      *resampler.resample(None)]
            for out in frames:
                pcm.writeframes(bytes(out.planes[0])[: out.samples * 2])
    except Exception:
        raise SpeechError("SPEECH_AUDIO_INVALID", "Audio could not be converted for the remote speech node") from None
    return output.getvalue()


def _node_transcribe(model, raw, media_type, options, timeout):
    pcm = _node_wav(raw, media_type)
    with wave.open(io.BytesIO(pcm)) as clip:
        rate = clip.getframerate()
    body = {"audio_base64": base64.b64encode(pcm).decode(), "media_type": "audio/wav", "sample_rate": rate,
            **options}
    result = _node_post("stt", "/v1/speech/transcribe", body, timeout)
    if not isinstance(result.get("text"), str):
        raise SpeechError("SPEECH_RESPONSE_INVALID", "Remote speech node returned invalid text", 502)
    return {
        "schema": "subllm.speech-transcription/v1",
        "ok": True,
        "text": result["text"],
        "engine": "remote",
        "model": model or result.get("engine"),
        "language": result.get("language", options.get("language")),
    }


def _node_synthesize(model, text, options, timeout):
    result = _node_post("tts", "/v1/speech/synthesize", {"text": text, **options}, timeout)
    try:
        audio = base64.b64decode(result.get("audio_base64") or "", validate=True)
        with wave.open(io.BytesIO(audio)) as clip:
            if not clip.getnframes():
                raise ValueError
    except (ValueError, TypeError, wave.Error, EOFError):
        raise SpeechError("SPEECH_RESPONSE_INVALID", "Remote speech node did not return PCM WAV", 502) from None
    return {
        "schema": "subllm.speech-synthesis/v1",
        "ok": True,
        "engine": "remote",
        "model": model or result.get("engine"),
        "media_type": "audio/wav",
        "audio_base64": base64.b64encode(audio).decode(),
    }
