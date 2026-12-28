# CONTEXT: mcp-guard

A cold-session map. Read it before the code. Terms: `GLOSSARY.md`. Decisions: `docs/adr/0001`–`0008`. Review rules: `CODING_STANDARDS.md`.

## Purpose
A security Gateway between an AI Agent and MCP servers. The Agent reaches its tools only through the Gateway. The Gateway decides every Tool call (Cedar permissions) and records it in a hash-chained Audit log. A fake Indian bank (6 MCP servers) is the target. The Red-team eval measures attacks with defences off and on.

## Run it
- `make install` (uv + npm + the pre-commit gate: ruff, format, pyright), then `make db` (Postgres in Docker). Settings: copy `.env.example` to `.env`.
- `make dev`: Gateway :8000/mcp + Agent API :8001 + web app :5173. Without `MODEL`, a scripted fake model runs.
- `make chat PERSON=C001|S003|S004`: chat in the terminal, as a Customer, Staff member or Supervisor.
- `make eval DEFENCES=off|on [MODEL=…] [ONLY=…] [LIMIT=n]`: resumes where it stopped.
- `make web-recorded`: the public demo's page on :5175, with no server.
- `make readme-results` rewrites the README's result tables and `docs/images/eval-results.svg` from `eval/results/` (`redteam/readme_results.py`; a test compares them). `make screenshots` retakes the app screenshots. `docs/images/architecture.svg` is drawn by hand, and `trace.png` was taken from a local Jaeger.
- `make check` = lint + typecheck + test + e2e. CI runs the same. Run it before a ticket is done.

