# Ticket 283: Configurable default speech engine so STT/TTS can move to a remote host without client changes

- **ID**: ticket-283
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-09

## Goal and scope

Speech requests on the SubLLM speech proxy always defaulted to the local engines (faster-whisper, piper), so moving STT/TTS to another host (owner decision 2026-12-09: voice to the Jetson Orin) required every client to send `engine: \"openai\"`. `SUBLLM_STT_ENGINE` / `SUBLLM_TTS_ENGINE` now set the host default engine (fail closed on unsupported values). When the remote engine is selected by that default, local-only options (device, compute_type, cpu_threads, speaker ...) are dropped and `SUBLLM_STT_MODEL` / `SUBLLM_TTS_MODEL` name the remote model; explicit `engine` requests keep the strict validation unchanged. `speech_capabilities()` reports `default_engines`.

## Acceptance criteria

- [x] AC-01: `tests/test_audio_proxy.py` covers remote STT/TTS via host default (model mapping, local options dropped, timeout kept), explicit engine staying strict, invalid default failing closed, and unchanged local defaults; audio suites 39 passed, 1 skipped.
- [x] AC-02: Full suite 1979 passed, 3 skipped; `./project/governance-check.sh` GOV-PASS.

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
| Estimated effort | 51 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
