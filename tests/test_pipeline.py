"""Sequencer + engine scenario tests (Checklist §3, §4, §9).

    python -m tests.test_pipeline          # offline, no LLM calls
    python -m tests.test_pipeline --llm    # also replays Night 0 with the real compiler
"""

import asyncio
import json
import sys
import time
from pathlib import Path

from app import evaluator, features
from app.engine import EvalResult, NightState
from app.sequencer import SessionManager

ROOT = Path(__file__).resolve().parent.parent
RESULTS: list[bool] = []


def rep(name, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


CUST = {"id": "C-1", "home_geo": "Dhaka", "avg_monthly_out": 1000}


def ev(seq, etype, sid="S", **kw):
    t = f"2026-12-10T22:{seq % 60:02d}:00+06:00"
    return {"session_id": sid, "seq": seq, "type": etype, "ts": t, "received_at": t, **kw}


def cfg(bal=100000, cap=1, gap=1500):
    return {"night_start": "", "night_end": "", "hold_capacity_per_hour": cap, "gap_timeout_ms": gap,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": bal},
                         {"account_id": "A-2", "customer_id": "C-2", "balance": 0}],
            "rules": {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}}


def tr(seq, amt=1000, sid="S", rail="NPSB", cp="X-1"):
    return ev(seq, "TRANSFER", sid, customer=CUST, account_id="A-1", amount=amt, rail=rail, device_id="D", geo="G",
              counterparty={"account_id": cp, "bank": "b", "name": "n", "first_seen": None})


def sim(seq, sid="S"):
    return ev(seq, "SIM_SWAP", sid, customer=CUST)


async def compile_empty(r):
    return {"default": r["default"], "rules": []}


def approve(ctx, rs):
    return EvalResult("APPROVE", ["NONE"], [])


def hold(ctx, rs):
    return EvalResult("HOLD", ["MULE_ACTIVITY"], ["R1"])


def mgr(evalf=approve, compf=compile_empty):
    return SessionManager(lambda: NightState(features.compute_facts, evalf, compf))


async def hold_capacity():
    m = mgr(hold)
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    await m.handle(tr(2))
    _, b = await m.handle(tr(3))
    rep("hold over capacity -> APPROVE [HOLD_CAPACITY_EXCEEDED], matched kept",
        (b["decision"], b["reason_codes"], b["matched_rules"]) == ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R1"]))


async def compile_failure():
    from app.compiler import CompilationFailed

    async def fail(r):
        raise CompilationFailed("x")

    m = mgr(compf=fail)
    s, b = await m.handle(ev(1, "SESSION_START", config=cfg()))
    _, b2 = await m.handle(tr(2))
    rep("CompilationFailed -> 422, night continues with default",
        s == 422 and b == {"error": "COMPILATION_FAILED"} and b2["decision"] == "APPROVE")


async def missing_envelope():
    s, b = await mgr().handle({"seq": 1, "type": "LOGIN"})
    rep("missing session_id -> 400 MISSING_FIELD", (s, b) == (400, {"error": "MISSING_FIELD"}))


async def gap_timer_reset():
    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    await m.handle(sim(2))
    a = asyncio.create_task(m.handle(sim(4)))
    await asyncio.sleep(0.1)
    await m.handle(sim(3))
    await a
    await asyncio.sleep(1.0)
    t = time.monotonic()
    await m.handle(sim(6))
    dt = time.monotonic() - t
    rep("a new gap waits the full gap timeout", 1.4 <= dt <= 1.7, f"{dt:.2f}s")


async def cancelled_request():
    async def slow(r):
        await asyncio.sleep(1.0)
        return {"default": r["default"], "rules": []}

    m = mgr(compf=slow)
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    task = asyncio.create_task(m.handle(ev(2, "RULES_UPDATE", rules=cfg()["rules"])))
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.sleep(1.0)
    dup = await m.handle(ev(2, "RULES_UPDATE", rules=cfg()["rules"]))
    s = m.sessions["S"]
    rep("cancelled request: processing completes, duplicate gets the stored answer",
        s.next_seq == 3 and 2 in s.processed and dup[0] == 200)


async def invalid_start():
    m = SessionManager(lambda: NightState(features.compute_facts, approve, compile_empty),
                       validate=lambda e, n: "MISSING_FIELD" if "config" not in e else None)
    s, _ = await m.handle(ev(1, "SESSION_START"))
    _, b2 = await m.handle(sim(2))
    rep("invalid SESSION_START creates no session", s == 400 and b2 == {"error": "UNKNOWN_SESSION"})


async def rush():
    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg(bal=10000)))
    res = await asyncio.gather(*(m.handle(tr(s, amt=1000)) for s in range(2, 32)))
    appr = sum(b["decision"] == "APPROVE" for _, b in res)
    dec = sum(b.get("reason_codes") == ["INSUFFICIENT_FUNDS"] for _, b in res)
    bal = m.sessions["S"].night.accounts["A-1"].available
    rep("30 concurrent debits on one account: no overspend", (appr, dec, bal) == (10, 20, 0),
        f"approved={appr} declined={dec} balance={bal}")


