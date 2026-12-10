"""Judge suite 1: HTTP contract, validation (every 400 code), sequencing (409s, gaps,
out-of-order, duplicates), isolation. Uses an empty ruleset, so no LLM call is made.

    python -m tests.judge.protocol [BASE_URL]
"""
import asyncio, copy, json
from .common import *


async def main():
    j = Judge("protocol")
    c = j.client
    print("-- health and HTTP")
    r = await c.get("/health")
    j.check("GET /health -> 200 {status: ok}", r.status_code == 200 and r.json().get("status") == "ok", r.text)
    for path, meth in [("/decide", "GET"), ("/nope", "GET"), ("/nope", "POST")]:
        r = await c.request(meth, path)
        j.check(f"{meth} {path} -> not 5xx, JSON body", r.status_code < 500 and r.headers.get("content-type", "").startswith("application/json"), f"{r.status_code} {r.text[:80]}")

    print("-- malformed bodies -> 400 MALFORMED_JSON")
    for name, raw in [("empty", b""), ("garbage", b"{not json"), ("array", b"[1,2]"), ("string", b'"hi"'),
                      ("number", b"42"), ("null", b"null"), ("truncated", b'{"session_id":"x"'),
                      ("invalid utf-8", b'{"a":"\xff\xfe"}'), ("deep nesting", b"[" * 100000 + b"]" * 100000),
                      ("NaN", b'{"seq": NaN}'), ("trailing comma", b'{"a":1,}')]:
        j.expect(f"{name}", await j.post(raw=raw), 400, error="MALFORMED_JSON")
    st, b = await j.post(raw=b'\xef\xbb\xbf{"x":1}')
    j.check("UTF-8 BOM body -> 400 (any code, not 5xx)", st == 400, f"{st} {b}")

    print("-- SESSION_START and session checks")
    s = sid("P1")
    j.expect("SESSION_START -> 200 ACK", await j.post(start(s, accounts=((1, 10000), (2, 500)))), 200, **ACK)
    j.expect("duplicate SESSION_START (other received_at) -> same ACK", await j.post({**start(s, accounts=((1, 10000), (2, 500))), "received_at": T(3)}), 200, **ACK)
    j.expect("SESSION_START seq 1 different payload -> 409 PAYLOAD_MISMATCH", await j.post(start(s, accounts=((1, 99), (2, 500)))), 409, error="PAYLOAD_MISMATCH")
    j.expect("event for unknown session -> 400 UNKNOWN_SESSION", await j.post(bill(sid("none"), 2, 1, 10)), 400, error="UNKNOWN_SESSION")
    j.expect("money event, unknown account -> 400 UNKNOWN_ACCOUNT", await j.post({**bill(s, 2, 1, 10), "account_id": "A-77"}), 400, error="UNKNOWN_ACCOUNT")
    j.expect("INTERNAL transfer, unknown receiver -> 400 UNKNOWN_ACCOUNT", await j.post(transfer(s, 2, 1, 10, to="A-77", rail="INTERNAL")), 400, error="UNKNOWN_ACCOUNT")
    j.expect("non-INTERNAL to an X- payee is fine", await j.post(transfer(s, 2, 1, 10, to="X-1")), 200, decision="APPROVE", balance_after=9990)

    print("-- one problem per event: MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE (400 uses no seq)")
    good = bill(s, 3, 2, 100)
    def mut(f):
        e = copy.deepcopy(good); f(e); return e
    missing = {
        "no session_id": lambda e: e.pop("session_id"), "no seq": lambda e: e.pop("seq"),
        "no type": lambda e: e.pop("type"), "no ts": lambda e: e.pop("ts"),
        "no received_at": lambda e: e.pop("received_at"), "amount null": lambda e: e.update(amount=None),
        "no customer": lambda e: e.pop("customer"), "customer.id missing": lambda e: e["customer"].pop("id"),
        "customer.home_geo null": lambda e: e["customer"].update(home_geo=None),
        "no biller_category": lambda e: e.pop("biller_category"),
    }
    for n, f in missing.items():
        st, b = await j.post(mut(f))
        want = "UNKNOWN_SESSION" if n == "no session_id" and b.get("error") == "UNKNOWN_SESSION" else "MISSING_FIELD"
        j.expect(n + " -> MISSING_FIELD", (st, b), 400, error="MISSING_FIELD")
    invalid = {
        "amount 0": lambda e: e.update(amount=0), "amount -5": lambda e: e.update(amount=-5),
        "amount 10.5": lambda e: e.update(amount=10.5), "amount '100'": lambda e: e.update(amount="100"),
        "amount true": lambda e: e.update(amount=True), "amount 100.0": lambda e: e.update(amount=100.0),
        "seq '3'": lambda e: e.update(seq="3"), "seq 3.0": lambda e: e.update(seq=3.0), "seq true": lambda e: e.update(seq=True),
        "seq 0": lambda e: e.update(seq=0), "seq -1": lambda e: e.update(seq=-1),
        "ts with Z": lambda e: e.update(ts="2026-12-10T22:02:00Z"),
        "ts no offset": lambda e: e.update(ts="2026-12-10T22:02:00"),
        "ts +05:00": lambda e: e.update(ts="2026-12-10T22:02:00+05:00"),
        "ts fractional seconds": lambda e: e.update(ts="2026-12-10T22:02:00.5+06:00"),
        "ts month 13": lambda e: e.update(ts="2026-13-10T22:02:00+06:00"),
        "ts Feb 30": lambda e: e.update(ts="2026-02-30T22:02:00+06:00"),
        "ts hour 24": lambda e: e.update(ts="2026-12-10T24:00:00+06:00"),
        "ts Bangla digits": lambda e: e.update(ts="২০২৬-১২-১০T22:02:00+06:00"),
        "ts as number": lambda e: e.update(ts=1765382520),
        "received_at before ts": lambda e: e.update(received_at=T(1)),
        "session_id number": lambda e: e.update(session_id=5),
        "customer not object": lambda e: e.update(customer="C-1"),
        "segment lowercase": lambda e: e["customer"].update(segment="general"),
        "age_band unknown": lambda e: e["customer"].update(age_band="70+"),
        "account_age_days string": lambda e: e["customer"].update(account_age_days="400"),
        "avg_monthly_out bool": lambda e: e["customer"].update(avg_monthly_out=False),
        "biller_category number": lambda e: e.update(biller_category=7),
    }
    for n, f in invalid.items():
        j.expect(n + " -> INVALID_FIELD", await j.post(mut(f)), 400, error="INVALID_FIELD")
    tgood = transfer(s, 3, 2, 100)
    for n, f in {"rail lowercase": lambda e: e.update(rail="npsb"), "rail unknown": lambda e: e.update(rail="SWIFT"),
                 "first_seen bad date": lambda e: e["counterparty"].update(first_seen="2026/01/01"),
                 "memo number": lambda e: e.update(memo=5), "counterparty list": lambda e: e.update(counterparty=[])}.items():
        e = copy.deepcopy(tgood); f(e)
        j.expect("TRANSFER " + n + " -> INVALID_FIELD", await j.post(e), 400, error="INVALID_FIELD")
    e = copy.deepcopy(tgood); e["counterparty"].pop("first_seen")
    j.expect("TRANSFER counterparty.first_seen key absent -> MISSING_FIELD", await j.post(e), 400, error="MISSING_FIELD")
    for tname in ["TRANSFERS", "transfer", "", "SESSION_PAUSE"]:
        j.expect(f"type {tname!r} -> UNKNOWN_TYPE", await j.post(mut(lambda e: e.update(type=tname))), 400, error="UNKNOWN_TYPE")
    j.expect("type 5 (not a string) -> 400 UNKNOWN_TYPE or INVALID_FIELD",
             (lambda r: (400, {"ok": r[1].get("error") in ("UNKNOWN_TYPE", "INVALID_FIELD")}))(await j.post(mut(lambda e: e.update(type=5)))), 400, ok=True)

    print("-- tolerated input")
    j.expect("seq 3 still free after all those 400s; extra unknown fields ignored", await j.post({**good, "x_extra": {"a": [1]}, "memo": None}), 200, decision="APPROVE", balance_after=9890)
    j.expect("non-money event with unlisted blocks/memo -> ACK", await j.post(env(s, 4, "SESSION_END", 3, customer={"id": 1}, merchant={}, memo=5)), 200, **ACK)
    j.expect("LOGIN with an unlisted 'merchant' block -> ACK", await j.post({**login(s, 5, 4), "merchant": {"x": 1}}), 200, **ACK)
    j.expect("TRANSFER memo null is fine", await j.post(transfer(s, 6, 5, 10, memo=None)), 200, decision="APPROVE", balance_after=9880)
    j.expect("Bangla/emoji memo, huge amount > balance -> INSUFFICIENT_FUNDS", await j.post(transfer(s, 7, 6, 10**15, memo="বিনিয়োগ 🚀 ‮")), 200,
             decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"], matched_rules=[], actions=[], balance_after=9880)
    j.expect("content-type text/plain still parsed", await j.post(raw=json.dumps(bill(s, 8, 7, 80)).encode(), headers={"content-type": "text/plain"}), 200, balance_after=9800)

    print("-- duplicates and 409")
    j.expect("duplicate of seq 3 (other received_at) -> same answer", await j.post({**good, "x_extra": {"a": [1]}, "memo": None, "received_at": T(50)}), 200, decision="APPROVE", balance_after=9890)
    j.expect("seq 3 with another amount -> 409 PAYLOAD_MISMATCH", await j.post({**good, "amount": 101}), 409, error="PAYLOAD_MISMATCH")
    j.expect("seq 3 with an extra field -> 409 PAYLOAD_MISMATCH (or same answer)",
             (lambda r: (409 if r[0] in (409, 200) else r[0], {}))(await j.post({**good, "memo": "x"})), 409)

    print("-- gap timeout and STALE_SEQ")
    import time as _t
    t0 = _t.monotonic()
    r10 = await j.post(bill(s, 10, 9, 100))         # seq 9 missing
    dt = _t.monotonic() - t0
    j.expect("seq 10 behind missing seq 9 -> answered after the gap", r10, 200, decision="APPROVE", balance_after=9700)
    j.check("gap wait about 1.5 s (1.3..4.0)", 1.3 <= dt <= 4.0, f"{dt:.2f}s")
    j.expect("late seq 9 -> 409 STALE_SEQ", await j.post(bill(s, 9, 8, 100)), 409, error="STALE_SEQ")
    j.expect("late seq 9 again -> 409 STALE_SEQ", await j.post(bill(s, 9, 8, 100)), 409, error="STALE_SEQ")
    j.expect("duplicate of seq 10 -> same", await j.post(bill(s, 10, 9, 100)), 200, balance_after=9700)
    j.expect("seq 2 (long processed, other payload) -> 409 PAYLOAD_MISMATCH", await j.post(bill(s, 2, 1, 5)), 409, error="PAYLOAD_MISMATCH")

    print("-- out-of-order wave and in-flight duplicates")
    s2 = sid("P2")
    await j.post(start(s2, accounts=((1, 1000),)))
    wave = [bill(s2, q, q, 100) for q in range(2, 12)]
    order = list(reversed(wave)) + [wave[3], {**wave[5], "received_at": T(40)}]
    res = await asyncio.gather(*(j.post(e) for e in order))
    got = {}
    for e, (st, b) in zip(order, res): got.setdefault(e["seq"], []).append(b.get("balance_after"))
    j.check("reverse wave of 10 + 2 in-flight duplicates: balances follow seq order",
            all(v == [1000 - 100 * (q - 1)] * len(v) for q, v in got.items()), str(got))
    j.expect("in-flight duplicate with another payload eventually 409", await j.post({**wave[2], "amount": 7}), 409, error="PAYLOAD_MISMATCH")
    s3 = sid("P3")
    await j.post(start(s3, accounts=((1, 1000),)))
    async def late_dup():
        await asyncio.sleep(0.3); return await j.post({**bill(s3, 3, 3, 5), "amount": 6})
    a, b = await asyncio.gather(j.post(bill(s3, 3, 3, 5)), late_dup())
    j.check("duplicate with other payload while its seq is still waiting -> 409; original then processed",
            b == (409, {"error": "PAYLOAD_MISMATCH"}) and a[1].get("balance_after") == 995, f"{a} {b}")

    print("-- isolation")
    sa, sb = sid("IA"), sid("IB")
    await asyncio.gather(j.post(start(sa, accounts=((1, 500),))), j.post(start(sb, accounts=((1, 700),))))
    ra, rb = await asyncio.gather(j.post(bill(sa, 2, 1, 100)), j.post(bill(sb, 2, 1, 100)))
    j.check("same account id in two nights stays separate", ra[1].get("balance_after") == 400 and rb[1].get("balance_after") == 600, f"{ra} {rb}")
    j.expect("SESSION_START reusing an existing session_id at seq 1 with new payload -> 409", await j.post(start(sa, accounts=((1, 1),))), 409, error="PAYLOAD_MISMATCH")

    print("-- SESSION_END, then more events")
    j.expect("SESSION_END -> ACK", await j.post(env(sa, 3, "SESSION_END", 5)), 200, **ACK)
    return await j.close()

if __name__ == "__main__":
    ok = asyncio.run(main()); raise SystemExit(0 if ok else 1)
