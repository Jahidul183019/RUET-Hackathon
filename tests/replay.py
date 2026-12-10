"""Replay a night file over HTTP and compare every response with the expected one.

    python -m tests.replay                                   # Night 0 against http://127.0.0.1:8000
    python -m tests.replay https://night-watch-3mc4.onrender.com
    python -m tests.replay URL path/to/night.json --keep-session

Deliveries are sent in the file's order. A "seq" delivery is sent alone and
awaited; consecutive "ooo" deliveries of one block are sent concurrently, about
50 ms apart, like the grader's out-of-order waves.

By default the session_id gets a random suffix so the replay can be repeated
against the same running service (nights are kept in memory).
"""

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
IGNORED = {"explanation"}  # not scored


def strip(body):
    return {k: v for k, v in body.items() if k not in IGNORED} if isinstance(body, dict) else body


def diff(got, exp):
    keys = sorted(set(got) | set(exp)) if isinstance(got, dict) and isinstance(exp, dict) else []
    return [f"{k}: got {got.get(k)!r}, expected {exp.get(k)!r}" for k in keys if got.get(k) != exp.get(k)] or [f"got {got!r}"]


async def replay(base: str, night_file: Path, fresh: bool = True) -> bool:
    data = json.loads(night_file.read_text())
    suffix = f"-{uuid.uuid4().hex[:6]}" if fresh else ""
    deliveries = data["deliveries"]
    # waves[k]["order"] is the seq order in which out-of-order block k is sent
    ooo_orders = [w.get("order", []) for w in data.get("waves", []) if w.get("kind") == "ooo"]
    results = []

    async with httpx.AsyncClient(base_url=base, timeout=10) as client:
        health = await client.get("/health")
        print(f"GET /health -> {health.status_code}")

        async def send(d, delay=0.0):
            await asyncio.sleep(delay)
            event = dict(d["event"], session_id=d["event"]["session_id"] + suffix)
            t0 = time.monotonic()
            r = await client.post("/decide", json=event)
            try:
                body = r.json()
            except ValueError:
                body = r.text
            return d, r.status_code, body, time.monotonic() - t0

        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d["wave"] == "ooo":
                block = []
                while i < len(deliveries) and deliveries[i]["wave"] == "ooo" and deliveries[i].get("block") == d.get("block"):
                    block.append(deliveries[i])
                    i += 1
                b = d.get("block", 0)
                order = ooo_orders[b] if b < len(ooo_orders) else []
                block.sort(key=lambda x: order.index(x["event"]["seq"]) if x["event"]["seq"] in order else len(order))
                print(f"out-of-order wave {b}: sending seq {[x['event']['seq'] for x in block]}")
                results += await asyncio.gather(*(send(x, 0.05 * k) for k, x in enumerate(block)))
            else:
                results.append(await send(d))
                i += 1

    ok = 0
    results.sort(key=lambda r: r[0]["event"]["seq"])
    for d, status, body, dt in results:
        e = d["event"]
        good = status == d["status"] and strip(body) == strip(d["body"])
        ok += good
        print(f"{'MATCH' if good else 'DIFF '}  seq {e['seq']:<3} {e['type']:<15} {status}  {dt:5.2f}s")
        if not good:
            if status != d["status"]:
                print(f"        status: got {status}, expected {d['status']}")
            for line in diff(strip(body), strip(d["body"])):
                print(f"        {line}")
    slowest = max(r[3] for r in results)
    print(f"\n{night_file.name}: {ok}/{len(results)} deliveries match, slowest {slowest:.2f}s")
    return ok == len(results)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    base = args[0] if args else "http://127.0.0.1:8000"
    night = Path(args[1]) if len(args) > 1 else ROOT / "problem_set" / "Night_Watch_Night_0.json"
    passed = asyncio.run(replay(base, night, fresh="--keep-session" not in sys.argv))
    raise SystemExit(0 if passed else 1)
