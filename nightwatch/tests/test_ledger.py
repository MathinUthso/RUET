"""§10.2 pipeline: funds, rules, combine policies, hold capacity, freeze, verdicts, INTERNAL."""
import pytest

from app.main import SESSIONS
from tests.helpers import CUST2, NightClient, put_rule, uniq

pytestmark = pytest.mark.anyio


def amt_rule(op, value, decision="HOLD", reason="MULE_ACTIVITY", freeze=False, stop=False):
    return put_rule(uniq("amt"), {"fact": "event.amount", "op": op, "value": value},
                    decision=decision, reason=reason, freeze=freeze, stop=stop)


def acct(n, a="A-1"):
    return SESSIONS[n.sid].night.accounts[a]


# ---------------------------------------------------------------- funds / money in
async def test_money_in_shape_and_no_facts(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("gte", 1, "DECLINE"))])
    await n.start()
    for ev in (n.salary(1, 500), n.remit(2, 250)):
        s, b = await n.post(ev)
        assert s == 200 and b["decision"] == "APPROVE" and b["reason_codes"] == ["NONE"]
        assert b["matched_rules"] == [] and b["actions"] == [] and "facts" not in b
        assert "explanation" in b
    assert b["balance_after"] == 100750


async def test_equal_amount_passes_funds_check_and_uses_available(client):
    hold = amt_rule("eq", 60)
    n = NightClient(client, accounts=(("A-1", "C-1", 100),), rules=[("R", 1, hold)])
    await n.start()
    s, b = await n.post(n.transfer(1, 60))
    assert b["decision"] == "HOLD" and b["balance_after"] == 40
    s, b = await n.post(n.transfer(2, 41))                   # balance 100, available 40
    assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["balance_after"] == 40
    assert "facts" not in b and b["matched_rules"] == []
    s, b = await n.post(n.transfer(3, 40))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 0


async def test_account_balance_fact_is_available_before_event(client):
    r = put_rule(uniq("bal"), {"fact": "account.balance", "op": "lt", "value": 100},
                 decision="DECLINE", reason="MULE_ACTIVITY")
    n = NightClient(client, accounts=(("A-1", "C-1", 150),), rules=[("R", 1, r)])
    await n.start()
    assert (await n.post(n.transfer(1, 60)))[1]["facts"] == {"account.balance": 150}
    s, b = await n.post(n.transfer(2, 10))
    assert b["decision"] == "DECLINE" and b["facts"] == {"account.balance": 90}


# ---------------------------------------------------------------- combine / order
def two_rules():
    return [("R-1", 1, amt_rule("gte", 1, "HOLD", "MULE_ACTIVITY")),
            ("R-2", 2, amt_rule("gte", 1, "DECLINE", "ACCOUNT_TAKEOVER"))]


def R(rid, pr, decision, reason):
    return (rid, pr, amt_rule("gte", 1, decision, reason))


@pytest.mark.parametrize("rules,decision,reasons", [
    # strictest decision wins; reasons only from rules with the winning decision
    ([R("R-1", 1, "HOLD", "MULE_ACTIVITY"), R("R-2", 2, "DECLINE", "ACCOUNT_TAKEOVER")],
     "DECLINE", ["ACCOUNT_TAKEOVER"]),
    ([R("R-1", 1, "DECLINE", "CARD_TESTING"), R("R-2", 2, "HOLD", "MULE_ACTIVITY"),
      R("R-3", 3, "DECLINE", "ACCOUNT_TAKEOVER")], "DECLINE", ["CARD_TESTING", "ACCOUNT_TAKEOVER"]),
    ([R("R-1", 1, "APPROVE", "NONE"), R("R-2", 2, "HOLD", "MULE_ACTIVITY"),
      R("R-3", 3, "HOLD", "MULE_ACTIVITY")], "HOLD", ["MULE_ACTIVITY"]),
    ([R("R-1", 1, "HOLD", "SOCIAL_ENGINEERING_SCAM"), R("R-2", 2, "APPROVE", "NONE"),
      R("R-3", 3, "HOLD", "MULE_ACTIVITY")], "HOLD", ["SOCIAL_ENGINEERING_SCAM", "MULE_ACTIVITY"]),
    ([R("R-1", 1, "APPROVE", "NONE"), R("R-2", 2, "APPROVE", "NONE")], "APPROVE", ["NONE"]),
    ([R("R-1", 1, "APPROVE", "NONE")], "APPROVE", ["NONE"]),
])
async def test_combine_strictest_and_winning_reasons(client, rules, decision, reasons):
    n = NightClient(client, rules=rules)
    await n.start()
    b = (await n.post(n.transfer(1, 10)))[1]
    assert (b["decision"], b["reason_codes"]) == (decision, reasons)
    assert b["matched_rules"] == [r[0] for r in rules]          # every matched rule is listed


