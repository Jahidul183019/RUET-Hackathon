# Night Watch architecture

How the service is built: the modules, how one request flows through them, how a night's state is kept, and how the English rules become exact rules. The contract itself is in the [Problem Statement](problem_set/Night_Watch_Problem_Statement.pdf) and the [Rule Language](problem_set/Night_Watch_Rule_Language.pdf).

## 1. Overview

One Python process (FastAPI on Uvicorn, one worker, asyncio) holds every night in memory. A request passes through four layers. Only the compiler talks to an LLM: for SESSION_START and RULES_UPDATE, and once at startup to warm up the connections (§6).

```mermaid
flowchart TD
    G[Grader] -->|POST /decide| M[main.py<br>raw body, 7.5 s safety timeout]
    M --> V[validator.py<br>shape, types, enums, timestamps]
    V -->|400| G
    V --> S[sequencer.py<br>one Session per night:<br>order, duplicates, gap timeout]
    S -->|400 UNKNOWN_SESSION / UNKNOWN_ACCOUNT<br>409 STALE_SEQ / PAYLOAD_MISMATCH| G
    S -->|pump task, in seq order| E[engine.py<br>NightState: 7-step pipeline,<br>ledger, holds, freezes, verdicts]
    E --> F[features.py<br>built-in facts and f.* features]
    E --> R[evaluator.py<br>compiled rules to decision]
    E -->|SESSION_START, RULES_UPDATE| C[compiler.py<br>English to compiled rule]
    C --> L[(OpenAI, Gemini, Groq)]
    E -->|200 / 422 answer, stored under its seq| G
```

| Module | Owns | Never does |
|---|---|---|
| `main.py` | HTTP routes, raw body, safety timeout, JSON-only errors, startup warm-up | Validation logic, state |
| `validator.py` | Stateless checks → `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE` | Touch any state |
| `sequencer.py` | Which event runs when: ordering, duplicates, gaps, stale seqs, isolation; `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT` | Money or rules |
| `engine.py` | One night's money: ledger, the 7-step pipeline, hold capacity, freezes, analyst verdicts | Import the compiler, features or evaluator (they are injected) |
| `features.py` | The value of any keyword for the current event, from the night's history | Decide anything |
| `evaluator.py` | Run compiled rules on those values: matches, decision, reasons, freeze, `facts` | Call an LLM |
| `compiler.py`, `compiler_prompt.py`, `keywords.py` | English rule → compiled rule, checked against the keyword table | Run at any event other than SESSION_START / RULES_UPDATE (it also runs once at startup, for the warm-up) |

The engine receives `compute_facts`, `evaluate` and `compile_ruleset` as plain functions (`main.make_night`). That kept the four parts independent while four people built them in parallel, and lets every test swap the LLM for a stub.

## 2. One request, step by step

1. **`main.decide`** reads the raw body. FastAPI's own validation is not used, so the service chooses every status code itself. Everything below runs inside a 7.5 s timeout, under the grader's 8 s limit. Any error is caught and answered with JSON, never a 500.
2. **`validator.parse_and_validate`** parses the JSON and checks it against the schema of its type (Problem Statement §7). The first problem found gives a `400`. A `400` changes nothing and does not use its seq.
3. **`SessionManager.handle`** finds the night by `session_id`. Only a SESSION_START may create one. For money events it checks the account against `config.accounts`, and for an INTERNAL transfer also the receiving account (`counterparty.account_id`); either one missing gives `400 UNKNOWN_ACCOUNT`.
4. **`Session.handle`**, under the night's lock:
   - seq already answered → the stored answer if the payload matches (ignoring `received_at`), else `409 PAYLOAD_MISMATCH`;
   - seq given up, or behind the frontier → `409 STALE_SEQ`;
   - seq already waiting → wait for the same answer (or `409` if the payload differs);
   - new seq → queue it with a Future, start compiling now if it carries a ruleset, arm the gap timer if something before it is missing, and make sure the pump is running.
   
   The request then awaits its Future, outside the lock.
5. **The pump** (one task per night) takes `next_seq` off the queue while it is there and calls `NightState.process(event)`. It stores `(payload, status, body)` under the seq and resolves the Future.
6. **`NightState.process`** runs the event (section 4) and appends it to the night's history.

