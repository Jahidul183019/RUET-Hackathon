"""Phase 6 feature cases from the rule language, plus boundary and history checks.

Run with: python -m unittest tests.test_phase6_features
"""

import unittest
from types import SimpleNamespace

from app.engine import NightState
from app.evaluator import evaluate
from app.features import FEATURES, MISSING, compute_facts
from app.keywords import FEATURE_NAMES


def event(kind, when, **fields):
    return {"type": kind, "ts": when, **fields}


def at(hour, minute, second=0, day=10):
    return f"2026-12-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}+06:00"


def customer(cid="C1"):
    return {"id": cid}


def value(name, history, current):
    night = SimpleNamespace(history=history, accounts={}, confirmed_fraud=set())
    return compute_facts(night, current).get(name)


class Phase6Features(unittest.TestCase):
    def test_every_keyword_has_an_implementation(self):
        self.assertEqual(set(FEATURES), FEATURE_NAMES)

    def test_card_windows_max_and_small_amount(self):
        cur = event("CARD_TXN", at(23, 0), card_id="CARD", account_id="A1", amount=80)
        h = [
            event("CARD_TXN", at(22, 55), card_id="CARD", amount=100),
            event("CARD_TXN", at(22, 50), card_id="CARD", amount=101),
            event("CARD_TXN", at(22, 45), card_id="CARD", amount=500),
            event("CARD_TXN", at(22, 30), card_id="CARD", amount=200),
            event("CARD_TXN", at(21, 0), card_id="CARD", amount=700),
            event("CARD_TXN", at(20, 59, 59), card_id="CARD", amount=999),
            event("CARD_TXN", at(22, 59), card_id="OTHER", amount=900),
        ]
        expected = {
            "f.card_30m": 4, "f.card_cnt_5m": 1, "f.card_count_10m": 2,
            "f.card_max_120m": 700, "f.card_max_30m": 500,
            "f.card_txn_15m": 3, "f.small_card_10m": 1,
        }
        for name, want in expected.items():
            with self.subTest(name=name):
                self.assertEqual(value(name, h, cur), want)
        self.assertEqual(value("f.card_max_120m", h, {**cur, "amount": 800}), 800)
        self.assertIs(value("f.card_max_30m", [], cur), MISSING)

    def test_cashout_windows_distinct_agents_and_customer_key(self):
        cur = event("MFS_CASHOUT", at(23, 0), account_id="A1", customer=customer(), agent_id="AG0", amount=90)
        h = [
            event("MFS_CASHOUT", at(22, 50), account_id="A1", customer=customer(), agent_id="AG1", amount=1000),
            event("MFS_CASHOUT", at(22, 15), account_id="A1", customer=customer(), agent_id="AG1", amount=3000),
            event("MFS_CASHOUT", at(22, 10), account_id="A1", customer=customer(), agent_id="AG2", amount=100),
            event("MFS_CASHOUT", at(21, 30), account_id="A1", customer=customer(), agent_id="AG3", amount=700),
            event("MFS_CASHOUT", at(22, 45), account_id="A2", customer=customer(), agent_id="AG5", amount=500),
            event("MFS_CASHOUT", at(22, 50), account_id="A1", customer=customer("C2"), agent_id="AG4", amount=200),
        ]
        expected = {"f.agents_90m": 5, "f.cash_count_60m": 4, "f.cash_max_45m": 3000, "f.cashouts_10m": 2}
        for name, want in expected.items():
            with self.subTest(name=name):
                self.assertEqual(value(name, h, cur), want)
        self.assertEqual(value("f.agents_90m", [], cur), 1)
        self.assertIs(value("f.cash_max_45m", [], cur), MISSING)

    def test_payee_sender_windows_and_new_payee_sum(self):
        def transfer(when, acct, cp="X", amount=1, seen="2026-12-01"):
            return event("TRANSFER", when, account_id=acct, counterparty={"account_id": cp, "first_seen": seen}, amount=amount)

        cur = transfer(at(23, 0), "A1", amount=4000)
        h = [
            transfer(at(22, 45), "A2"), transfer(at(22, 30), "A3"),
            transfer(at(22, 0), "A2"), transfer(at(21, 59, 59), "A4"),
            transfer(at(22, 55), "A1", cp="Y", amount=5000),
            transfer(at(22, 50), "A1", amount=1000, seen=None),
            transfer(at(22, 20), "A1", amount=2000),
            event("TRANSFER", at(22, 25), account_id="A1", counterparty={"account_id": "X"}, amount=600),
            transfer(at(21, 30), "A1", amount=3000, seen=None),
            transfer(at(21, 29, 59), "A1", amount=9000, seen=None),
        ]
        expected = {
            "f.cp_senders_30m": 3, "f.payers_60m": 3, "f.senders_15m": 2,
            "f.senders_to_cp_60m": 3, "f.out_new_sum_90m": 4600,
            "f.tr_max_60m": 5000,
        }
        for name, want in expected.items():
            with self.subTest(name=name):
                self.assertEqual(value(name, h, cur), want)
        self.assertEqual(value("f.payers_60m", [], cur), 0)
        self.assertEqual(value("f.cp_senders_30m", [], cur), 1)

    def test_outgoing_windows_include_all_four_types_and_exclude_current(self):
        cur = event("TRANSFER", at(23, 0), account_id="A1", amount=4000)
        h = [
            event("BILL_PAY", at(22, 50), account_id="A1", amount=10),
            event("CARD_TXN", at(22, 40), account_id="A1", amount=20),
            event("MFS_CASHOUT", at(22, 30), account_id="A1", amount=30),
            event("TRANSFER", at(22, 15), account_id="A1", amount=40),
            event("BILL_PAY", at(22, 0), account_id="A1", amount=50),
            event("MFS_CASHOUT", at(21, 30), account_id="A1", amount=60),
            event("TRANSFER", at(21, 29, 59), account_id="A1", amount=70),
            event("SALARY_CREDIT", at(22, 59), account_id="A1", amount=1000),
            event("BILL_PAY", at(22, 55), account_id="A2", amount=1000),
        ]
        h.sort(key=lambda e: e["ts"])  # history is in processed sequence order
        expected = {
            "f.bills_20m": 1, "f.out_cnt_60m": 5,
            "f.out_count_10m": 1, "f.out_count_15m": 1,
            "f.out_count_20m": 2, "f.out_count_25m": 2, "f.out_count_30m": 3,
            "f.out_sum_15m": 10, "f.out_sum_30m": 60,
            "f.out_sum_60m": 150, "f.out_sum_90m": 210,
            "f.out_sum_30m_inc": 4060, "f.mins_since_out": 10,
        }
        for name, want in expected.items():
            with self.subTest(name=name):
                self.assertEqual(value(name, h, cur), want)

    def test_login_device_customer_and_amount_filters(self):
        cur = event("TRANSFER", at(23, 0), customer=customer(), device_id="D1", amount=1)
        h = [
            event("LOGIN", at(22, 40), customer=customer(), device_id="D1", success=False, amount=700),
            event("LOGIN", at(22, 35), customer=customer(), device_id="D2", success=False),
            event("LOGIN", at(22, 15), customer=customer(), device_id="D1", success=True),
            event("LOGIN", at(22, 0), customer=customer(), device_id="D1", success=False),
            event("LOGIN", at(22, 31), customer=customer("C2"), device_id="D1", success=False),
            event("TRANSFER", at(22, 50), customer=customer("C2"), device_id="D1", amount=12000),
            event("TRANSFER", at(22, 10), customer=customer(), device_id="D1", amount=9999),
            event("MFS_CASHOUT", at(22, 20), customer=customer(), device_id="D1", amount=10000),
            event("TRANSFER", at(22, 59), customer=customer("C3"), device_id="D2", amount=20000),
        ]
        h.sort(key=lambda e: e["ts"])
        expected = {
            "f.cust_amt_60m": 10699, "f.dev_big_60m": 2, "f.dev_fail_30m": 2,
            "f.dev_people_60m": 2, "f.devices_60m": 2, "f.failed_25m": 2,
            "f.failed_logins_20m": 1, "f.failed_logins_30m": 2,
            "f.failed_logins_45m": 2, "f.failed_logins_60m": 3,
            "f.mins_since_fail": 20, "f.mins_since_login": 45,
        }
        for name, want in expected.items():
            with self.subTest(name=name):
                self.assertEqual(value(name, h, cur), want)

    def test_latest_values_and_missing_latest_memo(self):
        cur = event("TRANSFER", at(23, 0), account_id="A1", customer=customer())
        h = [
            event("TRANSFER", at(22, 0), account_id="A1", memo="older"),
            event("MFS_CASHOUT", at(22, 10), account_id="A1", memo="cash memo"),
            event("TRANSFER", at(22, 20), account_id="A2", memo="other account"),
            event("TRANSFER", at(22, 30), account_id="A1"),
            event("PASSWORD_RESET", at(22, 40), customer=customer(), method="SMS_OTP"),
            event("PASSWORD_RESET", at(22, 50), customer=customer(), method="CALL_CENTER"),
            event("DEVICE_CHANGE", at(22, 45), customer=customer(), new_device_id="NEW1"),
            event("DEVICE_CHANGE", at(22, 55), customer=customer(), new_device_id="NEW2"),
            event("SIM_SWAP", at(22, 42, 30), customer=customer()),
        ]
        expected = {
            "f.last_memo": MISSING, "f.last_out_memo": MISSING,
            "f.last_reset_method": "CALL_CENTER", "f.new_device": "NEW2",
            "f.mins_since_device_change": 5, "f.mins_since_reset": 10,
            "f.mins_since_sim_swap": 17,
        }
        for name, want in expected.items():
            with self.subTest(name=name):
                self.assertEqual(value(name, h, cur), want)
        self.assertEqual(value("f.last_out_memo", h[:-6], cur), "cash memo")

    def test_missing_current_key_future_events_and_undefined_feature(self):
        cur = event("TRANSFER", at(23, 0), account_id="A1")
        h = [event("CARD_TXN", at(23, 0, 1), card_id="CARD", account_id="A1", amount=900)]
        self.assertIs(value("f.card_30m", h, cur), MISSING)
        self.assertIs(value("f.failed_logins_15m", h, cur), MISSING)
        self.assertEqual(value("f.out_count_30m", h, cur), 0)
        self.assertEqual(value("f.out_count_30m", [event("BILL_PAY", at(22, 30), account_id="A1")], cur), 1)
        self.assertEqual(value("f.out_count_30m", [event("BILL_PAY", at(22, 29, 59), account_id="A1")], cur), 0)

    def test_extra_edges_distinct_types_missing_values_and_midnight(self):
        cur = event("MFS_CASHOUT", at(0, 0, day=11), account_id="A1", agent_id="1", amount=100)
        h = [
            event("MFS_CASHOUT", at(23, 0, day=10), account_id="A1", agent_id=1, amount=10),
            event("MFS_CASHOUT", at(23, 15, day=10), account_id="A1", agent_id=True, amount=20),
            event("MFS_CASHOUT", at(23, 30, day=10), account_id="A1", agent_id="1", amount=30),
            event("MFS_CASHOUT", at(23, 45, day=10), account_id="A1", amount=40),
            event("MFS_CASHOUT", at(23, 50, day=10), agent_id="ignored", amount=50),
        ]
        self.assertEqual(value("f.agents_90m", h, cur), 3)
        self.assertEqual(value("f.cashouts_10m", h, cur), 0)
        self.assertEqual(value("f.out_sum_60m", h, cur), 100)

        # A count uses the event type and key even when another required field
        # would be absent in this direct resolver test; a sum skips no-amount rows.
        transfer = event("TRANSFER", at(0, 0, day=11), account_id="A1", amount=50)
        self.assertEqual(value("f.out_count_10m", [event("TRANSFER", at(23, 50, day=10), account_id="A1")], transfer), 1)
        self.assertEqual(value("f.out_sum_15m", [event("TRANSFER", at(23, 50, day=10), account_id="A1")], transfer), 0)


