"""The keyword table (Rule Language §2) as data.

FEATURES drives the feature engine; BUILTIN_FACTS lists built-in facts; KEYWORD_TABLE_TEXT
is the human-readable table fed to the LLM compiler.
"""
from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Callable

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN_TYPES = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_OUT_TYPES = OUT_TYPES
MONEY_TYPES = MONEY_IN_TYPES + MONEY_OUT_TYPES

EVENT_TYPES = (
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
    "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
    "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
)

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = (
    "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
    "DORMANT_REACTIVATION", "NONE",
)
OPS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing")

BUILTIN_FACTS = (
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
)

KEY_ACCOUNT = "account_id"
KEY_CUSTOMER = "customer.id"
KEY_CARD = "card_id"
KEY_DEVICE = "device_id"
KEY_PAYEE = "counterparty.account_id"


def _success_false(ev) -> bool:
    return ev.get("success") is False


def _success_true(ev) -> bool:
    return ev.get("success") is True


def _amount_ge(n):
    def f(ev):
        a = ev.get("amount")
        return type(a) in (int, float) and type(a) is not bool and a >= n
    return f


def _amount_le(n):
    def f(ev):
        a = ev.get("amount")
        return type(a) in (int, float) and type(a) is not bool and a <= n
    return f


def _first_seen_null(ev) -> bool:
    cp = ev.get("counterparty")
    return not isinstance(cp, dict) or cp.get("first_seen") is None


@dataclass(frozen=True)
class FeatureSpec:
    agg: str                      # count | distinct | sum | max | latest_field | mins_since
    types: tuple
    key: str
    window: int | None = None     # minutes; None for latest/mins_since
    include_current: bool = False
    field: str | None = None      # value path for distinct/sum/max/latest_field
    filter: Callable | None = dc_field(default=None, compare=False)


