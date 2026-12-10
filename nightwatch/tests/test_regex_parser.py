"""Deterministic parser: exact full parses, safe partials, authoritative outcome and literals."""
import json

import pytest

from app.reconcile import ckey
from app.regex_parser import parse

SEED = json.load(open(__import__("os").path.join(__import__("os").path.dirname(__file__), "..",
                                                   "app", "seed_cache.json"), encoding="utf-8"))
SEED_RULES = [(v.get("text", k), v["rule"]) for k, v in SEED.items()]


@pytest.mark.parametrize("text,rule", SEED_RULES)
def test_night0_texts_match_official(text, rule):
    r = parse(text)
    assert r.full
    got = r.rule()
    assert got["then"] == rule["then"] and got["stop"] == rule["stop"]
    assert ckey(got["when"]) == ckey(rule["when"])


def L(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


GOLD = [
    ("If the transfer is sent by RTGS, decline it as a mule activity and keep checking the rest.",
     L("event.rail", "eq", "RTGS"), ("DECLINE", "MULE_ACTIVITY", False), False),
    ("If the amount is more than 20000 Taka, hold it as a social engineering scam and don't check "
     "any further rules.", L("event.amount", "gt", 20000),
     ("HOLD", "SOCIAL_ENGINEERING_SCAM", False), True),
    ("If the customer's account has failed to log in 3 or more times in the 30 minutes before "
     "this event, decline it as an account takeover, freeze the account, and don't check any "
     "further rules.", L("f.failed_logins_30m", "gte", 3), ("DECLINE", "ACCOUNT_TAKEOVER", True),
     True),
    ("If the memo is missing or null, approve it with no fraud reason and keep checking the rest.",
     L("event.memo", "is_missing", None), ("APPROVE", "NONE", False), False),
    ("If the amount is at least 5000 Taka, approve it with no fraud reason and don't check any "
     "further rules.", L("event.amount", "gte", 5000), ("APPROVE", "NONE", False), True),
    ("If the account has sent 3 or more outgoing payments (transfers, MFS cash-outs, card payments "
     "or bill payments) in the 15 minutes before this one, hold it as mule activity and keep "
     "checking the rest.", L("f.out_count_15m", "gte", 3), ("HOLD", "MULE_ACTIVITY", False), False),
    ("If the amount is more than 20000 Taka, decline it as an account takeover and keep checking "
     "the rest.", L("event.amount", "gt", 20000), ("DECLINE", "ACCOUNT_TAKEOVER", False), False),
    # undefined window -> unknown keyword (never the nearest one)
    ("If the customer has failed to log in 2 or more times in the 40 minutes before this event, "
     "hold it as an account takeover and keep checking the rest.",
     L("f.failed_logins_40m", "gte", 2), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
]


@pytest.mark.parametrize("text,when,outcome,stop", GOLD)
def test_gold_full_parses(text, when, outcome, stop):
    r = parse(text)
    assert r.full, r.notes
    rule = r.rule()
    assert ckey(rule["when"]) == ckey(when)
    assert (rule["then"]["decision"], rule["then"]["reason"], rule["then"]["freeze"]) == outcome
    assert rule["stop"] is stop


# Texts the parser must not claim to fully understand (the LLM handles them).
NOT_FULL = [
    "If the customer is aged 60 or more and the memo contains any of these, ignoring case: "
    "\"urgent\", \"জরুরি\", then hold it as a social engineering scam and keep checking the rest.",
    "If it is not the case that the payee is new, approve it with no fraud reason and keep "
    "checking the rest.",
    "If either the amount is 100 or more or both the rail is RTGS and the memo is \"x\", hold it "
    "as a mule activity and keep checking the rest.",
    "If the customer segment is elderly, hold it as a social engineering scam and keep checking "
    "the rest.",
    "If the rail is one of \"RTGS\", \"BEFTN\", hold it as mule activity and keep checking the "
    "rest.",
    "If the amount is the string \"7000\", decline it as card testing and keep checking the rest.",
    "If the amount is something other than 500, hold it as dormant reactivation and keep "
    "checking the rest.",
    "If the amount is less than 100 Taka and the card was used 5 or more times in the 10 minutes "
    "before this one, decline it as card testing and keep checking the rest.",
    "If the amount is 100 or less, hold it as card testing or decline it as mule activity and "
    "keep checking the rest.",
    "Blah blah zzz.",
    "",
]


@pytest.mark.parametrize("text", NOT_FULL)
def test_hard_texts_are_partial_never_wrong(text):
    r = parse(text)
    assert not r.full and r.rule() is None


@pytest.mark.parametrize("text,outcome,stop", [
    (NOT_FULL[0], {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False}, False),
    (NOT_FULL[4], {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, False),
    (NOT_FULL[5], {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False}, False),
])
def test_outcome_extracted_even_when_condition_partial(text, outcome, stop):
    r = parse(text)
    assert r.outcome == outcome and r.stop is stop


def test_ambiguous_outcome_is_not_guessed():
    r = parse(NOT_FULL[8])
    assert r.outcome is None


def test_literals_extracted_exactly():
    r = parse(NOT_FULL[0])
    assert r.strings == ["urgent", "জরুরি"] and r.numbers == [60]
    assert {"fact": "event.memo", "op": "contains_any", "value": ["urgent", "জরুরি"]} in r.leaves
    r = parse("If the memo is \"Rent  \", hold it as mule activity and keep checking the rest.")
    assert r.strings == ["Rent  "]


def test_windows_collected():
    assert parse(GOLD[2][0]).windows == [30]
    assert parse(SEED_RULES[0][0]).windows == [10]


@pytest.mark.parametrize("text", [t for t, *_ in GOLD] + [t for t, _ in SEED_RULES])
def test_parse_is_deterministic(text):
    assert json.dumps(parse(text).rule(), sort_keys=True) == \
        json.dumps(parse(text).rule(), sort_keys=True)
