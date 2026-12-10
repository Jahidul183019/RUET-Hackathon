"""Phase 5 tests: the 8 built-in facts (Rule Language §1.5, §2; Checklist §5).

    python -m tests.test_builtins            # given case + targeted + 400 random nights
    python -m tests.test_builtins --nights 2000

Offline: no LLM. The compiler is replaced by a stub that returns compiled
rules directly (for Night 0, the official compiled form printed in Rule
Language §1.7), so these tests exercise the real sequencer, engine, features
and evaluator.

Three parts:
  1. Given case   -- Night 0 end to end, delivered in its wave order.
  2. Targeted     -- boundaries and traps for each built-in.
  3. Randomised   -- random valid nights checked against an independent
                     reference model (ledger, built-ins, rule matching,
                     hold capacity, freezes), delivered both in order and
                     concurrently out of order.

Comparisons are JSON-strict (true != 1, null != 0).
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from app import evaluator, features
from app.engine import NightState
from app.features import MISSING, compute_facts
from app.sequencer import SessionManager
from app.validator import parse_and_validate

ROOT = Path(__file__).resolve().parent.parent
FAILS: list[str] = []
PASSED = 0

BUILTINS = [
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
]
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def canon(x) -> str:
    """JSON-strict form: true != 1, null != 0, key order ignored."""
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


def check(name: str, got, expected) -> None:
    global PASSED
    if canon(got) == canon(expected):
        PASSED += 1
    else:
        FAILS.append(f"{name}\n      got      {canon(got)}\n      expected {canon(expected)}")


def strip(body: dict) -> dict:
    return {k: v for k, v in body.items() if k != "explanation"}


# ===================================================================== builders
def ts_at(base: datetime) -> str:
    return base.strftime("%Y-%m-%dT%H:%M:%S+06:00")


def T(day: int, hh: int, mm: int, ss: int = 0) -> str:
    return f"2026-12-{day:02d}T{hh:02d}:{mm:02d}:{ss:02d}+06:00"


def cust(cid: str, home: str = "Rajshahi", avg: int = 30000) -> dict:
    return {"id": cid, "segment": "SALARIED", "age_band": "26-35", "account_age_days": 1000,
            "last_active_days": 1, "avg_monthly_out": avg, "home_geo": home}


def env(sid: str, seq: int, etype: str, ts: str, **fields) -> dict:
    return {"session_id": sid, "seq": seq, "type": etype, "ts": ts, "received_at": ts, **fields}


def transfer(sid, seq, ts, c, acct, amount, cp, first_seen=None, rail="NPSB", geo="Dhaka", memo=None):
    ev = env(sid, seq, "TRANSFER", ts, customer=c, account_id=acct, amount=amount, rail=rail,
             device_id="D-1", geo=geo,
             counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen})
    if memo is not None:
        ev["memo"] = memo
    return ev


def mfs(sid, seq, ts, c, acct, amount, geo="Dhaka"):
    return env(sid, seq, "MFS_CASHOUT", ts, customer=c, account_id=acct, amount=amount,
               agent_id="AG-1", geo=geo)


def card(sid, seq, ts, c, acct, amount):
    return env(sid, seq, "CARD_TXN", ts, customer=c, account_id=acct, amount=amount, card_id="K-1",
               merchant={"id": "M-1", "category": "GROCERY", "country": "BD"}, entry_mode="POS")


def bill(sid, seq, ts, c, acct, amount):
    return env(sid, seq, "BILL_PAY", ts, customer=c, account_id=acct, amount=amount,
               biller_category="ELECTRICITY")


def salary(sid, seq, ts, c, acct, amount):
    return env(sid, seq, "SALARY_CREDIT", ts, customer=c, account_id=acct, amount=amount, source="ACME")


def remit(sid, seq, ts, c, acct, amount):
    return env(sid, seq, "REMITTANCE_IN", ts, customer=c, account_id=acct, amount=amount,
               source_country="MY")


def ben_add(sid, seq, ts, c, payee):
    return env(sid, seq, "BENEFICIARY_ADD", ts, customer=c,
               beneficiary={"account_id": payee, "bank": "B", "name": "N"})


def login(sid, seq, ts, c, success=False):
    return env(sid, seq, "LOGIN", ts, customer=c, device_id="D-1", geo="Dhaka", success=success)


def verdict(sid, seq, ts, ref, v):
    return env(sid, seq, "ANALYST_VERDICT", ts, ref_seq=ref, verdict=v)


def L(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def rule(rid, prio, when, decision, reason, freeze=False, stop=False):
    return {"id": rid, "priority": prio, "when": when,
            "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


# A rule that reads every built-in (so all 8 appear in `facts`) and never
# changes the decision: it only ever APPROVEs with no fraud reason.
READ_ALL = rule("R-ZZ-READ", 999, {"all": [
    {"any": [L(b, "is_missing") for b in BUILTINS]}, L("event.amount", "eq", -1)]}, "APPROVE", "NONE")

# Amount-triggered outcomes used by the targeted tests.
TRIGGERS = [
    rule("R-HOLD", 1, L("event.amount", "eq", 777), "HOLD", "MULE_ACTIVITY"),
    rule("R-FRZ", 2, L("event.amount", "eq", 888), "DECLINE", "ACCOUNT_TAKEOVER", freeze=True),
    rule("R-DEC", 3, L("event.amount", "eq", 999), "DECLINE", "CARD_TESTING"),
]


def make_manager(rules: list[dict]) -> SessionManager:
    def compile_stub(rules_json):
        return {"version": rules_json.get("version"), "default": rules_json["default"],
                "rules": sorted(rules, key=lambda r: (r["priority"], r["id"])), "failed": []}

    return SessionManager(lambda: NightState(features.compute_facts, evaluator.evaluate, compile_stub))


def start(sid, accounts, cap=5, gap_ms=1500, rules=()):
    return env(sid, 1, "SESSION_START", T(10, 22, 0), config={
        "night_start": T(10, 22, 0), "night_end": T(11, 4, 0), "hold_capacity_per_hour": cap,
        "gap_timeout_ms": gap_ms,
        "accounts": [{"account_id": a, "customer_id": c, "balance": b} for a, c, b in accounts],
        "rules": {"version": "R-T", "default": {"decision": "APPROVE", "reason": "NONE"},
                  "rules": [{"id": r["id"], "priority": r["priority"], "enabled": True,
                             "text": "compiled by the test stub"} for r in rules]}})


async def send(mgr: SessionManager, ev: dict):
    """Every test event must be accepted by the real validator first."""
    _, err = parse_and_validate(json.dumps(ev).encode())
    if err is not None:
        raise AssertionError(f"test generator produced an invalid event ({err}): {ev}")
    return await mgr.handle(ev)


def ctx_night(history=(), balances=None, fraud=()):
    accts = {k: SimpleNamespace(available=v) for k, v in (balances or {}).items()}
    return SimpleNamespace(history=list(history), accounts=accts, confirmed_fraud=set(fraud))


# ===================================================================== 1. given case
NIGHT0_COMPILED = {
    "R-1": [
        rule("R-ATO-02", 10, {"all": [
            L("f.mins_since_sim_swap", "lte", 60), L("counterparty.is_new", "eq", True),
            {"any": [L("event.amount", "gte", 50000), L("f.out_count_10m", "gte", 1)]}]},
            "DECLINE", "ACCOUNT_TAKEOVER", freeze=True, stop=True)],
}
NIGHT0_COMPILED["R-2"] = NIGHT0_COMPILED["R-1"] + [
    rule("R-ATO-03", 20, {"all": [L("f.failed_logins_45m", "gte", 2), L("f.mins_since_sim_swap", "lte", 60)]},
         "HOLD", "ACCOUNT_TAKEOVER")]


async def test_night0():
    data = json.loads((ROOT / "problem_set" / "Night_Watch_Night_0.json").read_text())

    def compile_stub(rj):
        return {"version": rj["version"], "default": rj["default"], "rules": NIGHT0_COMPILED[rj["version"]]}

    mgr = SessionManager(lambda: NightState(features.compute_facts, evaluator.evaluate, compile_stub))
    dl = data["deliveries"]
    out = {}
    # Deliver exactly as the grader does: seq wave, then the out-of-order wave
    # (all of its events in flight together, staggered), then the rest.
    for d in [x for x in dl if x["wave"] == "seq" and x["event"]["seq"] < 3]:
        out[d["event"]["seq"]] = (d, await send(mgr, d["event"]))

    async def staggered(d, k):
        await asyncio.sleep(0.05 * k)
        return d, await send(mgr, d["event"])

    ooo = [x for x in dl if x["wave"] == "ooo"]
    for d, r in await asyncio.gather(*(staggered(d, k) for k, d in enumerate(ooo))):
        out[d["event"]["seq"]] = (d, r)
    for d in [x for x in dl if x["wave"] == "seq" and x["event"]["seq"] > 4]:
        out[d["event"]["seq"]] = (d, await send(mgr, d["event"]))

    for seq in sorted(out):
        d, (status, body) = out[seq]
        check(f"night0 seq {seq} status", status, d["status"])
        check(f"night0 seq {seq} body", strip(body), strip(d["body"]))


# ===================================================================== 2. targeted
def test_non_money_and_wrong_types_missing():
    """Every built-in is missing on an event it does not apply to."""
    c = cust("C-1")
    n = ctx_night(balances={"A-1": 5000}, fraud={"X-1"})
    for ev in (login("S", 2, T(10, 23, 0), c), ben_add("S", 2, T(10, 23, 0), c, "X-1"),
               salary("S", 2, T(10, 23, 0), c, "A-1", 100), remit("S", 2, T(10, 23, 0), c, "A-1", 100),
               verdict("S", 2, T(10, 23, 0), 1, "FRAUD"), env("S", 2, "SIM_SWAP", T(10, 23, 0), customer=c)):
        for b in BUILTINS:
            check(f"{ev['type']}: {b} missing", compute_facts(n, ev).get(b) is MISSING, True)
    # money-out but not a transfer: the four counterparty.* facts are missing
    for ev in (mfs("S", 2, T(10, 23, 0), c, "A-1", 10), card("S", 2, T(10, 23, 0), c, "A-1", 10),
               bill("S", 2, T(10, 23, 0), c, "A-1", 10)):
        for b in BUILTINS[4:]:
            check(f"{ev['type']}: {b} missing", compute_facts(n, ev).get(b) is MISSING, True)
    # geo is only carried by TRANSFER and MFS_CASHOUT among money-out events
    for ev in (card("S", 2, T(10, 23, 0), c, "A-1", 10), bill("S", 2, T(10, 23, 0), c, "A-1", 10)):
        check(f"{ev['type']}: txn.geo_is_home missing",
              compute_facts(n, ev).get("txn.geo_is_home") is MISSING, True)
    # an undefined built-in-looking name reads as missing
    check("undefined builtin name missing",
          compute_facts(n, transfer("S", 2, T(10, 23, 0), c, "A-1", 10, "X-1")).get("account.risk") is MISSING, True)


async def test_account_balance():
    sid = "S-BAL"
    c1, c2 = cust("C-1"), cust("C-2")
    m = make_manager(TRIGGERS + [READ_ALL])
    await send(m, start(sid, [("A-1", "C-1", 100000), ("A-2", "C-2", 5000)], rules=TRIGGERS + [READ_ALL]))

    async def go(ev):
        return (await send(m, ev))[1]

    def bal(b):
        return b["facts"].get("account.balance")

    b = await go(transfer(sid, 2, T(10, 22, 1), c1, "A-1", 10000, "X-1"))
    check("balance: opening balance on first debit", (bal(b), b["balance_after"]), (100000, 90000))
    b = await go(transfer(sid, 3, T(10, 22, 2), c1, "A-1", 777, "X-H"))
    check("balance: before a HOLD", (b["decision"], bal(b), b["balance_after"]), ("HOLD", 90000, 89223))
    b = await go(transfer(sid, 4, T(10, 22, 3), c1, "A-1", 1000, "X-1"))
    check("balance: a reserved HOLD lowers it", (bal(b), b["balance_after"]), (89223, 88223))
    b = await go(salary(sid, 5, T(10, 22, 4), c1, "A-1", 50000))
    check("balance: salary credit response", (b["decision"], b["balance_after"]), ("APPROVE", 138223))
    b = await go(transfer(sid, 6, T(10, 22, 5), c1, "A-1", 1000, "X-1"))
    check("balance: credits raise it", bal(b), 138223)
    await go(verdict(sid, 7, T(10, 22, 6), 3, "FRAUD"))
    b = await go(transfer(sid, 8, T(10, 22, 7), c1, "A-1", 1, "X-1"))
    check("balance: FRAUD verdict releases the reserve", bal(b), 138000)
    b = await go(transfer(sid, 9, T(10, 22, 8), c1, "A-1", 999, "X-1"))
    check("balance: plain DECLINE moves nothing", (b["decision"], bal(b), b["balance_after"]),
          ("DECLINE", 137999, 137999))
    b = await go(transfer(sid, 10, T(10, 22, 9), c1, "A-1", 1, "X-1"))
    check("balance: unchanged after the DECLINE", bal(b), 137999)
    b = await go(transfer(sid, 11, T(10, 22, 10), c1, "A-1", 2000, "A-2", rail="INTERNAL"))
    check("balance: INTERNAL sender", (bal(b), b["balance_after"]), (137998, 135998))
    b = await go(transfer(sid, 12, T(10, 22, 11), c2, "A-2", 100, "X-1"))
    check("balance: INTERNAL receiver was credited", (bal(b), b["balance_after"]), (7000, 6900))
    b = await go(mfs(sid, 13, T(10, 22, 12), c2, "A-2", 100))
    check("balance: MFS cash-out reads it too", bal(b), 6900)
    b = await go(card(sid, 14, T(10, 22, 13), c2, "A-2", 50))
    check("balance: card payment reads it too", bal(b), 6800)
    b = await go(bill(sid, 15, T(10, 22, 14), c2, "A-2", 50))
    check("balance: bill payment reads it too", bal(b), 6750)
    b = await go(transfer(sid, 16, T(10, 22, 15), c1, "A-1", 888, "X-1"))
    check("balance: DECLINE + freeze", (b["decision"], b["actions"], bal(b)),
          ("DECLINE", [{"type": "FREEZE", "account_id": "A-1"}], 135998))
    b = await go(transfer(sid, 17, T(10, 22, 16), c1, "A-1", 5, "X-1"))
    check("balance: frozen account never reaches the rules",
          (b["reason_codes"], b["facts"], b["balance_after"]), (["ACCOUNT_FROZEN"], {}, 135998))
    b = await go(transfer(sid, 18, T(10, 22, 17), c2, "A-2", 10 ** 9, "X-1"))
    check("balance: insufficient funds never reaches the rules",
          (b["reason_codes"], b["facts"], b["balance_after"]), (["INSUFFICIENT_FUNDS"], {}, 6700))
    b = await go(login(sid, 19, T(10, 22, 18), c1))
    check("balance: non-money event is a plain ACK", b, ACK)


async def test_hold_capacity_balance():
    """A HOLD turned into APPROVE by capacity debits; the next event sees it."""
    sid = "S-CAP"
    c1 = cust("C-1")
    m = make_manager(TRIGGERS + [READ_ALL])
    await send(m, start(sid, [("A-1", "C-1", 10000)], cap=1, rules=TRIGGERS + [READ_ALL]))
    _, b = await send(m, transfer(sid, 2, T(10, 22, 10), c1, "A-1", 777, "X-1"))
    check("cap: first HOLD is final", (b["decision"], b["balance_after"]), ("HOLD", 9223))
    _, b = await send(m, transfer(sid, 3, T(10, 22, 20), c1, "A-1", 777, "X-1"))
    check("cap: second HOLD in the hour -> APPROVE",
          (b["decision"], b["reason_codes"], b["matched_rules"], b["facts"]["account.balance"], b["balance_after"]),
          ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-HOLD"], 9223, 8446))
    _, b = await send(m, transfer(sid, 4, T(10, 23, 0), c1, "A-1", 777, "X-1"))
    check("cap: next Dhaka hour has fresh capacity", (b["decision"], b["facts"]["account.balance"]), ("HOLD", 8446))


def test_txn_hour():
    c = cust("C-1")
    n = ctx_night(balances={"A-1": 10 ** 6})
    for t, h in ((T(11, 0, 0, 0), 0), (T(11, 0, 59, 59), 0), (T(11, 9, 5), 9), (T(10, 12, 0), 12),
                 (T(10, 23, 59, 59), 23)):
        v = compute_facts(n, transfer("S", 2, t, c, "A-1", 10, "X-1")).get("txn.hour")
        check(f"txn.hour {t}", v, h)
    for mk in (mfs, card, bill):
        check(f"txn.hour on {mk.__name__}", compute_facts(n, mk("S", 2, T(11, 1, 30), c, "A-1", 10)).get("txn.hour"), 1)


def test_geo_is_home():
    c = cust("C-1", home="Rajshahi")
    n = ctx_night(balances={"A-1": 10 ** 6})
    cases = [("Rajshahi", True), ("Dhaka", False), ("rajshahi", False), ("RAJSHAHI", False),
             ("Rajshahi ", False), (" Rajshahi", False), ("", False)]
    for geo, want in cases:
        check(f"geo_is_home transfer {geo!r}",
              compute_facts(n, transfer("S", 2, T(10, 23, 0), c, "A-1", 10, "X-1", geo=geo)).get("txn.geo_is_home"), want)
        check(f"geo_is_home mfs {geo!r}",
              compute_facts(n, mfs("S", 2, T(10, 23, 0), c, "A-1", 10, geo=geo)).get("txn.geo_is_home"), want)
    bangla = cust("C-2", home="রাজশাহী")
    check("geo_is_home Bangla exact",
          compute_facts(n, transfer("S", 2, T(10, 23, 0), bangla, "A-1", 10, "X-1", geo="রাজশাহী")).get("txn.geo_is_home"), True)


def test_amount_pct():
    n = ctx_night(balances={"A-1": 10 ** 15})
    cases = [(30000, 45001, 150), (30000, 45000, 150), (30000, 44999, 149), (30000, 30000, 100),
             (30000, 29999, 99), (30000, 1, 0), (0, 7, 700), (1, 7, 700), (3, 10, 333),
             (3, 10 ** 12, 33333333333333), (12345, 12345, 100), (7, 1, 14)]
    for avg, amount, want in cases:
        c = cust("C-1", avg=avg)
        for mk in (transfer, mfs, card, bill):
            args = ("S", 2, T(10, 23, 0), c, "A-1", amount) + (("X-1",) if mk is transfer else ())
            got = compute_facts(n, mk(*args)).get("txn.amount_pct_of_monthly_avg")
            check(f"pct avg={avg} amount={amount} {mk.__name__}", got, want)


def test_is_new_and_first_seen_days():
    c = cust("C-1")
    n = ctx_night(balances={"A-1": 10 ** 6})

    def f(t, fs):
        ctx = compute_facts(n, transfer("S", 2, t, c, "A-1", 10, "X-1", first_seen=fs))
        return ctx.get("counterparty.is_new"), ctx.get("counterparty.first_seen_days")

    got = f(T(10, 23, 0), None)
    check("never paid: is_new true, first_seen_days missing", (got[0], got[1] is MISSING), (True, True))
    check("same day: 0", f(T(10, 23, 0), "2026-12-10"), (False, 0))
    check("10 days", f(T(10, 23, 0), "2026-11-30"), (False, 10))
    check("one year", f(T(10, 23, 0), "2025-12-10"), (False, 365))
    check("across a leap day", f(T(10, 23, 0), "2024-02-28"), (False, (date(2026, 12, 10) - date(2024, 2, 28)).days))
    check("Dhaka calendar: 00:30 next day is 1 day", f(T(11, 0, 30), "2026-12-10"), (False, 1))
    check("Dhaka calendar: 23:59:59 same day is 0", f(T(10, 23, 59, 59), "2026-12-10"), (False, 0))
    check("year boundary", f("2027-01-01T00:00:01+06:00", "2026-12-31"), (False, 1))


async def test_confirmed_fraud():
    sid = "S-FR"
    c1, c2 = cust("C-1"), cust("C-2")
    m = make_manager(TRIGGERS + [READ_ALL])
    await send(m, start(sid, [("A-1", "C-1", 10 ** 6), ("A-2", "C-2", 10 ** 6)], rules=TRIGGERS + [READ_ALL]))

    async def cf(ev):
        _, b = await send(m, ev)
        return b["facts"].get("counterparty.confirmed_fraud")

    check("fraud: unknown payee false", await cf(transfer(sid, 2, T(10, 22, 1), c1, "A-1", 999, "X-9")), False)
    check("fraud: still false", await cf(transfer(sid, 3, T(10, 22, 2), c2, "A-2", 10, "X-9")), False)
    await send(m, verdict(sid, 4, T(10, 22, 3), 2, "LEGIT"))
    check("fraud: LEGIT verdict does not mark", await cf(transfer(sid, 5, T(10, 22, 4), c1, "A-1", 10, "X-9")), False)
    await send(m, verdict(sid, 6, T(10, 22, 5), 2, "FRAUD"))   # seq 2 was DECLINEd, not held
    check("fraud: FRAUD on a declined transfer marks the payee, for every sender",
          await cf(transfer(sid, 7, T(10, 22, 6), c2, "A-2", 10, "X-9")), True)
    check("fraud: other payee unaffected", await cf(transfer(sid, 8, T(10, 22, 7), c1, "A-1", 10, "X-8")), False)
    await send(m, mfs(sid, 9, T(10, 22, 8), c1, "A-1", 10))
    await send(m, verdict(sid, 10, T(10, 22, 9), 9, "FRAUD"))   # FRAUD on a non-transfer
    check("fraud: FRAUD on a non-transfer marks nothing",
          await cf(transfer(sid, 11, T(10, 22, 10), c1, "A-1", 10, "X-8")), False)
    await send(m, verdict(sid, 12, T(10, 22, 11), 13, "FRAUD"))  # refers to a seq still in the future
    check("fraud: verdict on a future seq does nothing",
          await cf(transfer(sid, 13, T(10, 22, 12), c1, "A-1", 10, "X-7")), False)
    check("fraud: ... and still nothing after that transfer is processed",
          await cf(transfer(sid, 14, T(10, 22, 13), c2, "A-2", 10, "X-7")), False)
    await send(m, verdict(sid, 15, T(10, 22, 14), 13, "FRAUD"))
    await send(m, verdict(sid, 16, T(10, 22, 15), 13, "FRAUD"))  # repeated verdict
    check("fraud: a later FRAUD verdict marks it", await cf(transfer(sid, 17, T(10, 22, 16), c1, "A-1", 10, "X-7")), True)
    await send(m, verdict(sid, 18, T(10, 22, 17), 17, "LEGIT"))
    check("fraud: a LEGIT verdict never unmarks", await cf(transfer(sid, 19, T(10, 22, 18), c1, "A-1", 10, "X-7")), True)


async def test_mins_since_beneficiary_add():
    sid = "S-BEN"
    c1, c2 = cust("C-1"), cust("C-2")
    m = make_manager([READ_ALL])
    await send(m, start(sid, [("A-1", "C-1", 10 ** 6), ("A-2", "C-2", 10 ** 6)], rules=[READ_ALL]))
    key = "counterparty.mins_since_beneficiary_add"

    async def ms(ev):
        _, b = await send(m, ev)
        return b["facts"].get(key)

    check("ben: never added -> null", await ms(transfer(sid, 2, T(10, 22, 50), c1, "A-1", 10, "X-1")), None)
    await send(m, ben_add(sid, 3, T(10, 23, 0), c1, "X-1"))
    check("ben: floor 8m20s -> 8", await ms(transfer(sid, 4, T(10, 23, 8, 20), c1, "A-1", 10, "X-1")), 8)
    check("ben: other payee -> null", await ms(transfer(sid, 5, T(10, 23, 9), c1, "A-1", 10, "X-2")), None)
    check("ben: other customer -> null", await ms(transfer(sid, 6, T(10, 23, 10), c2, "A-2", 10, "X-1")), None)
    check("ben: 59m59s -> 59 (floor)", await ms(transfer(sid, 7, T(10, 23, 59, 59), c1, "A-1", 10, "X-1")), 59)
    await send(m, ben_add(sid, 8, T(11, 0, 20), c1, "X-1"))     # re-added after midnight
    check("ben: latest add wins, 59s -> 0", await ms(transfer(sid, 9, T(11, 0, 20, 59), c1, "A-1", 10, "X-1")), 0)
    check("ben: across an hour", await ms(transfer(sid, 10, T(11, 1, 21), c1, "A-1", 10, "X-1")), 61)
    await send(m, ben_add(sid, 11, T(11, 1, 30), c1, "A-2"))
    check("ben: INTERNAL payee", await ms(transfer(sid, 12, T(11, 1, 35), c1, "A-1", 10, "A-2", rail="INTERNAL")), 5)
    _, b = await send(m, mfs(sid, 13, T(11, 1, 36), c1, "A-1", 10))
    check("ben: not a transfer -> null", b["facts"].get(key), None)


async def test_facts_reporting():
    """`facts` holds exactly the built-ins read by enabled rules, missing as null."""
    sid = "S-FACTS"
    c1 = cust("C-1", home="Dhaka")
    rules = [rule("R-STOP", 1, L("event.amount", "gte", 1), "APPROVE", "NONE", stop=True),
             rule("R-LATE", 2, {"all": [L("txn.hour", "gte", 0), L("counterparty.first_seen_days", "gte", 0),
                                        L("event.geo", "eq", "Dhaka")]}, "HOLD", "MULE_ACTIVITY")]
    m = make_manager(rules)
    await send(m, start(sid, [("A-1", "C-1", 10 ** 6)], rules=rules))
    _, b = await send(m, transfer(sid, 2, T(10, 23, 15), c1, "A-1", 10, "X-1"))
    check("facts: only built-ins/features read, event.* never echoed; reported even after a stop rule",
          b["facts"], {"txn.hour": 23, "counterparty.first_seen_days": None})
    check("facts: stop rule decides", (b["decision"], b["matched_rules"]), ("APPROVE", ["R-STOP"]))
    _, b = await send(m, mfs(sid, 3, T(10, 23, 16), c1, "A-1", 10))
    check("facts: inapplicable built-in on MFS -> null", b["facts"], {"txn.hour": 23, "counterparty.first_seen_days": None})

    sid = "S-ALL"
    m = make_manager([READ_ALL])
    await send(m, start(sid, [("A-1", "C-1", 50000)], rules=[READ_ALL]))
    await send(m, ben_add(sid, 2, T(10, 23, 0), c1, "X-1"))
    _, b = await send(m, transfer(sid, 3, T(10, 23, 30, 30), c1, "A-1", 45001, "X-1", first_seen="2026-12-01", geo="Dhaka"))
    check("facts: all eight, exact JSON types", b["facts"], {
        "account.balance": 50000, "txn.hour": 23, "txn.geo_is_home": True,
        "txn.amount_pct_of_monthly_avg": 150, "counterparty.is_new": False,
        "counterparty.first_seen_days": 9, "counterparty.confirmed_fraud": False,
        "counterparty.mins_since_beneficiary_add": 30})
    _, b = await send(m, card(sid, 4, T(10, 23, 31), c1, "A-1", 10))
    check("facts: card payment", b["facts"], {
        "account.balance": 4999, "txn.hour": 23, "txn.geo_is_home": None,
        "txn.amount_pct_of_monthly_avg": 0, "counterparty.is_new": None,
        "counterparty.first_seen_days": None, "counterparty.confirmed_fraud": None,
        "counterparty.mins_since_beneficiary_add": None})


# ===================================================================== 3. randomised
RANDOM_RULES = [
    rule("R1", 1, L("counterparty.confirmed_fraud", "eq", True), "DECLINE", "MULE_ACTIVITY", freeze=True, stop=True),
    rule("R2", 2, L("counterparty.mins_since_beneficiary_add", "lte", 5), "DECLINE", "SOCIAL_ENGINEERING_SCAM"),
    rule("R3", 3, L("txn.amount_pct_of_monthly_avg", "gte", 150), "HOLD", "ACCOUNT_TAKEOVER"),
    rule("R4", 4, {"all": [L("txn.geo_is_home", "eq", False), L("counterparty.is_new", "eq", True)]},
         "HOLD", "SOCIAL_ENGINEERING_SCAM"),
    rule("R5", 5, {"any": [L("counterparty.first_seen_days", "gte", 365), L("txn.hour", "lt", 1)]},
         "HOLD", "DORMANT_REACTIVATION"),
    rule("R6", 6, L("account.balance", "lt", 20000), "APPROVE", "NONE"),
    rule("R7", 7, {"not": L("txn.geo_is_home", "eq", True)}, "APPROVE", "NONE"),
]
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def gen_night(rng: random.Random, sid: str):
    homes = ["Rajshahi", "Dhaka", "Sylhet"]
    custs = [cust(f"C-{i}", home=homes[i], avg=rng.choice([0, 3, 12345, 30000, 80000])) for i in range(3)]
    accts = [(f"A-{i}", f"C-{i}", rng.choice([3000, 20000, 60000, 150000, 10 ** 6])) for i in range(3)]
    cap = rng.choice([1, 2, 3])
    events = [start(sid, accts, cap=cap, rules=RANDOM_RULES)]
    t = datetime(2026, 12, 10, 22, 30, 0)
    payees = ["X-1", "X-2", "X-3", "X-4"]
    geos = ["Rajshahi", "Dhaka", "Sylhet", "rajshahi", "Dhaka ", "Khulna"]
    for seq in range(2, rng.randint(20, 70)):
        t += timedelta(seconds=rng.choice([1, 30, 59, 60, 61, 120, 299, 300, 301, 600, 1800, 2400]))
        ts = ts_at(t)
        i = rng.randrange(3)
        c, acct = custs[i], f"A-{i}"
        amount = rng.choice([1, 50, 100, 777, 1000, 4999, 15000, 45001, 60000, 300000])
        kind = rng.choices(["TR", "MFS", "CARD", "BILL", "SAL", "REM", "BEN", "LOGIN", "VER"],
                           weights=[30, 8, 6, 4, 4, 3, 10, 5, 12])[0]
        if kind == "TR":
            internal = rng.random() < 0.2
            cp = f"A-{rng.choice([j for j in range(3) if j != i])}" if internal else rng.choice(payees)
            fs = None if rng.random() < 0.4 else (t.date() - timedelta(days=rng.choice([0, 1, 30, 364, 365, 366, 800]))).isoformat()
            ev = transfer(sid, seq, ts, c, acct, amount, cp, first_seen=fs,
                          rail="INTERNAL" if internal else rng.choice(["NPSB", "BEFTN", "RTGS"]), geo=rng.choice(geos))
        elif kind == "MFS":
            ev = mfs(sid, seq, ts, c, acct, amount, geo=rng.choice(geos))
        elif kind == "CARD":
            ev = card(sid, seq, ts, c, acct, amount)
        elif kind == "BILL":
            ev = bill(sid, seq, ts, c, acct, amount)
        elif kind == "SAL":
            ev = salary(sid, seq, ts, c, acct, amount)
        elif kind == "REM":
            ev = remit(sid, seq, ts, c, acct, amount)
        elif kind == "BEN":
            ev = ben_add(sid, seq, ts, c, rng.choice(payees + ["A-0", "A-1", "A-2"]))
        elif kind == "LOGIN":
            ev = login(sid, seq, ts, c, success=rng.random() < 0.5)
        else:
            ev = verdict(sid, seq, ts, rng.randint(1, seq + 3), rng.choice(["FRAUD", "LEGIT"]))
        events.append(ev)
    events.append(env(sid, len(events) + 1, "SESSION_END", ts_at(t + timedelta(seconds=1))))
    return events, cap


class Oracle:
    """Independent reference model of one night, written from the spec."""

    def __init__(self, start_ev: dict, cap: int):
        self.bal = {a["account_id"]: a["balance"] for a in start_ev["config"]["accounts"]}
        self.cap = cap
        self.cap_used: dict = {}
        self.frozen: set = set()
        self.fraud: set = set()
        self.holds: dict = {}          # seq -> [account, amount, event, open]
        self.ben: list = []            # (customer id, payee, datetime)
        self.by_seq: dict = {}

    @staticmethod
    def _dt(ts: str) -> datetime:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S+06:00")

    def facts(self, ev: dict) -> dict:
        et, cu = ev["type"], ev["customer"]
        f = {"account.balance": self.bal[ev["account_id"]], "txn.hour": self._dt(ev["ts"]).hour,
             "txn.geo_is_home": (ev["geo"] == cu["home_geo"]) if et in ("TRANSFER", "MFS_CASHOUT") else None,
             "txn.amount_pct_of_monthly_avg": ev["amount"] * 100 // max(1, cu["avg_monthly_out"]),
             "counterparty.is_new": None, "counterparty.first_seen_days": None,
             "counterparty.confirmed_fraud": None, "counterparty.mins_since_beneficiary_add": None}
        if et == "TRANSFER":
            cp, fs = ev["counterparty"]["account_id"], ev["counterparty"]["first_seen"]
            f["counterparty.is_new"] = fs is None
            if fs is not None:
                f["counterparty.first_seen_days"] = (self._dt(ev["ts"]).date() - date.fromisoformat(fs)).days
            f["counterparty.confirmed_fraud"] = cp in self.fraud
            adds = [d for c, p, d in self.ben if c == cu["id"] and p == cp]
            if adds:
                f["counterparty.mins_since_beneficiary_add"] = int((self._dt(ev["ts"]) - adds[-1]).total_seconds() // 60)
        return f

    @staticmethod
    def _leaf(v, op, val) -> bool:
        if op == "is_missing":
            return v is None
        if v is None:
            return False
        same = type(v) is type(val)   # bool, int and str never equal each other
        if op == "eq":
            return same and v == val
        if op in ("lt", "lte", "gte", "gt"):
            if type(v) is not int or type(val) is not int:
                return False
            return {"lt": v < val, "lte": v <= val, "gte": v >= val, "gt": v > val}[op]
        raise ValueError(op)

    def _cond(self, c, f) -> bool:
        if "all" in c:
            return all(self._cond(x, f) for x in c["all"])
        if "any" in c:
            return any(self._cond(x, f) for x in c["any"])
        if "not" in c:
            return not self._cond(c["not"], f)
        return self._leaf(f[c["fact"]], c["op"], c["value"])

    def _credit_internal(self, ev):
        if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
            self.bal[ev["counterparty"]["account_id"]] += ev["amount"]

    def expect(self, ev: dict) -> dict:
        et = ev["type"]
        self.by_seq[ev["seq"]] = ev
        if et in MONEY_IN:
            self.bal[ev["account_id"]] += ev["amount"]
            return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                    "balance_after": self.bal[ev["account_id"]], "facts": {}}
        if et == "BENEFICIARY_ADD":
            self.ben.append((ev["customer"]["id"], ev["beneficiary"]["account_id"], self._dt(ev["ts"])))
        if et == "ANALYST_VERDICT":
            ref = self.by_seq.get(ev["ref_seq"]) if ev["ref_seq"] < ev["seq"] else None
            if ref is not None and ref["type"] == "TRANSFER" and ev["verdict"] == "FRAUD":
                self.fraud.add(ref["counterparty"]["account_id"])
            h = self.holds.get(ev["ref_seq"])
            if h is not None and h[3]:
                h[3] = False
                if ev["verdict"] == "FRAUD":
                    self.bal[h[0]] += h[1]
                else:
                    self._credit_internal(h[2])
        if et not in MONEY_OUT:
            return dict(ACK)

        acct, amt = ev["account_id"], ev["amount"]
        if acct in self.frozen or self.bal[acct] < amt:
            code = "ACCOUNT_FROZEN" if acct in self.frozen else "INSUFFICIENT_FUNDS"
            return {"decision": "DECLINE", "reason_codes": [code], "matched_rules": [], "actions": [],
                    "balance_after": self.bal[acct], "facts": {}}
        f = self.facts(ev)
        matched = []
        for r in RANDOM_RULES:
            if self._cond(r["when"], f):
                matched.append(r)
                if r["stop"]:
                    break
        if matched:
            decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
            reasons = []
            for r in matched:
                if r["then"]["decision"] == decision and r["then"]["reason"] != "NONE" and r["then"]["reason"] not in reasons:
                    reasons.append(r["then"]["reason"])
            reasons = reasons or ["NONE"]
        else:
            decision, reasons = "APPROVE", ["NONE"]
        freeze = decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"]["freeze"] for r in matched)
        actions = []
        if decision == "HOLD":
            key = ev["ts"][:13]
            if self.cap_used.get(key, 0) < self.cap:
                self.cap_used[key] = self.cap_used.get(key, 0) + 1
                self.bal[acct] -= amt
                self.holds[ev["seq"]] = [acct, amt, ev, True]
            else:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                self.bal[acct] -= amt
                self._credit_internal(ev)
        elif decision == "APPROVE":
            self.bal[acct] -= amt
            self._credit_internal(ev)
        elif freeze:
            self.frozen.add(acct)
            actions = [{"type": "FREEZE", "account_id": acct}]
        return {"decision": decision, "reason_codes": reasons,
                "matched_rules": [r["id"] for r in matched], "actions": actions,
                "balance_after": self.bal[acct], "facts": f}


async def run_random_night(rng: random.Random, sid: str, concurrent: bool) -> tuple[int, int]:
    events, cap = gen_night(rng, sid)
    m = make_manager(RANDOM_RULES)
    oracle = Oracle(events[0], cap)
    s, b = await send(m, events[0])
    check(f"{sid} SESSION_START", (s, b), (200, ACK))
    rest = events[1:]
    if concurrent:
        # All in flight at once, in random order, inside the gap timeout: the
        # sequencer must restore seq order before facts are computed.
        order = rest[:]
        rng.shuffle(order)

        async def deliver(ev, k):
            await asyncio.sleep(0.002 * k)
            return ev["seq"], await send(m, ev)

        got = dict(await asyncio.gather(*(deliver(ev, k) for k, ev in enumerate(order))))
    else:
        got = {ev["seq"]: await send(m, ev) for ev in rest}
    bad = 0
    for ev in rest:
        exp = oracle.expect(ev)
        status, body = got[ev["seq"]]
        before = len(FAILS)
        check(f"{sid} seq {ev['seq']} {ev['type']} status", status, 200)
        check(f"{sid} seq {ev['seq']} {ev['type']} body", strip(body), exp)
        bad += len(FAILS) > before
    return len(rest), bad


async def test_random(nights: int):
    rng = random.Random(20261210)
    total = 0
    for k in range(nights):
        n, bad = await run_random_night(rng, f"S-R{k}", concurrent=(k % 4 == 3))
        total += n
        if bad:
            print(f"  random night S-R{k}: {bad} mismatching event(s) -- first failures below")
            break
    return total


# ===================================================================== main
async def main():
    nights = 400
    if "--nights" in sys.argv:
        nights = int(sys.argv[sys.argv.index("--nights") + 1])
    sections = [("given: Night 0 end to end", test_night0()),
                ("built-ins missing where they do not apply", test_non_money_and_wrong_types_missing),
                ("account.balance through the ledger", test_account_balance()),
                ("account.balance with hold capacity", test_hold_capacity_balance()),
                ("txn.hour", test_txn_hour),
                ("txn.geo_is_home", test_geo_is_home),
                ("txn.amount_pct_of_monthly_avg", test_amount_pct),
                ("counterparty.is_new / first_seen_days", test_is_new_and_first_seen_days),
                ("counterparty.confirmed_fraud", test_confirmed_fraud()),
                ("counterparty.mins_since_beneficiary_add", test_mins_since_beneficiary_add()),
                ("facts reporting", test_facts_reporting())]
    for name, t in sections:
        before = len(FAILS)
        if asyncio.iscoroutine(t):
            await t
        else:
            t()
        print(f"{'PASS' if len(FAILS) == before else 'FAIL'}  {name}")
    before = len(FAILS)
    events = await test_random(nights)
    print(f"{'PASS' if len(FAILS) == before else 'FAIL'}  randomised: {nights} nights, {events} events vs reference model")
    if FAILS:
        print()
        for f in FAILS[:25]:
            print("FAIL " + f)
        print(f"\n{len(FAILS)} failure(s), {PASSED} checks passed")
        raise SystemExit(1)
    print(f"\nall built-in tests passed ({PASSED} checks)")


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    asyncio.run(main())
