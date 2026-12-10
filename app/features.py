"""Built-in facts and features (Rule Language §1.5, §1.6, §2; Checklist §5-6).

Public API (matches app/engine.py):

    ctx = compute_facts(night, event)   # lazy, memoised fact resolver
    ctx.get("f.out_count_10m")          # value, or MISSING

`night` needs:
    night.history          list of valid, non-duplicate, processed events in seq
                           order, NOT including the current event
    night.accounts         {account_id: obj with .available}  (available balance)
    night.confirmed_fraud  set of payee account ids with a FRAUD verdict
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from typing import Any, Callable

from app.keywords import BUILTIN_NAMES, EVENT_FIELD_NAMES, FEATURE_NAMES, UNDEFINED


class _Missing:
    """A fact that is missing or does not apply. Reported as null in `facts`."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()

MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
OUT4 = MONEY_OUT


# ---------------------------------------------------------------- helpers
@lru_cache(maxsize=65536)
def epoch(ts: str) -> float:
    """Seconds since epoch of 'YYYY-MM-DDTHH:MM:SS+06:00'."""
    return datetime.fromisoformat(ts).timestamp()


def get_path(event: dict, path: str) -> Any:
    """Dotted-path lookup; absent or null -> MISSING. '' is present."""
    cur: Any = event
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


def _typed(v: Any) -> tuple:
    """Key for 'different values; values of different types differ'."""
    return (type(v).__name__, v if not isinstance(v, (list, dict)) else repr(v))


# ---------------------------------------------------------------- feature table
@dataclass(frozen=True)
class Feature:
    kind: str                       # count | sum | max | distinct | last | mins_since
    types: frozenset                # event types that count
    key: str                        # path shared with the current event
    window: int | None = None       # minutes; None = whole night
    include_current: bool = False   # "the current event also counts if it qualifies"
    field: str | None = None        # amount for sum/max, value for distinct/last
    where: Callable[[dict], bool] | None = None


def _fs(*types):
    return frozenset(types)


def _failed(e):
    return e.get("success") is False


def _succeeded(e):
    return e.get("success") is True


def _amount_at_least(n):
    return lambda e: type(e.get("amount")) is int and e["amount"] >= n


def _amount_at_most(n):
    return lambda e: type(e.get("amount")) is int and e["amount"] <= n


def _first_seen_missing(e):
    return get_path(e, "counterparty.first_seen") is MISSING


