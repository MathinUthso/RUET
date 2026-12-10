"""Leaf and group semantics (Rule Language §1.3–1.4): strict JSON types, missing => false."""
import unicodedata

import pytest

from app.evaluator import cond_facts, eval_cond, eval_leaf
from app.util import MISSING

M = MISSING
CASES = [
    # eq / neq: same JSON type only
    (5, "eq", 5, True), (5, "eq", "5", False), ("5", "eq", 5, False), (True, "eq", 1, False),
    (1, "eq", True, False), (True, "eq", True, True), (False, "eq", 0, False),
    ("abc", "eq", "ABC", False), ("abc", "eq", "abc", True), (None, "eq", None, False),
    (5, "neq", 6, True), (5, "neq", 5, False), (5, "neq", "5", False), (True, "neq", 1, False),
    (M, "neq", 5, False), (None, "neq", 5, False), (M, "eq", None, False),
    # comparisons: non-bool numbers only
    (5, "gt", 4, True), (5, "gt", 5, False), (5, "gte", 5, True), (5, "lt", 6, True),
    (5, "lte", 5, True), (-1, "lt", 0, True), (True, "gt", 0, False), (5, "gt", True, False),
    ("5", "gt", 4, False), (5, "gt", "4", False), (M, "lt", 10, False), (None, "lte", 0, False),
    (10**30, "gt", 10**29, True),
    # in / not_in: typed element equality
    ("RTGS", "in", ["NPSB", "RTGS"], True), ("rtgs", "in", ["RTGS"], False),
    (1, "in", ["1", True], False), (True, "in", [1], False), (1, "in", [1], True),
    ("x", "in", [], False), ("x", "not_in", [], True), ("x", "not_in", ["x"], False),
    (1, "not_in", ["1"], True), (M, "not_in", ["x"], False), (None, "not_in", [1], False),
    ("x", "in", "x", False),
    # contains_any: NFC + lower, substring
    ("Please send URGENT", "contains_any", ["urgent"], True),
    ("hello", "contains_any", ["HELL"], True), ("hello", "contains_any", [], False),
    ("hello", "contains_any", [""], True), ("", "contains_any", [""], True),
    ("", "contains_any", ["a"], False), (M, "contains_any", [""], False),
    (5, "contains_any", ["5"], False), ("abc", "contains_any", [5, "z"], False),
    ("টাকা পাঠাও এখনই", "contains_any", ["পাঠাও"], True),
    ("taka pathao", "contains_any", ["টাকা পাঠাও"], False),     # no transliteration
    ("TAKA Pathao bhai", "contains_any", ["taka pathao"], True),
    # is_missing
    (M, "is_missing", None, True), (None, "is_missing", None, True), ("", "is_missing", None, False),
    (0, "is_missing", None, False), (False, "is_missing", None, False),
    # unknown op
    (5, "between", [1, 9], False),
]


@pytest.mark.parametrize("val,op,value,expected", CASES)
def test_leaf(val, op, value, expected):
    assert eval_leaf(val, op, value) is expected


def test_contains_any_nfc_vs_nfd_bangla():
    composed = "\u09df"                                    # য় precomposed
    decomposed = unicodedata.normalize("NFD", composed)    # য + nukta
    assert composed != decomposed
    assert eval_leaf("x" + decomposed + "x", "contains_any", [composed])
    assert eval_leaf("x" + composed, "contains_any", [decomposed])
    # eq stays exact: no normalisation
    assert not eval_leaf(decomposed, "eq", composed)


def test_lower_not_casefold():
    assert not eval_leaf("STRASSE", "contains_any", ["straße"])


class Ctx:
    def __init__(self, d):
        self.d = d

    def get(self, n):
        return self.d.get(n, MISSING)


@pytest.mark.parametrize("cond,expected", [
    ({"all": []}, True), ({"any": []}, False), ({"not": {"any": []}}, True),
    ({"not": {"fact": "x", "op": "eq", "value": 1}}, True),          # missing under not -> true
    ({"not": {"fact": "a", "op": "eq", "value": 1}}, False),
    ({"all": [{"fact": "a", "op": "eq", "value": 1}, {"fact": "x", "op": "is_missing"}]}, True),
    ({"any": [{"fact": "x", "op": "gt", "value": 0}, {"fact": "a", "op": "lt", "value": 2}]}, True),
    ({"not": {"not": {"fact": "a", "op": "gte", "value": 1}}}, True),
    ("garbage", False), ({}, False),
])
def test_groups(cond, expected):
    assert eval_cond(cond, Ctx({"a": 1})) is expected


def test_cond_facts_order_and_dedupe():
    c = {"all": [{"fact": "b", "op": "eq", "value": 1},
                 {"any": [{"fact": "a", "op": "eq", "value": 1},
                          {"not": {"fact": "b", "op": "eq", "value": 2}}]}]}
    out = cond_facts(c, [])
    assert out[0] == "b" and set(out) == {"a", "b"} and len(out) == len(set(out))