class Phase6EngineHistory(unittest.IsolatedAsyncioTestCase):
    async def test_update_reads_earlier_history_including_declines(self):
        compiled = {
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{
                "id": "HISTORY", "priority": 1,
                "when": {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
                "stop": True,
            }],
        }

        async def compile_ruleset(rules):
            return compiled if rules["version"] == "updated" else {"default": rules["default"], "rules": []}

        night = NightState(compute_facts, evaluate, compile_ruleset)
        start = event("SESSION_START", at(22, 0), seq=1, config={
            "hold_capacity_per_hour": 2,
            "accounts": [{"account_id": "A1", "customer_id": "C1", "balance": 500}],
            "rules": {"version": "initial", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        })
        self.assertEqual((await night.process(start))[0], 200)
        declined = event("BILL_PAY", at(22, 10), seq=2, account_id="A1", amount=600)
        declined_body = (await night.process(declined))[1]
        self.assertEqual(declined_body["reason_codes"], ["INSUFFICIENT_FUNDS"])
        self.assertEqual(declined_body["facts"], {})
        update = event("RULES_UPDATE", at(22, 11), seq=3, rules={
            "version": "updated", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [],
        })
        self.assertEqual((await night.process(update))[0], 200)
        current = event("TRANSFER", at(22, 15), seq=4, account_id="A1", amount=100)
        body = (await night.process(current))[1]
        self.assertEqual(body["decision"], "HOLD")
        self.assertEqual(body["facts"], {"f.out_count_10m": 1})
        self.assertEqual([e["seq"] for e in night.history], [1, 2, 3, 4])


if __name__ == "__main__":
    unittest.main()
