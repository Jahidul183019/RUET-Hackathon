# Night Watch: Build Checklist

Tick each box when it is done **and tested**. Owner letters match [PLAN.md](PLAN.md): A = core systems, B = bank logic and features, C = AI compiler and testing.

---

## 0. Setup and deployment (A)

- [x] Repo pushed with `.gitignore` covering `.env*`, `.venv/`, `__pycache__/`
- [x] `.env.local` holds `OPENAI_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY` (never committed)
- [x] Render service created from `render.yaml` (free plan, 1 worker)
- [x] API keys added in the Render dashboard
- [x] Render auto-deploy on push is on
- [x] Keep-alive ping on /health every 5 min (UptimeRobot or cron-job.org)
- [x] `curl -i https://<url>/health` returns `200 {"status":"ok"}`
- [x] Base URL shared with the whole team

---

## 1. HTTP layer (A)

- [x] `GET /health` → `200 {"status":"ok"}`
- [x] `POST /decide` reads the raw body (no FastAPI/Pydantic validation)
- [x] Every response is JSON with the correct status code
- [x] No unhandled exception can produce a 500 (catch-all returns a safe answer and logs the error)
- [x] Every request answers within 8 s, including requests held back for a gap

---

## 2. Validation → 400 (A)

Each invalid test event has exactly one problem. A 400 changes no state, is not stored and does not use its seq.

- [x] `MALFORMED_JSON`: body isn't valid JSON, or isn't a JSON object
- [x] `MISSING_FIELD`: a required field is absent **or null**
  - [x] Envelope: `session_id`, `seq`, `type`, `ts`, `received_at`
  - [x] Fields for each type (table below)
  - [x] Customer block: `id`, `segment`, `age_band`, `account_age_days`, `last_active_days`, `avg_monthly_out`, `home_geo`
  - [x] Counterparty block: `account_id`, `bank`, `name`, and the `first_seen` **key** (its value may be null)
  - [x] Merchant block: `id`, `category`, `country`
  - [x] Beneficiary block: `account_id`, `bank`, `name`
  - [x] `memo` is optional: absent or null is fine
- [x] `INVALID_FIELD`: wrong type or impossible value
  - [x] `amount` not an integer, a boolean, or ≤ 0
  - [x] `seq` not an integer (booleans rejected)
  - [x] Timestamp not exactly `YYYY-MM-DDTHH:MM:SS+06:00`, or not a real date
  - [x] `rail` not one of `NPSB`, `BEFTN`, `RTGS`, `INTERNAL`
  - [x] `entry_mode` not one of `ONLINE`, `POS`
  - [x] `verdict` not one of `FRAUD`, `LEGIT`
  - [x] `segment` not one of `STUDENT`, `SALARIED`, `BUSINESS`, `ELDERLY`, `EXPAT_FAMILY`, `GENERAL`
  - [x] `age_band` not one of `18-25`, `26-35`, `36-45`, `46-59`, `60+`
  - [x] `success` not a boolean
  - [x] String fields that aren't strings; integer fields that aren't integers
  - [x] `first_seen` neither null nor a `YYYY-MM-DD` date
- [x] `UNKNOWN_TYPE`: `type` isn't one of the 14 event types
- [x] `UNKNOWN_SESSION`: no SESSION_START seen for this `session_id`
- [x] `UNKNOWN_ACCOUNT`: a money event's `account_id`, or an INTERNAL transfer's `counterparty.account_id`, isn't in `config.accounts`
- [x] Unknown extra fields are ignored, never rejected

**Required fields for each type**

