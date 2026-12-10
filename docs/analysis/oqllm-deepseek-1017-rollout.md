---
{
  "schema": "wellmanifest.docs/document/v1",
  "id": "oqllm-deepseek-1017-rollout",
  "kind": "analysis",
  "version": 1,
  "title": "DeepSeek V4.1 Flash 1017 przez oqllm i CometAPI dla Heyasa i Coding Agenta",
  "status": "accepted",
  "owner": "subactor/subllm",
  "scope": "repository",
  "created": "2026-12-10",
  "updated": "2026-12-10",
  "review_after": "2026-12-17",
  "source_revision": "3917dbaeb57cfa5258d9d8339b85c1da7d4bf49b",
  "affected_repositories": ["subactor/subllm", "subactor/coding-agent", "paxlet-com/heyasa"],
  "evidence": [
    "https://github.com/subactor/subllm/pull/303",
    "https://github.com/subactor/subllm/pull/305",
    "https://github.com/subactor/subllm/pull/306",
    "https://github.com/subactor/subllm/issues/304",
    "https://github.com/subactor/coding-agent/pull/441"
  ]
}
---

# DeepSeek V4.1 Flash 1017 przez oqllm i CometAPI dla Heyasa i Coding Agenta

<!-- docs:section question -->
## Question

Czy Lockerless używa OpenRoutera i czy ruch można przekierować przez oqllm tak, aby autonomia Heyasa
(w tym pisanie kodu przez Coding Agenta) korzystała z `deepseek-v4.1-flash-1017` przez CometAPI?

<!-- docs:section scope -->
## Scope

Lokalny host deweloperski, 2026-12-10: `heyasa.service`, `subllm-provider-proxy.service` (:11435),
kontener `oqllm-local` (:11437) i `subactor-coding-agent.service`. Bez wdrożeń flotowych i bez oceny
jakości modelu na prawdziwych ticketach.

<!-- docs:section method -->
## Method

Odczyt kodu i środowiska procesów (sekrety nieczytane i maskowane), walidacja polityk subllm wersjami używanymi
przez każdą usługę, próby na żywo (czat i strumień przez :11435 i :11437, trasa `heyasa/command`, edycja kodu
`subllm-code-edit onedev-agent code-edit --provider oqllm`), dziennik prób `~/.local/state/subllm/usage.sqlite3`,
testy jednostkowe na kodzie sprzed i po zmianie.

<!-- docs:section evidence -->
## Evidence

- #303 (ticket-289): `COMETAPI_API_KEY` dzierżawiony z Lockerless (`api.cometapi.com` lub `cometapi`).
- #305 (ticket-290): strumień OpenAI-compatible przyjmuje `usage` w tym samym fragmencie co `finish_reason`
  (kształt DeepSeek). Na starym kodzie ten fragment dawał `usage before finish`.
- #306 (ticket-291): kolumna `attempts.diagnostic_reason` ze stałym powodem odrzucenia jakości.
- subactor/coding-agent #441 (ticket-384): `oqllm/deepseek-v4.1-flash-1017` jako obserwowalny model `subllm-aider`.
- `heyasa/command` przez `oqllm`: odpowiedź 1017 w 4,1 s; code-edit przez `oqllm`: `SUCCESS` w 7,8 s.
- Promocja proxy :11435 na `3917dbae` (uruchomiona przez właściciela): 1017 bez strumienia, ze strumieniem
  (`[DONE]`, bez błędu), łańcuch :11437 i kolumna dziennika — 4/4.

<!-- docs:section facts -->
## Facts

1. Lockerless nie wywołuje OpenRoutera; przechowuje klucze i wydaje krótkie dzierżawy.
2. `oqllm-local` (:11437) nie trzyma kluczy; przekazuje do `subllm-provider-proxy` (:11435).
3. Katalog subllm mapował 1017 tylko na OpenRoutera. Proxy :11435 ma dostawcę `cometapi` (tylko jawne żądania
   modelu, przed OpenRouterem), polityka `~/.config/subllm/proxy-cache-runtime/policy-cometapi.toml`.
4. Heyasa: pełna polityka `~/.config/heyasa/subllm-oqllm.toml` (domyślne + `minis` + `oqllm`), kolejność
   `…,codex-cli,oqllm,openrouter,zai`. Wcześniej kolejność zawierała `minis` bez polityki (`unknown provider`).
5. Coding Agent: wykonawca `subllm-aider` to edycja code2dsl zwykłym czatem (bez `tools`, bez strumienia), teraz
   pierwszy, z `CODING_AGENT_SUBLLM_PROVIDER=oqllm`, na zablokowanym worktree `runtime-36485000-coding-oqllm-20261210`.
6. Proxy :11435 działa od 2026-12-10 15:13 na `main` `3917dbae` (wcześniej `853f978`, 59 commitów za `main`).

<!-- docs:section hypotheses -->
## Hypotheses

- 32 z 55 prób 1017 odrzuconych jakościowo przed #306 dotyczyło klientów oqllm wysyłających `json_object`;
  bezpośrednia próba JSON działała, więc przyczyna to kształt konkretnych żądań. Rozstrzygnie to `diagnostic_reason`.

<!-- docs:section limitations -->
## Limitations

- Proxy nie obsługuje `tools` (zamknięty kontrakt procesu roboczego, zasada „never executes a tool”); żądania
  z narzędziami przez :11437 kończą się `all candidates failed`. 1017 nie obsłuży tą ścieżką agentów CLI (#304).
- Jakość 1017 na prawdziwych ticketach nie jest zmierzona; do chwili raportu Coding Agent nie przekazał zadania.
- Coding Agent używa własnej kopii subllm (`36485000`) bez #305/#306; ścieżka code-edit nie używa strumienia.

<!-- docs:section recommendations -->
## Recommendations

1. Odczytać `diagnostic_reason` dla `cometapi` po pierwszych odrzuceniach i dopiero wtedy zmieniać klientów lub model.
2. Obsługę `tools` (#304) traktować jako decyzję architektoniczną: zmienia zamknięty kontrakt procesu roboczego,
   API `complete()` i typy odpowiedzi.
3. Przy następnej promocji runtime Coding Agenta zaktualizować drop-in `99zzzzzzzzzzzzzzzz-oqllm-deepseek-1017.conf`,
   bo sortuje się ostatni i nadpisuje `PYTHONPATH` oraz guardy.
4. Wycofanie: `subllm/.subactor/recovery/oqllm-deepseek-1017-20261210/rollback.sh` (proxy + Heyasa),
   `…/coding-agent/rollback.sh` i `…/stream-usage-fix/rollback.sh` (proxy na `853f978`).
