"""End-to-end tests of the wired HTTP service (app/main.py), offline.

    python -m tests.test_http

Drives the real FastAPI app -- middleware, raw-body parsing, validator,
sequencer, engine, features, evaluator, timeout handling -- over HTTP
in-process (httpx ASGI transport). Only the LLM compiler is replaced by a
stub so no API keys are needed.

Every response is checked for an allowed status (200/400/409/422) and a JSON
object body.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid

import httpx

import app.compiler as compiler_mod
import app.main as main_mod
from tests.test_builtins import (ACK, NIGHT0_COMPILED, READ_ALL, ROOT, T, TRIGGERS, card, cust, env, login, mfs,
                                 rule, salary, start, strip, transfer, verdict, L)

RESULTS: list[bool] = []
ALLOWED = {200, 400, 409, 422}


def rep(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


def sid() -> str:
    return f"S-HTTP-{uuid.uuid4().hex[:8]}"


def stub_compiler(rules: list[dict], delay: float = 0.0, fail: bool = False):
    async def compile_ruleset(rules_json):
        if delay:
            await asyncio.sleep(delay)
        if fail:
            raise compiler_mod.CompilationFailed("stub: nothing compiled")
        return {"version": rules_json.get("version"), "default": rules_json["default"],
                "rules": sorted(rules, key=lambda r: (r["priority"], r["id"])), "failed": []}
    return compile_ruleset


class Client:
    def __init__(self, http: httpx.AsyncClient):
        self.http = http
        self.bad: list[str] = []

    async def raw(self, body: bytes | str, content_type: str = "application/json"):
        if isinstance(body, str):
            body = body.encode()
        r = await self.http.post("/decide", content=body, headers={"content-type": content_type})
        return self._check(r)

    async def post(self, ev: dict):
        return await self.raw(json.dumps(ev, ensure_ascii=False))

    def _check(self, r: httpx.Response):
        try:
            body = r.json()
        except Exception:
            body = None
        if r.status_code not in ALLOWED:
            self.bad.append(f"status {r.status_code}: {r.text[:120]}")
        if not isinstance(body, dict):
            self.bad.append(f"non-object body: {r.text[:120]}")
        if "application/json" not in r.headers.get("content-type", ""):
            self.bad.append(f"content-type {r.headers.get('content-type')}")
        return r.status_code, body


# ---------------------------------------------------------------------------
async def t_health(c: Client):
    r = await c.http.get("/health")
    h = await c.http.head("/health")
    rep("GET /health -> 200 {\"status\":\"ok\"}; HEAD -> 200",
        r.status_code == 200 and r.json() == {"status": "ok"} and h.status_code == 200)


async def t_night0(c: Client):
    compiler_mod.compile_ruleset = _night0_compiler
    data = json.loads((ROOT / "problem_set" / "Night_Watch_Night_0.json").read_text())
    s = sid()
    dl = [dict(d, event=dict(d["event"], session_id=s)) for d in data["deliveries"]]
    out = {}
    for d in [x for x in dl if x["wave"] == "seq" and x["event"]["seq"] < 3]:
        out[d["event"]["seq"]] = (d, await c.post(d["event"]))

    async def staggered(d, k):
        await asyncio.sleep(0.05 * k)
        return d, await c.post(d["event"])

    for d, r in await asyncio.gather(*(staggered(d, k) for k, d in enumerate(x for x in dl if x["wave"] == "ooo"))):
        out[d["event"]["seq"]] = (d, r)
    for d in [x for x in dl if x["wave"] == "seq" and x["event"]["seq"] > 4]:
        out[d["event"]["seq"]] = (d, await c.post(d["event"]))
    ok = [r[0] == d["status"] and strip(r[1]) == strip(d["body"]) for d, r in out.values()]
    rep("Night 0 over HTTP, grader's wave order, every field", all(ok), f"{sum(ok)}/{len(ok)}")


async def _night0_compiler(rj):
    return {"version": rj["version"], "default": rj["default"], "rules": NIGHT0_COMPILED[rj["version"]]}


async def t_raw_body_errors(c: Client):
    cases = [("{", "MALFORMED_JSON"), ("", "MALFORMED_JSON"), ("[]", "MALFORMED_JSON"), ("null", "MALFORMED_JSON"),
             ("123", "MALFORMED_JSON"), ('"x"', "MALFORMED_JSON"), ('{"a": NaN}', "MALFORMED_JSON"),
             ("\xff\xfe", "MALFORMED_JSON"), ("{}", "MISSING_FIELD")]
    got = [(b, await c.raw(b)) for b, _ in cases]
    ok = all(r == (400, {"error": code}) for (_, r), (_, code) in zip(got, cases))
    rep("malformed / non-object / empty bodies -> 400 exact code", ok,
        "; ".join(f"{b!r}->{r}" for (b, r), (_, code) in zip(got, cases) if r != (400, {"error": code})))
    s, b = await c.raw('{"session_id":"x"}', content_type="text/plain")
    rep("wrong content-type still parsed as JSON (no FastAPI 422)", (s, b) == (400, {"error": "MISSING_FIELD"}), f"{s} {b}")


async def t_validation_codes(c: Client):
    compiler_mod.compile_ruleset = stub_compiler([READ_ALL])
    s = sid()
    c1 = cust("C-1")
    await c.post(start(s, [("A-1", "C-1", 1000), ("A-2", "C-2", 1000)], rules=[READ_ALL]))
    good = transfer(s, 2, T(10, 23, 0), c1, "A-1", 10, "X-1")
    cases = {
        "MISSING_FIELD": {k: v for k, v in good.items() if k != "amount"},
        "INVALID_FIELD": dict(good, amount=0),
        "UNKNOWN_TYPE": dict(good, type="TELEPORT"),
        "UNKNOWN_SESSION": dict(good, session_id=sid()),
        "UNKNOWN_ACCOUNT": dict(good, account_id="A-9"),
    }
    bad = []
    for code, ev in cases.items():
        r = await c.post(ev)
        if r != (400, {"error": code}):
            bad.append(f"{code}: {r}")
    r = await c.post(dict(good, rail="INTERNAL", counterparty=dict(good["counterparty"], account_id="A-9")))
    if r != (400, {"error": "UNKNOWN_ACCOUNT"}):
        bad.append(f"INTERNAL counterparty: {r}")
    # none of those 400s used seq 2: the valid event with seq 2 is accepted now
    s2, b2 = await c.post(good)
    if not (s2 == 200 and b2["decision"] == "APPROVE" and b2["balance_after"] == 990):
        bad.append(f"seq 2 after 400s: {s2} {b2}")
    rep("400 codes over HTTP; a 400 does not use its seq", not bad, "; ".join(bad))


async def t_idempotency(c: Client):
    compiler_mod.compile_ruleset = stub_compiler([READ_ALL])
    s = sid()
    c1 = cust("C-1")
    await c.post(start(s, [("A-1", "C-1", 1000)], gap_ms=200, rules=[READ_ALL]))
    ev = transfer(s, 2, T(10, 23, 0), c1, "A-1", 100, "X-1")
    first = await c.post(ev)
    again = await c.post(dict(ev, received_at=T(10, 23, 5)))        # only received_at differs
    mism = await c.post(dict(ev, amount=101))
    # drop seq 3: seq 4 waits out the gap, then a late seq 3 is stale
    s4 = await c.post(login(s, 4, T(10, 23, 2), c1))
    late = await c.post(login(s, 3, T(10, 23, 1), c1))
    bal = await c.post(transfer(s, 5, T(10, 23, 3), c1, "A-1", 1, "X-1"))
    rep("duplicate -> identical answer; changed payload -> 409; dropped seq -> 409 STALE_SEQ",
        again == first and mism == (409, {"error": "PAYLOAD_MISMATCH"}) and s4 == (200, ACK)
        and late == (409, {"error": "STALE_SEQ"}) and bal[1]["balance_after"] == 899,
        f"again={again == first} mism={mism} s4={s4[0]} late={late} bal={bal[1].get('balance_after')}")


async def t_out_of_order(c: Client):
    compiler_mod.compile_ruleset = stub_compiler([READ_ALL])
    s = sid()
    c1 = cust("C-1")
    await c.post(start(s, [("A-1", "C-1", 10000)], rules=[READ_ALL]))
    evs = [transfer(s, k, T(10, 23, k), c1, "A-1", 1000 * k, "X-1") for k in range(2, 8)]

    async def late(ev, d):
        await asyncio.sleep(d)
        return ev["seq"], await c.post(ev)

    delays = {7: 0.0, 5: 0.01, 3: 0.02, 6: 0.03, 2: 0.04, 4: 0.05}
    res = dict(await asyncio.gather(*(late(ev, delays[ev["seq"]]) for ev in evs)))
    bal, ok = 10000, True
    for k in range(2, 8):
        st, b = res[k]
        exp_dec = "APPROVE" if bal >= 1000 * k else "DECLINE"
        if exp_dec == "APPROVE":
            ok &= b["facts"]["account.balance"] == bal
            bal -= 1000 * k
        ok &= st == 200 and b["decision"] == exp_dec and b["balance_after"] == bal
    rep("out-of-order wave over HTTP answered in seq order", ok, f"final balance {bal}")


async def t_rush(c: Client):
    compiler_mod.compile_ruleset = stub_compiler([READ_ALL])
    s = sid()
    c1 = cust("C-1")
    await c.post(start(s, [("A-1", "C-1", 10000)], rules=[READ_ALL]))
    evs = [mfs(s, k, T(10, 23, 0, k), c1, "A-1", 1000) for k in range(2, 32)]   # 30 requests at once
    res = await asyncio.gather(*(c.post(ev) for ev in evs))
    approved = sum(b["decision"] == "APPROVE" for _, b in res)
    final = await c.post(card(s, 32, T(10, 23, 1), c1, "A-1", 1))
    rep("30 concurrent debits over HTTP: no overspend",
        approved == 10 and final[1]["reason_codes"] == ["INSUFFICIENT_FUNDS"] and final[1]["balance_after"] == 0,
        f"approved={approved} then {final[1].get('reason_codes')} balance={final[1].get('balance_after')}")


async def t_isolation(c: Client):
    compiler_mod.compile_ruleset = stub_compiler(TRIGGERS + [READ_ALL])
    s1, s2 = sid(), sid()
    c1 = cust("C-1")
    await asyncio.gather(c.post(start(s1, [("A-1", "C-1", 5000)], rules=TRIGGERS)),
                         c.post(start(s2, [("A-1", "C-1", 5000)], rules=TRIGGERS)))
    r1, r2 = await asyncio.gather(c.post(transfer(s1, 2, T(10, 23, 0), c1, "A-1", 888, "X-1")),   # freeze in s1 only
                                  c.post(transfer(s2, 2, T(10, 23, 0), c1, "A-1", 100, "X-1")))
    f1, f2 = await asyncio.gather(c.post(transfer(s1, 3, T(10, 23, 1), c1, "A-1", 1, "X-1")),
                                  c.post(transfer(s2, 3, T(10, 23, 1), c1, "A-1", 1, "X-1")))
    rep("two nights with the same ids stay isolated over HTTP",
        r1[1]["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and f1[1]["reason_codes"] == ["ACCOUNT_FROZEN"]
        and f2[1]["decision"] == "APPROVE" and f2[1]["balance_after"] == 4899)


async def t_compile_failed(c: Client):
    compiler_mod.compile_ruleset = stub_compiler([], fail=True)
    s = sid()
    c1 = cust("C-1")
    st = await c.post(start(s, [("A-1", "C-1", 1000)]))
    dup = await c.post(start(s, [("A-1", "C-1", 1000)]))
    nxt = await c.post(transfer(s, 2, T(10, 23, 0), c1, "A-1", 10, "X-1"))
    rep("failed SESSION_START -> 422, duplicate same 422, night runs on the default",
        st == (422, {"error": "COMPILATION_FAILED"}) and dup == st and nxt[0] == 200
        and nxt[1]["decision"] == "APPROVE" and nxt[1]["balance_after"] == 990, f"{st} {nxt[0]}")


async def t_timeout(c: Client):
    """A slow compile past the deadline: the reply is abandoned, the night is not."""
    old = main_mod.DECIDE_TIMEOUT_SECONDS
    main_mod.DECIDE_TIMEOUT_SECONDS = 0.3
    try:
        compiler_mod.compile_ruleset = stub_compiler([READ_ALL], delay=0.8)
        s = sid()
        c1 = cust("C-1")
        ev = start(s, [("A-1", "C-1", 1000)], rules=[READ_ALL])
        first = await c.post(ev)
        await asyncio.sleep(0.8)
        dup = await c.post(ev)
        nxt = await c.post(transfer(s, 2, T(10, 23, 0), c1, "A-1", 10, "X-1"))
        rep("request timeout abandons only the reply; the night stays consistent",
            first[0] == 200 and dup == (200, ACK) and nxt[0] == 200 and nxt[1]["balance_after"] == 990,
            f"first={first[0]} dup={dup} next={nxt[0]}")
    finally:
        main_mod.DECIDE_TIMEOUT_SECONDS = old


async def t_money_in_and_verdict(c: Client):
    compiler_mod.compile_ruleset = stub_compiler(TRIGGERS + [READ_ALL])
    s = sid()
    c1 = cust("C-1")
    await c.post(start(s, [("A-1", "C-1", 1000)], rules=TRIGGERS))
    h = await c.post(transfer(s, 2, T(10, 23, 0), c1, "A-1", 777, "X-1"))
    v = await c.post(verdict(s, 3, T(10, 23, 1), 2, "FRAUD"))
    m = await c.post(salary(s, 4, T(10, 23, 2), c1, "A-1", 5))
    t = await c.post(transfer(s, 5, T(10, 23, 3), c1, "A-1", 1, "X-1"))
    rep("HOLD reserves, FRAUD releases + marks payee, salary credits",
        h[1]["decision"] == "HOLD" and h[1]["balance_after"] == 223 and v == (200, ACK)
        and m[1] == {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                     "balance_after": 1005, "facts": {}, "explanation": m[1].get("explanation")}
        and t[1]["facts"]["counterparty.confirmed_fraud"] is True and t[1]["decision"] == "APPROVE"
        and t[1]["balance_after"] == 1004,  # no rule here declines on confirmed fraud
        f"hold={h[1].get('balance_after')} money_in={m[1].get('balance_after')} next={t[1].get('decision')}")


# ---------------------------------------------------------------------------
async def main():
    original = compiler_mod.compile_ruleset
    transport = httpx.ASGITransport(app=main_mod.app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10) as http:
            c = Client(http)
            for t in (t_health, t_night0, t_raw_body_errors, t_validation_codes, t_idempotency, t_out_of_order,
                      t_rush, t_isolation, t_compile_failed, t_timeout, t_money_in_and_verdict):
                await t(c)
            rep("every response: allowed status, JSON object, JSON content-type", not c.bad, "; ".join(c.bad[:3]))
    finally:
        compiler_mod.compile_ruleset = original
    print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed")
    if not all(RESULTS):
        raise SystemExit(1)


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    asyncio.run(main())
