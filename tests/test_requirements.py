"""Spec requirements the other test files do not cover yet. Offline, no LLM.

    python -m tests.test_requirements

Each check names the spec section it comes from. The LLM call is replaced by
a fixed table of compiled rules, so the real compile_ruleset (enabled filter,
sorting, partial failure), sequencer, engine, features and evaluator all run.
"""

from __future__ import annotations

import asyncio
import unicodedata

from app import compiler, evaluator, features
from app.engine import NightState
from app.evaluator import eval_leaf
from app.features import MISSING, compute_facts
from app.sequencer import SessionManager
from app.validator import parse_and_validate
from tests.test_pipeline import CUST, cfg, ev, tr

RESULTS: list[bool] = []


def rep(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


# ------------------------------------------------------------ fake LLM
def leaf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def out(decision, reason, freeze=False, stop=False):
    return {"then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


COMPILED = {  # rule text -> what the LLM would return
    "T-ALWAYS-HOLD": {"when": {"all": []}, **out("HOLD", "MULE_ACTIVITY")},
    "T-ALWAYS-APPROVE": {"when": {"all": []}, **out("APPROVE", "NONE")},
    "T-HOUR": {"when": leaf("txn.hour", "gte", 0), **out("APPROVE", "NONE")},
    "T-OUT10": {"when": leaf("f.out_count_10m", "gte", 99), **out("DECLINE", "ACCOUNT_TAKEOVER")},
    "T-NEVER-STOP": {"when": leaf("event.amount", "gt", 10 ** 12), **out("DECLINE", "CARD_TESTING", stop=True)},
    "T-DECLINE-NOFREEZE": {"when": {"all": []}, **out("DECLINE", "MULE_ACTIVITY")},
    "T-DECLINE-FREEZE": {"when": leaf("event.amount", "gte", 1), **out("DECLINE", "ACCOUNT_TAKEOVER", freeze=True)},
    "T-UNDEFINED": {"when": leaf("UNDEFINED", "gte", 1), **out("DECLINE", "MULE_ACTIVITY")},
}


async def fake_llm(text, deadline):
    if text not in COMPILED:
        raise RuntimeError("all providers failed")
    return COMPILED[text]


def ruleset(*rules, version="V", default=("APPROVE", "NONE")):
    """rules: (id, priority, text, enabled)"""
    return {"version": version, "default": {"decision": default[0], "reason": default[1]},
            "rules": [{"id": i, "priority": p, "enabled": e, "text": t} for i, p, t, e in rules]}


def manager():
    return SessionManager(lambda: NightState(features.compute_facts, evaluator.evaluate, compiler.compile_ruleset))


def start(rules, bal=100000, cap=5, sid="S"):
    c = cfg(bal=bal, cap=cap)
    c["rules"] = rules
    return ev(1, "SESSION_START", sid, config=c)


# ------------------------------------------------------------ Rule Language §1.2
async def rule_order_and_enabled():
    m = manager()
    # Same priority: ties broken by id in code-point order ("R-10" < "R-9", "Z" < "a").
    rs = ruleset(("R-9", 1, "T-ALWAYS-APPROVE", True), ("R-10", 1, "T-ALWAYS-HOLD", True),
                 ("a", 0, "T-ALWAYS-APPROVE", True), ("Z", 0, "T-ALWAYS-APPROVE", True),
                 ("OFF", 0, "T-OUT10", False))
    await m.handle(start(rs))
    _, b = await m.handle(tr(2))
    rep("§1.2 priority ascending, ties by id in code-point order",
        b["matched_rules"] == ["Z", "a", "R-10", "R-9"], str(b["matched_rules"]))
    rep("§1.2 disabled rule skipped completely: not matched, its facts not reported",
        "OFF" not in b["matched_rules"] and "f.out_count_10m" not in b["facts"], str(b["facts"]))


async def stop_semantics():
    m = manager()
    rs = ruleset(("R1", 1, "T-NEVER-STOP", True), ("R2", 2, "T-ALWAYS-HOLD", True))
    await m.handle(start(rs))
    _, b = await m.handle(tr(2))
    rep("§1.2 a stop rule that does not match has no effect",
        (b["decision"], b["matched_rules"]) == ("HOLD", ["R2"]), f"{b['decision']} {b['matched_rules']}")


async def partial_compile_failure():
    m = manager()
    rs = ruleset(("R1", 1, "T-ALWAYS-HOLD", True), ("R2", 2, "T-LLM-CANNOT-DO-THIS", True))
    s, b1 = await m.handle(start(rs))
    _, b = await m.handle(tr(2))
    rep("§1.8 one rule fails to compile: ACK, the rules that compiled are live",
        s == 200 and b1["decision"] == "ACK" and b["matched_rules"] == ["R1"], f"{s} {b['matched_rules']}")


async def undefined_fact_reported_safely():
    m = manager()
    await m.handle(start(ruleset(("R1", 1, "T-UNDEFINED", True))))
    _, b = await m.handle(tr(2))
    rep("§1.6.5 a rule reading something the table lacks never matches; name not echoed",
        b["decision"] == "APPROVE" and b["matched_rules"] == [] and "UNDEFINED" not in b["facts"], str(b))


# ------------------------------------------------------------ Rule Language §1.4 / §1.5
def nfc_and_event_paths():
    composed, decomposed = "café", unicodedata.normalize("NFD", "café")
    assert composed != decomposed

    class Ctx:
        def __init__(self, **v):
            self.v = v

        def get(self, k):
            return self.v.get(k, MISSING)

    hit = eval_leaf(leaf("x", "contains_any", [decomposed.upper()]), Ctx(x="Paid at " + composed))
    rep("§1.4 contains_any applies Unicode NFC to both sides (composed vs decomposed é)", hit is True)

    night = type("N", (), {"history": [], "accounts": {}, "confirmed_fraud": set()})()
    base = tr(2)
    null_memo = compute_facts(night, dict(base, memo=None)).get("event.memo")
    empty_memo = compute_facts(night, dict(base, memo="")).get("event.memo")
    absent = compute_facts(night, base).get("event.memo")
    nested = compute_facts(night, base).get("event.counterparty.bank")
    rep("§1.5 event path: null and absent are missing, \"\" is present, nested path works",
        null_memo is MISSING and absent is MISSING and empty_memo == "" and nested == "b",
        f"{null_memo!r} {absent!r} {empty_memo!r} {nested!r}")


# ------------------------------------------------------------ Problem Statement §6, §8
async def duplicate_after_rules_change():
    m = manager()
    await m.handle(start(ruleset(("R1", 1, "T-ALWAYS-HOLD", True))))
    first = await m.handle(tr(2))
    await m.handle(ev(3, "RULES_UPDATE", rules=ruleset(("R2", 1, "T-ALWAYS-APPROVE", True), version="V2")))
    again = await m.handle(tr(2))
    _, new = await m.handle(tr(4))
    rep("§6 duplicate repeats its first answer even after the rules changed",
        again == first and first[1]["decision"] == "HOLD" and new["matched_rules"] == ["R2"])


async def session_start_duplicates():
    m = manager()
    rs = ruleset(("R1", 1, "T-ALWAYS-APPROVE", True))
    first = await m.handle(start(rs))
    again = await m.handle(start(rs))
    other = await m.handle(start(rs, bal=5))
    rep("§6/§8.4 SESSION_START duplicate -> same ACK; changed payload -> 409 PAYLOAD_MISMATCH",
        first == again == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
        and other == (409, {"error": "PAYLOAD_MISMATCH"}), f"{again} {other}")


async def response_shapes():
    m = manager()
    await m.handle(start(ruleset(("R1", 1, "T-HOUR", True)), bal=1000))
    money = [
        await m.handle(tr(2, amt=10)),                                                    # rules
        await m.handle(tr(3, amt=10 ** 9)),                                               # funds
        await m.handle(ev(4, "SALARY_CREDIT", customer=CUST, account_id="A-1", amount=5, source="X")),  # money in
    ]
    non_money = [await m.handle(ev(5, "SIM_SWAP", customer=CUST)), await m.handle(ev(6, "SESSION_END"))]
    keys = {"decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "explanation"}
    ok_money = all(s == 200 and keys <= b.keys() and isinstance(b["explanation"], str) and b["explanation"]
                   and isinstance(b["balance_after"], int) for s, b in money)
    ok_non = all(b == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
                 for _, b in non_money)
    rep("§8.2 every money response has all fields, an integer balance_after and a non-empty explanation",
        ok_money, str([sorted(b) for _, b in money]))
    rep("§8.2 non-money events: exactly the ACK body, no balance_after", ok_non)
    rep("§8.2 facts only for events that reached the rules ({} at steps 1 and 3)",
        money[0][1]["facts"] == {"txn.hour": 22} and money[1][1]["facts"] == {} and money[2][1]["facts"] == {},
        str([b["facts"] for _, b in money]))


# ------------------------------------------------------------ Problem Statement §10
async def pipeline_order_and_funds_boundary():
    m = manager()
    await m.handle(start(ruleset(("R1", 1, "T-DECLINE-FREEZE", True)), bal=1000))
    _, frz = await m.handle(tr(2, amt=10))
    _, b = await m.handle(tr(3, amt=10 ** 9))
    rep("§10.2 frozen is checked before funds (frozen + too big -> ACCOUNT_FROZEN)",
        frz["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["reason_codes"] == ["ACCOUNT_FROZEN"],
        str(b["reason_codes"]))

    m = manager()
    await m.handle(start(ruleset(("R1", 1, "T-ALWAYS-APPROVE", True)), bal=1000))
    _, exact = await m.handle(tr(2, amt=1000))
    _, over = await m.handle(tr(3, amt=1))
    rep("§10.2 amount equal to the available balance passes; then 1 more is INSUFFICIENT_FUNDS",
        (exact["decision"], exact["balance_after"], over["reason_codes"]) == ("APPROVE", 0, ["INSUFFICIENT_FUNDS"]))


async def freeze_needs_a_freezing_decline():
    m = manager()
    await m.handle(start(ruleset(("R1", 1, "T-DECLINE-NOFREEZE", True), ("R2", 2, "T-DECLINE-FREEZE", True))))
    _, b = await m.handle(tr(2))
    rep("§10.2 step 6: any matched DECLINE rule with freeze -> FREEZE",
        b["decision"] == "DECLINE" and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}])
    m = manager()
    await m.handle(start(ruleset(("R1", 1, "T-DECLINE-NOFREEZE", True))))
    _, b = await m.handle(tr(2))
    _, nxt = await m.handle(tr(3))
    rep("§10.2 step 6: DECLINE without freeze -> no action, account not frozen",
        b["actions"] == [] and nxt["reason_codes"] == ["MULE_ACTIVITY"])


async def verdict_cases():
    m = manager()
    await m.handle(start(ruleset(("R1", 1, "T-ALWAYS-HOLD", True)), bal=10000))
    n = m.sessions["S"].night
    _, h = await m.handle(tr(2, amt=3000))                      # NPSB hold: reserves
    await m.handle(ev(3, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
    after_legit = n.accounts["A-1"].available
    await m.handle(ev(4, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
    rep("§10.4 LEGIT on an external hold captures it; a later FRAUD moves no money but marks the payee",
        h["balance_after"] == 7000 and after_legit == 7000 and n.accounts["A-1"].available == 7000
        and "X-1" in n.confirmed_fraud)

    m = manager()
    c = cfg()
    c["rules"] = ruleset(("R1", 1, "T-ALWAYS-HOLD", True))
    c["gap_timeout_ms"] = 200
    await m.handle(ev(1, "SESSION_START", config=c))
    n = m.sessions["S"].night
    await m.handle(tr(3, amt=1000))                             # seq 2 never comes: given up
    _, v = await m.handle(ev(4, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
    rep("§10.4 verdict on a given-up seq: ACK, no money effect",
        v["decision"] == "ACK" and n.accounts["A-1"].available == 99000)


# ------------------------------------------------------------ Problem Statement §7, §8.4
def validation_extras():
    import json
    from tests.test_validator import event

    def code(**changes):
        return parse_and_validate(json.dumps({**event("TRANSFER"), **changes}).encode())[1]

    got = (code(amount=2 ** 40), code(memo=None), code(memo=""), code(unexpected_field=1),
           code(amount=1.5), code(amount=-3), code(amount=True), code(ts="2026-12-10T22:30:00Z"),
           code(rail="SWIFT"), code(customer=None))
    want = (None, None, None, None,
            "INVALID_FIELD", "INVALID_FIELD", "INVALID_FIELD", "INVALID_FIELD", "INVALID_FIELD", "MISSING_FIELD")
    rep("§7/§8.4 big amount, null/empty memo, extra field valid; 1.5, -3, true, Z-time, bad rail invalid; null = missing",
        got == want, str(got))


async def main():
    real = compiler._compile_text_uncached
    compiler._compile_text_uncached = fake_llm
    try:
        for t in [rule_order_and_enabled, stop_semantics, partial_compile_failure, undefined_fact_reported_safely,
                  duplicate_after_rules_change, session_start_duplicates, response_shapes,
                  pipeline_order_and_funds_boundary, freeze_needs_a_freezing_decline, verdict_cases]:
            await t()
        nfc_and_event_paths()
        validation_extras()
    finally:
        compiler._compile_text_uncached = real
    print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed")
    if not all(RESULTS):
        raise SystemExit(1)


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    asyncio.run(main())
