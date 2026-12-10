"""Every keyword-table feature and built-in fact against hand-computed values (Appendix A)."""
import pytest

from app.features import FactContext
from app.keywords import FEATURES, BUILTIN_FACTS
from app.state import Night
from app.util import MISSING
from tests.helpers import CUST, CUST2, ts

CFG = {"accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 5000}],
       "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500}

_seq = [0]


def E(type_, minute, **kw):
    _seq[0] += 1
    e = {"session_id": "F", "seq": _seq[0], "type": type_, "ts": ts(minute), "received_at": ts(minute)}
    e.update(kw)
    return e


def tr(minute, amount, account="A-1", cust=CUST, payee="X-7", first_seen=None, device="D-1",
       memo=None, geo="Dhaka"):
    e = E("TRANSFER", minute, customer=cust, account_id=account, amount=amount, rail="NPSB",
          device_id=device, geo=geo,
          counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen})
    if memo is not None:
        e["memo"] = memo
    return e


def history_night():
    """Timeline (minutes after 22:00). Current events are evaluated at t=50."""
    n = Night.from_config("F", CFG)
    evs = [
        E("LOGIN", 0, customer=CUST, device_id="D-1", geo="Dhaka", success=False),      # h1
        E("LOGIN", 5, customer=CUST, device_id="D-2", geo="Dhaka", success=False),      # h2
        E("LOGIN", 10, customer=CUST, device_id="D-1", geo="Dhaka", success=True),      # h3
        E("PASSWORD_RESET", 12, customer=CUST, device_id="D-1", method="SMS_OTP"),       # h4
        E("DEVICE_CHANGE", 14, customer=CUST, old_device_id="D-1", new_device_id="D-9"),  # h5
        E("SIM_SWAP", 15, customer=CUST),                                                # h6
        E("BENEFICIARY_ADD", 16, customer=CUST,
          beneficiary={"account_id": "X-7", "bank": "B", "name": "N"}),                 # h7
        tr(20, 12000, memo="rent"),                                                      # h8
        tr(25, 3000, account="A-2", cust=CUST2, first_seen="2026-12-01"),                # h9
        E("MFS_CASHOUT", 30, customer=CUST, account_id="A-1", amount=5000, agent_id="AG-1",
          geo="Dhaka", memo="cash"),                                                     # h10
        E("MFS_CASHOUT", 35, customer=CUST, account_id="A-1", amount=7000, agent_id="AG-2",
          geo="Dhaka"),                                                                  # h11 (no memo)
        E("CARD_TXN", 40, customer=CUST, account_id="A-1", amount=50, card_id="K-1",
          entry_mode="ONLINE", merchant={"id": "M", "category": "G", "country": "BD"}),  # h12
        E("CARD_TXN", 42, customer=CUST, account_id="A-1", amount=80, card_id="K-1",
          entry_mode="ONLINE", merchant={"id": "M", "category": "G", "country": "BD"}),  # h13
        E("CARD_TXN", 44, customer=CUST, account_id="A-1", amount=3000, card_id="K-1",
          entry_mode="POS", merchant={"id": "M", "category": "G", "country": "BD"}),     # h14
        E("BILL_PAY", 46, customer=CUST, account_id="A-1", amount=1000,
          biller_category="ELECTRICITY"),                                                # h15
        E("LOGIN", 48, customer=CUST, device_id="D-1", geo="Dhaka", success=False),     # h16
    ]
    for e in evs:
        n.record(e)
    return n


