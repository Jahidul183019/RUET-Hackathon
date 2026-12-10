"""The keyword table (Rule Language §2): every fact a compiled rule may read."""

EVENT_TYPES = [
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
]

# Event types: (keyword, plain name and meaning), as in Rule Language §2
EVENT_TYPE_ROWS = [
    ("LOGIN", "login. The customer tried to log in, on a device, from a place; success says whether it worked."),
    ("DEVICE_CHANGE", "device change. The customer moved the account from an old device to a new one."),
    ("SIM_SWAP", "SIM swap. The customer's SIM card was replaced."),
    ("PASSWORD_RESET", "password reset. The customer's password was reset, by a method such as SMS_OTP or CALL_CENTER."),
    ("BENEFICIARY_ADD", "beneficiary add. The customer saved a new payee (beneficiary)."),
    ("TRANSFER", "transfer. Money sent from the customer's account to a payee account, at this bank or another, over a rail."),
    ("MFS_CASHOUT", "MFS cash-out. Cash taken out of the customer's account through a mobile financial services agent."),
    ("CARD_TXN", "card payment. A payment with the customer's card at a merchant, online or at a point of sale."),
    ("BILL_PAY", "bill payment. A bill paid from the customer's account (electricity, gas, ...)."),
    ("SALARY_CREDIT", "salary credit. Salary paid into the customer's account."),
    ("REMITTANCE_IN", "incoming remittance. Money sent into the customer's account from abroad."),
    ("ANALYST_VERDICT", "analyst verdict. The bank's analysts' verdict (FRAUD or LEGIT) on an earlier event."),
]

# Event fields: (keyword, meaning)
EVENT_FIELDS = [
    ("event.type", "The event type, one of the event types."),
    ("event.amount", "The amount in whole Taka (money events)."),
    ("event.account_id", "The customer's own account at the bank (money events)."),
    ("event.customer.id", "The customer."),
    ("event.customer.segment", "The customer's segment: STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY or GENERAL."),
    ("event.customer.age_band", "The customer's age band: 18-25, 26-35, 36-45, 46-59 or 60+."),
    ("event.customer.account_age_days", "Days since the customer's account was opened."),
    ("event.customer.last_active_days", "Days since the customer was last active before tonight."),
    ("event.customer.avg_monthly_out", "The customer's average monthly outgoing amount in Taka."),
    ("event.customer.home_geo", "The customer's usual city or district."),
    ("event.geo", "Where this event was made (transfer, MFS cash-out, login)."),
    ("event.device_id", "The device used (transfer, login, password reset)."),
    ("event.rail", "The transfer rail: NPSB, BEFTN, RTGS or INTERNAL."),
    ("event.memo", "Free text the customer wrote on a transfer or MFS cash-out; may be absent or null."),
    ("event.counterparty.account_id", "The payee's account (transfer)."),
    ("event.counterparty.bank", "The payee's bank (transfer)."),
    ("event.counterparty.name", "The payee's name (transfer)."),
    ("event.counterparty.first_seen", "The date this customer first paid this payee, or null if never (transfer)."),
    ("event.agent_id", "The MFS agent who paid the cash out."),
    ("event.card_id", "The card used (card payment)."),
    ("event.merchant.id", "The merchant (card payment)."),
    ("event.merchant.category", "What the merchant sells, e.g. GROCERY (card payment)."),
    ("event.merchant.country", "The merchant's country, e.g. BD (card payment)."),
    ("event.entry_mode", "How the card was used: ONLINE or POS."),
    ("event.biller_category", "What kind of bill, e.g. ELECTRICITY (bill payment)."),
    ("event.source", "Who paid the salary (salary credit)."),
    ("event.source_country", "Where the remittance came from (incoming remittance)."),
    ("event.success", "Whether the login worked (login). Boolean."),
    ("event.old_device_id", "The device before the change (device change)."),
    ("event.new_device_id", "The device after the change (device change)."),
    ("event.method", "How the password was reset, e.g. SMS_OTP or CALL_CENTER (password reset)."),
    ("event.beneficiary.account_id", "The account saved as a payee (beneficiary add)."),
    ("event.beneficiary.bank", "The saved payee's bank (beneficiary add)."),
    ("event.beneficiary.name", "The saved payee's name (beneficiary add)."),
    ("event.ref_seq", "The seq of the earlier event the verdict is about (analyst verdict)."),
    ("event.verdict", "FRAUD or LEGIT (analyst verdict)."),
]

