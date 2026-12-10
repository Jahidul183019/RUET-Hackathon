import json
import unittest
from copy import deepcopy

from app.validator import (
    EVENT_FIELDS,
    configured_account_ids,
    parse_and_validate,
    validate_session_and_accounts,
)


def customer():
    return {
        "id": "C-1", "segment": "GENERAL", "age_band": "26-35",
        "account_age_days": 20, "last_active_days": 2, "avg_monthly_out": 0,
        "home_geo": "Rajshahi",
    }


def event(event_type):
    value = {
        "session_id": "S-1", "seq": 1, "type": event_type,
        "ts": "2026-12-10T22:30:00+06:00", "received_at": "2026-12-10T22:30:00+06:00",
    }
    if event_type == "SESSION_START":
        value["config"] = {
            "night_start": value["ts"], "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 500}],
            "rules": {},
        }
    elif event_type == "RULES_UPDATE":
        value["rules"] = {}
    elif event_type == "LOGIN":
        value.update(customer=customer(), device_id="D-1", geo="Rajshahi", success=True)
    elif event_type == "SIM_SWAP":
        value["customer"] = customer()
    elif event_type == "DEVICE_CHANGE":
        value.update(customer=customer(), old_device_id="D-0", new_device_id="D-1")
    elif event_type == "PASSWORD_RESET":
        value.update(customer=customer(), device_id="D-1", method="SMS_OTP")
    elif event_type == "BENEFICIARY_ADD":
        value.update(customer=customer(), beneficiary={"account_id": "X-1", "bank": "Other", "name": "Payee"})
    elif event_type == "TRANSFER":
        value.update(customer=customer(), account_id="A-1", amount=1, rail="NPSB", device_id="D-1", geo="Rajshahi",
                     counterparty={"account_id": "X-1", "bank": "Other", "name": "Payee", "first_seen": None})
    elif event_type == "MFS_CASHOUT":
        value.update(customer=customer(), account_id="A-1", amount=1, agent_id="AG-1", geo="Rajshahi")
    elif event_type == "CARD_TXN":
        value.update(customer=customer(), account_id="A-1", amount=1, card_id="CARD-1",
                     merchant={"id": "M-1", "category": "GROCERY", "country": "BD"}, entry_mode="POS")
    elif event_type == "BILL_PAY":
        value.update(customer=customer(), account_id="A-1", amount=1, biller_category="ELECTRICITY")
    elif event_type == "SALARY_CREDIT":
        value.update(customer=customer(), account_id="A-1", amount=1, source="Employer")
    elif event_type == "REMITTANCE_IN":
        value.update(customer=customer(), account_id="A-1", amount=1, source_country="AE")
    elif event_type == "ANALYST_VERDICT":
        value.update(ref_seq=1, verdict="FRAUD")
    return value


def validate(value):
    return parse_and_validate(json.dumps(value).encode("utf-8"))