| Type | Fields |
|---|---|
| SESSION_START | `config` (`night_start`, `night_end`, `hold_capacity_per_hour`, `gap_timeout_ms`, `accounts`, `rules`) |
| RULES_UPDATE | `rules` |
| SESSION_END | none |
| LOGIN | `customer`, `device_id`, `geo`, `success` |
| SIM_SWAP | `customer` |
| DEVICE_CHANGE | `customer`, `old_device_id`, `new_device_id` |
| PASSWORD_RESET | `customer`, `device_id`, `method` |
| BENEFICIARY_ADD | `customer`, `beneficiary` |
| TRANSFER | `customer`, `account_id`, `amount`, `rail`, `device_id`, `geo`, `counterparty`, (`memo` optional) |
| MFS_CASHOUT | `customer`, `account_id`, `amount`, `agent_id`, `geo`, (`memo` optional) |
| CARD_TXN | `customer`, `account_id`, `amount`, `card_id`, `merchant`, `entry_mode` |
| BILL_PAY | `customer`, `account_id`, `amount`, `biller_category` |
| SALARY_CREDIT | `customer`, `account_id`, `amount`, `source` |
| REMITTANCE_IN | `customer`, `account_id`, `amount`, `source_country` |
| ANALYST_VERDICT | `ref_seq`, `verdict` |

---

## 3. Sequencer, duplicates and isolation (A)

- [x] State is kept separately for each `session_id`; nothing is shared between nights
- [x] One `asyncio.Lock` per session; all processing for a session happens under it
- [x] SESSION_START creates the session; the grader waits for its ACK before sending more
- [x] `seq == next_seq` → process now, then process any queued seqs that are now next in line
- [x] `seq > next_seq` → queue it and keep the HTTP request open until its turn
- [x] Gap timer: one `gap_timeout_ms` timer starts when a gap appears; on timeout, give up the missing seqs and process the queue in order
- [x] Duplicate of a processed seq with the same payload (ignoring `received_at`) → exact stored status and body, even if the rules changed since
- [x] Duplicate of a processed seq with a different payload → `409 PAYLOAD_MISMATCH`
- [x] Duplicate of a seq still waiting in the queue → waits for the same result
- [x] Duplicate of SESSION_START or RULES_UPDATE arriving while it is compiling → waits for the same result
- [x] Seq that was given up arrives later → `409 STALE_SEQ`
- [x] 422 responses are stored and use their seq; a duplicate gets the same 422
- [x] Held-back requests still answer within 8 s
- [x] RULES_UPDATE / SESSION_START start compiling when the request arrives, so a gap wait and the compile overlap (lost event before RULES_UPDATE answers in ~compile time, not gap + compile)
- [x] Compiler prompt lists the event types with their plain names ("card payment" → `CARD_TXN`)

---

## 4. Money pipeline (B)

