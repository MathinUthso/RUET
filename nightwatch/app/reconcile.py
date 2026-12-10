"""Compare regex and LLM compilations and decide the final rule (plan §7)."""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter

from .keywords import DECISIONS, REASONS, OPS
from .regex_parser import ParseResult, ENUM_VALUES, FEATURE_INTRINSIC_NUMBERS

MAX_DEPTH = 5


# ---------------------------------------------------------------- structure checks
def valid_cond(c, depth: int = 1) -> bool:
    if depth > MAX_DEPTH + 1 or not isinstance(c, dict):
        return False
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return len(c) == 1 and isinstance(c[k], list) and all(valid_cond(x, depth + 1) for x in c[k])
    if "not" in c:
        return len(c) == 1 and valid_cond(c["not"], depth + 1)
    if "fact" in c and "op" in c:
        if not isinstance(c["fact"], str) or c["op"] not in OPS:
            return False
        v = c.get("value")
        if c["op"] in ("in", "not_in", "contains_any"):
            return isinstance(v, list)
        if c["op"] in ("gt", "gte", "lt", "lte"):
            return type(v) in (int, float)
        return True
    return False


def valid_rule(r) -> bool:
    if not isinstance(r, dict) or not valid_cond(r.get("when")):
        return False
    th = r.get("then")
    if not isinstance(th, dict) or th.get("decision") not in DECISIONS or th.get("reason") not in REASONS:
        return False
    return type(r.get("stop")) is bool


def normalize_rule(r: dict) -> dict:
    th = r["then"]
    dec = th["decision"]
    return {"when": r["when"],
            "then": {"decision": dec, "reason": th["reason"],
                     "freeze": bool(th.get("freeze")) and dec == "DECLINE"},
            "stop": r["stop"]}


