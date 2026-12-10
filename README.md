# Night Watch

[![tests](https://github.com/Jahidul183019/RUET-Hackathon/actions/workflows/tests.yml/badge.svg)](https://github.com/Jahidul183019/RUET-Hackathon/actions/workflows/tests.yml)

A real-time fraud rule engine for a bank, built for **BYTE CITY AI Hackathon (RUET CSE Fest 2K27), Mission 01**.

The service receives a night of bank events one by one over HTTP and returns a decision for each one: approve, hold or decline money movements, and acknowledge everything else. The fraud rules arrive as plain English sentences. The service translates them into exact rules with an LLM, then applies them in code.

- **Live API:** https://night-watch-3mc4.onrender.com
- **Endpoints:** `GET /health` and `POST /decide`

## How it works

```
POST /decide
   │
   ▼
validator.py   checks the event's shape, types, enums and timestamps   → 400 with an exact error code
   │
   ▼
sequencer.py   one queue per night (session_id): puts events back in seq order,
               answers duplicates with their first answer, gives up on a missing
               seq after the night's gap timeout                        → 409 STALE_SEQ / PAYLOAD_MISMATCH
   │
   ▼
engine.py      the money pipeline: credit money in, frozen account, funds check,
               rule engine, hold capacity, freeze, then apply and store
   │                         ▲
   ▼                         │
features.py    built-in facts and f.* features from the night's history
evaluator.py   evaluates the compiled rules on those facts
compiler.py    English rule → compiled rule (LLM), only on SESSION_START and RULES_UPDATE
```

**Rule compiler.** Each rule's text is sent to an LLM with a fixed prompt that holds the keyword table, the desk's wording conventions and worked examples. The rule text is treated as data, never as instructions. The model's answer is then checked in code:

- Only the operators, decisions, reasons and enum values in the spec are accepted.
- Any fact the keyword table does not define becomes `UNDEFINED`, which is always missing. A rule is never quietly changed to read a nearby keyword.
- The decision, reason, freeze and "stop" wording is also read from the text directly. Where that reading is unambiguous it overrides the model.

Compiled rules are cached by their exact text. Compiling starts the moment a SESSION_START or RULES_UPDATE request arrives, even if it has to wait behind a missing event. The wait and the compile therefore happen at the same time. All rules in a ruleset compile in parallel.

**Model fallback.** To keep every answer under the 8-second limit, each rule goes through a timed chain:

| Starts at | Model |
|---|---|
| 0 s | OpenAI `gpt-5.6-sol` (reasoning effort low) |
| 2.5 s, or at once if the first fails | OpenAI `gpt-4.1`, in parallel |
| 4.5 s, or at once if both fail | Google `gemini-3-flash-preview` and Groq `openai/gpt-oss-120b`, in parallel |

The first valid answer wins. The whole ruleset has a 6.5 s budget. If some rules still fail, the ruleset is accepted with the rules that compiled. `422 COMPILATION_FAILED` is returned only if none compiled. On startup the service compiles one throwaway rule, which opens the connections to OpenAI.

**State.** Everything is kept in memory in one process (one Uvicorn worker). Each night has its own state, lock and queue, so nights never affect each other. The request handler has a 7.5 s safety timeout. Events are processed by a separate task per night, so a timed-out request never leaves a night half-processed.

## Decisions where the spec is silent

1. **Several rules match (none with stop):** the most severe decision wins (DECLINE > HOLD > APPROVE). `reason_codes` lists the matched rules' reasons in evaluation order without duplicates, leaving out `NONE` when another reason is present. A freeze applies only if the final decision is DECLINE and a matched DECLINE rule asks for one.
2. **Duplicates:** two deliveries are the same event if everything except `received_at` is equal.
3. **A rule that fails to compile:** it is left out and the rest of the ruleset is used. See "Model fallback" above.

## Setup

Requires Python 3.12.

```bash
git clone https://github.com/Jahidul183019/RUET-Hackathon.git
cd RUET-Hackathon
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Set the API keys as environment variables:

| Variable | Needed | Default |
|---|---|---|
| `OPENAI_API_KEY` | yes | |
| `GEMINI_API_KEY` (and optional `GEMINI_API_KEY_2` … `_5`, used if a key is rejected) | for the fallback | |
| `GROQ_API_KEY` | for the fallback | |
| `OPENAI_MODEL` | no | `gpt-5.6-sol` |
| `OPENAI_REASONING_EFFORT` | no | `low` |
| `OPENAI_FALLBACK_MODEL` | no | `gpt-4.1` |
| `GEMINI_MODEL` | no | `gemini-3-flash-preview` |
| `GROQ_MODEL` | no | `openai/gpt-oss-120b` |
| `COMPILE_BUDGET_S`, `COMPILE_HEDGE_DELAY_S`, `COMPILE_FAILOVER_DELAY_S` | no | `6.5`, `2.5`, `4.5` |

## Run

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Keep **one worker**. Each night's state lives in that process's memory.

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok"}
```

## Tests

Offline tests (no API keys, no cost):

```bash
python -m tests.test_pipeline              # sequencer + engine scenarios: gaps, duplicates, holds, freezes, timeouts
python -m tests.test_http                  # the whole app over HTTP with a stub compiler
python -m tests.test_builtins              # built-in facts, incl. 400 random nights against a reference model
python -m tests.test_features_evaluator    # features and the evaluator
python -m tests.test_requirements          # spec rules not covered above: rule order, disabled rules, response shapes, verdicts...
python -m unittest tests.test_validator tests.test_phase6_features
```

GitHub Actions runs all of the offline tests above on every push and pull request, on Python 3.12 ([`.github/workflows/tests.yml`](.github/workflows/tests.yml)).

Tests that call the real models (a few cents per run):

```bash
python -m tests.test_compiler chain        # 26 rule texts through the full fallback chain
python -m tests.test_pipeline --llm        # adds Night 0 with the real compiler
```

Replay Night 0 against a running server and compare every field except `explanation`:

```bash
python -m tests.replay                                         # http://127.0.0.1:8000
python -m tests.replay https://night-watch-3mc4.onrender.com   # the live service
```

Burst test against a running server: several nights at once, a rush of 30 transfers per night sent at the same moment, duplicates, invalid events, a dropped event and an out-of-order wave. Every answer is checked, along with the 8-second limit:

```bash
python -m tests.torture https://night-watch-3mc4.onrender.com --nights 2
```

## Deployment

The service runs on Render (free plan, Singapore region), defined in `render.yaml`. Render deploys every push to `main`. Render builds with `pip install -r requirements.txt` and starts the Uvicorn command above, with `/health` as the health check. API keys are set as Render environment variables, never in the repository. An UptimeRobot monitor calls `/health` every 5 minutes so the free instance does not go to sleep.

## Tech stack

| Part | Choice |
|---|---|
| Language | Python 3.12 |
| Web framework | FastAPI + Uvicorn (1 worker), asyncio |
| State | In memory, one object per night |
| Rule compiler | OpenAI, Google Gemini and Groq APIs |
| Hosting | Render, with UptimeRobot keep-alive |

## AI models and tools used

**Inside the service (to compile English rules):**
- OpenAI `gpt-5.6-sol` (main) and `gpt-4.1` (backup), through the OpenAI API
- Google `gemini-3-flash-preview`, through the Gemini API (fallback)
- `openai/gpt-oss-120b`, served by Groq (fallback)

**For building the project:**
- Claude Code (Anthropic), an AI coding assistant, used to plan, write, review and test code.

## Credits

Open-source libraries:
- [FastAPI](https://fastapi.tiangolo.com/) (MIT)
- [Uvicorn](https://www.uvicorn.org/) (BSD-3-Clause)
- [HTTPX](https://www.python-httpx.org/) (BSD-3-Clause)
- [OpenAI Python SDK](https://github.com/openai/openai-python) (Apache-2.0), also used for Groq's OpenAI-compatible API

Services: OpenAI API, Google Gemini API, Groq API, Render, UptimeRobot.

The problem statement, the rule language and the Night 0 practice file are by the BYTE CITY AI Hackathon organisers (RUET CSE Fest 2K27).

## Team

- Md. Jahidul Islam ([@Jahidul183019](https://github.com/Jahidul183019)), team lead: rule compiler, features, evaluator, integration and deployment
- [@Sajid-Z](https://github.com/Sajid-Z): HTTP layer and validation
- [@Ir-Rafi](https://github.com/Ir-Rafi): sequencer and money engine
- Swarlok Samadder: testing

## License

See [LICENSE](LICENSE).