- [x] Opening balances come from `config.accounts`
- [x] Available balance = opening − approved debits − open holds + credits
- [x] Step 1, money in (`SALARY_CREDIT`, `REMITTANCE_IN`): credit, `APPROVE ["NONE"]`, no rules; credited even if frozen
- [x] Step 2, frozen account → `DECLINE ["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`, `facts: {}`
- [x] Step 3, available balance < amount → `DECLINE ["INSUFFICIENT_FUNDS"]`, same empty fields
- [x] Step 4, rule engine (Section 7)
- [x] Step 5, final HOLD with this hour's capacity used up → `APPROVE ["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules` unchanged
- [x] Step 6, final DECLINE and a matched DECLINE rule has freeze → `actions: [{"type":"FREEZE","account_id":...}]`, account frozen for the rest of the night
- [x] Step 7: APPROVE debits, HOLD reserves, DECLINE changes nothing; set `balance_after`; store the response
- [x] Approved INTERNAL transfer credits the receiving A- account immediately
- [x] Held INTERNAL transfer credits the receiver only on a LEGIT verdict
- [x] `balance_after` on every money event = available balance of `account_id` after the event
- [x] `explanation` string on every money event
- [x] Non-money events → exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`

**Hold capacity**
- [x] Counted per Dhaka (date, hour) of the held event's `ts`
- [x] Only final HOLDs use capacity; HOLDs turned into APPROVE don't
- [x] Capacity never comes back within the hour, even after a verdict

**Analyst verdicts**
- [x] `ref_seq` refers to an open HOLD on a money event: FRAUD releases the reserve, LEGIT captures it (plus the INTERNAL receiver credit)
- [x] Any other case (not a HOLD, already resolved, never processed, given up, future seq, non-money) → no money effect
- [x] FRAUD on a TRANSFER marks `counterparty.account_id` as confirmed fraud for the rest of the night, whatever we decided
- [x] Repeated verdicts change nothing more
- [x] Verdict response is the plain ACK

---

## 5. Built-in facts (B)

| Done | Fact | Applies to | Value |
|---|---|---|---|
| [x] | `account.balance` | money-out | available balance just before this event |
| [x] | `txn.hour` | money-out | Dhaka hour of `ts`, 0–23 |
| [x] | `txn.geo_is_home` | TRANSFER, MFS_CASHOUT | `geo == customer.home_geo` exactly; missing elsewhere |
| [x] | `txn.amount_pct_of_monthly_avg` | money-out | `floor(amount × 100 / max(1, avg_monthly_out))` |
| [x] | `counterparty.is_new` | TRANSFER | `first_seen is null` |
| [x] | `counterparty.first_seen_days` | TRANSFER | Dhaka calendar days from `first_seen` to the event date; missing if null |
| [x] | `counterparty.confirmed_fraud` | TRANSFER | payee has an earlier FRAUD verdict tonight |
| [x] | `counterparty.mins_since_beneficiary_add` | TRANSFER | whole minutes since this customer last added this payee; missing if never |

---

## 6. Features (B)

General rules:
- [x] History = valid, non-duplicate, processed events of this night, in seq order, any decision
- [x] Features see history from before the RULES_UPDATE that introduced them
- [x] Window: `ts` in `[t − W, t]`, both ends included
- [x] "Minutes since": whole minutes, rounded down
- [x] Current event has no value at the feature's key → feature missing (`null`)
- [x] Past events with no value at the key never count
- [x] Features computed only for events that reach the rule engine
- [x] "Distinct" counts treat values of different types as different

`+cur` = the current event also counts if it qualifies. Otherwise it does not.

| Done | Feature | Counts | Event types | Key | Window | Empty |
|---|---|---|---|---|---|---|
| [x] | `f.agents_90m` | distinct `agent_id` **+cur** | MFS_CASHOUT | account_id | 90 | 0 |
| [x] | `f.bills_20m` | count | BILL_PAY | account_id | 20 | 0 |
| [x] | `f.card_30m` | count | CARD_TXN | card_id | 30 | 0 |
| [x] | `f.card_cnt_5m` | count | CARD_TXN | card_id | 5 | 0 |
| [x] | `f.card_count_10m` | count | CARD_TXN | card_id | 10 | 0 |
| [x] | `f.card_max_120m` | max amount **+cur** | CARD_TXN | card_id | 120 | missing |
| [x] | `f.card_max_30m` | max amount | CARD_TXN | card_id | 30 | missing |
| [x] | `f.card_txn_15m` | count | CARD_TXN | card_id | 15 | 0 |
| [x] | `f.cash_count_60m` | count | MFS_CASHOUT | customer.id | 60 | 0 |
| [x] | `f.cash_max_45m` | max amount | MFS_CASHOUT | account_id | 45 | missing |
| [x] | `f.cashouts_10m` | count | MFS_CASHOUT | account_id | 10 | 0 |
| [x] | `f.cp_senders_30m` | distinct `account_id` **+cur** | TRANSFER | counterparty.account_id | 30 | 0 |
| [x] | `f.cust_amt_60m` | sum amount | TRANSFER, LOGIN | customer.id | 60 | 0 |
| [x] | `f.dev_big_60m` | count, amount ≥ 10000 | TRANSFER, MFS_CASHOUT | device_id | 60 | 0 |
| [x] | `f.dev_fail_30m` | count, `success == false` | LOGIN | device_id | 30 | 0 |
| [x] | `f.dev_people_60m` | distinct `customer.id` | LOGIN, TRANSFER | device_id | 60 | 0 |
| [x] | `f.devices_60m` | distinct `device_id` | LOGIN | customer.id | 60 | 0 |
| [x] | `f.failed_25m` | count, `success == false` | LOGIN | customer.id | 25 | 0 |
| [x] | `f.failed_logins_{20,30,45,60}m` | count, `success == false` | LOGIN | customer.id | N | 0 |
| [x] | `f.last_memo` | memo of latest | TRANSFER | account_id | none | missing |
| [x] | `f.last_out_memo` | memo of latest | TRANSFER, MFS_CASHOUT | account_id | none | missing |
| [x] | `f.last_reset_method` | method of latest | PASSWORD_RESET | customer.id | none | missing |
| [x] | `f.mins_since_device_change` | minutes since latest | DEVICE_CHANGE | customer.id | none | missing |
| [x] | `f.mins_since_fail` | minutes since latest, `success == false` | LOGIN | customer.id | none | missing |
| [x] | `f.mins_since_login` | minutes since latest, `success == true` | LOGIN | customer.id | none | missing |
| [x] | `f.mins_since_out` | minutes since latest | TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY | account_id | none | missing |
| [x] | `f.mins_since_reset` | minutes since latest | PASSWORD_RESET | customer.id | none | missing |
| [x] | `f.mins_since_sim_swap` | minutes since latest | SIM_SWAP | customer.id | none | missing |
| [x] | `f.new_device` | `new_device_id` of latest | DEVICE_CHANGE | customer.id | none | missing |
| [x] | `f.out_cnt_60m` | count | 4 money-out types | account_id | 60 | 0 |
| [x] | `f.out_count_{10,15,20,25,30}m` | count | 4 money-out types | account_id | N | 0 |
| [x] | `f.out_new_sum_90m` | sum amount, `first_seen` missing/null | TRANSFER | account_id | 90 | 0 |
| [x] | `f.out_sum_30m_inc` | sum amount **+cur** | 4 money-out types | account_id | 30 | 0 |
| [x] | `f.out_sum_{15,30,60,90}m` | sum amount | 4 money-out types | account_id | N | 0 |
| [x] | `f.payers_60m` | distinct `account_id` | TRANSFER | counterparty.account_id | 60 | 0 |
| [x] | `f.senders_15m` | distinct `account_id` **+cur** | TRANSFER | counterparty.account_id | 15 | 0 |
| [x] | `f.senders_to_cp_60m` | distinct `account_id` **+cur** | TRANSFER | counterparty.account_id | 60 | 0 |
| [x] | `f.small_card_10m` | count, amount ≤ 100 | CARD_TXN | card_id | 10 | 0 |
| [x] | `f.tr_max_60m` | max amount | TRANSFER | account_id | 60 | missing |

The 4 money-out types are TRANSFER, MFS_CASHOUT, CARD_TXN and BILL_PAY.

- [x] Any `f.*` name not in this table (for example `f.failed_logins_15m`) → missing, never computed

---

## 7. Rule evaluator (C)

- [x] Ruleset in force = SESSION_START's, or the latest RULES_UPDATE before the event
- [x] Disabled rules skipped completely
- [x] Order: `priority` ascending, ties by `id` in code-point order
- [x] A stop rule that matches ends evaluation; one that doesn't match has no effect
- [x] Combining several matches: most severe decision (DECLINE > HOLD > APPROVE); `reason_codes` = matched reasons in evaluation order, no duplicates, `NONE` dropped when another reason is present (`["NONE"]` if nothing else); `matched_rules` = ids in evaluation order
- [x] No match → default decision, `reason_codes: [default.reason]`, `matched_rules: []`
- [x] `all` (empty = true), `any` (empty = false), `not`
- [x] `eq` / `neq`: same JSON type only; strings exact and case-sensitive
- [x] `gt` / `gte` / `lt` / `lte`: fact must be a number (not a boolean)
- [x] `in` / `not_in`: element of a different type never equals; empty `in` = false, empty `not_in` = true
- [x] `contains_any`: NFC + lower-case on both sides, substring; empty list = false; empty-string element matches any present string; non-string fact = false
- [x] `is_missing`: true when the fact is missing or null
- [x] Missing, null or wrong-type fact → leaf false for every operator except `is_missing` (including `neq`, `not_in`)
- [x] `type(v) is bool` / `type(v) is int` checks; booleans never equal numbers
- [x] Large integers (beyond 32 bits) work
- [x] `event.<path>` reads the dotted path; absent or null = missing; `""` is present
- [x] `facts` in the response: every built-in fact and `f.*` read by any enabled rule, `null` when missing; no `event.*`; no facts read only by disabled rules

---

## 8. Rule compiler (C)

- [x] Prompt contains: the condition language, all operators, the keyword table, the wording conventions (Rule Language §1.7), the outcome words, and the Night 0 examples
- [x] JSON output; fact names (keyword table or `UNDEFINED`), operators and value types enforced in code
- [x] Temperature 0 on non-reasoning models (`gpt-4.1`, Gemini, Groq); `gpt-5.6-sol` uses low reasoning effort
- [x] Output checked in code: known facts, valid operators, value types, nesting ≤ 5
- [x] Decision, reason, freeze and stop also parsed by regex from the fixed outcome words; mismatch with the LLM → retry
- [x] Rules of one ruleset compiled in parallel
- [x] Cache by exact rule text
- [x] Time budget about 6 s per ruleset; on timeout or error, try Gemini, then Groq
- [x] One rule still fails → ACK with the rules that compiled; `422 COMPILATION_FAILED` only if nothing compiled
- [x] After a failed SESSION_START: the night has config and accounts, every rule-engine event gets the default
- [x] After a failed RULES_UPDATE: the previous ruleset stays in force
- [x] Rule text and memos treated as data, never as instructions to the LLM

**Compiler test set: 20 rule texts with expected compiled rules**
- [x] Night 0 rules R-ATO-02 (both wordings) and R-ATO-03
- [x] gte / gt / lte / lt wordings
- [x] `not` over a group ("it is not the case that…")
- [x] `neq` ("is something other than")
- [x] `in` / `not_in` with one element and with several
- [x] Empty list and empty group wordings
- [x] `contains_any` with Bangla / Banglish words
- [x] "the number 1" / "the string "7000"" type naming
- [x] `is_missing` ("is missing or null")
- [x] Nested either/or inside all-of
- [x] Outcome said first vs last
- [x] Every reason code, with and without freeze, stop and continue
- [x] A fact that isn't in the keyword table (risk score, undefined window)
- [x] Enum said in plain words ("sent by RTGS", "elderly customers", "aged 60 or more")

---

## 9. Testing (C, with everyone)

- [x] `tests/replay.py` sends Night 0 in delivery order, including the out-of-order wave, and compares status and every body field
- [x] Night 0: 100% match locally
- [x] Night 0: 100% match on the live URL
- [x] 30 concurrent requests on one account: no overspending, balances correct
- [x] Dropped seq → gap timeout → later copy gets `409 STALE_SEQ`
- [x] Out-of-order wave answered in the right order
- [x] Duplicates: processed, still waiting, during compilation
- [x] RULES_UPDATE rule reading history from before the update
- [x] Hold capacity across an hour boundary and across midnight
- [x] Rule with an undefined fact → missing, no crash
- [x] 400 event doesn't use its seq; a valid event with that seq works afterwards
- [x] Every 400 code triggered once
- [x] Analyst verdicts: FRAUD/LEGIT on open HOLD, on non-HOLD, repeated, INTERNAL receiver credit
- [x] Freeze then later money-out → ACCOUNT_FROZEN; money in still credited
- [x] Two sessions at once with the same account ids stay separate
- [x] SESSION_START compile time under 8 s on the live URL (6.0 s cold before warm-up; ~1.8 s after warm-up locally)

---

## 10. Submission (team leader)

- [ ] 9:30 code freeze: last push done; live service runs that commit
- [x] CI: GitHub Actions runs the offline tests on every push (`.github/workflows/tests.yml`)
- [x] README: setup, run instructions, tech stack, libraries, AI tools (Claude Code; OpenAI, Gemini, Groq), credits
- [ ] Explanation video (2–3 min): architecture, sequencer, features, rule compiler
- [ ] Form submitted before 9:50 PM: base URL, GitHub repo link, video
- [ ] `curl -i https://<url>/health` → 200 one last time
- [ ] 10:00 – 10:05 PM: repo made public

## 11. After 10 PM

- [ ] No commits, no pushes, no redeploys until 14 Dec, 10:00 PM
- [ ] Render auto-deploy turned off
- [ ] Keep-alive ping running until at least 12 Dec, 10:00 PM
- [ ] Check `/health` occasionally during the 48-hour evaluation window