FEATURES: dict[str, Feature] = {
    "f.agents_90m": Feature("distinct", _fs("MFS_CASHOUT"), "account_id", 90, True, "agent_id"),
    "f.bills_20m": Feature("count", _fs("BILL_PAY"), "account_id", 20),
    "f.card_30m": Feature("count", _fs("CARD_TXN"), "card_id", 30),
    "f.card_cnt_5m": Feature("count", _fs("CARD_TXN"), "card_id", 5),
    "f.card_count_10m": Feature("count", _fs("CARD_TXN"), "card_id", 10),
    "f.card_max_120m": Feature("max", _fs("CARD_TXN"), "card_id", 120, True, "amount"),
    "f.card_max_30m": Feature("max", _fs("CARD_TXN"), "card_id", 30, False, "amount"),
    "f.card_txn_15m": Feature("count", _fs("CARD_TXN"), "card_id", 15),
    "f.cash_count_60m": Feature("count", _fs("MFS_CASHOUT"), "customer.id", 60),
    "f.cash_max_45m": Feature("max", _fs("MFS_CASHOUT"), "account_id", 45, False, "amount"),
    "f.cashouts_10m": Feature("count", _fs("MFS_CASHOUT"), "account_id", 10),
    "f.cp_senders_30m": Feature("distinct", _fs("TRANSFER"), "counterparty.account_id", 30, True, "account_id"),
    "f.cust_amt_60m": Feature("sum", _fs("TRANSFER", "LOGIN"), "customer.id", 60, False, "amount"),
    "f.dev_big_60m": Feature("count", _fs("TRANSFER", "MFS_CASHOUT"), "device_id", 60, where=_amount_at_least(10000)),
    "f.dev_fail_30m": Feature("count", _fs("LOGIN"), "device_id", 30, where=_failed),
    "f.dev_people_60m": Feature("distinct", _fs("LOGIN", "TRANSFER"), "device_id", 60, False, "customer.id"),
    "f.devices_60m": Feature("distinct", _fs("LOGIN"), "customer.id", 60, False, "device_id"),
    "f.failed_25m": Feature("count", _fs("LOGIN"), "customer.id", 25, where=_failed),
    "f.last_memo": Feature("last", _fs("TRANSFER"), "account_id", field="memo"),
    "f.last_out_memo": Feature("last", _fs("TRANSFER", "MFS_CASHOUT"), "account_id", field="memo"),
    "f.last_reset_method": Feature("last", _fs("PASSWORD_RESET"), "customer.id", field="method"),
    "f.mins_since_device_change": Feature("mins_since", _fs("DEVICE_CHANGE"), "customer.id"),
    "f.mins_since_fail": Feature("mins_since", _fs("LOGIN"), "customer.id", where=_failed),
    "f.mins_since_login": Feature("mins_since", _fs("LOGIN"), "customer.id", where=_succeeded),
    "f.mins_since_out": Feature("mins_since", OUT4, "account_id"),
    "f.mins_since_reset": Feature("mins_since", _fs("PASSWORD_RESET"), "customer.id"),
    "f.mins_since_sim_swap": Feature("mins_since", _fs("SIM_SWAP"), "customer.id"),
    "f.new_device": Feature("last", _fs("DEVICE_CHANGE"), "customer.id", field="new_device_id"),
    "f.out_cnt_60m": Feature("count", OUT4, "account_id", 60),
    "f.out_new_sum_90m": Feature("sum", _fs("TRANSFER"), "account_id", 90, False, "amount", _first_seen_missing),
    "f.out_sum_30m_inc": Feature("sum", OUT4, "account_id", 30, True, "amount"),
    "f.payers_60m": Feature("distinct", _fs("TRANSFER"), "counterparty.account_id", 60, False, "account_id"),
    "f.senders_15m": Feature("distinct", _fs("TRANSFER"), "counterparty.account_id", 15, True, "account_id"),
    "f.senders_to_cp_60m": Feature("distinct", _fs("TRANSFER"), "counterparty.account_id", 60, True, "account_id"),
    "f.small_card_10m": Feature("count", _fs("CARD_TXN"), "card_id", 10, where=_amount_at_most(100)),
    "f.tr_max_60m": Feature("max", _fs("TRANSFER"), "account_id", 60, False, "amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = Feature("count", _fs("LOGIN"), "customer.id", _n, where=_failed)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = Feature("count", OUT4, "account_id", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = Feature("sum", OUT4, "account_id", _n, False, "amount")

assert set(FEATURES) == FEATURE_NAMES, set(FEATURES) ^ FEATURE_NAMES


def compute_feature(feat: Feature, history: list[dict], event: dict) -> Any:
    key_val = get_path(event, feat.key)
    if key_val is MISSING:
        return MISSING  # the current event has no value at the feature's key
    t = epoch(event["ts"])
    lo = t - feat.window * 60 if feat.window is not None else None
    want = _typed(key_val)

    def qualifies(e: dict, check_window: bool) -> bool:
        if e.get("type") not in feat.types:
            return False
        kv = get_path(e, feat.key)
        if kv is MISSING or _typed(kv) != want:
            return False
        if feat.where is not None and not feat.where(e):
            return False
        if check_window and lo is not None:
            te = epoch(e["ts"])
            if te < lo or te > t:
                return False
        return True

    if feat.kind in ("last", "mins_since"):
        for e in reversed(history):
            if qualifies(e, check_window=False):
                if feat.kind == "last":
                    return get_path(e, feat.field)
                return int((t - epoch(e["ts"])) // 60)
        return MISSING

    events = [e for e in history if qualifies(e, check_window=True)]
    if feat.include_current and qualifies(event, check_window=True):
        events.append(event)

    if feat.kind == "count":
        return len(events)
    if feat.kind == "sum":
        return sum(e["amount"] for e in events if type(e.get("amount")) is int)
    if feat.kind == "max":
        amounts = [e["amount"] for e in events if type(e.get("amount")) is int]
        return max(amounts) if amounts else MISSING
    if feat.kind == "distinct":
        vals = {_typed(v) for v in (get_path(e, feat.field) for e in events) if v is not MISSING}
        return len(vals)
    raise ValueError(feat.kind)


# ---------------------------------------------------------------- built-in facts
def compute_builtin(name: str, night: Any, event: dict) -> Any:
    etype = event.get("type")
    money_out = etype in MONEY_OUT
    transfer = etype == "TRANSFER"

    if name == "account.balance":
        if not money_out:
            return MISSING
        acct = night.accounts.get(event.get("account_id"))
        return acct.available if acct is not None else MISSING
    if name == "txn.hour":
        return int(event["ts"][11:13]) if money_out else MISSING
    if name == "txn.geo_is_home":
        if not money_out:
            return MISSING
        geo, home = get_path(event, "geo"), get_path(event, "customer.home_geo")
        if geo is MISSING:
            return MISSING
        return home is not MISSING and geo == home
    if name == "txn.amount_pct_of_monthly_avg":
        if not money_out:
            return MISSING
        avg = get_path(event, "customer.avg_monthly_out")
        avg = avg if type(avg) is int else 0
        return (event["amount"] * 100) // max(1, avg)

    if not transfer:
        return MISSING
    first_seen = get_path(event, "counterparty.first_seen")
    cp = get_path(event, "counterparty.account_id")
    if name == "counterparty.is_new":
        return first_seen is MISSING
    if name == "counterparty.first_seen_days":
        if first_seen is MISSING:
            return MISSING
        return (date.fromisoformat(event["ts"][:10]) - date.fromisoformat(first_seen)).days
    if name == "counterparty.confirmed_fraud":
        return cp in night.confirmed_fraud
    if name == "counterparty.mins_since_beneficiary_add":
        cust = get_path(event, "customer.id")
        t = epoch(event["ts"])
        for e in reversed(night.history):
            if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, "customer.id") == cust
                    and get_path(e, "beneficiary.account_id") == cp):
                return int((t - epoch(e["ts"])) // 60)
        return MISSING
    raise KeyError(name)


# ---------------------------------------------------------------- context
class FactContext:
    """Lazy, memoised resolver for every keyword of one event."""

    def __init__(self, night: Any, event: dict) -> None:
        self.night = night
        self.event = event
        self._memo: dict[str, Any] = {}

    def get(self, name: str) -> Any:
        if name in self._memo:
            return self._memo[name]
        if name in EVENT_FIELD_NAMES:
            v = get_path(self.event, name[len("event."):])
        elif name in BUILTIN_NAMES:
            v = compute_builtin(name, self.night, self.event)
        elif name in FEATURES:
            v = compute_feature(FEATURES[name], self.night.history, self.event)
        else:  # UNDEFINED or anything the table does not define
            v = MISSING
        self._memo[name] = v
        return v


def compute_facts(night: Any, event: dict) -> FactContext:
    return FactContext(night, event)


__all__ = ["MISSING", "FactContext", "compute_facts", "compute_feature", "compute_builtin", "UNDEFINED"]
