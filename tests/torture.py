"""Burst test against a running service: several nights at once, rushes, drops,
duplicates, invalid events and out-of-order waves. Checks every answer and the
8-second limit.

    python -m tests.torture                                         # http://127.0.0.1:8000, 4 nights
    python -m tests.torture https://night-watch-3mc4.onrender.com --nights 4
    python -m tests.torture URL --nights 4 --warm      # open all connections before the rush

Each night has one live rule (the official Night 0 account-takeover rule, so
the server compiles it once, then serves it from cache). No event in these
nights matches it, so every expected answer follows from the ledger and the
sequencer alone:

  seq 1      SESSION_START, A-1 opens with 10000 Taka
  seq 2-31   rush: 30 transfers of 1000 sent at the same moment, in random order
             -> seq 2-11 APPROVE (9000 ... 0), seq 12-31 DECLINE INSUFFICIENT_FUNDS
  duplicates of seq 5 and 20 -> the same answers; seq 5 with another amount -> 409
  seq 32     three invalid versions (400, no seq used), then a valid salary credit of 5000
  seq 33     dropped; seq 34-35 wait out the gap, then APPROVE (4000, 3000); a late seq 33 -> 409 STALE_SEQ
  seq 36-40  out-of-order wave, sent in reverse 50 ms apart
  seq 41     SESSION_END
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
LIMIT_S = 8.0
DHAKA = timezone(timedelta(hours=6))
BASE_TS = datetime(2026, 12, 10, 23, 0, 0, tzinfo=DHAKA)
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
CUSTOMER = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
            "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka"}


def night0_rules() -> dict:
    data = json.loads((ROOT / "problem_set" / "Night_Watch_Night_0.json").read_text())
    return data["deliveries"][0]["event"]["config"]["rules"]


def ts(seq: int) -> str:
    return (BASE_TS + timedelta(seconds=10 * seq)).isoformat()


def env(sid: str, seq: int, etype: str, **fields) -> dict:
    return {"session_id": sid, "seq": seq, "type": etype, "ts": ts(seq), "received_at": ts(seq), **fields}


def transfer(sid: str, seq: int, amount: int = 1000, account: str = "A-1") -> dict:
    return env(sid, seq, "TRANSFER", customer=CUSTOMER, account_id=account, amount=amount, rail="NPSB",
               device_id="D-1", geo="Dhaka",
               counterparty={"account_id": "X-1", "bank": "Other Bank", "name": "Payee", "first_seen": "2026-11-01"})


def money(decision: str, reasons: list[str], balance: int) -> dict:
    return {"decision": decision, "reason_codes": reasons, "balance_after": balance}


class Night:
    def __init__(self, client: httpx.AsyncClient, rules: dict):
        self.client = client
        self.rules = rules
        self.sid = f"S-TORTURE-{uuid.uuid4().hex[:8]}"
        self.fails: list[str] = []
        self.times: list[float] = []
        self.count = 0

    async def post(self, event: dict) -> tuple[int, object]:
        t0 = time.monotonic()
        try:
            r = await self.client.post("/decide", json=event)
        except httpx.HTTPError as e:
            self.fails.append(f"seq {event.get('seq')}: request failed: {type(e).__name__}")
            return 0, None
        dt = time.monotonic() - t0
        self.times.append(dt)
        self.count += 1
        if dt > LIMIT_S:
            self.fails.append(f"seq {event.get('seq')}: took {dt:.2f}s (limit {LIMIT_S}s)")
        try:
            body = r.json()
        except ValueError:
            self.fails.append(f"seq {event.get('seq')}: body is not JSON")
            body = None
        if r.status_code not in (200, 400, 409, 422) or not isinstance(body, dict):
            self.fails.append(f"seq {event.get('seq')}: status {r.status_code}")
        return r.status_code, body

    def expect(self, what: str, got: tuple[int, object], status: int, subset: dict) -> None:
        s, b = got
        if s != status or not isinstance(b, dict) or any(b.get(k) != v for k, v in subset.items()):
            self.fails.append(f"{what}: got {s} {b}, expected {status} {subset}")

    async def run(self) -> None:
        sid = self.sid
        cfg = {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": 5,
               "gap_timeout_ms": 1500, "rules": self.rules,
               "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                            {"account_id": "A-2", "customer_id": "C-2", "balance": 0}]}
        self.expect("SESSION_START", await self.post(env(sid, 1, "SESSION_START", config=cfg)), 200, ACK)

        # rush: 30 transfers at once, random arrival order
        rush = [transfer(sid, s) for s in range(2, 32)]
        random.shuffle(rush)
        answers = dict(zip([e["seq"] for e in rush], await asyncio.gather(*(self.post(e) for e in rush))))
        for seq in range(2, 32):
            exp = money("APPROVE", ["NONE"], 10000 - 1000 * (seq - 1)) if seq <= 11 \
                else money("DECLINE", ["INSUFFICIENT_FUNDS"], 0)
            self.expect(f"rush seq {seq}", answers[seq], 200, exp)

        # duplicates and a changed payload
        d5, d20, mism = await asyncio.gather(self.post(transfer(sid, 5)), self.post(transfer(sid, 20)),
                                             self.post(transfer(sid, 5, amount=999)))
        if d5 != answers[5] or d20 != answers[20]:
            self.fails.append("duplicate of seq 5 or 20 got a different answer than the first time")
        self.expect("seq 5 with another amount", mism, 409, {"error": "PAYLOAD_MISMATCH"})

        # invalid events do not use seq 32
        self.expect("negative amount", await self.post(transfer(sid, 32, amount=-1)), 400, {"error": "INVALID_FIELD"})
        self.expect("unknown type", await self.post(env(sid, 32, "TELEPORT")), 400, {"error": "UNKNOWN_TYPE"})
        self.expect("unknown account", await self.post(transfer(sid, 32, account="A-9")), 400,
                    {"error": "UNKNOWN_ACCOUNT"})
        salary = env(sid, 32, "SALARY_CREDIT", customer=CUSTOMER, account_id="A-1", amount=5000, source="Employer")
        self.expect("seq 32 valid after three 400s", await self.post(salary), 200, money("APPROVE", ["NONE"], 5000))

        # gap: seq 33 never comes; 34 and 35 wait for the gap timeout
        t0 = time.monotonic()
        a34, a35 = await asyncio.gather(self.post(transfer(sid, 34)), self.post(transfer(sid, 35)))
        waited = time.monotonic() - t0
        self.expect("seq 34 after the gap", a34, 200, money("APPROVE", ["NONE"], 4000))
        self.expect("seq 35 after the gap", a35, 200, money("APPROVE", ["NONE"], 3000))
        if not 1.4 <= waited <= LIMIT_S:
            self.fails.append(f"gap wait {waited:.2f}s, expected about 1.5s")
        self.expect("late seq 33", await self.post(transfer(sid, 33)), 409, {"error": "STALE_SEQ"})

        # out-of-order wave, reverse order, 50 ms apart
        wave = [transfer(sid, 36), transfer(sid, 37), transfer(sid, 38),
                env(sid, 39, "SIM_SWAP", customer=CUSTOMER), transfer(sid, 40, amount=1)]

        async def later(i, e):
            await asyncio.sleep(0.05 * i)
            return await self.post(e)
        got = await asyncio.gather(*(later(i, e) for i, e in enumerate(reversed(wave))))
        by_seq = {e["seq"]: g for e, g in zip(reversed(wave), got)}
        self.expect("wave seq 36", by_seq[36], 200, money("APPROVE", ["NONE"], 2000))
        self.expect("wave seq 37", by_seq[37], 200, money("APPROVE", ["NONE"], 1000))
        self.expect("wave seq 38", by_seq[38], 200, money("APPROVE", ["NONE"], 0))
        self.expect("wave seq 39", by_seq[39], 200, ACK)
        self.expect("wave seq 40", by_seq[40], 200, money("DECLINE", ["INSUFFICIENT_FUNDS"], 0))

        self.expect("SESSION_END", await self.post(env(sid, 41, "SESSION_END")), 200, ACK)


async def main() -> None:
    argv = sys.argv[1:]
    nights_n = 4
    if "--nights" in argv:
        i = argv.index("--nights")
        nights_n = int(argv[i + 1])
        del argv[i:i + 2]
    argv = [a for a in argv if a != "--warm"]
    base = argv[0] if argv else "http://127.0.0.1:8000"

    limits = httpx.Limits(max_connections=200, max_keepalive_connections=100)
    async with httpx.AsyncClient(base_url=base, timeout=LIMIT_S + 2, limits=limits) as client:
        h = await client.get("/health")
        print(f"GET /health -> {h.status_code} {h.text}")
        s = await client.post("/decide", json=transfer(f"S-NEVER-{uuid.uuid4().hex[:6]}", 2))
        print(f"unknown session -> {s.status_code} {s.text}")
        unknown_ok = s.status_code == 400 and s.json() == {"error": "UNKNOWN_SESSION"}

        if "--warm" in sys.argv:  # open the connections first, so the rush measures the server, not TLS setup
            await asyncio.gather(*(client.get("/health") for _ in range(30 * nights_n)))

        rules = night0_rules()
        t0 = time.monotonic()
        nights = [Night(client, rules) for _ in range(nights_n)]
        await asyncio.gather(*(n.run() for n in nights))
        total = time.monotonic() - t0

    times = sorted(t for n in nights for t in n.times)
    fails = [f"{n.sid}: {f}" for n in nights for f in n.fails]
    if not unknown_ok:
        fails.append("unknown session did not answer 400 UNKNOWN_SESSION")
    p95 = times[int(0.95 * (len(times) - 1))] if times else 0
    print(f"\n{nights_n} nights at once, {sum(n.count for n in nights)} requests in {total:.1f}s "
          f"(rush of {30 * nights_n} requests at the same moment)")
    print(f"latency: median {times[len(times) // 2]:.2f}s, p95 {p95:.2f}s, max {times[-1]:.2f}s (limit {LIMIT_S}s)")
    for f in fails[:30]:
        print("FAIL ", f)
    print("ALL CHECKS PASSED" if not fails else f"{len(fails)} FAILED")
    if fails:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
