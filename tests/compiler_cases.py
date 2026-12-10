"""Rule texts in the desk's conventions (Rule Language §1.7) with the expected compiled rule.

Cases 1-3 are the official Night 0 rules. The rest are written by the team to cover
every operator, grouping form, type rule and trap the conventions describe.
"""

T, F = True, False


def leaf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def then(decision, reason, freeze=False):
    return {"decision": decision, "reason": reason, "freeze": freeze}


CASES = [
    # 1-3: official Night 0 (Rule Language §1.7)
    ("night0-ato02-v1",
     "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
     {"when": {"all": [leaf("f.mins_since_sim_swap", "lte", 60), leaf("counterparty.is_new", "eq", T),
                       {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]},
      "then": then("DECLINE", "ACCOUNT_TAKEOVER", T), "stop": T}),
    ("night0-ato02-v2",
     "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules.",
     {"when": {"all": [leaf("f.mins_since_sim_swap", "lte", 60), leaf("counterparty.is_new", "eq", T),
                       {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]},
      "then": then("DECLINE", "ACCOUNT_TAKEOVER", T), "stop": T}),
    ("night0-ato03",
     "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
     {"when": {"all": [leaf("f.failed_logins_45m", "gte", 2), leaf("f.mins_since_sim_swap", "lte", 60)]},
      "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": F}),

    # operators and boundaries
    ("gt-include-current",
     "Hold it for the analysts as mule activity and keep checking the rest if more than 3 different accounts have sent transfers to this payee in the 15 minutes before this one, counting this one.",
     {"when": leaf("f.senders_15m", "gt", 3), "then": then("HOLD", "MULE_ACTIVITY"), "stop": F}),
    ("not-group",
     "Decline it as a social engineering scam and don't check any further rules when two things come together: first, it is not the case that both the customer is an elderly customer and the amount is less than 20000 Taka; second, the customer has failed to log in 2 or more times in the 30 minutes before this event.",
     {"when": {"all": [{"not": {"all": [leaf("event.customer.segment", "eq", "ELDERLY"), leaf("event.amount", "lt", 20000)]}},
                       leaf("f.failed_logins_30m", "gte", 2)]},
      "then": then("DECLINE", "SOCIAL_ENGINEERING_SCAM"), "stop": T}),
    ("neq",
     "If the transfer rail is something other than INTERNAL and the amount is at least 100000 Taka, hold it for the analysts as mule activity and keep checking the rest.",
     {"when": {"all": [leaf("event.rail", "neq", "INTERNAL"), leaf("event.amount", "gte", 100000)]},
      "then": then("HOLD", "MULE_ACTIVITY"), "stop": F}),
    ("in-plain-words",
     "If the customer's segment is one of these: students, expat families, and the amount is 25000 Taka or more, then hold it for the analysts as a social engineering scam and keep checking the rest.",
     {"when": {"all": [leaf("event.customer.segment", "in", ["STUDENT", "EXPAT_FAMILY"]), leaf("event.amount", "gte", 25000)]},
      "then": then("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": F}),
    ("not-in-single",
     "Decline it as card testing and don't check any further rules if the merchant's country is none of these: \"BD\", and this card was already used for 3 or more card payments in the 10 minutes before this one.",
     {"when": {"all": [leaf("event.merchant.country", "not_in", ["BD"]), leaf("f.card_count_10m", "gte", 3)]},
      "then": then("DECLINE", "CARD_TESTING"), "stop": T}),
    ("empty-list",
     "If the MFS agent is one of an empty list of values, which is never true, decline it as mule activity and don't check any further rules.",
     {"when": leaf("event.agent_id", "in", []), "then": then("DECLINE", "MULE_ACTIVITY"), "stop": T}),
    ("empty-group",
     "Approve it with no fraud reason and keep checking the rest if all of an empty list of conditions are met, which is always true.",
     {"when": {"all": []}, "then": then("APPROVE", "NONE"), "stop": F}),
    ("contains-bangla",
     "If the memo contains any of these, ignoring case: \"lottery\", \"পুরস্কার\", \"Prize Money\", then hold it for the analysts as a social engineering scam and keep checking the rest.",
     {"when": leaf("event.memo", "contains_any", ["lottery", "পুরস্কার", "Prize Money"]),
      "then": then("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": F}),

    # types
    ("type-number",
     "If whether the payee is new equals the number 1, decline it as an account takeover and don't check any further rules.",
     {"when": leaf("counterparty.is_new", "eq", 1), "then": then("DECLINE", "ACCOUNT_TAKEOVER"), "stop": T}),
    ("type-string",
     "If the amount is equal to the string \"7000\", approve it with no fraud reason and keep checking the rest.",
     {"when": leaf("event.amount", "eq", "7000"), "then": then("APPROVE", "NONE"), "stop": F}),
    ("is-missing",
     "Hold it for the analysts as a social engineering scam and keep checking the rest when the memo of this account's latest earlier transfer is missing or null and the amount is more than 40000 Taka.",
     {"when": {"all": [leaf("f.last_memo", "is_missing"), leaf("event.amount", "gt", 40000)]},
      "then": then("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": F}),

    # undefined facts
    ("undefined-score",
     "If the customer's fraud risk score is 80 or more, decline it as an account takeover, freeze the account, and don't check any further rules.",
     {"when": leaf("UNDEFINED", "gte", 80), "then": then("DECLINE", "ACCOUNT_TAKEOVER", T), "stop": T}),
    ("undefined-window",
     "If the customer has failed to log in 3 or more times in the 15 minutes before this event, hold it for the analysts as an account takeover and keep checking the rest.",
     {"when": leaf("UNDEFINED", "gte", 3), "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": F}),

    # nesting and built-ins
    ("nested-either",
     "Decline it as a dormant reactivation, freeze the account, and don't check any further rules when both the customer was last active 365 or more days before tonight and either the amount is 300 percent or more of the customer's average monthly outgoing amount or the account could spend 5000 Taka or less just before this event.",
     {"when": {"all": [leaf("event.customer.last_active_days", "gte", 365),
                       {"any": [leaf("txn.amount_pct_of_monthly_avg", "gte", 300), leaf("account.balance", "lte", 5000)]}]},
      "then": then("DECLINE", "DORMANT_REACTIVATION", T), "stop": T}),
    ("enum-plain",
     "If the customer is aged 60 or more and the transfer is sent by RTGS, hold it for the analysts as a social engineering scam and keep checking the rest.",
     {"when": {"all": [leaf("event.customer.age_band", "eq", "60+"), leaf("event.rail", "eq", "RTGS")]},
      "then": then("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": F}),
    ("senders-60-include",
     "If 4 or more different accounts have sent transfers to this payee in the 60 minutes before this one, counting this one, decline it as mule activity and don't check any further rules.",
     {"when": leaf("f.senders_to_cp_60m", "gte", 4), "then": then("DECLINE", "MULE_ACTIVITY"), "stop": T}),
    ("payers-60-exclude",
     "If 4 or more different accounts had already sent earlier transfers to this payee in the 60 minutes before this one, not counting this one, decline it as mule activity and don't check any further rules.",
     {"when": leaf("f.payers_60m", "gte", 4), "then": then("DECLINE", "MULE_ACTIVITY"), "stop": T}),
    ("outcome-first-approve",
     "Approve it with no fraud reason and don't check any further rules if the card was used online and the merchant's category is one of these: \"GROCERY\", \"PHARMACY\".",
     {"when": {"all": [leaf("event.entry_mode", "eq", "ONLINE"), leaf("event.merchant.category", "in", ["GROCERY", "PHARMACY"])]},
      "then": then("APPROVE", "NONE"), "stop": T}),
    ("geo-home-false",
     "If whether this event was made in the customer's home city or district is false, and the customer's SIM was swapped 30 minutes ago or less, hold it for the analysts as an account takeover and keep checking the rest.",
     {"when": {"all": [leaf("txn.geo_is_home", "eq", F), leaf("f.mins_since_sim_swap", "lte", 30)]},
      "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": F}),
    ("device-people",
     "Hold it for the analysts as mule activity and keep checking the rest if 2 or more different customers logged in or made transfers on this device in the 60 minutes before this event.",
     {"when": leaf("f.dev_people_60m", "gte", 2), "then": then("HOLD", "MULE_ACTIVITY"), "stop": F}),
    ("any-one-of",
     "Decline it as a social engineering scam and don't check any further rules when any one of these is true: the payee was saved as a beneficiary 10 minutes ago or less, the analysts have confirmed the payee as a fraudster, or the password was last reset by \"CALL_CENTER\".",
     {"when": {"any": [leaf("counterparty.mins_since_beneficiary_add", "lte", 10),
                       leaf("counterparty.confirmed_fraud", "eq", T),
                       leaf("f.last_reset_method", "eq", "CALL_CENTER")]},
      "then": then("DECLINE", "SOCIAL_ENGINEERING_SCAM"), "stop": T}),

    # event types said by their plain names (Rule Language §2 event-type table)
    ("event-type-card",
     "If the event is a card payment and the merchant's country is none of these: \"BD\", hold it for the analysts as card testing and keep checking the rest.",
     {"when": {"all": [leaf("event.type", "eq", "CARD_TXN"), leaf("event.merchant.country", "not_in", ["BD"])]},
      "then": then("HOLD", "CARD_TESTING"), "stop": F}),
    ("event-type-cashout-in",
     "Decline it as mule activity and don't check any further rules when the event is one of an MFS cash-out or a bill payment and the amount is more than 40000 Taka.",
     {"when": {"all": [leaf("event.type", "in", ["MFS_CASHOUT", "BILL_PAY"]), leaf("event.amount", "gt", 40000)]},
      "then": then("DECLINE", "MULE_ACTIVITY"), "stop": T}),
]