async def test_capacity_exceeded_replaces_winning_reasons(client):
    rules = [R("R-1", 1, "HOLD", "MULE_ACTIVITY"), R("R-2", 2, "APPROVE", "NONE")]
    n = NightClient(client, rules=rules, cap=0)
    await n.start()
    b = (await n.post(n.transfer(1, 10)))[1]
    assert (b["decision"], b["reason_codes"], b["matched_rules"]) == \
        ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-1", "R-2"])


async def test_priority_then_codepoint_id_order_and_stop(client):
    stop = amt_rule("gte", 1, "HOLD", "CARD_TESTING", stop=True)
    later = put_rule(uniq("later"), {"fact": "f.out_count_10m", "op": "gte", "value": 0},
                     decision="DECLINE", reason="MULE_ACTIVITY")
    rules = [("R-9", 5, later), ("R-10", 5, stop), ("R-2", 9, later)]
    n = NightClient(client, rules=rules)
    await n.start()
    b = (await n.post(n.transfer(1, 10)))[1]
    # "R-10" < "R-9" by codepoint; it stops, so R-9/R-2 are skipped but their facts reported
    assert b["matched_rules"] == ["R-10"] and b["decision"] == "HOLD"
    assert b["facts"] == {"f.out_count_10m": 0}


async def test_disabled_rule_skipped_and_facts_excluded(client):
    r = put_rule(uniq("dis"), {"fact": "f.mins_since_sim_swap", "op": "is_missing", "value": None},
                 decision="DECLINE", reason="ACCOUNT_TAKEOVER")
    n = NightClient(client, rules=[("R-1", 1, r, False)])
    await n.start()
    b = (await n.post(n.transfer(1, 10)))[1]
    assert b["decision"] == "APPROVE" and b["facts"] == {} and b["matched_rules"] == []


async def test_facts_exclude_event_fields_and_report_null_for_missing(client):
    r = put_rule(uniq("facts"), {"all": [
        {"fact": "event.amount", "op": "gte", "value": 1},
        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        {"fact": "f.failed_logins_40m", "op": "gte", "value": 1},       # not a keyword
        {"not": {"fact": "counterparty.is_new", "op": "eq", "value": False}}]})
    n = NightClient(client, rules=[("R", 1, r)])
    await n.start()
    b = (await n.post(n.transfer(1, 10)))[1]
    assert b["facts"] == {"f.mins_since_sim_swap": None, "counterparty.is_new": True}


# ---------------------------------------------------------------- default decisions
async def test_default_hold_consumes_capacity_default_decline_never_freezes(client):
    n = NightClient(client, default=("HOLD", "MULE_ACTIVITY"), cap=1)
    await n.start()
    b1 = (await n.post(n.transfer(1, 10)))[1]
    b2 = (await n.post(n.transfer(2, 10)))[1]
    assert b1["decision"] == "HOLD" and b1["matched_rules"] == []
    assert b2["decision"] == "APPROVE" and b2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b2["balance_after"] == 100000 - 10 - 10
    m = NightClient(client, default=("DECLINE", "MULE_ACTIVITY"))
    await m.start()
    b = (await m.post(m.transfer(1, 10)))[1]
    assert b["decision"] == "DECLINE" and b["actions"] == [] and not acct(m).frozen


# ---------------------------------------------------------------- hold capacity
async def test_capacity_per_dhaka_hour_bucket(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("gte", 1))], cap=2)
    await n.start()
    out = []
    for minute in (10, 20, 59, 60, 61, 62, 119):     # 22:10 22:20 22:59 | 23:00 23:01 23:02 23:59
        out.append((await n.post(n.transfer(minute, 1)))[1]["decision"])
    assert out == ["HOLD", "HOLD", "APPROVE", "HOLD", "HOLD", "APPROVE", "APPROVE"]
    # 00:xx next day is a new bucket
    assert (await n.post(n.transfer(121, 1)))[1]["decision"] == "HOLD"


