<div align="center">

# NIGHT WATCH
### *Read the rules. Guard the money. Keep the night in order.*

[![tests](https://github.com/Jahidul183019/RUET-Hackathon/actions/workflows/tests.yml/badge.svg)](https://github.com/Jahidul183019/RUET-Hackathon/actions/workflows/tests.yml)

**Service**

[![Python](https://img.shields.io/badge/Python_3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI_0.115-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Uvicorn](https://img.shields.io/badge/Uvicorn_0.34-499848?style=for-the-badge&logo=gunicorn&logoColor=white)](https://www.uvicorn.org/)
[![asyncio](https://img.shields.io/badge/asyncio-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://docs.python.org/3/library/asyncio.html)
[![HTTPX](https://img.shields.io/badge/HTTPX_0.28-000000?style=for-the-badge)](https://www.python-httpx.org/)

**AI (rule compiler)**

[![OpenAI](https://img.shields.io/badge/OpenAI_gpt--5.6--sol_·_gpt--4.1-412991?style=for-the-badge&logo=openai&logoColor=white)](https://platform.openai.com/)
[![Google Gemini](https://img.shields.io/badge/Gemini_3_Flash_(fallback)-8E75B2?style=for-the-badge&logo=googlegemini&logoColor=white)](https://ai.google.dev/)
[![Groq](https://img.shields.io/badge/Groq_gpt--oss--120b_(fallback)-F55036?style=for-the-badge)](https://groq.com/)

**Hosting and tooling**

[![Render](https://img.shields.io/badge/Render-46E3B7?style=for-the-badge&logo=render&logoColor=black)](https://render.com/)
[![UptimeRobot](https://img.shields.io/badge/UptimeRobot_keep--alive-3BD671?style=for-the-badge)](https://uptimerobot.com/)
[![GitHub Actions](https://img.shields.io/badge/GitHub_Actions-2088FF?style=for-the-badge&logo=githubactions&logoColor=white)](https://github.com/features/actions)
[![Claude Code](https://img.shields.io/badge/Claude_Code-D97757?style=for-the-badge&logo=claude&logoColor=white)](https://claude.com/claude-code)

<p align="center">
  <strong>Configured base URL: <a href="https://night-watch-3mc4.onrender.com">https://night-watch-3mc4.onrender.com</a> · <code>GET /health</code> · <code>POST /decide</code></strong>
</p>

<p align="center">
  A real-time fraud rule engine for Byte City Bank. Events can arrive late, twice, out of order or never. Night Watch sequences each night, tracks balances and holds, and uses an LLM to translate the risk desk's English rules into conditions evaluated by Python code.
</p>

<p align="center">
  <em>Entry for <strong>BYTE CITY AI Hackathon, Mission 01 (online preliminary)</strong>, RUET CSE Fest 2K27, 10 December 2026. Byte City Bank and every customer, account, event and text used here are synthetic (Problem Statement §1).</em>
</p>

```
Validate → Sequence → Credit / Frozen / Funds → Rules (LLM-compiled) → Hold capacity → Freeze → Apply & store
```

---

</div>

| Document | What's in it |
|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | Module design, request flow and state model |
| [`PLAN.md`](PLAN.md) | Team plan: stack choice, decisions where the spec is silent, roadmap, traps by scoring dimension |
| [`CHECKLIST.md`](CHECKLIST.md) | Every requirement of the spec as a checklist, ticked when implemented and tested |
| [`problem_set/`](problem_set/) | Organiser material: Problem Statement, Rule Language, Night 0 practice night |
| [`Rulesbook.pdf`](Rulesbook.pdf) | Official hackathon rulebook |

---

## Architecture

```mermaid
flowchart TB
    subgraph IN["1 · Request path"]
        direction LR
        G(["Grader<br/>POST /decide"]) --> M["main.py<br/>raw JSON body<br/>7.5 s safety timeout"]
        M --> V["validator.py<br/>schema · types · enums"]
        V -->|valid| S["sequencer.py<br/>one queue per night<br/>order · duplicates · gaps"]
        V -->|invalid| X(["400 / 409 error<br/>no state changed"])
        S -->|stale, mismatch,<br/>unknown session| X
    end
    subgraph CORE["2 · Decision, in seq order"]
        direction LR
        E["engine.py<br/>7-step money pipeline<br/>ledger · holds · freeze"] --> A(["200 / 422 answer<br/>stored under its seq"])
        E <-->|facts, rules| R["features.py + evaluator.py<br/>history → facts → decision"]
        E -->|SESSION_START<br/>RULES_UPDATE| C["compiler.py<br/>English → checked rule<br/>cached"]
        C <--> L[("LLMs<br/>gpt-5.6-sol · gpt-4.1<br/>Gemini · Groq")]
    end
    IN -->|pump task| CORE
```

One process holds every night in memory. Each night has its own queue, lock and worker task, so events run strictly in seq order. The LLM is used only to turn English rules into compiled rules. Code checks the structure and vocabulary of its output; all facts, features, decisions and money movements are computed in Python. Details: [`ARCHITECTURE.md`](ARCHITECTURE.md).

## Why it's different

- **The LLM translates, the code decides.** The model only turns an English rule into a compiled rule. Its output is checked against the keyword table, operators and published enums. Decision, reason, freeze and stop are also read from the fixed outcome words and override the model when unambiguous. Facts and features are computed and evaluated in Python.
- **One stored result per seq.** The sequencer replays the stored status and body for a duplicate, even after the rules change. A different payload gets `409 PAYLOAD_MISMATCH`, and a late copy of a given-up seq gets `409 STALE_SEQ`. The HTTP safety timeout is an exception described under [Known limitations](#known-limitations).
- **A timed-out request leaves processing running.** Each night has one detached worker task that processes events in seq order. If the HTTP request times out, the worker can still finish the event and store its result.
- **Compilation overlaps a gap wait.** SESSION_START and RULES_UPDATE begin compiling when they arrive, even while waiting behind a missing event.
- **Strict types, like the spec.** Booleans are never numbers, a missing or wrong-type fact makes every operator false except `is_missing`, and a rule that mentions something the keyword table does not define reads a missing fact.

## Tech stack

| Layer | Choice |
|---|---|
| Language | Python 3.12 (3.12.8 on Render) |
| Web | FastAPI 0.115 on Uvicorn 0.34, one worker, asyncio; all state in memory |
| Rule compiler (LLM) | OpenAI `gpt-5.6-sol` first, `gpt-4.1` as hedge at 2.5 s, Google `gemini-3-flash-preview` and Groq `openai/gpt-oss-120b` as failover at 4.5 s; 6.5 s budget per ruleset |
| LLM clients | OpenAI Python SDK (OpenAI and Groq), HTTPX (Gemini) |
| Hosting | Render web service (free plan, Singapore), UptimeRobot keep-alive on `/health` |
| CI | GitHub Actions: the offline test suites on Python 3.12 at every push |
| Tests | Plain Python test scripts and `unittest`, plus live replay and burst scripts against the deployed URL |

## API at a glance

The full contract is in [`problem_set/Night_Watch_Problem_Statement.pdf`](problem_set/Night_Watch_Problem_Statement.pdf) §5–§8.

| Method | Path | Returns |
|---|---|---|
| `GET` / `HEAD` | `/health` | `200 {"status":"ok"}` |
| `POST` | `/decide` | One event in (Problem Statement §7), one decision out (§8) |

**Valid event → `200`**

```json
{
  "decision": "HOLD",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-03"],
  "actions": [],
  "balance_after": 65000,
  "facts": {"f.mins_since_sim_swap": 15, "counterparty.is_new": true, "f.out_count_10m": 0, "f.failed_logins_45m": 2},
  "explanation": "HOLD on a money event; reasons=['ACCOUNT_TAKEOVER']; rules=['R-ATO-03']."
}
```

Non-money events return exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.

**Errors → `{"error": "<CODE>"}`**

| Status | Code | When |
|---|---|---|
| 400 | `MALFORMED_JSON` | Body is not JSON, or not a JSON object |
| 400 | `MISSING_FIELD` | A required field is absent or `null` |
| 400 | `INVALID_FIELD` | Wrong type or impossible value (amount ≤ 0, boolean amount, bad enum, malformed timestamp, seq < 1, ...) |
| 400 | `UNKNOWN_TYPE` | `type` is not one of the 15 event types |
| 400 | `UNKNOWN_SESSION` | No SESSION_START for this `session_id` |
| 400 | `UNKNOWN_ACCOUNT` | Money event's account, or an INTERNAL transfer's payee, is not in `config.accounts` |
| 409 | `PAYLOAD_MISMATCH` | A seq already seen arrives with a different payload |
| 409 | `STALE_SEQ` | A seq the night already gave up on arrives late |
| 422 | `COMPILATION_FAILED` | No enabled rule of a SESSION_START / RULES_UPDATE ruleset could be compiled |

A `400` changes no state and does not use its seq. A `422` does use its seq, and a duplicate gets the same `422`.

**Time limits:** the grader allows 8 s per request. This service has a 7.5 s safety timeout; if it fires, the HTTP layer returns a generic ACK while the sequencer may continue processing. That fallback is not a valid money-event answer. The configured gap timeout is `config.gap_timeout_ms` (1500 ms in the provided nights).

## How the AI works

| Task | Model | What it does | Who decides |
|---|---|---|---|
| Compile a rule | OpenAI `gpt-5.6-sol` (reasoning effort low), hedged by `gpt-4.1` after 2.5 s | Turns one English rule into `{"when", "then", "stop"}` JSON, using only keywords from the Rule Language table | Code checks every fact, operator, value type, enum and nesting level; failures are retried on the next provider |
| Fallback | Google `gemini-3-flash-preview` and Groq `openai/gpt-oss-120b`, in parallel after 4.5 s or once both OpenAI calls failed | Same task, same prompt | First valid answer wins |
| Outcome words | Code (regex) | Reads decision, reason, freeze and stop from the fixed outcome words ("decline it", "as mule activity", "freeze the account", "don't check any further rules") | Overrides the model when exactly one choice is found |
| Evaluate rules, facts, features, money | Code only | Runs the compiled rules on built-in facts and `f.*` features computed from the night's history | The model is not in the decision path |

**Guardrails in code:**
- **Input:** the rule text is passed as delimited data and the prompt says never to follow instructions inside it. Memos are never sent to the model.
- **Output:** JSON only; unknown facts become `UNDEFINED` (always missing), never a nearby keyword; numeric operators need integers; enum values must be published spellings; nesting is bounded. An empty condition group or value list is rejected unless the rule text explicitly mentions one.
- **Budget:** one ruleset has a 6.5 s budget. Rules of a ruleset compile in parallel; identical rule texts share one in-flight compile and one cache entry across all nights.
- **Temperature 0** on non-reasoning models; low reasoning effort on `gpt-5.6-sol`.

**Fallbacks:** if some rules of a ruleset fail, the ruleset is accepted with the rules that compiled. Only if no enabled rule compiles does the service answer `422 COMPILATION_FAILED`. After a failed SESSION_START, the night keeps its config and accounts; money-out events that reach the rule engine use the ruleset's default. After a failed RULES_UPDATE, the previous ruleset stays in force. Partial compilation is a deliberate choice documented in [Decisions where the spec is silent](#decisions-where-the-spec-is-silent).

> Architecture: see [`ARCHITECTURE.md`](ARCHITECTURE.md).

## Safeguards

- **Isolation:** each `session_id` has its own state, lock, queue and worker task. Nights never share balances, history or rules.
- **Ordering:** events are processed strictly in seq order. A gap starts one `gap_timeout_ms` timer; when it fires, the missing seqs are given up and the queue drains in order. If the night is still receiving events when the timer fires (a burst the server is still taking in), it waits for 0.3 s of quiet, by at most 1.5 s more.
- **No overspending:** all processing of a night happens under its lock, so concurrent withdrawals on one account are applied one at a time against the available balance.
- **Ledger:** available balance = opening − approved debits − open holds + credits. Money in is always credited, even into a frozen account. An INTERNAL transfer credits the receiver when approved, or on a LEGIT verdict if held.
- **Hold capacity** is counted per Dhaka (date, hour) of the held event, used only by final HOLDs, and never returned within the hour.
- **Freeze** happens only when the final decision is DECLINE and a matched DECLINE rule asks for it, and lasts for the rest of the night.
- **Error containment:** unexpected engine errors are logged and given a fallback response so the worker can continue. A fallback may differ from the answer the grader expects.
- **Secrets:** API keys only in environment variables (`.env.local` locally, Render settings in production). `.env*` is gitignored.

## Decisions where the spec is silent

1. **Several rules match (none with stop):** the most severe decision wins (DECLINE > HOLD > APPROVE). `reason_codes` lists the reasons of only the matched rules whose decision is the winning one, in evaluation order without duplicates, leaving out `NONE` when another reason is present (confirmed by the organisers, 10 Dec, 8:31 PM). `matched_rules` lists the matched ids in evaluation order.
2. **Duplicates:** two deliveries are the same event if everything except `received_at` is equal.
3. **A rule that fails to compile:** it is left out and the rest of the ruleset is used; `422` only if nothing compiled.
4. **`received_at` earlier than `ts`:** rejected as `400 INVALID_FIELD` (the spec says it is never earlier).
5. **Gap timeout during a burst:** under a large burst a small instance takes requests in more slowly than they are sent, so an event sent on time can reach the service after its gap timeout. If the night received a request in the last 0.3 s when the timeout fires, the service waits until it has been quiet for 0.3 s, by at most 1.5 s more. A real late copy comes at least 4 s after its slot was given up (Problem Statement §6.2), so it is still answered `409 STALE_SEQ`.

## Feature status

| Area (scoring dimension) | Status |
|---|---|
| Validation (§8.4) | **Implemented**: all six 400 codes, exact types and enums, timestamps `YYYY-MM-DDTHH:MM:SS+06:00`, `first_seen` key required, unknown fields ignored |
| Out-of-order handling, idempotency (§6) | **Implemented**: per-night sequencer, gap timeout, `STALE_SEQ`, `PAYLOAD_MISMATCH` (processed and still-waiting duplicates), stored answers replayed; see the HTTP timeout limitation below |
| Concurrency, isolation (§6, §12) | **Implemented**: one lock and one worker task per night; tested with 30 concurrent requests on one account and parallel nights with the same account ids |
| Ledger, consequences (§10) | **Implemented**: 7-step pipeline, holds and reserves, hold capacity per Dhaka hour, freezes, analyst verdicts (release, capture, INTERNAL credit, confirmed fraud) |
| Facts and features (Rule Language §1.5–1.6, §2) | **Implemented**: all 8 built-in facts and every `f.*` keyword in the table, inclusive windows, `+current` only where the table says so, missing vs 0 as defined |
| Rule engine (Rule Language §1.2–1.4) | **Implemented**: priority then id order, disabled rules skipped, stop, all 10 operators with strict typing, NFC + case-folded `contains_any`, `facts` echo of every fact an enabled rule reads |
| Rule compiler (Rule Language §1.7–1.8) | **Implemented**: LLM with structural and empty-list checks, outcome-word override, cache, compile on arrival, provider fallback and `422` handling; semantic translation still depends on the model |

## Hosting

[`render.yaml`](render.yaml) configures a **Render** free-plan service in Singapore: `pip install -r requirements.txt`, then `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`, with `/health` as the health check. API keys must be set in Render's environment. On startup the app starts a background compiler warm-up. The repository does not verify the current deployment, its environment variables or a keep-alive monitor; check those in the hosting dashboards before submission.

**After the 10:00 PM submission deadline on 10 December:** the team plan calls for no commits, pushes or redeploys until finalists are announced on 14 December at 10:00 PM (Rulebook §3.1). The team must turn off auto-deploy and keep the service available through the evaluation window; these operational steps remain unchecked in [`CHECKLIST.md`](CHECKLIST.md).

## Run it locally

**Prerequisites:** Python 3.12. The offline tests need no API keys.

```bash
git clone https://github.com/Jahidul183019/RUET-Hackathon.git
cd RUET-Hackathon
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

```bash
# Create .env.local with OPENAI_API_KEY and any fallback keys before testing real rules.
uvicorn app.main:app --env-file .env.local --host 0.0.0.0 --port 8000 --workers 1
curl http://127.0.0.1:8000/health        # {"status":"ok"}
```

Keep **one worker**: each night's state lives in that process's memory. The app does not load `.env.local` on its own; `--env-file` passes it to Uvicorn. Without provider keys, `/health` works but rulesets with enabled English rules cannot be compiled.

### Configuration

All settings are environment variables (locally in `.env.local`, which is gitignored; in production, Render settings).

| Variable | Needed | Default |
|---|---|---|
| `OPENAI_API_KEY` | recommended for the primary models | |
| `GEMINI_API_KEY` (optional `GEMINI_API_KEY_2` … `_5`, used if a key is rejected) | for the fallback | |
| `GROQ_API_KEY` | for the fallback | |
| `OPENAI_MODEL` | no | `gpt-5.6-sol` |
| `OPENAI_REASONING_EFFORT` | no | `low` |
| `OPENAI_FALLBACK_MODEL` | no | `gpt-4.1` |
| `GEMINI_MODEL` | no | `gemini-3-flash-preview` |
| `GROQ_MODEL` | no | `openai/gpt-oss-120b` |
| `COMPILE_BUDGET_S`, `COMPILE_HEDGE_DELAY_S`, `COMPILE_FAILOVER_DELAY_S` | no | `6.5`, `2.5`, `4.5` |

## Testing

The following offline results were reproduced on the current checkout on 10 December 2026. These suites use stubs or fixed answers instead of live model calls and run in CI on every push ([`.github/workflows/tests.yml`](.github/workflows/tests.yml)).

| Suite | Result |
|---|---|
| `tests.test_pipeline`: sequencer and engine (gaps, busy-night grace, duplicates, holds, freezes, timeouts, 422) | **33 / 33** |
| `tests.test_http`: the whole app over HTTP with a stub compiler | **13 / 13** |
| `tests.test_requirements`: spec rules (rule order, disabled rules, response shapes, verdicts, ...) | **19 / 19** |
| `tests.test_builtins`: built-in facts, incl. 400 random nights against a reference model | **34,838 checks passed** |
| `tests.test_features_evaluator`: features and the evaluator | **all passed** |
| `tests.test_validator`, `tests.test_phase6_features`, `tests.test_compiler_checks` | **21 / 21**; includes ignoring unlisted blocks and rejecting unworded empty conditions |

```bash
# offline (no API keys, no cost)
python -m tests.test_pipeline
python -m tests.test_http
python -m tests.test_requirements
python -m tests.test_builtins
python -m tests.test_features_evaluator
python -m unittest tests.test_validator tests.test_phase6_features tests.test_compiler_checks

# real models (a few cents per run; needs keys in .env.local)
python -m tests.test_compiler chain        # 26 rule texts through the full fallback chain
python -m tests.test_pipeline --llm        # adds Night 0 with the real compiler

# replay Night 0 against a running server, every field except `explanation`
python -m tests.replay                                         # http://127.0.0.1:8000
python -m tests.replay https://night-watch-3mc4.onrender.com   # the live service

# burst test against a running server: several nights at once, a rush of 30 transfers
# per night sent at the same moment, duplicates, invalid events, a dropped event and an
# out-of-order wave; every answer is checked, along with the 8-second limit
python -m tests.torture https://night-watch-3mc4.onrender.com --nights 2
```

**Previously reported live results (10 December 2026, not rerun for this README update):**

| Test | Recorded result |
|---|---|
| Night 0 replay with the real compiler | 7 / 7 deliveries matched |
| Differential test: 40 rule texts (26 team cases and 14 unseen wordings), 120 nights | 8,640 / 8,640 responses matched |
| Combined 40-rule ruleset | 288 / 288 responses matched |
| Bursts of 30 and 60 requests with `tests.torture` | All checks passed; slowest 2.2 s |
| Additional live robustness cases | 30 / 30 passed |

**Previously measured live performance:**
- Ruleset compile: median 1.6 s, max 3.6 s over 40 fresh rule texts; cached texts 0.3 s.
- Non-compile requests: 0.1–0.7 s, including a burst of 30 concurrent requests.
- Lost seq in front of a RULES_UPDATE with a fresh compile: answered in 2.4 s.

## Known limitations

- **State is in memory.** A restart of the instance loses the nights in progress. There is one worker by design, so all state stays in one process.
- **HTTP safety timeout.** At 7.5 s, `/decide` sends a generic ACK while the queued event may finish later. On a money event, the ACK lacks the required money fields. A later duplicate can return the worker's stored money decision instead of that first ACK.
- **Hosting availability.** A host restart resets in-memory state. The deployed service and any keep-alive monitor need separate verification.
- **Burst size on the free instance.** Earlier tests reported passing bursts of 30 and 60 requests. At 120 simultaneous requests, some arrived after a gap wait and were answered `STALE_SEQ`. This result has not been rerun against the current deployment.
- **LLM translation is checked, not proven.** The code rejects malformed, out-of-vocabulary and unworded empty-list answers. A well-formed answer with a wrong threshold or operator can still pass. The earlier live differential results above are evidence for the tested wordings, not every possible rule.
- **Partial ruleset compilation.** If at least one enabled rule compiles, the service acknowledges the ruleset and omits failed rules. Later decisions may therefore use an incomplete ruleset.
- **A failed rule text is not retried for 20 s.** If a compile fails (for example, every provider timed out), the same text is not compiled again within 20 s, including by another night.
- **`explanation`** is a readable summary and is not scored.

## Repository layout

| Path | Contents |
|---|---|
| `app/main.py` | FastAPI app: `/health`, `/decide`, safety timeout, JSON error handler, startup warm-up |
| `app/validator.py` | Request validation → 400 codes |
| `app/sequencer.py` | Per-night ordering, duplicates, gap timeout (with busy-night grace), isolation |
| `app/engine.py` | Money pipeline, ledger, holds, freezes, verdicts |
| `app/features.py` | Built-in facts and `f.*` features |
| `app/evaluator.py` | Compiled-rule evaluator |
| `app/compiler.py`, `app/compiler_prompt.py`, `app/keywords.py` | LLM rule compiler, its prompt and the keyword table |
| `tests/` | Offline suites, compiler cases, live replay (`replay.py`), live burst test (`torture.py`) |
| `tests/judge/` | Judge-style suite against a running service: protocol, money pipeline, compiler differential, API-key timing, security (`python -m tests.judge.run_all URL`) |
| `presentation/` | Explainer slides and the explanation video |
| `problem_set/`, `Rulesbook.pdf` | Organiser material |
| `render.yaml`, `.github/workflows/` | Deployment and CI |

## Submission

| Item | Value |
|---|---|
| Base URL | https://night-watch-3mc4.onrender.com (`GET /health` → 200) |
| GitHub repository | https://github.com/Jahidul183019/RUET-Hackathon |
| Deployed commit | [`b3739ea`](https://github.com/Jahidul183019/RUET-Hackathon/commit/b3739ea) (the only later commit adds this hash to the README and was not deployed) |
| Explanation video | https://www.youtube.com/watch?v=3NtgYYjQIAI (also in [`presentation/Video.mp4`](presentation/Video.mp4)) |
| Slides | [`presentation/night-watch-slides.pdf`](presentation/night-watch-slides.pdf) |

## Team

**Team name:** DU_AlgoArchitects

| Role | Member |
|---|---|
| Team Leader: rule compiler, features, evaluator, integration, deployment | Md. Jahidul Islam ([Jahidul183019](https://github.com/Jahidul183019)) |
| HTTP layer and validation | [Sajid-Z](https://github.com/Sajid-Z) |
| Sequencer and money engine | [Ir-Rafi](https://github.com/Ir-Rafi) |
| Testing and QA | Swarlok Samadder ([Swarlok](https://github.com/Swarlok)) |

Every member can explain every part of the code (Rulebook §4.1).

## AI tools used

Declared as the rulebook requires (§4.1, §6.1).

| Tool | Used for |
|---|---|
| OpenAI `gpt-5.6-sol` (main) and `gpt-4.1` (hedge) | In the service: compiling English rules |
| Google `gemini-3-flash-preview` | In the service: fallback compiler |
| `openai/gpt-oss-120b` on Groq | In the service: fallback compiler |
| Claude Code (Anthropic) | In development: planning, writing, reviewing and testing code and documentation, with team review |
| OpenAI Codex | In development: repository audit, edge-case testing and README update |

## External dependencies

| Dependency | Use | Licence |
|---|---|---|
| [FastAPI](https://fastapi.tiangolo.com/) 0.115.6 | HTTP framework | MIT |
| [Uvicorn](https://www.uvicorn.org/) 0.34.0 (`[standard]`) | ASGI server | BSD-3-Clause |
| [HTTPX](https://www.python-httpx.org/) 0.28.1 | Gemini API client, test client | BSD-3-Clause |
| [OpenAI Python SDK](https://github.com/openai/openai-python) ≥ 1.60 | OpenAI API, and Groq's OpenAI-compatible API | Apache-2.0 |
| OpenAI, Google Gemini and Groq APIs | Rule compiling | Paid / free-tier services |
| Render, UptimeRobot, GitHub Actions | Hosting, keep-alive, CI | Services |

## Data and licences

- **Organiser material:** the Problem Statement, the Rule Language, the Night 0 practice file and the Rulebook are by the BYTE CITY AI Hackathon organisers (Department of CSE, RUET) and are included as supplied.
- **Data:** every customer, account, event and text is synthetic; no real customer data or payment system is involved.
- **Code:** the team's code is released under the [MIT License](LICENSE).
