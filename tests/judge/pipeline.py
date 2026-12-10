"""Judge suite 2: the money pipeline with LLM-compiled rules, against expected answers
worked out by hand from Problem Statement §10 (not from our engine).

Covers hold capacity per Dhaka hour, analyst verdicts (FRAUD/LEGIT, repeated, non-hold,
future seq), confirmed-fraud payees, freeze and frozen accounts, money-in into a frozen
account, INTERNAL transfers (approved and held), exact-balance spends, NONE handling,
default decisions, RULES_UPDATE replacing rules, duplicates after a rules change, and a
ruleset that cannot be compiled (422, previous rules stay). Uses 6 short rule texts.

    python -m tests.judge.pipeline [BASE_URL]
"""
import asyncio
from .common import *

R_HOLD = "If the amount is 50000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."
R_FRZ = "If the amount is 150000 Taka or more, decline it as an account takeover, freeze the account, and keep checking the rest."
R_CF = "If the analysts have confirmed the payee as a fraudster, decline it as mule activity and don't check any further rules."
R_SCAM = "If the amount is 50000 Taka or more, decline it as a social engineering scam and keep checking the rest."
R_NONE = "Approve it with no fraud reason and keep checking the rest when the amount is 100 Taka or more."
R_BAD = "Purple elephants hum quietly whenever the moon is a spreadsheet."
CF = "counterparty.confirmed_fraud"
FREEZE = lambda a: [{"type": "FREEZE", "account_id": a}]