async def test_capacity_zero_and_not_returned_after_verdict(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("gte", 1))], cap=1)
    await n.start()
    e = n.transfer(1, 100)
    assert (await n.post(e))[1]["decision"] == "HOLD"
    await n.post(n.verdict(2, e["seq"], "FRAUD"))
    assert (await n.post(n.transfer(3, 100)))[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    z = NightClient(client, rules=[("R", 1, amt_rule("gte", 1))], cap=0)
    await z.start()
    b = (await z.post(z.transfer(1, 5)))[1]
    assert b["decision"] == "APPROVE" and b["matched_rules"] != [] and b["balance_after"] == 99995


async def test_capacity_counts_per_night_not_per_account(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("gte", 1))], cap=1)
    await n.start()
    assert (await n.post(n.transfer(1, 1)))[1]["decision"] == "HOLD"
    b = (await n.post(n.transfer(2, 1, account="A-2", cust=CUST2)))[1]
    assert b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


# ---------------------------------------------------------------- freeze
async def test_freeze_only_with_final_decline_from_freezing_rule(client):
    rules = [("R-1", 1, amt_rule("gte", 1000, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True))]
    n = NightClient(client, rules=rules)
    await n.start()
    assert (await n.post(n.transfer(1, 999)))[1]["actions"] == []
    b = (await n.post(n.transfer(2, 1000)))[1]
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert b["balance_after"] == 100000 - 999
    b = (await n.post(n.card(3, 1)))[1]
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["actions"] == [] and "facts" not in b
    b = (await n.post(n.salary(4, 50)))[1]
    assert b["decision"] == "APPROVE" and b["balance_after"] == 100000 - 999 + 50
    # other accounts unaffected
    assert (await n.post(n.transfer(5, 1, account="A-2", cust=CUST2)))[1]["decision"] == "APPROVE"


async def test_decline_beats_earlier_hold_and_freezes(client):
    rules = [("R-1", 1, amt_rule("gte", 1, "HOLD", "MULE_ACTIVITY")),
             ("R-2", 2, amt_rule("gte", 1, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True))]
    n = NightClient(client, rules=rules)
    await n.start()
    b = (await n.post(n.transfer(1, 1)))[1]
    assert b["decision"] == "DECLINE" and b["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and acct(n).frozen


async def test_hold_rule_freeze_flag_never_freezes(client):
    rules = [("R-1", 1, amt_rule("gte", 1, "HOLD", "MULE_ACTIVITY", freeze=True))]
    n = NightClient(client, rules=rules)
    await n.start()
    b = (await n.post(n.transfer(1, 1)))[1]
    assert b["decision"] == "HOLD" and b["actions"] == [] and not acct(n).frozen


async def test_freeze_when_any_matched_decline_rule_freezes(client):
    rules = [("R-1", 1, amt_rule("gte", 1, "DECLINE", "MULE_ACTIVITY")),
             ("R-2", 2, amt_rule("gte", 1, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True))]
    n = NightClient(client, rules=rules)
    await n.start()
    b = (await n.post(n.transfer(1, 1)))[1]
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]


# ---------------------------------------------------------------- verdicts
async def test_verdict_fraud_releases_legit_captures(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("gte", 1))])
    await n.start()
    h1 = n.transfer(1, 1000)
    h2 = n.transfer(2, 2000)
    await n.post(h1)
    assert (await n.post(h2))[1]["balance_after"] == 97000
    assert (await n.post(n.verdict(3, h1["seq"], "FRAUD")))[1]["decision"] == "ACK"
    assert acct(n).available == 98000 and acct(n).balance == 100000
    await n.post(n.verdict(4, h2["seq"], "LEGIT"))
    assert acct(n).available == 98000 and acct(n).balance == 98000 and acct(n).held == 0
    # repeated / conflicting verdicts change nothing
    await n.post(n.verdict(5, h2["seq"], "FRAUD"))
    await n.post(n.verdict(6, h1["seq"], "LEGIT"))
    assert (acct(n).balance, acct(n).held) == (98000, 0)


async def test_verdict_no_money_effect_cases(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("eq", 7))], cap=1)
    await n.start()
    ap = n.transfer(1, 100)                    # APPROVE
    await n.post(ap)
    h = n.transfer(2, 7)                       # HOLD
    await n.post(h)
    conv = n.transfer(3, 7)                    # capacity -> APPROVE
    assert (await n.post(conv))[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    lg = n.login(4, True)
    await n.post(lg)
    before = (acct(n).balance, acct(n).held)
    for ref in (ap["seq"], conv["seq"], lg["seq"], 1, 999):
        await n.post(n.verdict(5, ref, "LEGIT"))
    v = n.verdict(6, 0, "LEGIT")
    v["ref_seq"] = v["seq"]                    # self reference
    assert (await n.post(v))[1]["decision"] == "ACK"
    assert (acct(n).balance, acct(n).held) == before


async def test_verdict_future_ref_does_not_touch_later_hold(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("gte", 1))])
    await n.start()
    v = n.verdict(1, 3, "LEGIT")               # seq 2 references seq 3 (future)
    await n.post(v)
    h = n.transfer(2, 500)
    assert h["seq"] == 3
    await n.post(h)
    assert acct(n).held == 500