TRANSFER_EXPECT = {
    "f.out_count_10m": 4, "f.out_count_15m": 5, "f.out_count_20m": 6, "f.out_count_25m": 6,
    "f.out_count_30m": 7, "f.out_cnt_60m": 7,
    "f.out_sum_15m": 11130, "f.out_sum_30m": 28130, "f.out_sum_60m": 28130, "f.out_sum_90m": 28130,
    "f.out_sum_30m_inc": 48130, "f.out_new_sum_90m": 12000, "f.tr_max_60m": 12000,
    "f.mins_since_out": 4, "f.last_memo": "rent", "f.last_out_memo": None,
    "f.mins_since_sim_swap": 35, "f.mins_since_device_change": 36, "f.new_device": "D-9",
    "f.mins_since_reset": 38, "f.last_reset_method": "SMS_OTP",
    "f.mins_since_fail": 2, "f.mins_since_login": 40,
    "f.failed_logins_20m": 1, "f.failed_logins_30m": 1, "f.failed_25m": 1,
    "f.failed_logins_45m": 2,            # h2 at exactly t-45: window edge included
    "f.failed_logins_60m": 3,
    "f.dev_fail_30m": 1, "f.devices_60m": 2, "f.dev_people_60m": 2, "f.dev_big_60m": 1,
    "f.cust_amt_60m": 12000,
    "f.payers_60m": 2, "f.senders_to_cp_60m": 2, "f.senders_15m": 1, "f.cp_senders_30m": 2,
    "f.cash_count_60m": 2, "f.cashouts_10m": 0, "f.cash_max_45m": 7000, "f.agents_90m": 2,
    "f.bills_20m": 1,
    # card features need card_id, absent on a TRANSFER -> missing
    "f.card_30m": None, "f.card_cnt_5m": None, "f.card_count_10m": None, "f.card_txn_15m": None,
    "f.card_max_30m": None, "f.card_max_120m": None, "f.small_card_10m": None,
    # built-ins
    "account.balance": 100000, "txn.hour": 22, "txn.geo_is_home": True,
    "txn.amount_pct_of_monthly_avg": 66, "counterparty.is_new": True,
    "counterparty.first_seen_days": None, "counterparty.confirmed_fraud": False,
    "counterparty.mins_since_beneficiary_add": 34,
}


def val(ctx, name):
    v = ctx.get(name)
    return None if v is MISSING else v


def test_expectations_cover_every_keyword():
    assert set(TRANSFER_EXPECT) == set(FEATURES) | set(BUILTIN_FACTS)


@pytest.mark.parametrize("name", sorted(TRANSFER_EXPECT))
def test_transfer_reference(name):
    n = history_night()
    cur = tr(50, 20000, geo="Rajshahi")
    assert val(FactContext(cur, n), name) == TRANSFER_EXPECT[name]


CARD_EXPECT = {
    "f.card_cnt_5m": 0, "f.card_count_10m": 3, "f.card_txn_15m": 3, "f.card_30m": 3,
    "f.card_max_30m": 3000, "f.card_max_120m": 3000, "f.small_card_10m": 2,
    "txn.geo_is_home": None, "counterparty.is_new": None, "counterparty.confirmed_fraud": None,
    "f.dev_big_60m": None, "f.payers_60m": None, "f.out_count_10m": 4, "txn.hour": 22,
    "txn.amount_pct_of_monthly_avg": 0,
}


@pytest.mark.parametrize("name", sorted(CARD_EXPECT))
def test_card_reference(name):
    n = history_night()
    cur = E("CARD_TXN", 50, customer=CUST, account_id="A-1", amount=100, card_id="K-1",
            entry_mode="ONLINE", merchant={"id": "M", "category": "G", "country": "BD"})
    assert val(FactContext(cur, n), name) == CARD_EXPECT[name]


def test_card_max_120m_includes_current_when_larger():
    n = history_night()
    cur = E("CARD_TXN", 50, customer=CUST, account_id="A-1", amount=9999, card_id="K-1",
            entry_mode="ONLINE", merchant={"id": "M", "category": "G", "country": "BD"})
    ctx = FactContext(cur, n)
    assert val(ctx, "f.card_max_120m") == 9999 and val(ctx, "f.card_max_30m") == 3000


def test_cashout_reference():
    n = history_night()
    cur = E("MFS_CASHOUT", 50, customer=CUST, account_id="A-1", amount=100, agent_id="AG-3",
            geo="Rajshahi")
    ctx = FactContext(cur, n)
    assert val(ctx, "f.agents_90m") == 3                 # AG-1, AG-2 + current AG-3
    assert val(ctx, "f.cashouts_10m") == 0
    assert val(ctx, "f.cash_count_60m") == 2
    assert val(ctx, "f.dev_big_60m") is None             # cash-outs carry no device_id
    assert val(ctx, "txn.geo_is_home") is True
    assert val(ctx, "counterparty.is_new") is None
    # same agent as before is not a new distinct value
    cur2 = dict(cur, agent_id="AG-1")
    assert val(FactContext(cur2, n), "f.agents_90m") == 2


