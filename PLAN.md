# Night Watch: Team Execution Plan

BYTE CITY AI Hackathon (RUET CSE Fest 2K27), Mission 01, 10 Dec 2026, 6:00 – 10:00 PM BST.

**Goal:** one HTTPS service with `GET /health` and `POST /decide` that passes Night 0 and our own edge-case tests, deployed, and submitted (base URL, GitHub repo, explanation video) before 10:00 PM. It must stay up and unchanged until 14 Dec, 10:00 PM (finalists announced, Rulebook §3.1).

## 1. Tech stack

| Part | Choice | Why |
|---|---|---|
| Language | Python 3.12 | Fast to write rules, data handling and date arithmetic. |
| Framework | FastAPI + Uvicorn, **1 worker**, asyncio | Holding a request while waiting for a missing seq is simple with asyncio. One worker keeps all state in one process. |
| State | In memory, one object per `session_id` | Nights are small and short. No database means no extra latency or failure points. |
| Hosting | Render free plan + keep-alive ping every 5 min, `render.yaml` | HTTPS included, deploys on every push. The ping stops the free instance sleeping. |
| Rule compiler | OpenAI structured output; fallback Gemini, then Groq | Runs only on SESSION_START and RULES_UPDATE, cached by rule text. |

Not used: serverless (no shared memory), Redis or Postgres (not needed with one process), Docker (`render.yaml` covers deployment).

## 2. Architecture

```
app/
├── main.py        routes; reads the raw body (no FastAPI validation, so we control 400/409 codes)
├── validator.py   schema, type, enum and timestamp checks -> 400 codes
├── sequencer.py   per-session ordering, duplicates, gap timeout, STALE_SEQ, PAYLOAD_MISMATCH
├── engine.py      7-step money pipeline, ledger, holds, freezes, analyst verdicts
├── features.py    8 built-in facts + every f.* feature in the keyword table
├── evaluator.py   strict-typed condition evaluator
└── compiler.py    English rule -> compiled rule (LLM), checked against the keyword table, cached
tests/
├── replay.py      replays Night 0 (local or live URL) and compares every field
└── torture.py     concurrency, drops, duplicates, hour rollover, 400/409 cases
```

## 3. Decisions we have made where the spec is silent

1. **Several matching rules (none with stop):** the most severe decision wins (DECLINE > HOLD > APPROVE). `reason_codes` lists the reasons of the matched rules whose decision is the winning one, in evaluation order, without duplicates; `NONE` is left out when any other reason is present (`["NONE"]` only when there is nothing else to report, Problem Statement §8.2). Freeze only applies when the final decision is DECLINE. No match: default decision with `[default.reason]`. *(Confirmed by the organisers, 10 Dec, 8:31 PM.)*
2. **"Same payload" for duplicates:** the whole event compared, except `received_at`.
3. **Compiler failure:** retry with the fallback providers. If one rule still fails, return ACK with the rules that compiled. Return `422 COMPILATION_FAILED` only if nothing compiled.
4. **Gap timeout during a burst:** if the night received a request in the last 0.3 s when the gap timeout fires, wait until it has been quiet for 0.3 s, by at most 1.5 s more (a late copy comes at least 4 s after give-up, so it is still answered STALE_SEQ).

## 4. Roadmap

| Time | Work |
|---|---|
| 6:30 – 6:45 | Deploy `/health` on Render (auto-deploy on push). Lock the decisions in Section 3. |
| 6:45 – 8:00 | **In parallel:**<br>**A:** `validator.py` + `sequencer.py`<br>**B:** `engine.py` + `features.py`<br>**C:** `evaluator.py` + `compiler.py` + 20 test rule texts with expected compiled rules |
| 8:00 – 8:30 | Integrate. Night 0 replay must match 100% field by field, locally and on the live URL. |
| 8:30 – 9:15 | Torture tests on the live URL (list in Section 6). Fix bugs; each push redeploys. |
| 9:15 – 9:30 | Final fixes only. **9:30 code freeze:** last push, confirm the live service runs that commit. |
| 9:30 – 9:50 | README (setup, stack, libraries, AI tools: Claude Code + OpenAI/Gemini/Groq), 2–3 min video, submit the form. |
| 10:00 – 10:05 | Make the repo public. No commits or redeploys until 14 Dec, 10:00 PM. |

