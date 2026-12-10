"""Offline checks of compiler.check_compiled (no LLM calls, no API keys).

The model's answer is checked in code; these cases feed it fixed answers.
"""

import json
import unittest

from app.compiler import InvalidCompile, check_compiled

AMOUNT = {"fact": "event.amount", "op": "gte", "value": 50000}


def answer(when, decision="DECLINE", reason="MULE", stop=False):
    return json.dumps({"when": when, "then": {"decision": decision, "reason": reason}, "stop": stop})


class EmptyListGuard(unittest.TestCase):
    TEXT = "If the amount is at least 50000, decline it as mule activity and keep checking the rest."

    def test_normal_condition_is_kept(self):
        self.assertEqual(AMOUNT, check_compiled(answer(AMOUNT), self.TEXT)["when"])

    def test_empty_group_or_list_without_the_words_is_rejected(self):
        for when in ({"all": []}, {"any": []}, {"all": [AMOUNT, {"any": []}]},
                     {"not": {"all": []}},
                     {"fact": "event.agent_id", "op": "in", "value": []}):
            with self.subTest(when=when), self.assertRaises(InvalidCompile):
                check_compiled(answer(when), self.TEXT)

    def test_empty_group_or_list_said_by_the_desk_is_kept(self):
        text = ("Approve it with no fraud reason and keep checking the rest if all of an empty "
                "list of conditions are met, which is always true.")
        self.assertEqual({"all": []}, check_compiled(answer({"all": []}, "APPROVE", "NONE"), text)["when"])
        text = ("If the MFS agent is one of an empty list of values, which is never true, decline it "
                "as mule activity and don't check any further rules.")
        when = {"fact": "event.agent_id", "op": "in", "value": []}
        self.assertEqual(when, check_compiled(answer(when, stop=True), text)["when"])


if __name__ == "__main__":
    unittest.main()
