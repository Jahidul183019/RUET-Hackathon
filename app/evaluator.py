"""Rule evaluator (Rule Language §1.2-1.4; Checklist §7).

Public API (matches app/engine.py):

    result = evaluate(fact_ctx, compiled_ruleset)
        compiled_ruleset: output of compiler.compile_ruleset
                          {"default", "rules": [enabled rules sorted by (priority, id)]}
        result: EvalResult(decision, reason_codes, matched_rules, freeze, facts)

Combining several matched rules (the documents do not define it; team decision,
PLAN.md §3): the most severe decision wins (DECLINE > HOLD > APPROVE);
reason_codes are the reasons of the matched rules whose decision is the
winning one (organiser clarification, 10 Dec 8:31 PM), in evaluation order
without duplicates, leaving out NONE unless nothing else is left.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any

from app.compiler import facts_read
from app.features import MISSING

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


@dataclass
class EvalResult:
    decision: str
    reason_codes: list
    matched_rules: list
    freeze: bool = False
    facts: dict = field(default_factory=dict)


def _same_type(a: Any, b: Any) -> bool:
    """JSON-type equality: booleans are not numbers."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is bool and type(b) is bool
    if isinstance(a, int) and isinstance(b, int):
        return True
    return type(a) is type(b)


def _is_int(v: Any) -> bool:
    return type(v) is int


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(leaf: dict, ctx: Any) -> bool:
    op, value = leaf["op"], leaf.get("value")
    fact = ctx.get(leaf["fact"])
    missing = fact is MISSING or fact is None

    if op == "is_missing":
        return missing
    if missing or isinstance(fact, (dict, list)):
        return False  # missing, null or a type no operator accepts

    if op == "eq":
        return _same_type(fact, value) and fact == value
    if op == "neq":
        return _same_type(fact, value) and fact != value
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_int(fact) and _is_int(value)):
            return False
        return {"gt": fact > value, "gte": fact >= value, "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        found = any(_same_type(fact, v) and fact == v for v in value)
        return found if op == "in" else not found
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list) or not value:
            return False
        f = _norm(fact)
        return any(isinstance(v, str) and _norm(v) in f for v in value)
    return False


def eval_condition(cond: dict, ctx: Any) -> bool:
    if "all" in cond:
        return all(eval_condition(c, ctx) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, ctx) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], ctx)
    return eval_leaf(cond, ctx)


def evaluate(ctx: Any, ruleset: dict) -> EvalResult:
    rules = ruleset.get("rules", [])
    default = ruleset.get("default") or {"decision": "APPROVE", "reason": "NONE"}

    # facts: every built-in fact and feature an enabled rule reads, null if missing
    facts = {}
    for name in facts_read(rules):
        v = ctx.get(name)
        facts[name] = None if v is MISSING else v

    matched = []
    for rule in rules:  # already enabled-only and sorted by (priority, id)
        if eval_condition(rule["when"], ctx):
            matched.append(rule)
            if rule["stop"]:
                break

    if not matched:
        return EvalResult(default["decision"], [default["reason"]], [], False, facts)

    decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
    reasons: list[str] = []
    for r in matched:
        if r["then"]["decision"] != decision:
            continue  # only the rules with the winning decision give reasons
        code = r["then"]["reason"]
        if code != "NONE" and code not in reasons:
            reasons.append(code)
    freeze = decision == "DECLINE" and any(
        r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched
    )
    return EvalResult(decision, reasons or ["NONE"], [r["id"] for r in matched], freeze, facts)


__all__ = ["EvalResult", "evaluate", "eval_condition", "eval_leaf"]