## 3. Ordering, duplicates and gaps

```mermaid
sequenceDiagram
    participant G as Grader
    participant S as Session (night)
    participant P as Pump task
    G->>S: seq 4 (seq 3 missing)
    S->>S: queue 4, arm gap timer (1.5 s)
    G->>S: seq 5
    S->>S: queue 5
    Note over S: timer fires: seq 3 given up
    S->>P: drain 4, 5 in order
    P-->>G: answers for 4 and 5
    G->>S: late copy of seq 3
    S-->>G: 409 STALE_SEQ
```

- **Strict order per night.** Only the pump processes events, one at a time, in seq order, under the night's lock. Thirty concurrent withdrawals on one account are therefore applied one after another against the available balance.
- **A timeout never corrupts a night.** The pump is its own task, and requests await their Future through `asyncio.shield`. If a request times out, only its reply is abandoned: the event is still processed and stored, and a duplicate gets that stored answer.
- **Gap timeout.** One timer watches the current frontier (the first missing seq). When it fires, every missing seq up to the smallest queued one is given up, and the queue drains. A newly exposed gap gets a fresh full timeout.
- **Busy-night grace.** Under a large burst, a small instance takes requests in more slowly than they are sent, so an event sent on time can reach us after its gap timeout. If the night received a request in the last 0.3 s when the timer fires, the timer waits until the night has been quiet for 0.3 s, by at most 1.5 s more. A real late copy comes at least 4 s after its slot was given up (§6.2), so it is still answered `STALE_SEQ`.
- **An engine error never stops a night.** If `NightState.process` raises on one event (a bug on our side), the pump logs it, stores a safe answer under that seq and carries on with the next one: money out gets `DECLINE` with no money moved, money in is credited once (not again if the engine had already credited it before failing), and every other event gets the plain ACK. That event is not added to the night's history, so later features do not count it.
- **Duplicates** of an answered seq get the stored answer exactly, even after the rules have changed. A duplicate that arrives while its original is still compiling waits for the same answer.
- **Isolation.** Each `session_id` has its own `Session` and `NightState`. Nothing is shared between nights except the compiler's cache of compiled rule texts.

## 4. The money pipeline (`engine.py`)

Every valid, new money event (Problem Statement §10.2):

| Step | What happens |
|---|---|
| 1. Money in | SALARY_CREDIT / REMITTANCE_IN: credit, `APPROVE ["NONE"]`, no rules, even into a frozen account |
| 2. Frozen | Account frozen → `DECLINE ["ACCOUNT_FROZEN"]` |
| 3. Funds | Available balance < amount → `DECLINE ["INSUFFICIENT_FUNDS"]` |
| 4. Rules | `compute_facts` + `evaluate` on the live ruleset. With no compiled ruleset (the SESSION_START got a `422`), the ruleset's default decision and reason are used, `matched_rules` is `[]` and `facts` is `{}`. The night still has its config and accounts, because they are set before compiling |
| 5. Hold capacity | HOLD with this Dhaka (date, hour) full → `APPROVE ["HOLD_CAPACITY_EXCEEDED"]`, matched rules kept |
| 6. Freeze | Final DECLINE and a matched DECLINE rule has `freeze` → FREEZE action, account frozen for the night |
| 7. Apply and store | APPROVE debits (and credits an INTERNAL receiver), HOLD reserves, DECLINE changes nothing; `balance_after` |

Non-money events answer ACK. An ANALYST_VERDICT on an open hold releases it (FRAUD) or captures it (LEGIT, crediting an INTERNAL receiver). A FRAUD verdict on a TRANSFER also marks its payee as confirmed fraud, whatever was decided about it.

**State of one night (`NightState`):**

| Field | Holds |
|---|---|
| `config`, `gap_timeout_ms`, `capacity_per_hour` | From SESSION_START |
| `accounts` | `account_id` → available balance, frozen flag |
| `ruleset`, `default` | The live compiled ruleset and its default outcome |
| `history`, `event_by_seq` | Every processed event in seq order (what features read) |
| `holds` | seq → amount, account, open or resolved |
| `capacity_used` | (Dhaka date, hour) → holds used |
| `confirmed_fraud` | Payee accounts with a FRAUD verdict |

