"""Offline tests for app/features.py and app/evaluator.py (no LLM calls).

    python -m tests.test_features_evaluator
"""

import json
from pathlib import Path
from types import SimpleNamespace

from app.evaluator import eval_leaf, evaluate
from app.features import MISSING, compute_facts

ROOT = Path(__file__).resolve().parent.parent
FAILS: list[str] = []


def check(name, got, expected):
    if got != expected or type(got) is not type(expected):
        FAILS.append(f"{name}: got {got!r}, expected {expected!r}")


def night(history, balances=None, fraud=()):
    accts = {k: SimpleNamespace(available=v) for k, v in (balances or {}).items()}
    return SimpleNamespace(history=history, accounts=accts, confirmed_fraud=set(fraud))


def ts(hh, mm, ss=0):
    return f"2026-12-10T{hh:02d}:{mm:02d}:{ss:02d}+06:00"


CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}


def tr(seq, t, amount=1000, cp="X-1", acct="A-1", first_seen=None, **kw):
    return {"session_id": "S", "seq": seq, "type": "TRANSFER", "ts": t, "customer": CUST, "account_id": acct,
            "amount": amount, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}, **kw}


# ---------------------------------------------------------------- Night 0, seq 6
def test_night0():
    data = json.loads((ROOT / "problem_set" / "Night_Watch_Night_0.json").read_text())
    events = {d["event"]["seq"]: d["event"] for d in data["deliveries"]}
    expected = next(d["body"] for d in data["deliveries"] if d["event"]["seq"] == 6)
    history = [events[s] for s in (1, 2, 3, 4, 5)]
    n = night(history, {"A-113": 80000})
    ruleset = {"default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
        {"id": "R-ATO-02", "priority": 10, "when": {"all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
                     {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
         "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True},
        {"id": "R-ATO-03", "priority": 20, "when": {"all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
         "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
    ]}
    r = evaluate(compute_facts(n, events[6]), ruleset)
    check("night0.decision", r.decision, expected["decision"])
    check("night0.reason_codes", r.reason_codes, expected["reason_codes"])
    check("night0.matched_rules", r.matched_rules, expected["matched_rules"])
    check("night0.freeze", r.freeze, False)
    check("night0.facts", r.facts, expected["facts"])


# ---------------------------------------------------------------- operators
class Ctx:
    def __init__(self, **facts):
        self.facts = facts

    def get(self, name):
        return self.facts.get(name, MISSING)


def leaf(fact, op, value=None, **facts):
    return eval_leaf({"fact": fact, "op": op, "value": value}, Ctx(**facts))


def test_operators():
    check("bool is not number (eq 1)", leaf("x", "eq", 1, x=True), False)
    check("number is not bool (eq true)", leaf("x", "eq", True, x=1), False)
    check("eq string exact", leaf("x", "eq", "Cash", x="cash"), False)
    check("eq null never true", leaf("x", "eq", None, x="a"), False)
    check("neq type mismatch false", leaf("x", "neq", "5", x=5), False)
    check("neq missing false", leaf("x", "neq", 5), False)
    check("neq true", leaf("x", "neq", 4, x=5), True)
    check("gte bool fact false", leaf("x", "gte", 0, x=True), False)
    check("gte string false", leaf("x", "gte", 1, x="5"), False)
    check("gte boundary", leaf("x", "gte", 5, x=5), True)
    check("gt boundary", leaf("x", "gt", 5, x=5), False)
    check("lte negative", leaf("x", "lte", -5, x=-5), True)
    check("big int", leaf("x", "gt", 2**40, x=2**41), True)
    check("in empty", leaf("x", "in", [], x="a"), False)
    check("not_in empty", leaf("x", "not_in", [], x="a"), True)
    check("in type mismatch", leaf("x", "in", ["1"], x=1), False)
    check("not_in type mismatch", leaf("x", "not_in", ["1"], x=1), True)
    check("not_in missing false", leaf("x", "not_in", ["a"]), False)
    check("contains NFC+case", leaf("x", "contains_any", ["PRIZE"], x="won a prize!"), True)
    check("contains bangla", leaf("x", "contains_any", ["পুরস্কার"], x="আপনার পুরস্কার"), True)
    check("contains empty list", leaf("x", "contains_any", [], x="abc"), False)
    check("contains empty string", leaf("x", "contains_any", [""], x="abc"), True)
    check("contains non-string", leaf("x", "contains_any", ["1"], x=1), False)
    check("contains on missing", leaf("x", "contains_any", ["a"]), False)
    check("is_missing missing", leaf("x", "is_missing"), True)
    check("is_missing present", leaf("x", "is_missing", x=""), False)
    check("undefined reads missing", leaf("UNDEFINED", "gte", 0), False)
    check("not over missing", eval_leaf_not(), True)


def eval_leaf_not():
    from app.evaluator import eval_condition
    return eval_condition({"not": {"fact": "x", "op": "eq", "value": 1}}, Ctx())


# ---------------------------------------------------------------- combining rules
def test_combining():
    rs = {"default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
        {"id": "A", "priority": 1, "when": {"all": []}, "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False},
        {"id": "B", "priority": 2, "when": {"all": []}, "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True}, "stop": False},
        {"id": "C", "priority": 3, "when": {"all": []}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": True},
        {"id": "D", "priority": 4, "when": {"all": []}, "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False},
    ]}
    r = evaluate(Ctx(), rs)
    check("combine.decision", r.decision, "DECLINE")
    check("combine.reasons (winning decision only)", r.reason_codes, ["CARD_TESTING"])

    def rule(i, d, reason):
        return {"id": i, "priority": 1, "when": {"all": []}, "then": {"decision": d, "reason": reason, "freeze": False}, "stop": False}

    for name, rules, want in [
        ("reasons: HOLD rule left out under DECLINE",
         [rule("A", "HOLD", "MULE_ACTIVITY"), rule("B", "DECLINE", "NONE"), rule("C", "DECLINE", "CARD_TESTING")], ("DECLINE", ["CARD_TESTING"])),
        ("reasons: NONE dropped beside a real reason",
         [rule("A", "HOLD", "NONE"), rule("B", "HOLD", "MULE_ACTIVITY")], ("HOLD", ["MULE_ACTIVITY"])),
        ("reasons: winning rules only say NONE",
         [rule("A", "HOLD", "MULE_ACTIVITY"), rule("B", "DECLINE", "NONE")], ("DECLINE", ["NONE"])),
        ("reasons: APPROVE loses to HOLD",
         [rule("A", "APPROVE", "NONE"), rule("B", "HOLD", "SOCIAL_ENGINEERING_SCAM")], ("HOLD", ["SOCIAL_ENGINEERING_SCAM"])),
    ]:
        r2 = evaluate(Ctx(), {"default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rules})
        check(name, (r2.decision, r2.reason_codes, r2.matched_rules), (want[0], want[1], [x["id"] for x in rules]))
    check("combine.matched (stop at C)", r.matched_rules, ["A", "B", "C"])
    check("combine.freeze", r.freeze, True)
    r = evaluate(Ctx(), {"default": {"decision": "HOLD", "reason": "MULE_ACTIVITY"}, "rules": []})
    check("default", (r.decision, r.reason_codes, r.matched_rules), ("HOLD", ["MULE_ACTIVITY"], []))


# ---------------------------------------------------------------- features
def feat(name, history, event, **kw):
    return compute_facts(night(history, **kw), event).get(name)


def test_features():
    cur = tr(10, ts(23, 30))
    # window includes both ends: exactly 10 minutes before counts, 10m01s does not
    check("out_count_10m edge", feat("f.out_count_10m", [tr(1, ts(23, 19, 59)), tr(2, ts(23, 20))], cur), 1)
    # current event never counts in out_count, but does in out_sum_30m_inc
    check("out_sum_30m excl", feat("f.out_sum_30m", [tr(1, ts(23, 10), 500)], cur), 500)
    check("out_sum_30m_inc incl", feat("f.out_sum_30m_inc", [tr(1, ts(23, 10), 500)], cur), 1500)
    # different account does not count
    check("other account", feat("f.out_count_30m", [tr(1, ts(23, 25), acct="A-2")], cur), 0)
    # distinct senders to payee, +cur
    hist = [tr(1, ts(23, 20), acct="A-2"), tr(2, ts(23, 21), acct="A-3"), tr(3, ts(23, 22), acct="A-2")]
    check("senders_15m +cur", feat("f.senders_15m", hist, cur), 3)
    check("payers_60m excl", feat("f.payers_60m", hist, cur), 2)
    # key missing on current event -> missing (card feature on a transfer)
    check("card feature on transfer", feat("f.card_30m", [], cur), MISSING)
    check("max none -> missing", feat("f.tr_max_60m", [], cur), MISSING)
    check("max", feat("f.tr_max_60m", [tr(1, ts(23, 0), 7000), tr(2, ts(23, 5), 3000)], cur), 7000)
    # mins since: floor
    swap = {"seq": 1, "type": "SIM_SWAP", "ts": ts(23, 0, 30), "customer": CUST}
    check("mins_since floor", feat("f.mins_since_sim_swap", [swap], cur), 29)
    check("mins_since none", feat("f.mins_since_sim_swap", [], cur), MISSING)
    # last memo: latest transfer without memo -> missing
    check("last_memo latest has none", feat("f.last_memo", [tr(1, ts(23, 0), memo="hi"), tr(2, ts(23, 1))], cur), MISSING)
    check("last_memo", feat("f.last_memo", [tr(1, ts(23, 0), memo="hi")], cur), "hi")
    # failed logins
    fl = lambda s, t, ok: {"seq": s, "type": "LOGIN", "ts": t, "customer": CUST, "device_id": "D-1", "geo": "Dhaka", "success": ok}
    check("failed_logins_20m", feat("f.failed_logins_20m", [fl(1, ts(23, 5), False), fl(2, ts(23, 15), False), fl(3, ts(23, 16), True)], cur), 1)
    check("dev_fail_30m", feat("f.dev_fail_30m", [fl(1, ts(23, 5), False)], cur), 1)
    # built-ins
    check("account.balance", feat("account.balance", [], cur, balances={"A-1": 4242}), 4242)
    check("txn.hour", feat("txn.hour", [], cur), 23)
    check("geo_is_home false", feat("txn.geo_is_home", [], cur), False)
    check("pct", feat("txn.amount_pct_of_monthly_avg", [], tr(10, ts(23, 30), 45001)), 150)
    check("is_new", feat("counterparty.is_new", [], cur), True)
    check("first_seen_days", feat("counterparty.first_seen_days", [], tr(10, ts(23, 30), first_seen="2026-12-01")), 9)
    check("confirmed_fraud", feat("counterparty.confirmed_fraud", [], cur, fraud={"X-1"}), True)
    login = fl(11, ts(23, 30), False)
    check("is_new on login missing", feat("counterparty.is_new", [], login), MISSING)
    check("balance on login missing", feat("account.balance", [], login), MISSING)
    ben = {"seq": 1, "type": "BENEFICIARY_ADD", "ts": ts(23, 21, 40), "customer": CUST,
           "beneficiary": {"account_id": "X-1", "bank": "B", "name": "N"}}
    check("mins_since_beneficiary_add", feat("counterparty.mins_since_beneficiary_add", [ben], cur), 8)


if __name__ == "__main__":
    for t in (test_night0, test_operators, test_combining, test_features):
        t()
    if FAILS:
        print("\n".join("FAIL " + f for f in FAILS))
        print(f"\n{len(FAILS)} failure(s)")
        raise SystemExit(1)
    print("all features/evaluator tests passed")