FEATURES: dict[str, FeatureSpec] = {
    "f.agents_90m": FeatureSpec("distinct", ("MFS_CASHOUT",), KEY_ACCOUNT, 90, True, "agent_id"),
    "f.bills_20m": FeatureSpec("count", ("BILL_PAY",), KEY_ACCOUNT, 20),
    "f.card_30m": FeatureSpec("count", ("CARD_TXN",), KEY_CARD, 30),
    "f.card_cnt_5m": FeatureSpec("count", ("CARD_TXN",), KEY_CARD, 5),
    "f.card_count_10m": FeatureSpec("count", ("CARD_TXN",), KEY_CARD, 10),
    "f.card_max_120m": FeatureSpec("max", ("CARD_TXN",), KEY_CARD, 120, True, "amount"),
    "f.card_max_30m": FeatureSpec("max", ("CARD_TXN",), KEY_CARD, 30, False, "amount"),
    "f.card_txn_15m": FeatureSpec("count", ("CARD_TXN",), KEY_CARD, 15),
    "f.cash_count_60m": FeatureSpec("count", ("MFS_CASHOUT",), KEY_CUSTOMER, 60),
    "f.cash_max_45m": FeatureSpec("max", ("MFS_CASHOUT",), KEY_ACCOUNT, 45, False, "amount"),
    "f.cashouts_10m": FeatureSpec("count", ("MFS_CASHOUT",), KEY_ACCOUNT, 10),
    "f.cp_senders_30m": FeatureSpec("distinct", ("TRANSFER",), KEY_PAYEE, 30, True, "account_id"),
    "f.cust_amt_60m": FeatureSpec("sum", ("TRANSFER", "LOGIN"), KEY_CUSTOMER, 60, False, "amount"),
    "f.dev_big_60m": FeatureSpec("count", ("TRANSFER", "MFS_CASHOUT"), KEY_DEVICE, 60,
                                 filter=_amount_ge(10000)),
    "f.dev_fail_30m": FeatureSpec("count", ("LOGIN",), KEY_DEVICE, 30, filter=_success_false),
    "f.dev_people_60m": FeatureSpec("distinct", ("LOGIN", "TRANSFER"), KEY_DEVICE, 60, False,
                                    "customer.id"),
    "f.devices_60m": FeatureSpec("distinct", ("LOGIN",), KEY_CUSTOMER, 60, False, "device_id"),
    "f.failed_25m": FeatureSpec("count", ("LOGIN",), KEY_CUSTOMER, 25, filter=_success_false),
    "f.last_memo": FeatureSpec("latest_field", ("TRANSFER",), KEY_ACCOUNT, field="memo"),
    "f.last_out_memo": FeatureSpec("latest_field", ("TRANSFER", "MFS_CASHOUT"), KEY_ACCOUNT,
                                   field="memo"),
    "f.last_reset_method": FeatureSpec("latest_field", ("PASSWORD_RESET",), KEY_CUSTOMER,
                                       field="method"),
    "f.mins_since_device_change": FeatureSpec("mins_since", ("DEVICE_CHANGE",), KEY_CUSTOMER),
    "f.mins_since_fail": FeatureSpec("mins_since", ("LOGIN",), KEY_CUSTOMER, filter=_success_false),
    "f.mins_since_login": FeatureSpec("mins_since", ("LOGIN",), KEY_CUSTOMER, filter=_success_true),
    "f.mins_since_out": FeatureSpec("mins_since", OUT_TYPES, KEY_ACCOUNT),
    "f.mins_since_reset": FeatureSpec("mins_since", ("PASSWORD_RESET",), KEY_CUSTOMER),
    "f.mins_since_sim_swap": FeatureSpec("mins_since", ("SIM_SWAP",), KEY_CUSTOMER),
    "f.new_device": FeatureSpec("latest_field", ("DEVICE_CHANGE",), KEY_CUSTOMER,
                                field="new_device_id"),
    "f.out_cnt_60m": FeatureSpec("count", OUT_TYPES, KEY_ACCOUNT, 60),
    "f.out_new_sum_90m": FeatureSpec("sum", ("TRANSFER",), KEY_ACCOUNT, 90, False, "amount",
                                     filter=_first_seen_null),
    "f.out_sum_30m_inc": FeatureSpec("sum", OUT_TYPES, KEY_ACCOUNT, 30, True, "amount"),
    "f.payers_60m": FeatureSpec("distinct", ("TRANSFER",), KEY_PAYEE, 60, False, "account_id"),
    "f.senders_15m": FeatureSpec("distinct", ("TRANSFER",), KEY_PAYEE, 15, True, "account_id"),
    "f.senders_to_cp_60m": FeatureSpec("distinct", ("TRANSFER",), KEY_PAYEE, 60, True,
                                       "account_id"),
    "f.small_card_10m": FeatureSpec("count", ("CARD_TXN",), KEY_CARD, 10,
                                    filter=_amount_le(100)),
    "f.tr_max_60m": FeatureSpec("max", ("TRANSFER",), KEY_ACCOUNT, 60, False, "amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = FeatureSpec("count", ("LOGIN",), KEY_CUSTOMER, _n,
                                                     filter=_success_false)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = FeatureSpec("count", OUT_TYPES, KEY_ACCOUNT, _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = FeatureSpec("sum", OUT_TYPES, KEY_ACCOUNT, _n, False, "amount")

EVENT_FIELDS = (
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band", "event.customer.account_age_days",
    "event.customer.last_active_days", "event.customer.avg_monthly_out",
    "event.customer.home_geo", "event.geo", "event.device_id", "event.rail", "event.memo",
    "event.counterparty.account_id", "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id", "event.merchant.id",
    "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method", "event.beneficiary.account_id",
    "event.beneficiary.bank", "event.beneficiary.name", "event.ref_seq", "event.verdict",
)


def is_known_fact(name: str) -> bool:
    return name in FEATURES or name in BUILTIN_FACTS or name.startswith("event.")


def is_reported_fact(name: str) -> bool:
    """Facts echoed in the response: built-ins and features from the table (not event.*)."""
    return name in FEATURES or name in BUILTIN_FACTS


# --- Human-readable table for the LLM prompt (wording follows Rule Language §2). ---
KEYWORD_TABLE_TEXT = r"""
EVENT TYPES (plain name): LOGIN (login), DEVICE_CHANGE (device change), SIM_SWAP (SIM swap),
PASSWORD_RESET (password reset), BENEFICIARY_ADD (beneficiary add), TRANSFER (transfer),
MFS_CASHOUT (MFS cash-out), CARD_TXN (card payment), BILL_PAY (bill payment),
SALARY_CREDIT (salary credit), REMITTANCE_IN (incoming remittance), ANALYST_VERDICT (analyst verdict).
"Outgoing payments" always means transfers, MFS cash-outs, card payments or bill payments.

EVENT FIELDS (read from the current event):
event.type; event.amount (whole Taka); event.account_id; event.customer.id;
event.customer.segment (STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL);
event.customer.age_band ("18-25","26-35","36-45","46-59","60+"); event.customer.account_age_days;
event.customer.last_active_days; event.customer.avg_monthly_out; event.customer.home_geo;
event.geo (where this event was made); event.device_id; event.rail (NPSB, BEFTN, RTGS, INTERNAL);
event.memo; event.counterparty.account_id; event.counterparty.bank; event.counterparty.name;
event.counterparty.first_seen; event.agent_id; event.card_id; event.merchant.id;
event.merchant.category; event.merchant.country; event.entry_mode (ONLINE, POS);
event.biller_category; event.source (who paid the salary); event.source_country;
event.success (login worked); event.old_device_id; event.new_device_id;
event.method (password reset method); event.beneficiary.account_id; event.beneficiary.bank;
event.beneficiary.name; event.ref_seq; event.verdict (FRAUD, LEGIT).

BUILT-IN FACTS:
account.balance = what the customer could still spend from the account just before this event.
txn.hour = hour (0-23) on a Dhaka clock when the event happened.
txn.geo_is_home = whether geo is exactly the customer's home geo (boolean).
txn.amount_pct_of_monthly_avg = floor(amount*100/max(1,avg_monthly_out)) i.e. amount as a percent of the monthly average.
counterparty.is_new = transfer to a payee this customer has never paid before (boolean).
counterparty.first_seen_days = how many days ago the customer first paid this payee.
counterparty.confirmed_fraud = analysts have confirmed this payee as a fraudster (boolean).
counterparty.mins_since_beneficiary_add = full minutes since this customer last added this payee as a beneficiary.

FEATURES (history of the night; "earlier" = before this event; windows include both ends):
f.agents_90m = number of different MFS agents among MFS cash-outs of the same account in the 90 minutes before this event, CURRENT EVENT ALSO COUNTS.
f.bills_20m = number of earlier bill payments of the same account in the 20 minutes before this event (current not counted).
f.card_30m = number of earlier card payments of the same card in the 30 minutes before.
f.card_cnt_5m = number of earlier card payments of the same card in the 5 minutes before.
f.card_count_10m = number of earlier card payments of the same card in the 10 minutes before.
f.card_txn_15m = number of earlier card payments of the same card in the 15 minutes before.
f.card_max_120m = largest amount among card payments of the same card in the 120 minutes before, CURRENT EVENT ALSO COUNTS.
f.card_max_30m = largest amount among earlier card payments of the same card in the 30 minutes before (current not counted).
f.cash_count_60m = number of earlier MFS cash-outs of the same CUSTOMER in the 60 minutes before.
f.cash_max_45m = largest amount among earlier MFS cash-outs of the same ACCOUNT in the 45 minutes before.
f.cashouts_10m = number of earlier MFS cash-outs of the same ACCOUNT in the 10 minutes before.
f.cp_senders_30m = number of different sending accounts among transfers to the same payee account in the 30 minutes before, CURRENT EVENT ALSO COUNTS.
f.cust_amt_60m = sum of amounts over earlier transfers or logins of the same customer in the 60 minutes before.
f.dev_big_60m = number of earlier transfers or MFS cash-outs from the same device with amount at least 10000 in the 60 minutes before.
f.dev_fail_30m = number of earlier failed logins on the same DEVICE in the 30 minutes before.
f.dev_people_60m = number of different customers among earlier logins or transfers on the same device in the 60 minutes before.
f.devices_60m = number of different devices among earlier logins of the same customer in the 60 minutes before.
f.failed_25m = number of earlier failed logins of the same customer in the 25 minutes before.
f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m = number of earlier failed logins of the same customer in the N minutes before (ONLY N = 20, 30, 45, 60 exist).
f.last_memo = memo of the latest earlier transfer of the same account.
f.last_out_memo = memo of the latest earlier transfer or MFS cash-out of the same account.
f.last_reset_method = method of the latest earlier password reset of the same customer.
f.mins_since_device_change = whole minutes since the latest earlier device change of the same customer.
f.mins_since_fail = whole minutes since the latest earlier failed login of the same customer.
f.mins_since_login = whole minutes since the latest earlier successful login of the same customer.
f.mins_since_out = whole minutes since the latest earlier outgoing payment of the same account.
f.mins_since_reset = whole minutes since the latest earlier password reset of the same customer.
f.mins_since_sim_swap = whole minutes since the latest earlier SIM swap of the same customer ("SIM was swapped N minutes ago").
f.new_device = new device id of the latest earlier device change of the same customer.
f.out_cnt_60m = number of earlier outgoing payments of the same account in the 60 minutes before.
f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m = number of earlier outgoing payments of the same account in the N minutes before (ONLY N = 10, 15, 20, 25, 30; 60 is f.out_cnt_60m).
f.out_new_sum_90m = sum of amounts over earlier transfers of the same account to payees never paid before (first_seen null) in the 90 minutes before.
f.out_sum_30m_inc = sum of amounts over outgoing payments of the same account in the 30 minutes before, CURRENT EVENT ALSO COUNTS.
f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m = sum of amounts over earlier outgoing payments of the same account in the N minutes before, current not counted (ONLY N = 15, 30, 60, 90).
f.payers_60m = number of different sending accounts among earlier transfers to the same payee account in the 60 minutes before (current NOT counted).
f.senders_15m = number of different sending accounts among transfers to the same payee account in the 15 minutes before, CURRENT EVENT ALSO COUNTS.
f.senders_to_cp_60m = number of different sending accounts among transfers to the same payee account in the 60 minutes before, CURRENT EVENT ALSO COUNTS.
f.small_card_10m = number of earlier card payments of the same card with amount at most 100 in the 10 minutes before.
f.tr_max_60m = largest amount among earlier transfers of the same account in the 60 minutes before.
""".strip()