async def drop_and_stale():
    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    t = time.monotonic()
    r5 = asyncio.create_task(m.handle(sim(5)))
    r4 = asyncio.create_task(m.handle(sim(4)))
    await asyncio.sleep(0.05)
    await m.handle(sim(2))
    await r4
    await r5
    dt = time.monotonic() - t
    late = await m.handle(sim(3))
    rep("dropped seq given up after the gap; late copy -> 409 STALE_SEQ",
        1.4 <= dt <= 1.8 and late == (409, {"error": "STALE_SEQ"}), f"{dt:.2f}s")


async def duplicates():
    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    a = await m.handle(tr(2))
    rep("duplicate of a processed seq -> same answer", await m.handle(tr(2)) == a)
    rep("processed seq, different payload -> 409 PAYLOAD_MISMATCH",
        await m.handle(tr(2, amt=999)) == (409, {"error": "PAYLOAD_MISMATCH"}))
    w1 = asyncio.create_task(m.handle(tr(4)))
    w2 = asyncio.create_task(m.handle(tr(4)))
    await asyncio.sleep(0.05)
    await m.handle(tr(3))
    r1, r2 = await w1, await w2
    rep("duplicate of a still-waiting seq -> same answer", r1 == r2 and r1[0] == 200)
    w3 = asyncio.create_task(m.handle(tr(6)))
    await asyncio.sleep(0.02)
    r4 = await m.handle(tr(6, amt=5))
    await m.handle(tr(5))
    await w3
    rep("still-waiting seq, different payload -> 409 PAYLOAD_MISMATCH", r4 == (409, {"error": "PAYLOAD_MISMATCH"}))


async def isolation():
    m = mgr()
    await m.handle(ev(1, "SESSION_START", "S1", config=cfg(bal=5000)))
    await m.handle(ev(1, "SESSION_START", "S2", config=cfg(bal=5000)))
    a, b = await asyncio.gather(m.handle(tr(2, amt=5000, sid="S1")), m.handle(tr(2, amt=5000, sid="S2")))
    rep("two nights with the same account ids stay separate", a[1]["decision"] == b[1]["decision"] == "APPROVE")