async def test_fraud_verdict_marks_payee_whatever_decision(client):
    cf = put_rule(uniq("cf"), {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                  decision="DECLINE", reason="MULE_ACTIVITY")
    n = NightClient(client, accounts=(("A-1", "C-1", 100),), rules=[("R", 1, cf)])
    await n.start()
    declined = n.transfer(1, 1000, payee="X-BAD")              # insufficient funds
    assert (await n.post(declined))[1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert (await n.post(n.transfer(2, 1, payee="X-BAD")))[1]["decision"] == "APPROVE"
    await n.post(n.verdict(3, declined["seq"], "FRAUD"))
    b = (await n.post(n.transfer(4, 1, payee="X-BAD")))[1]
    assert b["decision"] == "DECLINE" and b["facts"] == {"counterparty.confirmed_fraud": True}
    b = (await n.post(n.transfer(5, 1, payee="X-OK")))[1]
    assert b["facts"] == {"counterparty.confirmed_fraud": False}


async def test_legit_verdict_or_fraud_on_cashout_marks_nothing(client):
    cf = put_rule(uniq("cf2"), {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                  decision="DECLINE", reason="MULE_ACTIVITY")
    n = NightClient(client, rules=[("R", 1, cf)])
    await n.start()
    t = n.transfer(1, 1, payee="X-1")
    await n.post(t)
    await n.post(n.verdict(2, t["seq"], "LEGIT"))
    co = n.cashout(3, 1)
    await n.post(co)
    await n.post(n.verdict(4, co["seq"], "FRAUD"))
    assert SESSIONS[n.sid].night.fraud_payees == set()


# ---------------------------------------------------------------- INTERNAL transfers
async def test_internal_approve_credits_receiver_even_if_frozen(client):
    fr = put_rule(uniq("frz"), {"fact": "event.amount", "op": "eq", "value": 3},
                  decision="DECLINE", reason="MULE_ACTIVITY", freeze=True)
    n = NightClient(client, rules=[("R", 1, fr)])
    await n.start()
    await n.post(n.transfer(1, 3, account="A-2", cust=CUST2))   # freezes A-2
    assert acct(n, "A-2").frozen
    b = (await n.post(n.transfer(2, 700, rail="INTERNAL", payee="A-2")))[1]
    assert b["decision"] == "APPROVE" and b["balance_after"] == 99300
    assert acct(n, "A-2").balance == 5700


async def test_internal_hold_then_legit_or_fraud(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("gte", 100))])
    await n.start()
    h1 = n.transfer(1, 100, rail="INTERNAL", payee="A-2")
    h2 = n.transfer(2, 200, rail="INTERNAL", payee="A-2")
    await n.post(h1)
    await n.post(h2)
    assert acct(n, "A-2").balance == 5000
    await n.post(n.verdict(3, h1["seq"], "LEGIT"))
    assert acct(n, "A-2").balance == 5100 and acct(n).balance == 99900
    await n.post(n.verdict(4, h2["seq"], "FRAUD"))
    assert acct(n, "A-2").balance == 5100 and acct(n).available == 99900


async def test_internal_capacity_converted_credits_receiver(client):
    n = NightClient(client, rules=[("R", 1, amt_rule("gte", 1))], cap=0)
    await n.start()
    b = (await n.post(n.transfer(1, 50, rail="INTERNAL", payee="A-2")))[1]
    assert b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert acct(n, "A-2").balance == 5050


async def test_explanations_present_on_every_money_response(client):
    n = NightClient(client, accounts=(("A-1", "C-1", 10),), rules=[("R", 1, amt_rule("eq", 5))])
    await n.start()
    for e in (n.transfer(1, 5), n.transfer(2, 50), n.card(3, 1), n.salary(4, 1)):
        b = (await n.post(e))[1]
        assert isinstance(b.get("explanation"), str) and b["explanation"]
    b = (await n.post(n.login(5, True)))[1]
    assert b == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