async def scenario_a(j):
    print("-- A: hold capacity, verdicts, confirmed-fraud payee (cap 1/hour)")
    s = sid("A")
    j.expect("start (2 rules compile)", await j.post(start(s, accounts=((1, 200000),), cap=1, rules=ruleset(R_HOLD, R_CF))), 200, **ACK)
    j.expect("small transfer -> APPROVE, facts has confirmed_fraud=false", await j.post(transfer(s, 2, 1, 1000)), 200,
             decision="APPROVE", reason_codes=["NONE"], matched_rules=[], actions=[], balance_after=199000, facts={CF: False})
    j.expect("60000 -> HOLD, reserves", await j.post(transfer(s, 3, 5, 60000)), 200,
             decision="HOLD", reason_codes=["MULE_ACTIVITY"], matched_rules=["R-1"], balance_after=139000)
    j.expect("70000 same hour, cap used -> APPROVE HOLD_CAPACITY_EXCEEDED, rules kept", await j.post(transfer(s, 4, 10, 70000, to="X-8")), 200,
             decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"], matched_rules=["R-1"], balance_after=69000)
    j.expect("FRAUD verdict on the hold -> ACK", await j.post(verdict(s, 5, 12, 3, "FRAUD")), 200, **ACK)
    j.expect("bill pay shows the 60000 released; facts null on non-transfer", await j.post(bill(s, 6, 13, 1)), 200,
             decision="APPROVE", balance_after=128999, facts={CF: None})
    j.expect("transfer to the confirmed fraudster -> DECLINE by stop rule", await j.post(transfer(s, 7, 15, 100)), 200,
             decision="DECLINE", reason_codes=["MULE_ACTIVITY"], matched_rules=["R-2"], actions=[], balance_after=128999, facts={CF: True})
    j.expect("new Dhaka hour 23:05 -> HOLD again", await j.post(transfer(s, 8, 65, 60000, to="X-7")), 200,
             decision="HOLD", balance_after=68999)
    j.expect("LEGIT verdict -> ACK", await j.post(verdict(s, 9, 66, 8, "LEGIT")), 200, **ACK)
    j.expect("repeat FRAUD on the resolved hold -> ACK", await j.post(verdict(s, 10, 67, 8, "FRAUD")), 200, **ACK)
    j.expect("LEGIT captured, repeat changed nothing", await j.post(bill(s, 11, 68, 1)), 200, balance_after=68998)
    j.expect("verdict on an approved event / future seq -> ACK", await j.post(verdict(s, 12, 69, 2, "FRAUD")), 200, **ACK)
    j.expect("verdict on a future seq -> ACK", await j.post(verdict(s, 13, 70, 99, "LEGIT")), 200, **ACK)
    j.expect("no money effect from those", await j.post(bill(s, 14, 71, 1)), 200, balance_after=68997)
    j.expect("23:59, hour 23 cap used -> HOLD_CAPACITY_EXCEEDED", await j.post(transfer(s, 15, 119, 60000, to="X-6")), 200,
             decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"], balance_after=8997)
    j.expect("00:00 next day (new hour) but funds short -> INSUFFICIENT_FUNDS, no rules", await j.post(transfer(s, 16, 120, 60000, to="X-5")), 200,
             decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"], matched_rules=[], actions=[], balance_after=8997)


async def scenario_b(j):
    print("-- B: freeze, frozen account, money in")
    s = sid("B")
    await j.post(start(s, accounts=((1, 500000), (2, 1000)), rules=ruleset(R_HOLD, R_FRZ, R_CF)))
    first = await j.post(transfer(s, 2, 1, 200000, to="X-1"))
    j.expect("HOLD + freeze DECLINE -> DECLINE, both reasons in order, FREEZE", first, 200, decision="DECLINE",
             reason_codes=["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"], matched_rules=["R-1", "R-2"], actions=FREEZE("A-1"),
             balance_after=500000, facts={CF: False})
    j.expect("frozen -> DECLINE ACCOUNT_FROZEN", await j.post(bill(s, 3, 2, 10)), 200,
             decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"], matched_rules=[], actions=[], balance_after=500000)
    j.expect("salary into frozen account -> credited", await j.post(salary(s, 4, 3, 5000)), 200,
             decision="APPROVE", reason_codes=["NONE"], matched_rules=[], actions=[], balance_after=505000)
    j.expect("frozen checked before funds", await j.post(transfer(s, 5, 4, 900000)), 200, reason_codes=["ACCOUNT_FROZEN"])
    j.check("duplicate of the freezing event -> identical answer", (await j.post({**transfer(s, 2, 1, 200000, to="X-1"), "received_at": T(30)})) == first)
    j.expect("other account unaffected", await j.post(bill(s, 6, 5, 100, acct=2)), 200, decision="APPROVE", balance_after=900)
    j.expect("INTERNAL into the frozen account -> APPROVE", await j.post(transfer(s, 7, 6, 500, to="A-1", acct=2, rail="INTERNAL")), 200,
             decision="APPROVE", balance_after=400)
    j.expect("frozen account was credited", await j.post(salary(s, 8, 7, 1)), 200, balance_after=505501)


async def scenario_c(j):
    print("-- C: INTERNAL held then LEGIT, exact-balance spend")
    s = sid("C")
    await j.post(start(s, accounts=((1, 100000), (2, 0)), rules=ruleset(R_HOLD)))
    j.expect("INTERNAL 60000 -> HOLD", await j.post(transfer(s, 2, 1, 60000, to="A-2", rail="INTERNAL")), 200, decision="HOLD", balance_after=40000)
    j.expect("receiver not credited while held", await j.post(salary(s, 3, 2, 1, acct=2)), 200, balance_after=1)
    await j.post(verdict(s, 4, 3, 2, "LEGIT"))
    j.expect("LEGIT credits the INTERNAL receiver", await j.post(salary(s, 5, 4, 1, acct=2)), 200, balance_after=60002)
    j.expect("INTERNAL back 1000 -> APPROVE", await j.post(transfer(s, 6, 5, 1000, to="A-1", acct=2, rail="INTERNAL")), 200, decision="APPROVE", balance_after=59002)
    j.expect("sender side credited", await j.post(salary(s, 7, 6, 1)), 200, balance_after=41001)
    j.expect("spend exactly the balance -> APPROVE 0", await j.post(bill(s, 8, 7, 41001)), 200, decision="APPROVE", balance_after=0)
    j.expect("then 1 Taka -> INSUFFICIENT_FUNDS", await j.post(bill(s, 9, 8, 1)), 200, decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"], balance_after=0)


async def scenario_d(j):
    print("-- D: RULES_UPDATE, duplicates after a change, 422")
    s = sid("D")
    await j.post(start(s, accounts=((1, 1000000),), rules=ruleset(R_HOLD)))
    held = await j.post(transfer(s, 2, 1, 60000))
    j.expect("old rules -> HOLD", held, 200, decision="HOLD")
    j.expect("RULES_UPDATE -> ACK", await j.post(env(s, 3, "RULES_UPDATE", 2, rules=ruleset(R_SCAM, version="v2"))), 200, **ACK)
    j.check("duplicate of seq 2 after the change -> stored HOLD", (await j.post(transfer(s, 2, 1, 60000))) == held)
    j.expect("new rules -> DECLINE scam", await j.post(transfer(s, 4, 3, 60000)), 200, decision="DECLINE",
             reason_codes=["SOCIAL_ENGINEERING_SCAM"], matched_rules=["R-1"], actions=[], balance_after=940000)
    off = ruleset({"id": "R-9", "priority": 1, "enabled": False, "text": R_CF}, version="v3")
    j.expect("RULES_UPDATE with only a disabled rule -> ACK", await j.post(env(s, 5, "RULES_UPDATE", 4, rules=off)), 200, **ACK)
    st, b = await j.post(transfer(s, 6, 5, 60000))
    j.expect("no enabled rule -> APPROVE, facts empty", (st, b), 200, decision="APPROVE", matched_rules=[], balance_after=880000)
    j.check("facts {} or absent when no enabled rule reads anything", b.get("facts") in ({}, None), str(b.get("facts")))
    bad = await j.post(env(s, 7, "RULES_UPDATE", 6, rules=ruleset(R_BAD, version="v4")))
    j.check("nonsense ruleset -> 422 COMPILATION_FAILED, or ACK with a rule that never matches", bad in ((422, {"error": "COMPILATION_FAILED"}), (200, ACK)), str(bad))
    j.check("duplicate of the 422 -> same 422", (await j.post(env(s, 7, "RULES_UPDATE", 6, rules=ruleset(R_BAD, version="v4")))) == bad)
    j.expect("previous (empty) ruleset stays", await j.post(transfer(s, 8, 7, 60000)), 200, decision="APPROVE", balance_after=820000)


async def scenario_e(j):
    print("-- E: NONE handling, default decision")
    s = sid("E")
    await j.post(start(s, accounts=((1, 1000000),), rules=ruleset(R_NONE, R_HOLD, default={"decision": "DECLINE", "reason": "MULE_ACTIVITY"})))
    j.expect("APPROVE-NONE + HOLD matched -> HOLD, NONE dropped", await j.post(transfer(s, 2, 1, 60000)), 200,
             decision="HOLD", reason_codes=["MULE_ACTIVITY"], matched_rules=["R-1", "R-2"])
    j.expect("only the NONE rule -> APPROVE [NONE]", await j.post(transfer(s, 3, 2, 200)), 200,
             decision="APPROVE", reason_codes=["NONE"], matched_rules=["R-1"], balance_after=939800)
    j.expect("nothing matched -> default DECLINE MULE_ACTIVITY", await j.post(transfer(s, 4, 3, 50)), 200,
             decision="DECLINE", reason_codes=["MULE_ACTIVITY"], matched_rules=[], actions=[], balance_after=939800)
    j.expect("money in skips rules and default", await j.post(salary(s, 5, 4, 10)), 200, decision="APPROVE", reason_codes=["NONE"], balance_after=939810)
    s2 = sid("E2")
    r = await j.post(start(s2, accounts=((1, 5000),), rules=ruleset(R_BAD, default={"decision": "HOLD", "reason": "NONE"})))
    j.check("nonsense SESSION_START -> 422, or ACK with a rule that never matches", r in ((422, {"error": "COMPILATION_FAILED"}), (200, ACK)), str(r))
    j.expect("night exists; default HOLD used", await j.post(transfer(s2, 2, 1, 100)), 200, decision="HOLD", reason_codes=["NONE"], matched_rules=[], balance_after=4900)


async def main():
    j = Judge("pipeline")
    await scenario_a(j)
    await asyncio.gather(scenario_b(j), scenario_c(j), scenario_e(j))
    await scenario_d(j)
    return await j.close()

if __name__ == "__main__":
    ok = asyncio.run(main()); raise SystemExit(0 if ok else 1)