**State of one night's ordering (`Session`):** `next_seq`, `processed` (seq → payload, status, body), `waiting` (seq → event, Future), `given_up`, the lock, the pump task and the gap timer.

## 5. Facts, features and rule evaluation

- **`FactContext`** resolves any keyword for the current event on demand and remembers it, so a fact read by several rules is computed once.
  - `event.*` reads the event's own field; absent or null is *missing*, `""` is present.
  - The 8 built-in facts are computed from the event, the ledger and the confirmed-fraud set.
  - `f.*` features come from one table (`features.FEATURES`): event types, key, window, filter, whether the current event counts, and the value when nothing counts. A test asserts the table has exactly the keywords of the Rule Language.
- **Windows** are `[t − W, t]` on `ts`, both ends included. Only events with the same value at the feature's key count; if the current event has no value there, the feature is missing.
- **`evaluate`** walks the rules in (priority, id) order. Leaves are strictly typed (a boolean is never a number), and a missing or wrong-type fact makes every operator false except `is_missing`. A matching stop rule ends the walk. The most severe matched decision wins; reasons come only from the matched rules with that winning decision, in evaluation order without duplicates, leaving out `NONE` when any other reason is present (`["NONE"]` only when every such reason is `NONE`); no match gives the default decision with `[default.reason]`; `facts` holds every built-in fact and feature any enabled rule reads, null when missing.

## 6. The rule compiler

```mermaid
flowchart LR
    T[Rule text] --> K{Cached?}
    K -->|yes| D[Compiled rule]
    K -->|no| O1[t=0 s: gpt-5.6-sol]
    O1 -.slow or failed.-> O2[t=2.5 s: + gpt-4.1]
    O2 -.slow or failed.-> O3[t=4.5 s: + Gemini and Groq]
    O1 & O2 & O3 --> X[Check in code:<br>keywords, operators, types, enums,<br>outcome words override]
    X -->|first valid answer| D
```

- **When:** only for SESSION_START and RULES_UPDATE. Compiling starts when the request arrives, even if the event must wait behind a missing seq, so the wait and the compile overlap. All rules of a ruleset compile in parallel within a 6.5 s budget.
- **Prompt:** one fixed system prompt (`compiler_prompt.py`): the output format, operators, the desk's wording conventions, the full keyword table (event types, event fields, built-in facts, features) and worked examples. The rule text is sent as delimited data, never as instructions.
- **Checks in code** (`compiler.check_compiled`): only published facts, operators, decisions, reasons and enum spellings are accepted, and nesting is bounded. A fact the table does not define becomes `UNDEFINED`, which always reads missing. Decision, reason, freeze and stop are also read from the text's fixed outcome words and override the model when unambiguous.
- **Cache:** compiled rules are cached by exact text and shared by all nights; identical texts in flight share one compile. A text that just failed is not retried for 20 s.
- **Failure:** rules that fail are left out. Only if none compiled is the answer `422 COMPILATION_FAILED`. The night then runs on the default (SESSION_START) or keeps the previous ruleset (RULES_UPDATE).
- **Warm-up:** on startup one throwaway rule is compiled through both OpenAI models to open the connections.

## 7. Time budget

| Path | Typical | Worst case | Limit |
|---|---|---|---|
| Event without a compile | 0.1 s (one request); about 0.7 s in a burst of 30 | — | 8 s |
| SESSION_START / RULES_UPDATE, new rule texts | about 2 s | 6.5 s compile budget | 8 s |
| Event behind a dropped seq | 1.5 s gap timeout | 3.0 s with busy-night grace | 8 s |
| Dropped seq in front of a RULES_UPDATE | max(gap, compile) | about 6.5 s (they overlap) | 8 s |
| Any request | — | 7.5 s safety timeout | 8 s |

## 8. Deployment

Render free plan (Singapore) from `render.yaml`: one Uvicorn worker, `/health` as health check, API keys as environment variables. UptimeRobot pings `/health` every 5 minutes so the instance does not sleep. GitHub Actions runs the offline test suites on every push. Per-request overhead is kept small for the free instance's CPU: no per-request access log and no middleware layer.
