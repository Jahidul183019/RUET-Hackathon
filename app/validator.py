"""Strict request validation for the Night Watch HTTP API."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any, Mapping


EVENT_TYPES = {
    "SESSION_START",
    "RULES_UPDATE",
    "SESSION_END",
    "LOGIN",
    "SIM_SWAP",
    "DEVICE_CHANGE",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
    "ANALYST_VERDICT",
}

CUSTOMER_FIELDS = {
    "id": "string",
    "segment": "segment",
    "age_band": "age_band",
    "account_age_days": "integer",
    "last_active_days": "integer",
    "avg_monthly_out": "integer",
    "home_geo": "string",
}
COUNTERPARTY_FIELDS = {"account_id": "string", "bank": "string", "name": "string"}
BENEFICIARY_FIELDS = {"account_id": "string", "bank": "string", "name": "string"}
MERCHANT_FIELDS = {"id": "string", "category": "string", "country": "string"}
CONFIG_FIELDS = {
    "night_start": "timestamp",
    "night_end": "timestamp",
    "hold_capacity_per_hour": "integer",
    "gap_timeout_ms": "integer",
    "accounts": "accounts",
    "rules": "object",
}
ACCOUNT_FIELDS = {"account_id": "string", "customer_id": "string", "balance": "integer"}

# Required top-level fields by event type. `type` selects the schema, and memo is
# deliberately absent because it is optional and nullable.
EVENT_FIELDS = {
    "SESSION_START": {"config": "object"},
    "RULES_UPDATE": {"rules": "object"},
    "SESSION_END": {},
    "LOGIN": {"customer": "object", "device_id": "string", "geo": "string", "success": "boolean"},
    "SIM_SWAP": {"customer": "object"},
    "DEVICE_CHANGE": {"customer": "object", "old_device_id": "string", "new_device_id": "string"},
    "PASSWORD_RESET": {"customer": "object", "device_id": "string", "method": "string"},
    "BENEFICIARY_ADD": {"customer": "object", "beneficiary": "object"},
    "TRANSFER": {
        "customer": "object", "account_id": "string", "amount": "amount", "rail": "rail",
        "device_id": "string", "geo": "string", "counterparty": "object",
    },
    "MFS_CASHOUT": {
        "customer": "object", "account_id": "string", "amount": "amount", "agent_id": "string", "geo": "string",
    },
    "CARD_TXN": {
        "customer": "object", "account_id": "string", "amount": "amount", "card_id": "string",
        "merchant": "object", "entry_mode": "entry_mode",
    },
    "BILL_PAY": {
        "customer": "object", "account_id": "string", "amount": "amount", "biller_category": "string",
    },
    "SALARY_CREDIT": {
        "customer": "object", "account_id": "string", "amount": "amount", "source": "string",
    },
    "REMITTANCE_IN": {
        "customer": "object", "account_id": "string", "amount": "amount", "source_country": "string",
    },
    "ANALYST_VERDICT": {"ref_seq": "integer", "verdict": "verdict"},
}

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
MEMO_TYPES = {"TRANSFER", "MFS_CASHOUT"}
MONEY_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"}
TIMESTAMP_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+06:00\Z")
DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not TIMESTAMP_RE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S+06:00")
    except ValueError:
        return None


def _is_timestamp(value: Any) -> bool:
    return _parse_timestamp(value) is not None


def _is_date(value: Any) -> bool:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _missing_object_fields(value: Any, fields: Mapping[str, str]) -> bool:
    return isinstance(value, dict) and any(key not in value or value[key] is None for key in fields)


def _has_missing_required(event: dict[str, Any], event_type: str) -> bool:
    if any(key not in event or event[key] is None for key in ("session_id", "seq", "type", "ts", "received_at")):
        return True
    for key in EVENT_FIELDS[event_type]:
        if key not in event or event[key] is None:
            return True

    # Nested blocks are checked only on the event types that list them
    # (Problem Statement §7.3); on any other type they are unknown fields and
    # are ignored, like any field the type does not list.
    listed = EVENT_FIELDS[event_type]
    if "customer" in listed and _missing_object_fields(event.get("customer"), CUSTOMER_FIELDS):
        return True
    counterparty = event.get("counterparty")
    if "counterparty" in listed and (
        _missing_object_fields(counterparty, COUNTERPARTY_FIELDS)
        or (isinstance(counterparty, dict) and "first_seen" not in counterparty)
    ):
        return True
    if "beneficiary" in listed and _missing_object_fields(event.get("beneficiary"), BENEFICIARY_FIELDS):
        return True
    if "merchant" in listed and _missing_object_fields(event.get("merchant"), MERCHANT_FIELDS):
        return True

    config = event.get("config") if "config" in listed else None
    if _missing_object_fields(config, CONFIG_FIELDS):
        return True
    if isinstance(config, dict) and isinstance(config.get("accounts"), list):
        for account in config["accounts"]:
            if _missing_object_fields(account, ACCOUNT_FIELDS):
                return True
    return False


def _matches_kind(value: Any, kind: str) -> bool:
    if kind == "string":
        return isinstance(value, str)
    if kind in {"integer", "amount"}:
        return type(value) is int and (kind != "amount" or value > 0)
    if kind == "boolean":
        return type(value) is bool
    if kind == "timestamp":
        return _is_timestamp(value)
    if kind == "accounts":
        return isinstance(value, list) and all(
            isinstance(account, dict)
            and all(key in account and account[key] is not None for key in ACCOUNT_FIELDS)
            and all(_matches_kind(account[key], field_kind) for key, field_kind in ACCOUNT_FIELDS.items())
            for account in value
        )
    if kind == "object":
        return isinstance(value, dict)
    if kind == "segment":
        return isinstance(value, str) and value in SEGMENTS
    if kind == "age_band":
        return isinstance(value, str) and value in AGE_BANDS
    if kind == "rail":
        return isinstance(value, str) and value in RAILS
    if kind == "entry_mode":
        return isinstance(value, str) and value in ENTRY_MODES
    if kind == "verdict":
        return isinstance(value, str) and value in VERDICTS
    return False


def _valid_customer(value: Any) -> bool:
    return isinstance(value, dict) and all(
        _matches_kind(value.get(key), kind) for key, kind in CUSTOMER_FIELDS.items()
    )


def _valid_block(value: Any, fields: Mapping[str, str]) -> bool:
    return isinstance(value, dict) and all(_matches_kind(value.get(key), kind) for key, kind in fields.items())


def _valid_event_fields(event: dict[str, Any], event_type: str) -> bool:
    if not isinstance(event.get("session_id"), str) or type(event.get("seq")) is not int or event["seq"] < 1:
        return False
    event_ts = _parse_timestamp(event.get("ts"))
    received_at = _parse_timestamp(event.get("received_at"))
    if not isinstance(event.get("type"), str) or event_ts is None or received_at is None or received_at < event_ts:
        return False

    if event_type in {"LOGIN", "SIM_SWAP", "DEVICE_CHANGE", "PASSWORD_RESET", "BENEFICIARY_ADD", "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"}:
        if not _valid_customer(event.get("customer")):
            return False
    for key, kind in EVENT_FIELDS[event_type].items():
        if key == "customer":
            continue
        if not _matches_kind(event.get(key), kind):
            return False

    if event_type == "TRANSFER":
        if not _valid_block(event.get("counterparty"), COUNTERPARTY_FIELDS):
            return False
        first_seen = event["counterparty"].get("first_seen")
        if first_seen is not None and not _is_date(first_seen):
            return False
    elif event_type == "BENEFICIARY_ADD" and not _valid_block(event.get("beneficiary"), BENEFICIARY_FIELDS):
        return False
    elif event_type == "CARD_TXN" and not _valid_block(event.get("merchant"), MERCHANT_FIELDS):
        return False
    elif event_type == "SESSION_START":
        config = event["config"]
        if not _matches_kind(config.get("night_start"), "timestamp") or not _matches_kind(config.get("night_end"), "timestamp"):
            return False
        if type(config.get("hold_capacity_per_hour")) is not int or type(config.get("gap_timeout_ms")) is not int:
            return False
        if not _matches_kind(config.get("accounts"), "accounts") or not isinstance(config.get("rules"), dict):
            return False
    # memo is listed (optional, string or null) only on TRANSFER and MFS_CASHOUT.
    if event_type in MEMO_TYPES and event.get("memo") is not None and not isinstance(event["memo"], str):
        return False
    return True


def parse_and_validate(raw_body: bytes) -> tuple[dict[str, Any] | None, str | None]:
    """Parse JSON and validate event shape; return (event, error_code)."""
    try:
        event = json.loads(raw_body, parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("invalid JSON constant")))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError):
        # RecursionError: JSON nested too deeply to parse is treated as malformed.
        return None, "MALFORMED_JSON"
    if not isinstance(event, dict):
        return None, "MALFORMED_JSON"

    # First find missing envelope members. A missing/null `type` is a missing
    # field; a present but non-string type is an invalid field.
    if any(key not in event or event[key] is None for key in ("session_id", "seq", "type", "ts", "received_at")):
        return None, "MISSING_FIELD"
    if not isinstance(event["type"], str):
        return None, "INVALID_FIELD"
    event_type = event["type"]
    if event_type not in EVENT_TYPES:
        return None, "UNKNOWN_TYPE"
    if _has_missing_required(event, event_type):
        return None, "MISSING_FIELD"
    if not _valid_event_fields(event, event_type):
        return None, "INVALID_FIELD"
    return event, None


def validate_session_and_accounts(
    event: dict[str, Any], session_accounts: Mapping[str, set[str]]
) -> str | None:
    """Apply state-dependent validation after shape validation, without mutation."""
    session_id = event["session_id"]
    if event["type"] != "SESSION_START" and session_id not in session_accounts:
        return "UNKNOWN_SESSION"
    if event["type"] in MONEY_TYPES:
        accounts = session_accounts.get(session_id)
        if accounts is None or event["account_id"] not in accounts:
            return "UNKNOWN_ACCOUNT"
        if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL" and event["counterparty"]["account_id"] not in accounts:
            return "UNKNOWN_ACCOUNT"
    return None


def configured_account_ids(event: dict[str, Any]) -> set[str]:
    """Return account IDs from a validated SESSION_START event."""
    return {account["account_id"] for account in event["config"]["accounts"]}
