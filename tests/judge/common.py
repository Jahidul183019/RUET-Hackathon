"""Shared helpers for the judge-style suite: HTTP client, event builders, checks, timings."""
from __future__ import annotations

import asyncio, json, sys, time, uuid
import httpx

BASE = next((a for a in sys.argv[1:] if a.startswith("http")), "https://night-watch-3mc4.onrender.com")
LIMIT_S = 8.0
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
DEFAULT = {"decision": "APPROVE", "reason": "NONE"}

def T(m: int, base_min: int = 22 * 60) -> str:
    """Timestamp m minutes after 22:00 on 10 Dec (rolls over midnight)."""
    h, mm = divmod(base_min + m, 60); d = 10 + h // 24; h %= 24
    return f"2026-12-{d:02d}T{h:02d}:{mm:02d}:00+06:00"

def T_s(m: int, s: int) -> str:
    return T(m)[:-8] + f"{s:02d}+06:00"

def cust(i=1, **kw):
    c = {"id": f"C-{i}", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 400,
         "last_active_days": 1, "avg_monthly_out": 20000, "home_geo": "Dhaka"}
    c.update(kw); return c

def sid(tag: str) -> str:
    return f"J-{tag}-{uuid.uuid4().hex[:8]}"

def env(s, seq, typ, m, **kw):
    e = {"session_id": s, "seq": seq, "type": typ, "ts": T(m), "received_at": T(m)}
    e.update(kw); return e

def ruleset(*texts, default=None, version="v1"):
    rules = []
    for i, t in enumerate(texts, 1):
        if isinstance(t, dict): rules.append(t)
        else: rules.append({"id": f"R-{i}", "priority": i, "enabled": True, "text": t})
    return {"version": version, "default": default or DEFAULT, "rules": rules}

def start(s, accounts=((1, 100000),), cap=5, rules=None, gap=1500, m=0):
    accts = [{"account_id": f"A-{i}", "customer_id": f"C-{i}", "balance": b} for i, b in accounts]
    return env(s, 1, "SESSION_START", m, config={
        "night_start": T(m), "night_end": T(m + 360), "hold_capacity_per_hour": cap,
        "gap_timeout_ms": gap, "accounts": accts, "rules": rules or ruleset()})

def transfer(s, seq, m, amt, to="X-9", acct=1, rail="NPSB", memo=None, first_seen=None, **kw):
    e = env(s, seq, "TRANSFER", m, customer=cust(acct), account_id=f"A-{acct}", amount=amt, rail=rail,
            device_id=f"D-{acct}", geo="Dhaka",
            counterparty={"account_id": to, "bank": "BB" if to.startswith("A-") else "OTHER", "name": "P", "first_seen": first_seen})
    if memo is not None: e["memo"] = memo
    e.update(kw); return e

def bill(s, seq, m, amt, acct=1):
    return env(s, seq, "BILL_PAY", m, customer=cust(acct), account_id=f"A-{acct}", amount=amt, biller_category="GAS")

def salary(s, seq, m, amt, acct=1):
    return env(s, seq, "SALARY_CREDIT", m, customer=cust(acct), account_id=f"A-{acct}", amount=amt, source="ACME")

def verdict(s, seq, m, ref, v):
    return env(s, seq, "ANALYST_VERDICT", m, ref_seq=ref, verdict=v)

def login(s, seq, m, ok=True, acct=1):
    return env(s, seq, "LOGIN", m, customer=cust(acct), device_id=f"D-{acct}", geo="Dhaka", success=ok)


class Judge:
    def __init__(self, name: str):
        self.name, self.passed, self.failed, self.times = name, 0, [], []
        self.client = httpx.AsyncClient(base_url=BASE, timeout=15,
                                        limits=httpx.Limits(max_connections=400, max_keepalive_connections=400))

    async def post(self, ev=None, raw: bytes | None = None, headers=None):
        t = time.monotonic()
        if raw is not None:
            r = await self.client.post("/decide", content=raw, headers=headers or {"content-type": "application/json"})
        else:
            r = await self.client.post("/decide", json=ev)
        dt = time.monotonic() - t
        self.times.append(dt)
        try: body = r.json()
        except Exception: body = {"__non_json__": r.text[:200]}
        if dt > LIMIT_S: self.check(f"8 s limit ({dt:.2f}s) for {str(ev)[:60] if ev else raw[:40]}", False)
        return r.status_code, body

    def check(self, name, cond, info=""):
        if cond: self.passed += 1
        else: self.failed.append(name)
        print(("  PASS " if cond else "  FAIL ") + name + (f"   [{info}]" if info and not cond else ""))
        return cond

    def expect(self, name, got, status, **fields):
        st, body = got
        bad = []
        if st != status: bad.append(f"status {st}!={status}")
        for k, v in fields.items():
            if body.get(k) != v: bad.append(f"{k}={json.dumps(body.get(k), ensure_ascii=False)} want {json.dumps(v, ensure_ascii=False)}")
        return self.check(name, not bad, "; ".join(bad) + f" | body={json.dumps(body, ensure_ascii=False)[:300]}")

    async def close(self):
        await self.client.aclose()
        ts = sorted(self.times)
        p = lambda q: ts[min(len(ts) - 1, int(q * len(ts)))] if ts else 0
        print(f"== {self.name}: {self.passed} passed, {len(self.failed)} failed; "
              f"{len(ts)} requests, p50 {p(.5):.2f}s p95 {p(.95):.2f}s max {p(1):.2f}s")
        for f in self.failed: print("   FAILED:", f)
        return not self.failed