def test_bill_pay_has_no_geo_or_device():
    n = history_night()
    cur = E("BILL_PAY", 50, customer=CUST, account_id="A-1", amount=10, biller_category="GAS")
    ctx = FactContext(cur, n)
    assert val(ctx, "txn.geo_is_home") is None
    assert val(ctx, "f.dev_fail_30m") is None
    assert val(ctx, "f.bills_20m") == 1


def test_non_money_event_builtins_missing():
    n = history_night()
    cur = E("LOGIN", 50, customer=CUST, device_id="D-1", geo="Dhaka", success=True)
    ctx = FactContext(cur, n)
    for f in ("account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
              "counterparty.is_new"):
        assert val(ctx, f) is None
    assert val(ctx, "f.failed_logins_60m") == 3
    assert val(ctx, "f.dev_fail_30m") == 1


def test_first_seen_days_dhaka_calendar_and_midnight():
    n = history_night()
    assert val(FactContext(tr(50, 1, first_seen="2026-12-01"), n), "counterparty.first_seen_days") == 9
    late = tr(150, 1, first_seen="2026-12-10")           # 00:30 on 11 Dec, Dhaka
    ctx = FactContext(late, n)
    assert val(ctx, "counterparty.first_seen_days") == 1 and val(ctx, "txn.hour") == 0
    assert val(ctx, "counterparty.is_new") is False


def test_confirmed_fraud_and_new_payee_beneficiary():
    n = history_night()
    n.fraud_payees.add("X-7")
    ctx = FactContext(tr(50, 1), n)
    assert val(ctx, "counterparty.confirmed_fraud") is True
    ctx2 = FactContext(tr(50, 1, payee="X-8"), n)
    assert val(ctx2, "counterparty.confirmed_fraud") is False
    assert val(ctx2, "counterparty.mins_since_beneficiary_add") is None


def test_account_balance_is_available_after_holds():
    n = history_night()
    n.accounts["A-1"].held = 30000
    assert val(FactContext(tr(50, 1), n), "account.balance") == 70000


def test_pct_of_monthly_avg_zero_average_uses_one():
    n = history_night()
    cust = dict(CUST, avg_monthly_out=0)
    assert val(FactContext(tr(50, 7, cust=cust), n), "txn.amount_pct_of_monthly_avg") == 700


def test_window_edge_exactly_w_minutes_and_one_second_more():
    n = Night.from_config("F", CFG)
    n.record(E("LOGIN", 0, customer=CUST, device_id="D", geo="G", success=False))
    at_edge = E("LOGIN", 45, customer=CUST, device_id="D", geo="G", success=True)
    assert val(FactContext(at_edge, n), "f.failed_logins_45m") == 1
    past = dict(at_edge, ts=ts(45, 1))
    assert val(FactContext(past, n), "f.failed_logins_45m") == 0
    assert val(FactContext(past, n), "f.mins_since_fail") == 45     # 45m01s floors to 45


def test_distinct_values_are_typed_and_missing_values_skipped():
    n = Night.from_config("F", CFG)
    for i, acc in enumerate(["A-1", "A-2"]):
        n.record(tr(i, 10, account=acc, payee="X-1", cust=CUST if acc == "A-1" else CUST2))
    cur = tr(5, 10, account="A-1", payee="X-1")
    ctx = FactContext(cur, n)
    assert val(ctx, "f.payers_60m") == 2
    assert val(ctx, "f.senders_15m") == 2      # A-1 again (current) is not a new value


def test_latest_event_without_field_is_missing_not_older():
    n = Night.from_config("F", CFG)
    n.record(tr(1, 10, memo="old memo"))
    n.record(tr(2, 10))                         # latest transfer has no memo
    assert val(FactContext(tr(3, 10), n), "f.last_memo") is None
    n.record(tr(4, 10, memo=""))                # empty string is present
    assert val(FactContext(tr(5, 10), n), "f.last_memo") == ""


def test_event_fields_only_keyword_table_paths():
    n = Night.from_config("F", CFG)
    cur = tr(1, 10, memo="x")
    cur["extra_field"] = 5
    ctx = FactContext(cur, n)
    assert val(ctx, "event.amount") == 10
    assert val(ctx, "event.counterparty.first_seen") is None
    assert val(ctx, "event.memo") == "x"
    assert val(ctx, "event.extra_field") is None
    assert val(ctx, "event.seq") is None and val(ctx, "event.ts") is None
    assert val(ctx, "event.customer") is None   # objects never compare
    assert val(ctx, "risk.score") is None and val(ctx, "f.failed_logins_40m") is None
