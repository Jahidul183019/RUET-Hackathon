# 14 held-out rule texts in the desk's conventions, with the compiled rule they must mean.
T, F = True, False
def leaf(f, o, v=None): return {"fact": f, "op": o, "value": v}
def then(d, r, fr=False): return {"decision": d, "reason": r, "freeze": fr}
NEW = [
 ("n-agents", "If the number of different MFS agents this account has cashed out through in the 90 minutes before this event, this cash-out included, is 3 or more, hold it for the analysts as mule activity, and keep checking the rest.",
  {"when": leaf("f.agents_90m", "gte", 3), "then": then("HOLD", "MULE_ACTIVITY"), "stop": F}),
 ("n-small-card", "Decline it as card testing and don't check any further rules when this card was used for 4 or more card payments of 100 Taka or less in the 10 minutes before this one.",
  {"when": leaf("f.small_card_10m", "gte", 4), "then": then("DECLINE", "CARD_TESTING"), "stop": T}),
 ("n-reset-benef", "If the customer's latest password reset was 30 minutes ago or less and the payee was added as a beneficiary by this customer less than 15 minutes ago, decline it as an account takeover, freeze the account, and keep checking the rest.",
  {"when": {"all": [leaf("f.mins_since_reset", "lte", 30), leaf("counterparty.mins_since_beneficiary_add", "lt", 15)]}, "then": then("DECLINE", "ACCOUNT_TAKEOVER", T), "stop": F}),
 ("n-dormant", "Hold it for the analysts as a dormant reactivation, and keep checking the rest, if the customer was last active 180 days or more before tonight and the amount is 300 percent or more of the customer's average monthly outgoing amount.",
  {"when": {"all": [leaf("event.customer.last_active_days", "gte", 180), leaf("txn.amount_pct_of_monthly_avg", "gte", 300)]}, "then": then("HOLD", "DORMANT_REACTIVATION"), "stop": F}),
 ("n-outsum-inc", "If the total amount of this account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 30 minutes before this one, this payment included, is 50000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.",
  {"when": leaf("f.out_sum_30m_inc", "gte", 50000), "then": then("HOLD", "MULE_ACTIVITY"), "stop": F}),
 ("n-first-seen", "Approve it with no fraud reason and don't check any further rules when the customer first paid this payee 90 days ago or more.",
  {"when": leaf("counterparty.first_seen_days", "gte", 90), "then": then("APPROVE", "NONE"), "stop": T}),
 ("n-rail-notin", "If the transfer's rail is none of these: NPSB, BEFTN, and the amount is at least 200000 Taka, decline it as a social engineering scam and keep checking the rest.",
  {"when": {"all": [leaf("event.rail", "not_in", ["NPSB", "BEFTN"]), leaf("event.amount", "gte", 200000)]}, "then": then("DECLINE", "SOCIAL_ENGINEERING_SCAM"), "stop": F}),
 ("n-lastmemo", "If the memo of this account's latest earlier transfer contains any of these, ignoring case: \"invest\", \"বিনিয়োগ\", and this event's memo is missing or null, hold it for the analysts as a social engineering scam and keep checking the rest.",
  {"when": {"all": [leaf("f.last_memo", "contains_any", ["invest", "বিনিয়োগ"]), leaf("event.memo", "is_missing")]}, "then": then("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": F}),
 ("n-undef-15", "If the customer failed to log in 1 or more times in the 15 minutes before this event, decline it as an account takeover and don't check any further rules.",
  {"when": leaf("UNDEFINED", "gte", 1), "then": then("DECLINE", "ACCOUNT_TAKEOVER"), "stop": T}),
 ("n-cardmax", "If the largest card payment on this card in the 120 minutes before this one, this payment included, is more than 30000 Taka and the card was used for no more than 2 card payments in the 5 minutes before this one, hold it for the analysts as card testing, and keep checking the rest.",
  {"when": {"all": [leaf("f.card_max_120m", "gt", 30000), leaf("f.card_cnt_5m", "lte", 2)]}, "then": then("HOLD", "CARD_TESTING"), "stop": F}),
 ("n-devbig", "Decline it as mule activity and keep checking the rest when the device was used for 2 or more transfers or MFS cash-outs of at least 10000 Taka each in the 60 minutes before this one.",
  {"when": leaf("f.dev_big_60m", "gte", 2), "then": then("DECLINE", "MULE_ACTIVITY"), "stop": F}),
 ("n-either-not", "If either the merchant's category is one of these: \"JEWELRY\", \"ELECTRONICS\" or it is not the case that both the payment was made at a point of sale and the merchant's country is equal to \"BD\", hold it for the analysts as card testing, and keep checking the rest.",
  {"when": {"any": [leaf("event.merchant.category", "in", ["JEWELRY", "ELECTRONICS"]), {"not": {"all": [leaf("event.entry_mode", "eq", "POS"), leaf("event.merchant.country", "eq", "BD")]}}]}, "then": then("HOLD", "CARD_TESTING"), "stop": F}),
 ("n-cpsenders", "Decline it as mule activity, freeze the account, and don't check any further rules when the number of different accounts that sent transfers to this payee in the 30 minutes before this one, this transfer included, is 3 or more.",
  {"when": leaf("f.cp_senders_30m", "gte", 3), "then": then("DECLINE", "MULE_ACTIVITY", T), "stop": T}),
 ("n-cash-hour", "If the customer made 2 or more MFS cash-outs in the 60 minutes before this one and the hour on the Dhaka clock is less than 5, hold it for the analysts as an account takeover, and keep checking the rest.",
  {"when": {"all": [leaf("f.cash_count_60m", "gte", 2), leaf("txn.hour", "lt", 5)]}, "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": F}),
]
