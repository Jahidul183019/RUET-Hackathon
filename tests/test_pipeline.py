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


async def main():
    cases = [hold_capacity, compile_failure, missing_envelope, gap_timer_reset, cancelled_request, invalid_start,
             rush, drop_and_stale, duplicates, isolation, verdicts, engine_error]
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
