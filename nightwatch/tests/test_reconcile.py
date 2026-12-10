"""Regex-vs-LLM reconciliation: outcome override, literals, windows, majority, last resort."""
import copy

import pytest

from app.reconcile import canon, ckey, fix_literals, invariants_ok, reconcile, remap_windows
from app.regex_parser import parse

FULL = ("If the customer has failed to log in 2 or more times in the 45 minutes before this "
        "event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an "
        "account takeover, and keep checking the rest.")
FULL_WHEN = {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                     {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}
PARTIAL = ("If the customer is aged 60 or more and the memo contains any of these, ignoring case: "
           "\"urgent\", \"জরুরি\", then hold it as a social engineering scam and keep checking "
           "the rest.")
PARTIAL_WHEN = {"all": [{"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
                        {"fact": "event.memo", "op": "contains_any",
                         "value": ["urgent", "জরুরি"]}]}


def cand(when, decision="APPROVE", reason="NONE", stop=True):
    return {"when": copy.deepcopy(when), "then": {"decision": decision, "reason": reason,
                                                  "freeze": False}, "stop": stop}


def test_canon_flattens_sorts_and_collapses():
    a = {"all": [{"all": [{"fact": "b", "op": "eq", "value": 1}]},
                 {"fact": "a", "op": "eq", "value": 1}]}
    b = {"all": [{"fact": "a", "op": "eq", "value": 1}, {"fact": "b", "op": "eq", "value": 1}]}
    assert ckey(a) == ckey(b)
    assert ckey({"any": [{"fact": "a", "op": "eq", "value": 1}]}) == \
        ckey({"fact": "a", "op": "eq", "value": 1})
    assert ckey({"not": {"fact": "a", "op": "eq", "value": 1}}) != \
        ckey({"fact": "a", "op": "eq", "value": 1})
    assert canon({"all": []}) is not None


def test_full_agreement_is_high_and_outcome_from_regex():
    rx = parse(FULL)
    v = reconcile(rx, [("gem", cand(FULL_WHEN)), ("groq", cand(FULL_WHEN))], final=False)
    assert v.confidence == "high" and v.source.startswith("regex+")
    assert v.rule["then"] == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}
    assert v.rule["stop"] is False


def test_llm_wrong_window_is_remapped_to_stated_window():
    rx = parse(FULL)
    wrong = {"all": [{"fact": "f.failed_logins_30m", "op": "gte", "value": 2},
                     {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}
    v = reconcile(rx, [("gem", cand(wrong))], final=False)
    assert v.confidence == "high" and ckey(v.rule["when"]) == ckey(FULL_WHEN)


def test_remap_to_undefined_window_gives_unknown_fact():
    out = remap_windows({"fact": "f.failed_logins_30m", "op": "gte", "value": 1}, [40])
    assert out["fact"].startswith("undefined:")


def test_full_disagreement_asks_more_then_falls_back_to_regex():
    rx = parse(FULL)
    other = {"all": [{"fact": "f.failed_logins_45m", "op": "gt", "value": 2},
                     {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}
    assert reconcile(rx, [("gem", cand(other))], final=False).need_more
    v = reconcile(rx, [("gem", cand(other))], final=True)
    assert v.source == "regex" and ckey(v.rule["when"]) == ckey(FULL_WHEN)


def test_two_llms_agreeing_against_regex_win_majority():
    rx = parse(FULL)
    other = {"all": [{"fact": "f.failed_logins_45m", "op": "gt", "value": 2},
                     {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}
    v = reconcile(rx, [("a", cand(other)), ("b", cand(other))], final=False)
    assert v.source == "llm-majority" and ckey(v.rule["when"]) == ckey(other)


def test_partial_two_llms_agree_and_keep_regex_leaves():
    rx = parse(PARTIAL)
    v = reconcile(rx, [("a", cand(PARTIAL_WHEN)), ("b", cand(PARTIAL_WHEN))], final=False)
    assert v.confidence == "high" and ckey(v.rule["when"]) == ckey(PARTIAL_WHEN)
    assert v.rule["then"]["reason"] == "SOCIAL_ENGINEERING_SCAM"


def test_partial_llm_literal_respelled_is_fixed():
    rx = parse(PARTIAL)
    import unicodedata
    resp = copy.deepcopy(PARTIAL_WHEN)
    resp["all"][1]["value"] = ["urgent", unicodedata.normalize("NFD", "জরুরি") + " "]
    v = reconcile(rx, [("a", cand(resp)), ("b", cand(resp))], final=False)
    assert v.source == "llm-agree" and v.confidence == "high"
    assert v.rule["when"]["all"][1]["value"] == ["urgent", "জরুরি"]


def test_invented_number_or_dropped_quote_fails_invariants():
    rx = parse(PARTIAL)
    bad_num = {"all": [{"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
                       {"fact": "event.amount", "op": "gte", "value": 999},
                       {"fact": "event.memo", "op": "contains_any", "value": ["urgent", "জরুরি"]}]}
    assert not invariants_ok(bad_num, rx)[0]
    dropped = {"all": [{"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
                       {"fact": "event.memo", "op": "contains_any", "value": ["urgent"]}]}
    assert not invariants_ok(dropped, rx)[0]
    assert invariants_ok(PARTIAL_WHEN, rx)[0]


def test_lone_unverified_candidate_is_used_as_last_resort():
    rx = parse(PARTIAL)
    dropped = {"all": [{"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
                       {"fact": "event.memo", "op": "contains_any", "value": ["urgent"]}]}
    assert reconcile(rx, [("a", cand(dropped))], final=False).need_more
    v = reconcile(rx, [("a", cand(dropped))], final=True)
    assert v.rule is not None and v.confidence == "low" and v.source.endswith("-unverified")


def test_invalid_candidates_and_nothing_left():
    rx = parse("Blah blah zzz.")
    junk = [("a", None), ("b", {"when": {"fact": "x"}}), ("c", {"oops": 1})]
    v = reconcile(rx, junk, final=True)
    assert v.rule is None


def test_partial_with_no_outcome_from_regex_takes_llm_outcome():
    rx = parse("Blah blah zzz.")
    v = reconcile(rx, [("a", cand({"fact": "event.amount", "op": "gte", "value": 1},
                                  "HOLD", "MULE_ACTIVITY")),
                       ("b", cand({"fact": "event.amount", "op": "gte", "value": 1},
                                  "HOLD", "MULE_ACTIVITY"))], final=True)
    # literal 1 is not in the text -> unverified, but still a usable last resort
    assert v.confidence == "low" and v.rule["then"]["decision"] == "HOLD"


def test_fix_literals_nfc_and_whitespace():
    c = {"fact": "event.memo", "op": "eq", "value": "Rent "}
    assert fix_literals(c, ["Rent"])["value"] == "Rent"
    c = {"fact": "event.memo", "op": "eq", "value": "RENT"}
    assert fix_literals(c, ["Rent"])["value"] == "RENT"          # case is never "fixed"
