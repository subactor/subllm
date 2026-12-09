# Ticket 284: Remote subllm-protocol speech engine forwarding STT/TTS to a fleet node such as the Jetson Orin

- **ID**: ticket-284
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-09

## Goal and scope

Owner decision 2026-12-09: move STT and TTS from the local RTX 4060 to the Jetson Orin, whose `oqllm-jetson-speech` bridge (sherpa-onnx nemotron-pl STT, Piper gosia TTS) speaks the SubLLM speech protocol (`/v1/speech/transcribe|synthesize`) behind a bearer-token proxy and accepts only PCM WAV. New engine `remote`: `SUBLLM_{STT,TTS}_REMOTE_URL` (HTTPS, or plain HTTP only to a loopback tunnel) and `SUBLLM_{STT,TTS}_REMOTE_TOKEN_FILE`; selected explicitly or via `SUBLLM_{STT,TTS}_ENGINE=remote`. Compressed browser audio (webm/ogg) is converted to 16 kHz mono PCM WAV with `av` before forwarding; node failures surface as `SPEECH_BACKEND_UNAVAILABLE` with no silent local fallback; responses keep the local SubLLM schemas.

## Acceptance criteria

- [x] AC-01: `tests/test_audio_remote_node.py` (real HTTP node fixture): token + PCM forwarding, local schema, node 4xx/5xx -> 503 without local fallback, non-WAV reply rejected, HTTPS-or-loopback enforcement, ogg/opus -> 16 kHz WAV (with `av`), capabilities; 10 passed with `av`, 9 + 1 skipped without.
- [x] AC-02: Live end-to-end against the Orin through the loopback tunnel (temporary proxy on :11446): TTS 1.46 s; STT wav 1.5 s, webm 1.11 s, ogg 1.10 s.
- [x] AC-03: Full suite 1988 passed, 4 skipped; `./project/governance-check.sh` GOV-PASS.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 52/100 |
| Complexity | M |
| Estimated effort | 54 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