async def verdicts():
    m = mgr(hold)
    await m.handle(ev(1, "SESSION_START", config=cfg(cap=5)))
    _, b = await m.handle(tr(2, amt=3000, rail="INTERNAL", cp="A-2"))
    n = m.sessions["S"].night
    before = n.accounts["A-2"].available
    await m.handle(ev(3, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
    rep("held INTERNAL transfer reserves, LEGIT credits the receiver",
        b["balance_after"] == 97000 and before == 0 and n.accounts["A-2"].available == 3000)
    await m.handle(tr(4, amt=1000))
    await m.handle(ev(5, "ANALYST_VERDICT", ref_seq=4, verdict="FRAUD"))
    rep("FRAUD releases the hold and marks the payee",
        n.accounts["A-1"].available == 97000 and "X-1" in n.confirmed_fraud)


async def engine_error():
    def boom(ctx, rs):
        raise RuntimeError("simulated bug")

    m = mgr(boom)
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    t = time.monotonic()
    s, b = await asyncio.wait_for(m.handle(tr(2)), 3)
    dt = time.monotonic() - t
    nxt = await asyncio.wait_for(m.handle(sim(3)), 3)
    rep("engine error: answered at once with DECLINE, no money moved, night continues",
        s == 200 and b["decision"] == "DECLINE" and b["balance_after"] == 100000 and dt < 0.5 and nxt[0] == 200,
        f"{dt:.2f}s")


def at(e, hh, mm):
    """Set an event's time to 2026-12-10 hh:mm (hh may be 24 -> next day 00)."""
    day, hh = ("2026-12-11", 0) if hh == 24 else ("2026-12-10", hh)
    t = f"{day}T{hh:02d}:{mm:02d}:00+06:00"
    return dict(e, ts=t, received_at=t)


async def freeze_flow():
    def decline_freeze(ctx, rs):
        return EvalResult("DECLINE", ["ACCOUNT_TAKEOVER"], ["R9"], freeze=True)

    m = mgr(decline_freeze)
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    _, b = await m.handle(tr(2))
    rep("DECLINE with freeze -> FREEZE action, no debit",
        b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["balance_after"] == 100000)
    _, b = await m.handle(tr(3))
    rep("frozen account -> DECLINE [ACCOUNT_FROZEN], empty rules/actions/facts",
        (b["decision"], b["reason_codes"], b["matched_rules"], b["actions"], b["facts"])
        == ("DECLINE", ["ACCOUNT_FROZEN"], [], [], {}))
    _, b = await m.handle(ev(4, "SALARY_CREDIT", customer=CUST, account_id="A-1", amount=500, source="X"))
    rep("money in is credited even into a frozen account",
        (b["decision"], b["reason_codes"], b["balance_after"]) == ("APPROVE", ["NONE"], 100500))


async def insufficient_funds():
    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg(bal=500)))
    _, b = await m.handle(tr(2, amt=501))
    rep("amount above available -> DECLINE [INSUFFICIENT_FUNDS], facts {}",
        (b["decision"], b["reason_codes"], b["balance_after"], b["facts"]) == ("DECLINE", ["INSUFFICIENT_FUNDS"], 500, {}))


async def internal_approve():
    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    await m.handle(tr(2, amt=2500, rail="INTERNAL", cp="A-2"))
    n = m.sessions["S"].night
    rep("approved INTERNAL transfer credits the receiver at once",
        (n.accounts["A-1"].available, n.accounts["A-2"].available) == (97500, 2500))


