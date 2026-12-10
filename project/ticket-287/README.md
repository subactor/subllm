# Ticket 287: Host redirect of explicit local speech engines to the remote fleet node when local voice is disabled

- **ID**: ticket-287
- **Owner**: agent:claude
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-10

## Goal and scope

Owner decision 2026-12-10: after voice moved to the Jetson Orin (ticket-284), fleet clients that explicitly request `engine: faster-whisper` got 503 on .212 (six STT requests on 2026-12-10 08:22 and 08:40) because the host no longer runs local Whisper. New `SUBLLM_{STT,TTS}_LOCAL_REDIRECT` (`remote` or `openai`): explicit local engines (`faster-whisper`/`vosk`, `piper`) are served by that engine and handled like host-defaulted requests (portable options only). Unset keeps explicit local engines local; local engine names or unknown values fail closed with 503; explicit `openai`/`remote` are never rewritten. `speech_capabilities()` reports `local_redirect`.

## Acceptance criteria

- [x] AC-01: `tests/test_audio_local_redirect.py`: faster-whisper/vosk/piper redirect with portable options only, no redirect when unset, explicit openai untouched, invalid values fail closed, capabilities.
- [x] AC-02: Full suite 1998 passed, 4 skipped; `./project/governance-check.sh` GOV-PASS.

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