**Roles:** A = core systems and deployment, B = bank logic and features, C = AI compiler and testing. With two people: one takes A+B, the other C.

## 5. Traps, by scoring dimension

**Facts & features (18)**
- `facts` holds every built-in fact and `f.*` feature read by **any enabled rule** in the live ruleset, `null` when missing. This holds even if an earlier stop rule matched. Never include `event.*` fields or facts read only by disabled rules.
- Only six features count the current event: `f.agents_90m`, `f.card_max_120m`, `f.cp_senders_30m`, `f.out_sum_30m_inc`, `f.senders_15m`, `f.senders_to_cp_60m`. All others exclude it.
- If the current event has no value for the feature's key (for example a card feature on a TRANSFER), the feature is missing (`null`), not 0.
- History is every valid, non-duplicate processed event of the night in seq order, whatever its decision, including events before a RULES_UPDATE.
- Windows include both ends: `ts` in `[t − W, t]`. "Minutes since" rounds down.
- `txn.geo_is_home` only exists on TRANSFER and MFS_CASHOUT. `counterparty.first_seen_days` counts calendar days in Dhaka time.
- Events declined at step 2 (frozen) or step 3 (funds) never reach the rules: `facts: {}`.

**Rule engine (14) + Taka (12)**
- `isinstance(True, int)` is True in Python. Use `type(v) is int` / `type(v) is bool`; booleans never equal numbers.
- A missing, null or wrong-type fact makes the leaf false for every operator except `is_missing`, including `neq` and `not_in`. A surrounding `not` turns it true.
- `contains_any`: Unicode NFC normalisation and lower-casing on both sides.
- Rule order: enabled rules sorted by `(priority, id)`. Stop only when a stop rule matches.
- A rule that mentions something not in the keyword table reads a missing fact. Never compute it.

**Concurrency (12) + Out-of-order (12) + Idempotency (9)**
- Validate before sequencing. A 400 event changes nothing and doesn't use its seq.
- Per-session state: `next_seq`, processed (seq → payload, status, body), given-up set, waiting (seq → payload, future).
- Duplicate of a processed seq: the exact stored response, or `409 PAYLOAD_MISMATCH` if the payload differs. This applies even if the rules have changed since.
- Duplicate of a seq that is **still waiting**: wait for the same result. This includes SESSION_START or RULES_UPDATE duplicates that arrive while compiling.
- Given-up seq arriving later: `409 STALE_SEQ`.
- Gap: when a later seq arrives with `next_seq` missing, start one `gap_timeout_ms` timer. On timeout, give up the missing seqs and process the queued events in order under the session lock.

**Ledger (10) + Validation (7) + Isolation (6)**
- Hold capacity is keyed by Dhaka (date, hour) of the held event's `ts`. Only final HOLDs use it, and it is never returned.
- FRAUD verdict on a TRANSFER marks the payee as confirmed fraud for the rest of the night, whatever we decided. Money moves only if the referenced event is an open HOLD.
- INTERNAL transfer: credit the receiver on APPROVE, or on a LEGIT verdict if held.
- Money in is always credited, even into a frozen account.

## 6. Torture tests

1. 30 concurrent requests on one account: no overspending.
2. Dropped seq → gap timeout → later copy gets `409 STALE_SEQ`.
3. RULES_UPDATE with a rule that reads history from before the update.
4. Hold capacity across an hour boundary and midnight (Dhaka).
5. Rule mentioning an undefined fact → treated as missing, no crash.
6. Invalid 400 event doesn't use its seq; a valid event with that seq is accepted afterwards.
7. Duplicates: processed, still waiting, and during compilation.