class ValidationTests(unittest.TestCase):
    def test_all_event_types_accept_valid_minimal_payloads(self):
        types = {
            "SESSION_START", "RULES_UPDATE", "SESSION_END", "LOGIN", "SIM_SWAP", "DEVICE_CHANGE",
            "PASSWORD_RESET", "BENEFICIARY_ADD", "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY",
            "SALARY_CREDIT", "REMITTANCE_IN", "ANALYST_VERDICT",
        }
        self.assertEqual(types, set(EVENT_FIELDS))
        for event_type in sorted(types):
            with self.subTest(event_type=event_type):
                parsed, error = validate(event(event_type))
                self.assertIsNone(error)
                self.assertEqual(event_type, parsed["type"])

    def test_too_deeply_nested_json_is_malformed(self):
        self.assertEqual((None, "MALFORMED_JSON"), parse_and_validate(b"[" * 100000 + b"]" * 100000))
        self.assertEqual((None, "MALFORMED_JSON"), parse_and_validate(b'{"a":' + b"{\"b\":" * 100000 + b"1" + b"}" * 100001))

    def test_malformed_json_and_non_object_roots(self):
        for body in (b"{", b"[]", b"null", b"1", b"\xff", b'{"x":NaN}'):
            with self.subTest(body=body):
                self.assertEqual((None, "MALFORMED_JSON"), parse_and_validate(body))

    def test_missing_envelope_and_type_specific_fields(self):
        base = event("LOGIN")
        for key in ("session_id", "seq", "type", "ts", "received_at"):
            missing = deepcopy(base)
            del missing[key]
            self.assertEqual("MISSING_FIELD", validate(missing)[1], key)
            null = deepcopy(base)
            null[key] = None
            self.assertEqual("MISSING_FIELD", validate(null)[1], key)

        for event_type, fields in EVENT_FIELDS.items():
            for key in fields:
                with self.subTest(event_type=event_type, field=key):
                    missing = event(event_type)
                    del missing[key]
                    self.assertEqual("MISSING_FIELD", validate(missing)[1])
                    null = event(event_type)
                    null[key] = None
                    self.assertEqual("MISSING_FIELD", validate(null)[1])

        for key in EVENT_FIELDS["LOGIN"]:
            missing = event("LOGIN")
            del missing[key]
            self.assertEqual("MISSING_FIELD", validate(missing)[1], key)
            null = event("LOGIN")
            null[key] = None
            self.assertEqual("MISSING_FIELD", validate(null)[1], key)

    def test_nested_required_keys_and_nullable_first_seen(self):
        nested = [
            ("LOGIN", "customer", ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo")),
            ("TRANSFER", "counterparty", ("account_id", "bank", "name", "first_seen")),
            ("BENEFICIARY_ADD", "beneficiary", ("account_id", "bank", "name")),
            ("CARD_TXN", "merchant", ("id", "category", "country")),
        ]
        for event_type, block, keys in nested:
            for key in keys:
                null_is_allowed = block == "counterparty" and key == "first_seen"
                for use_null in (False, True):
                    if use_null and null_is_allowed:
                        continue
                    with self.subTest(event_type=event_type, block=block, field=key, null=use_null):
                        item = event(event_type)
                        if use_null:
                            item[block][key] = None
                        else:
                            del item[block][key]
                        self.assertEqual("MISSING_FIELD", validate(item)[1])

        transfer = event("TRANSFER")
        del transfer["counterparty"]["first_seen"]
        self.assertEqual("MISSING_FIELD", validate(transfer)[1])
        transfer["counterparty"]["first_seen"] = None
        self.assertIsNone(validate(transfer)[1])
        transfer["counterparty"]["first_seen"] = "2024-02-30"
        self.assertEqual("INVALID_FIELD", validate(transfer)[1])
        transfer["counterparty"]["first_seen"] = "২০২৪-০২-২৮"
        self.assertEqual("INVALID_FIELD", validate(transfer)[1])

        start = event("SESSION_START")
        for key in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"):
            missing = event("SESSION_START")
            del missing["config"][key]
            self.assertEqual("MISSING_FIELD", validate(missing)[1], key)
            null = event("SESSION_START")
            null["config"][key] = None
            self.assertEqual("MISSING_FIELD", validate(null)[1], key)
        start["config"]["accounts"][0]["balance"] = None
        self.assertEqual("MISSING_FIELD", validate(start)[1])

    def test_types_enums_dates_and_amount_bounds(self):
        mutations = [
            ("seq", True), ("seq", 1.0), ("seq", 0), ("seq", -3), ("session_id", 1),
            ("ts", "2026-12-10T22:30:00Z"), ("ts", "2026-02-30T22:30:00+06:00"),
            ("ts", "২০২৬-১২-১০T২২:৩০:০০+06:00"),
            ("received_at", "2026-12-10T22:30:00+06:00 "),
            ("received_at", "2026-12-10T22:29:59+06:00"),
        ]
        for key, bad in mutations:
            item = event("LOGIN")
            item[key] = bad
            self.assertEqual("INVALID_FIELD", validate(item)[1], (key, bad))

        for field, bad in (("amount", True), ("amount", 1.0), ("amount", 0), ("amount", -1),
                           ("rail", "SWIFT"), ("entry_mode", "ATM"), ("verdict", "UNKNOWN")):
            type_name = "TRANSFER" if field in {"amount", "rail"} else "CARD_TXN" if field == "entry_mode" else "ANALYST_VERDICT"
            item = event(type_name)
            item[field] = bad
            self.assertEqual("INVALID_FIELD", validate(item)[1], (field, bad))

        item = event("LOGIN")
        item["success"] = 1
        self.assertEqual("INVALID_FIELD", validate(item)[1])
        item = event("SIM_SWAP")
        item["customer"]["segment"] = "OTHER"
        self.assertEqual("INVALID_FIELD", validate(item)[1])
        item["customer"]["age_band"] = "18-24"
        self.assertEqual("INVALID_FIELD", validate(item)[1])

    def test_wrong_block_types_optional_memo_and_extra_fields(self):
        item = event("TRANSFER")
        item["customer"] = "not an object"
        self.assertEqual("INVALID_FIELD", validate(item)[1])
        item = event("TRANSFER")
        item["memo"] = None
        item["ignored_extra"] = {"anything": True}
        self.assertIsNone(validate(item)[1])
        item["memo"] = 5
        self.assertEqual("INVALID_FIELD", validate(item)[1])

    def test_blocks_not_listed_for_the_type_are_ignored(self):
        # Problem Statement §7.3: a field the event type does not list is ignored,
        # even when another type uses that name.
        extras = [
            {"customer": {"id": "C-1"}}, {"merchant": {"id": "M-1"}},
            {"counterparty": {"account_id": "X"}}, {"beneficiary": {}},
            {"config": {"accounts": "nope"}}, {"memo": 5},
        ]
        for event_type in ("SESSION_END", "ANALYST_VERDICT", "RULES_UPDATE"):
            for extra in extras:
                item = {**event(event_type), **extra}
                with self.subTest(event_type=event_type, extra=extra):
                    self.assertIsNone(validate(item)[1])
        for event_type, extra in [("LOGIN", {"merchant": {"id": "M-1"}}),
                                  ("BILL_PAY", {"counterparty": {}}),
                                  ("BILL_PAY", {"memo": 5}),
                                  ("TRANSFER", {"merchant": {}})]:
            item = {**event(event_type), **extra}
            with self.subTest(event_type=event_type, extra=extra):
                self.assertIsNone(validate(item)[1])
        # Listed blocks are still checked.
        item = event("CARD_TXN")
        del item["merchant"]["id"]
        self.assertEqual("MISSING_FIELD", validate(item)[1])
        item = event("MFS_CASHOUT")
        item["memo"] = 5
        self.assertEqual("INVALID_FIELD", validate(item)[1])

    def test_unknown_type_and_state_dependent_session_account_checks(self):
        item = event("LOGIN")
        item["type"] = "NOT_A_TYPE"
        self.assertEqual("UNKNOWN_TYPE", validate(item)[1])

        start, error = validate(event("SESSION_START"))
        self.assertIsNone(error)
        accounts = {start["session_id"]: configured_account_ids(start)}
        transfer = event("TRANSFER")
        self.assertIsNone(validate_session_and_accounts(transfer, accounts))
        transfer["account_id"] = "A-unknown"
        self.assertEqual("UNKNOWN_ACCOUNT", validate_session_and_accounts(transfer, accounts))
        transfer = event("TRANSFER")
        transfer["rail"] = "INTERNAL"
        transfer["counterparty"]["account_id"] = "A-unknown"
        self.assertEqual("UNKNOWN_ACCOUNT", validate_session_and_accounts(transfer, accounts))
        self.assertEqual("UNKNOWN_SESSION", validate_session_and_accounts(event("LOGIN"), {}))


if __name__ == "__main__":
    unittest.main()