async def hold_capacity_hours():
    m = mgr(hold)
    await m.handle(ev(1, "SESSION_START", config=cfg(cap=1)))
    r = [await m.handle(at(tr(2), 22, 10)), await m.handle(at(tr(3), 22, 59)),
         await m.handle(at(tr(4), 23, 0)), await m.handle(at(tr(5), 23, 59)), await m.handle(at(tr(6), 24, 0))]
    got = [b["decision"] for _, b in r]
    rep("hold capacity per Dhaka hour, resets at the hour and at midnight",
        got == ["HOLD", "APPROVE", "HOLD", "APPROVE", "HOLD"], str(got))
    await m.handle(at(ev(7, "ANALYST_VERDICT", ref_seq=6, verdict="FRAUD"), 24, 1))
    _, b = await m.handle(at(tr(8), 24, 2))
    rep("capacity does not come back after a verdict", b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"])


async def verdict_no_effect():
    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    await m.handle(tr(2, amt=1000))  # APPROVE, not a hold
    n = m.sessions["S"].night
    s1 = await m.handle(ev(3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))      # not a hold
    s2 = await m.handle(ev(4, "ANALYST_VERDICT", ref_seq=99, verdict="LEGIT"))     # future / unknown
    s3 = await m.handle(ev(5, "ANALYST_VERDICT", ref_seq=3, verdict="LEGIT"))      # non-money event
    ack = (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
    rep("verdicts on non-holds move no money, answer ACK, FRAUD still marks payee",
        s1 == s2 == s3 == ack and n.accounts["A-1"].available == 99000 and "X-1" in n.confirmed_fraud)
    m2 = mgr(hold)
    await m2.handle(ev(1, "SESSION_START", config=cfg(cap=5)))
    await m2.handle(tr(2, amt=1000))
    await m2.handle(ev(3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
    await m2.handle(ev(4, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
    rep("repeated verdict changes nothing more", m2.sessions["S"].night.accounts["A-1"].available == 100000)


async def duplicate_during_compile():
    async def slow(r):
        await asyncio.sleep(0.8)
        return {"default": r["default"], "rules": []}

    m = mgr(compf=slow)
    first = asyncio.create_task(m.handle(ev(1, "SESSION_START", config=cfg())))
    await asyncio.sleep(0.3)
    dup = await m.handle(ev(1, "SESSION_START", config=cfg()))
    rep("duplicate arriving during compile waits for the same answer", dup == await first and dup[0] == 200)

    from app.compiler import CompilationFailed

    async def fail(r):
        raise CompilationFailed("x")

    m2 = mgr(compf=fail)
    a = await m2.handle(ev(1, "SESSION_START", config=cfg()))
    b = await m2.handle(ev(1, "SESSION_START", config=cfg()))
    rep("422 uses its seq and a duplicate gets the same 422", a == b == (422, {"error": "COMPILATION_FAILED"}))


async def night0():
    from app import compiler

    m = SessionManager(lambda: NightState(features.compute_facts, evaluator.evaluate, compiler.compile_ruleset))
    data = json.loads((ROOT / "problem_set" / "Night_Watch_Night_0.json").read_text())

    def strip(b):
        return {k: v for k, v in b.items() if k != "explanation"}

    out = {}
    dl = data["deliveries"]
    for d in [x for x in dl if x["wave"] == "seq" and x["event"]["seq"] < 3]:
        out[d["event"]["seq"]] = (d, await m.handle(d["event"]))

    async def send(d, k):
        await asyncio.sleep(0.05 * k)
        return d, await m.handle(d["event"])

    ooo = [x for x in dl if x["wave"] == "ooo"]
    for d, r in await asyncio.gather(*(send(d, k) for k, d in enumerate(ooo))):
        out[d["event"]["seq"]] = (d, r)
    for d in [x for x in dl if x["wave"] == "seq" and x["event"]["seq"] > 4]:
        out[d["event"]["seq"]] = (d, await m.handle(d["event"]))
    ok = sum(r[0] == d["status"] and strip(r[1]) == strip(d["body"]) for d, r in out.values())
    rep("Night 0 end to end (real compiler)", ok == len(out), f"{ok}/{len(out)}")

def _fake_llm(delay, fail=False):
    """Stand-in for one rule's LLM compile: sleeps, then returns a rule or fails."""
    calls = []

    async def fake(text, deadline):
        calls.append(text)
        await asyncio.sleep(delay)
        if fail:
            raise RuntimeError("all providers failed")
        return {"when": {"all": []}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False}
    return fake, calls


def _rules(text):
    return {"version": "R2", "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": text}]}


async def gap_before_rules_update():
    """A lost event right before a RULES_UPDATE: the compile must run during the gap wait."""
    from app import compiler
    real = compiler._compile_text_uncached
    compiler._compile_text_uncached, calls = _fake_llm(5.5)
    try:
        m = SessionManager(lambda: NightState(features.compute_facts, approve, compiler.compile_ruleset))
        await m.handle(ev(1, "SESSION_START", config=cfg()))
        t = time.monotonic()
        # seq 2 never arrives
        (s3, b3), (s4, b4) = await asyncio.gather(
            m.handle(ev(3, "RULES_UPDATE", rules=_rules("prefetch test rule A"))), m.handle(tr(4)))
        dt = time.monotonic() - t
        rep("lost event before RULES_UPDATE: compile overlaps the gap, both answered in time",
            s3 == 200 and s4 == 200 and b4["decision"] == "APPROVE" and dt < 6.5 and len(calls) == 1,
            f"{dt:.2f}s for 1.5 s gap + 5.5 s compile, {len(calls)} LLM compile")
    finally:
        compiler._compile_text_uncached = real


async def failed_prefetch_not_retried():
    from app import compiler
    real = compiler._compile_text_uncached
    compiler._compile_text_uncached, calls = _fake_llm(3.0, fail=True)
    try:
        m = SessionManager(lambda: NightState(features.compute_facts, approve, compiler.compile_ruleset))
        await m.handle(ev(1, "SESSION_START", config=cfg()))
        t = time.monotonic()
        s3, b3 = await m.handle(ev(3, "RULES_UPDATE", rules=_rules("prefetch test rule B")))
        dt = time.monotonic() - t
        rep("failed early compile is not started again when the event's turn comes",
            s3 == 422 and dt < 4.0 and len(calls) == 1, f"{dt:.2f}s, {len(calls)} LLM compile")
    finally:
        compiler._compile_text_uncached = real


async def engine_error_money_in():
    def salary(seq):
        return ev(seq, "SALARY_CREDIT", customer=CUST, account_id="A-1", amount=500, source="ACME")

    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    night = m.sessions["S"].night
    real = night._money_in

    def fail_before(event):
        raise RuntimeError("bug before credit")

    def fail_after(event):
        real(event)
        raise RuntimeError("bug after credit")

    night._money_in = fail_before
    _, b2 = await m.handle(salary(2))
    night._money_in = fail_after
    _, b3 = await m.handle(salary(3))
    rep("engine error on money in: credited exactly once either way",
        (b2["decision"], b2["balance_after"], b3["balance_after"]) == ("APPROVE", 100500, 101000),
        f"{b2['balance_after']}, {b3['balance_after']}")


async def failed_update_keeps_ruleset():
    from app.compiler import CompilationFailed
    hold_rule = {"id": "R-HOLD", "priority": 1, "when": {"fact": "event.amount", "op": "gte", "value": 1},
                 "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}

    async def comp(r):
        if r["version"] == "BAD":
            raise CompilationFailed("nothing compiled")
        return {"version": r["version"], "default": r["default"], "rules": [hold_rule], "failed": []}

    m = mgr(evaluator.evaluate, comp)
    await m.handle(ev(1, "SESSION_START", config=cfg(cap=5)))
    bad = {"version": "BAD", "default": {"decision": "DECLINE", "reason": "NONE"}, "rules": []}
    s2, b2 = await m.handle(ev(2, "RULES_UPDATE", rules=bad))
    _, b3 = await m.handle(tr(3))
    rep("failed RULES_UPDATE -> 422, previous ruleset and default stay in force",
        (s2, b2) == (422, {"error": "COMPILATION_FAILED"})
        and (b3["decision"], b3["matched_rules"]) == ("HOLD", ["R-HOLD"])
        and m.sessions["S"].night.default["decision"] == "APPROVE",
        f"{s2} {b3['decision']} {b3['matched_rules']}")


async def busy_night_grace():
    """Under a burst, an on-time event can reach us after the gap timeout while the
    night's other events are still arriving: it must be processed, not given up."""
    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    loop = asyncio.get_running_loop()
    t0 = loop.time()

    async def at(delay, e):
        await asyncio.sleep(delay)
        return await m.handle(e)

    sends = [at(0.0, tr(3))] + [at(0.15 * (i - 3), tr(i)) for i in range(4, 19)] + [at(2.1, tr(2))]
    res = await asyncio.gather(*sends)
    by_seq = {r_seq: r for r_seq, r in zip([3] + list(range(4, 19)) + [2], res)}
    ok = all(by_seq[s][0] == 200 and by_seq[s][1]["balance_after"] == 100000 - 1000 * (s - 1) for s in range(2, 19))
    rep("busy night: an event arriving 2.1 s late while the night is still receiving events is processed",
        ok, f"seq 2 -> {by_seq[2][0]} {by_seq[2][1].get('error', by_seq[2][1].get('balance_after'))}")

    m = mgr()
    await m.handle(ev(1, "SESSION_START", config=cfg()))
    stop = False

    async def keep_busy():  # duplicates of seq 1 every 0.15 s: the night never goes quiet
        while not stop:
            await m.handle(ev(1, "SESSION_START", config=cfg()))
            await asyncio.sleep(0.15)
    busy = asyncio.create_task(keep_busy())
    t0 = loop.time()
    s3, _ = await m.handle(tr(3))                     # seq 2 never comes
    waited = loop.time() - t0
    stop = True
    await busy
    rep("busy night: the gap wait is capped at gap timeout + 1.5 s", s3 == 200 and 2.9 <= waited <= 3.3,
        f"{waited:.2f}s")


async def main():
    cases = [hold_capacity, compile_failure, missing_envelope, gap_timer_reset, cancelled_request, invalid_start,
             rush, drop_and_stale, duplicates, isolation, verdicts, engine_error, freeze_flow, insufficient_funds,
             internal_approve, hold_capacity_hours, verdict_no_effect, duplicate_during_compile,
             gap_before_rules_update, failed_prefetch_not_retried, engine_error_money_in,
             failed_update_keeps_ruleset, busy_night_grace]
    if "--llm" in sys.argv:
        import tests.test_compiler  # noqa: F401  loads .env.local
        cases.append(night0)
    for t in cases:
        await t()
    print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed")
    if not all(RESULTS):
        raise SystemExit(1)


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)  # the engine-error test logs a traceback on purpose
    asyncio.run(main())