BUILTIN_FACTS = [
    ("account.balance", "integer. What the customer could still spend from the account just before this event."),
    ("txn.hour", "integer 0-23. The hour a clock in Dhaka showed when the event happened."),
    ("txn.geo_is_home", "boolean. Whether the event's place (geo) is exactly the customer's home city/district."),
    ("txn.amount_pct_of_monthly_avg", "integer. floor(amount x 100 / max(1, avg monthly outgoing)): the amount as a percentage of the customer's average monthly outgoing amount."),
    ("counterparty.is_new", "boolean. Whether this is a transfer to a payee this customer has never paid before."),
    ("counterparty.first_seen_days", "integer. How many days ago (Dhaka calendar) the customer first paid this payee."),
    ("counterparty.confirmed_fraud", "boolean. Whether the bank's analysts have confirmed this payee as a fraudster."),
    ("counterparty.mins_since_beneficiary_add", "integer. Full minutes since this customer last added this payee as a beneficiary (saved payee)."),
]

OUT4 = "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"

# Features: (keyword, meaning). "THIS EVENT COUNTS TOO" marks the only ones that include the current event.
FEATURES = [
    ("f.agents_90m", "Number of different MFS agents among MFS cash-outs of the same account in the 90 minutes before this event. THIS EVENT COUNTS TOO."),
    ("f.bills_20m", "Number of earlier bill payments of the same account in the 20 minutes before this event."),
    ("f.card_30m", "Number of earlier card payments of the same card in the 30 minutes before this event."),
    ("f.card_cnt_5m", "Number of earlier card payments of the same card in the 5 minutes before this event."),
    ("f.card_count_10m", "Number of earlier card payments of the same card in the 10 minutes before this event."),
    ("f.card_max_120m", "Largest amount among card payments of the same card in the 120 minutes before this event. THIS EVENT COUNTS TOO."),
    ("f.card_max_30m", "Largest amount among earlier card payments of the same card in the 30 minutes before this event."),
    ("f.card_txn_15m", "Number of earlier card payments of the same card in the 15 minutes before this event."),
    ("f.cash_count_60m", "Number of earlier MFS cash-outs of the same CUSTOMER in the 60 minutes before this event."),
    ("f.cash_max_45m", "Largest amount among earlier MFS cash-outs of the same account in the 45 minutes before this event."),
    ("f.cashouts_10m", "Number of earlier MFS cash-outs of the same account in the 10 minutes before this event."),
    ("f.cp_senders_30m", "Number of different sending accounts among transfers to the same payee account in the 30 minutes before this event. THIS EVENT COUNTS TOO."),
    ("f.cust_amt_60m", "Sum of amounts over earlier transfers or logins of the same customer in the 60 minutes before this event."),
    ("f.dev_big_60m", "Number of earlier transfers or MFS cash-outs from the same DEVICE with amount at least 10000, in the 60 minutes before this event."),
    ("f.dev_fail_30m", "Number of earlier failed logins on the same DEVICE in the 30 minutes before this event."),
    ("f.dev_people_60m", "Number of different customers among earlier logins or transfers on the same DEVICE in the 60 minutes before this event."),
    ("f.devices_60m", "Number of different devices among earlier logins of the same customer in the 60 minutes before this event."),
    ("f.failed_25m", "Number of earlier failed logins of the same customer in the 25 minutes before this event."),
    ("f.failed_logins_20m", "Number of earlier failed logins of the same customer in the 20 minutes before this event."),
    ("f.failed_logins_30m", "Number of earlier failed logins of the same customer in the 30 minutes before this event."),
    ("f.failed_logins_45m", "Number of earlier failed logins of the same customer in the 45 minutes before this event."),
    ("f.failed_logins_60m", "Number of earlier failed logins of the same customer in the 60 minutes before this event."),
    ("f.last_memo", "The memo of the latest earlier TRANSFER of the same account."),
    ("f.last_out_memo", "The memo of the latest earlier transfer or MFS cash-out of the same account."),
    ("f.last_reset_method", "The method of the latest earlier password reset of the same customer."),
    ("f.mins_since_device_change", "Whole minutes since the latest earlier device change of the same customer."),
    ("f.mins_since_fail", "Whole minutes since the latest earlier FAILED login of the same customer."),
    ("f.mins_since_login", "Whole minutes since the latest earlier SUCCESSFUL login of the same customer."),
    ("f.mins_since_out", f"Whole minutes since the latest earlier {OUT4} of the same account."),
    ("f.mins_since_reset", "Whole minutes since the latest earlier password reset of the same customer."),
    ("f.mins_since_sim_swap", "Whole minutes since the latest earlier SIM swap of the same customer."),
    ("f.new_device", "The new device id of the latest earlier device change of the same customer."),
    ("f.out_cnt_60m", f"Number of earlier {OUT4} of the same account in the 60 minutes before this event."),
    ("f.out_count_10m", f"Number of earlier {OUT4} of the same account in the 10 minutes before this event."),
    ("f.out_count_15m", f"Number of earlier {OUT4} of the same account in the 15 minutes before this event."),
    ("f.out_count_20m", f"Number of earlier {OUT4} of the same account in the 20 minutes before this event."),
    ("f.out_count_25m", f"Number of earlier {OUT4} of the same account in the 25 minutes before this event."),
    ("f.out_count_30m", f"Number of earlier {OUT4} of the same account in the 30 minutes before this event."),
    ("f.out_new_sum_90m", "Sum of amounts over earlier transfers of the same account to payees never paid before (first_seen null), in the 90 minutes before this event."),
    ("f.out_sum_15m", f"Sum of amounts over earlier {OUT4} of the same account in the 15 minutes before this event."),
    ("f.out_sum_30m", f"Sum of amounts over earlier {OUT4} of the same account in the 30 minutes before this event (this event NOT counted)."),
    ("f.out_sum_30m_inc", f"Sum of amounts over {OUT4} of the same account in the 30 minutes before this event. THIS EVENT COUNTS TOO."),
    ("f.out_sum_60m", f"Sum of amounts over earlier {OUT4} of the same account in the 60 minutes before this event."),
    ("f.out_sum_90m", f"Sum of amounts over earlier {OUT4} of the same account in the 90 minutes before this event."),
    ("f.payers_60m", "Number of different sending accounts among earlier transfers to the same payee account in the 60 minutes before this event (this event NOT counted)."),
    ("f.senders_15m", "Number of different sending accounts among transfers to the same payee account in the 15 minutes before this event. THIS EVENT COUNTS TOO."),
    ("f.senders_to_cp_60m", "Number of different sending accounts among transfers to the same payee account in the 60 minutes before this event. THIS EVENT COUNTS TOO."),
    ("f.small_card_10m", "Number of earlier card payments of the same card with amount at most 100, in the 10 minutes before this event."),
    ("f.tr_max_60m", "Largest amount among earlier transfers of the same account in the 60 minutes before this event."),
]

EVENT_FIELD_NAMES = {k for k, _ in EVENT_FIELDS}
BUILTIN_NAMES = {k for k, _ in BUILTIN_FACTS}
FEATURE_NAMES = {k for k, _ in FEATURES}
KNOWN_FACTS = EVENT_FIELD_NAMES | BUILTIN_NAMES | FEATURE_NAMES

UNDEFINED = "UNDEFINED"

OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
NUMERIC_OPS = {"gt", "gte", "lt", "lte"}
LIST_OPS = {"in", "not_in", "contains_any"}

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {
    "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING", "DORMANT_REACTIVATION", "NONE",
}

# Published enum values: a value said in plain words must map to exactly one of these.
ENUMS = {
    "event.type": EVENT_TYPES,
    "event.customer.segment": ["STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"],
    "event.customer.age_band": ["18-25", "26-35", "36-45", "46-59", "60+"],
    "event.rail": ["NPSB", "BEFTN", "RTGS", "INTERNAL"],
    "event.entry_mode": ["ONLINE", "POS"],
    "event.verdict": ["FRAUD", "LEGIT"],
}