# ---------------------------------------------------------------- canonical form
def canon(c):
    if not isinstance(c, dict):
        return c
    for k in ("all", "any"):
        if k in c:
            kids = []
            for x in c[k]:
                x = canon(x)
                if isinstance(x, dict) and k in x and len(x) == 1:
                    kids.extend(x[k])            # flatten all/all, any/any
                else:
                    kids.append(x)
            if len(kids) == 1:
                return kids[0]
            kids.sort(key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
            return {k: kids}
    if "not" in c:
        return {"not": canon(c["not"])}
    v = c.get("value")
    if c.get("op") == "is_missing":
        v = None
    if type(v) is float and v.is_integer():
        v = int(v)
    return {"fact": c["fact"], "op": c["op"], "value": v}


def ckey(c) -> str:
    return json.dumps(canon(c), sort_keys=True, ensure_ascii=False)


def leaves(c, out=None) -> list:
    out = [] if out is None else out
    if isinstance(c, dict):
        for k in ("all", "any"):
            if k in c:
                for x in c[k]:
                    leaves(x, out)
                return out
        if "not" in c:
            return leaves(c["not"], out)
        out.append(json.dumps(canon(c), sort_keys=True, ensure_ascii=False))
    return out


# ---------------------------------------------------------------- literals
def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def fix_literals(c, quotes: list[str]):
    """Replace LLM string literals by the exact quoted text when they are NFC/case-equal."""
    if not isinstance(c, dict):
        return c
    for k in ("all", "any"):
        if k in c:
            return {k: [fix_literals(x, quotes) for x in c[k]]}
    if "not" in c:
        return {"not": fix_literals(c["not"], quotes)}

    def fix(s):
        if not isinstance(s, str) or s in quotes:
            return s
        for q in quotes:
            if _nfc(q) == _nfc(s):
                return q
        for q in quotes:
            if _nfc(q).strip() == _nfc(s).strip():
                return q
        return s
    v = c.get("value")
    v = [fix(x) for x in v] if isinstance(v, list) else fix(v)
    return {"fact": c["fact"], "op": c["op"], "value": v}


def _literals(c, nums: list, strs: list):
    if not isinstance(c, dict):
        return
    for k in ("all", "any"):
        if k in c:
            for x in c[k]:
                _literals(x, nums, strs)
            return
    if "not" in c:
        _literals(c["not"], nums, strs)
        return
    if c.get("op") == "is_missing":
        return
    v = c.get("value")
    for x in (v if isinstance(v, list) else [v]):
        if type(x) in (int, float) and type(x) is not bool:
            nums.append(int(x))
        elif isinstance(x, str):
            strs.append(x)
            if x in ENUM_VALUES:          # "60+", "26-35": their digits are said in the text
                nums.extend(int(n) for n in re.findall(r"\d+", x))


def invariants_ok(when, rx: ParseResult) -> tuple[bool, str]:
    nums, strs = [], []
    _literals(when, nums, strs)
    text_nums = Counter(rx.numbers)
    extra = Counter(nums) - text_nums
    enum_nums = Counter(int(n) for x in strs if x in ENUM_VALUES for n in re.findall(r"\d+", x))
    extra = extra - enum_nums
    if extra:
        return False, f"numbers not in text: {dict(extra)}"
    leftover = text_nums - Counter(nums)
    if any(n not in FEATURE_INTRINSIC_NUMBERS for n in leftover.elements()):
        return False, f"text numbers unused: {dict(leftover)}"
    q = Counter(rx.strings)
    s = Counter(strs)
    if q - s:
        return False, f"quoted strings unused: {dict(q - s)}"
    for x in (s - q).elements():
        if x not in ENUM_VALUES and not x.isupper():
            return False, f"string not quoted in text: {x!r}"
    return True, ""


def contains_leaves(when, required: list) -> bool:
    have = Counter(leaves(when))
    need = Counter(json.dumps(canon(lf), sort_keys=True, ensure_ascii=False) for lf in required)
    return not (need - have)


# ---------------------------------------------------------------- window remap
FAMILIES = {
    "failed_logins": {20: "f.failed_logins_20m", 25: "f.failed_25m", 30: "f.failed_logins_30m",
                      45: "f.failed_logins_45m", 60: "f.failed_logins_60m"},
    "out_count": {10: "f.out_count_10m", 15: "f.out_count_15m", 20: "f.out_count_20m",
                  25: "f.out_count_25m", 30: "f.out_count_30m", 60: "f.out_cnt_60m"},
    "out_sum": {15: "f.out_sum_15m", 30: "f.out_sum_30m", 60: "f.out_sum_60m", 90: "f.out_sum_90m"},
    "card_count": {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m",
                   30: "f.card_30m"},
    "senders_inc": {15: "f.senders_15m", 30: "f.cp_senders_30m", 60: "f.senders_to_cp_60m"},
}
FEATURE_WINDOW: dict[str, tuple[str, int]] = {}
for _fam, _m in FAMILIES.items():
    for _w, _k in _m.items():
        FEATURE_WINDOW[_k] = (_fam, _w)
_OTHER_WINDOWS = {"f.agents_90m": 90, "f.bills_20m": 20, "f.card_max_120m": 120,
                  "f.card_max_30m": 30, "f.cash_count_60m": 60, "f.cash_max_45m": 45,
                  "f.cashouts_10m": 10, "f.cust_amt_60m": 60, "f.dev_big_60m": 60,
                  "f.dev_fail_30m": 30, "f.dev_people_60m": 60, "f.devices_60m": 60,
                  "f.out_new_sum_90m": 90, "f.out_sum_30m_inc": 30, "f.payers_60m": 60,
                  "f.small_card_10m": 10, "f.tr_max_60m": 60}


def fact_window(name: str):
    if name in FEATURE_WINDOW:
        return FEATURE_WINDOW[name][1]
    return _OTHER_WINDOWS.get(name)


def _windowed_facts(c, out: list):
    if not isinstance(c, dict):
        return out
    for k in ("all", "any"):
        if k in c:
            for x in c[k]:
                _windowed_facts(x, out)
            return out
    if "not" in c:
        return _windowed_facts(c["not"], out)
    if fact_window(c.get("fact", "")) is not None:
        out.append(c["fact"])
    return out


def remap_windows(when, text_windows: list[int]):
    """Fix a family keyword whose window is not in the text, when the stated window is clear."""
    used = _windowed_facts(when, [])
    leftover = Counter(text_windows) - Counter(fact_window(f) for f in used)
    bad = [f for f in used if fact_window(f) not in text_windows]
    if not bad:
        return when
    free = list(leftover.elements())
    mapping = {}
    if len(bad) == 1 and len(free) == 1:
        f, w = bad[0], free[0]
        if f in FEATURE_WINDOW:
            fam = FEATURE_WINDOW[f][0]
            mapping[f] = FAMILIES[fam].get(w, f"undefined:{fam}_{w}m")

    def walk(c):
        if not isinstance(c, dict):
            return c
        for k in ("all", "any"):
            if k in c:
                return {k: [walk(x) for x in c[k]]}
        if "not" in c:
            return {"not": walk(c["not"])}
        return dict(c, fact=mapping.get(c["fact"], c["fact"]))
    return walk(when) if mapping else when


def windows_ok(when, text_windows: list[int]) -> bool:
    return all(fact_window(f) in text_windows for f in _windowed_facts(when, []))


# ---------------------------------------------------------------- decision
class Verdict:
    def __init__(self, rule=None, source="", confidence="", need_more=False, note=""):
        self.rule, self.source, self.confidence = rule, source, confidence
        self.need_more, self.note = need_more, note


def reconcile(rx: ParseResult, cands: list[tuple[str, dict | None]], final: bool) -> Verdict:
    """cands: [(provider, raw rule or None)]. final=True means no more LLM calls are possible."""
    scored: list[tuple[str, dict, list]] = []       # (source, normalized rule, problems)
    notes = []
    for src, r in cands:
        if r is None or not valid_rule(r):
            notes.append(f"{src}: invalid/none")
            continue
        r = normalize_rule(r)
        if rx.outcome is not None:
            r["then"] = dict(rx.outcome)
        if rx.stop is not None:
            r["stop"] = rx.stop
        r["when"] = fix_literals(r["when"], rx.strings)
        r["when"] = remap_windows(r["when"], rx.windows)
        problems = []
        if not windows_ok(r["when"], rx.windows):
            problems.append("feature window not stated in text")
        ok, why = invariants_ok(r["when"], rx)
        if not ok:
            problems.append(why)
        if problems:
            notes.append(f"{src}: {'; '.join(problems)}")
        scored.append((src, r, problems))
    valid = [(s, r) for s, r, p in scored if not p]

    rx_rule = rx.rule() if rx.full else None
    if rx_rule is not None:
        agree = [s for s, r, _ in scored if ckey(r["when"]) == ckey(rx_rule["when"])]
        if agree:
            return Verdict(rx_rule, "regex+" + "+".join(agree), "high")
        if len(valid) >= 2 and ckey(valid[0][1]["when"]) == ckey(valid[1][1]["when"]):
            return Verdict(valid[0][1], "llm-majority", "medium", note="; ".join(notes))
        if not final:
            return Verdict(need_more=True, note="regex/llm disagree")
        return Verdict(rx_rule, "regex", "medium", note="no majority; " + "; ".join(notes))

    # regex partial: prefer verified LLM candidates that keep every leaf regex was sure about
    good = [(s, r) for s, r in valid if contains_leaves(r["when"], rx.leaves)]
    if len(good) >= 2:
        if ckey(good[0][1]["when"]) == ckey(good[1][1]["when"]):
            return Verdict(good[0][1], "llm-agree", "high")
        if not final:
            return Verdict(need_more=True, note="llms disagree")
        best = _majority(good) or good[0]
        return Verdict(best[1], best[0], "medium", note="llms disagree; majority/primary")
    if good:
        if not final and (rx.outcome is None or len(scored) < 2):
            return Verdict(need_more=True, note="single verified candidate")
        return Verdict(good[0][1], good[0][0], "medium")
    if not final:
        return Verdict(need_more=True, note="; ".join(notes) or "no candidate")
    # last resort: the score ranks, it never rejects a lone candidate
    if scored:
        maj = _majority([(s, r) for s, r, _ in scored])
        if maj:
            return Verdict(maj[1], maj[0] + "-unverified", "low", note="; ".join(notes))
        best = min(scored, key=lambda x: (len(x[2]), not contains_leaves(x[1]["when"], rx.leaves)))
        return Verdict(best[1], best[0] + "-unverified", "low", note="; ".join(notes))
    return Verdict(note="; ".join(notes + rx.notes) or "no candidate")


def _majority(cands: list[tuple[str, dict]]):
    counts = Counter(ckey(r["when"]) for _, r in cands)
    if not counts:
        return None
    key, n = counts.most_common(1)[0]
    if n >= 2:
        return next((s, r) for s, r in cands if ckey(r["when"]) == key)
    return None