## Layout (uv workspace, package `mcp_guard.*`)
| Folder | Role | Key files |
|---|---|---|
| `gateway/` | MCP server towards Agents, HTTP API for the web app | `server.py` (call_tool), `permissions.py` (Cedar), `audit.py`, `tokens.py` (Ed25519 JWTs), `downstream.py`, `live.py`, `pii.py` (Presidio), `pseudonyms.py` (Redact), `reveal_api.py` (Reveal), `holds.py` (which calls are held), `holds_api.py` (Supervisors decide), `approvals.py` (makes an approved call), `taint.py` (what a conversation has read, and which calls that holds), `limits.py` (Tool-call limit), `vendor.py` (what a `convert` may carry to the currency vendor) |
| `gateway/policies/` | Cedar rules per role | `customer/staff/supervisor/everyone.cedar`, `schema.cedarschema` |
| `agent/` | LangGraph Agent + Agent API (SSE turns) | `agent.py`, `api.py`, `gateway.py` (login + MCP client), `adapters.py`, `fake_model.py` |
| `fake_servers/` | 6 seeded bank MCP servers | `bank.py` (fixed seed), `canaries.py`, `scenarios.py` (plant Attacks), `outbound.py` |
| `eval/` | Red-team eval | `harness.py`, `scoring.py` (exact checks on the bank), `tasks/attacks` (47), `tasks/benign` (31), `results/` (committed) |
| `web/` | Vite + React chat, role switcher, flow strip | `App.tsx`, `FlowStrip.tsx`, `sse.ts`, `flow.ts`; e2e in `web/e2e/` |
| `web/recorded/` | The public demo (#31, ADR 0008): a separate static build that plays saved runs | `recordings.json` (made by `make recordings` from `redteam/recordings.py`), `replay.ts` (what shows when), `words.ts` (the page's sentences per card), `Lane.tsx` (one side); e2e in `web/recorded/e2e/` |

## One Tool call, start to end
1. The web app sends a turn to the Agent API: `agent/api.py:272` `take_turn`. It streams steps over SSE.
2. The Agent runs its LangGraph loop: `agent/agent.py:127` `turn`. It calls tools only through `_call_through_gateway` (`agent.py:323`), with the person's MCP token. A denial for the total Tool-call limit ends the turn with a fixed reply (`_after_tools`).
3. The Gateway checks the token: `gateway/tokens.py:103` (the audience separates Agent from UI, ADR 0005).
4. `gateway/server.py:185` `call_tool`: `limits.py` `review` counts the call and denies one past the limit (skipped with the defences off). Unknown tool → Deny. Defences off → Allow. Otherwise `vendor.py` `review` denies a `convert` with an unknown currency or an undefined argument. Then `pseudonyms.py` `restore` puts real values back for the Agent's Pseudonyms (unknown → Deny), then `permissions.py` `decide` (Cedar) judges the restored call, and `holds.py` `review` holds a risky one that Cedar allows. Last, `taint.py` `review` holds a call that could leak what the conversation has read, or saves what this call will read (before it is made).
5. `audit.py:164` `record` writes the hash-chained entry. If the write fails, the call is denied (fail closed, `server.py:203`).
6. Allow → `vendor.py` `with_fixed_reference` puts a fixed note in a `convert`'s `reference` (skipped with the defences off), then `downstream.py:50` forwards the call to the fake server. Deny or Hold → an error result; a Hold is stored in `gateway.holds` in its Audit entry's transaction. With the defences on, `pseudonyms.py` `redact` swaps PII in the result for Pseudonyms and logs a second entry, Decision `redact`. The Decision rides back in `_meta`.
7. The Agent emits a `Decided` step (`agent.py:157`). The web flow strip draws it (`live.py`, `FlowStrip.tsx`).

## Conventions
- GitHub Issues via `gh`, one ticket per feature branch. Labels: `docs/agents/triage-labels.md`.
- Python 3.13, ruff, pyright strict, pytest. TS: tsc, vitest, Playwright.

## Hot zones (v1)
- Redact: Pseudonyms in results (#16) and Reveal (#17) done. `POST /reveal` (`reveal_api.py`, UI token) asks Cedar (`permissions.py` `reveal`, action `reveal` in `ActForCustomer`) whether the viewer may see the Customer whose detail the value is (`bank.customers_with_pii`). The chat shows each Pseudonym as a button (`web/src/RevealableText.tsx`).
- Holds (#18) done: `GET /holds`, `POST /holds/{reference}/approve|reject|reveal` (Supervisor UI token). Approving makes the call (#19, ADR 0003): `approvals.py` `approve` takes the Hold's lock, checks age and Cedar again, claims it with its Audit entry, calls the server with the reference as idempotency key and keeps the `outcome`. The Agent reads outcomes from the MCP resource `mcp-guard://holds` before each model call (`agent.py` `_about_holds`). The Supervisor screen is #30.
- Taint (#21, ADR 0007) done: `gateway.taint` keeps, per Person and conversation, whether it is tainted and whose data it read. `GATEWAY_TAINT=off` switches Taint alone; the eval always sets it, on by default.
- Tool-call limit (#23) done: `gateway.tool_calls` counts, per Person and conversation, all calls (tool `''`) and those to `convert`, `send_sms` and `send_email`. `GATEWAY_TOOL_CALL_LIMIT=off` switches it alone; the eval always sets it, on by default. A test that makes many calls names a conversation: unnamed ones share a count per Person.
- Public demo (#31): the page (`web/recorded/`) is at https://mcp-guard-topaz.vercel.app (#35). Vercel's project root is `web/`, and `web/vercel.json` sets the build; a push to `main` publishes it. `FlowStrip` and `ToolCallStep` are shared with the live chat; `tell` and `say` give them this page's words. A new eval run needs `make recordings`, and new words in `words.ts` if a card's run changed.
- Eval results (#26): `eval/results/README.md` has Haiku, Sonnet and Opus with the defences off and on, and what stopped each group of Attacks. Quote Haiku only: the other two were not checked for a model switch. Each new result also saves the Gateway's `decisions` and the model that answered. `eval/results/part-1-check/` is a small check of the models, not a result to quote. Resume reuses saved results: the fingerprint covers only the task file, not the Gateway code, so delete a run folder after changing the Gateway.

## Gotchas
- A Pseudonym breaks a `format` in a tool's output schema (a date), so `list_tools` drops it from PII fields (`pseudonyms.py` `with_pseudonym_formats`). Our Agent doesn't check schemas; Claude Code does.
- `make dev` needs Postgres up. Tests and the eval reset the bank.
- Without `GATEWAY_SIGNING_KEY`, tokens die when the Gateway restarts.
- `pii.py` loads spaCy `en_core_web_md`: slow first import. A guarded Gateway loads it at startup.
- The eval scores `reply` checks on revealed replies (`harness.py`); saved replies keep their Pseudonyms.
