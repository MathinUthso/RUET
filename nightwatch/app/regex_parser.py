"""Deterministic rule-text parser built from Rule Language §1.7 conventions.

It is authoritative for the OUTCOME (closed vocabulary) and for LITERALS (numbers and quoted
strings). For the condition it handles the common shapes (a conjunction of leaves, optionally
with one either/or group) and reports `full=False` whenever it is not sure, so the LLM path and
the reconciler decide.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .keywords import FEATURES

REASON_PHRASES = [
    (r"account takeover", "ACCOUNT_TAKEOVER"),
    (r"mule activity", "MULE_ACTIVITY"),
    (r"social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    (r"card testing", "CARD_TESTING"),
    (r"dormant reactivation", "DORMANT_REACTIVATION"),
    (r"no fraud reason", "NONE"),
]

SEGMENT_WORDS = {
    "student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS",
    "elderly": "ELDERLY", "expat family": "EXPAT_FAMILY", "expat_family": "EXPAT_FAMILY",
    "general": "GENERAL",
}
ENUM_VALUES = {
    "NPSB", "BEFTN", "RTGS", "INTERNAL", "ONLINE", "POS", "FRAUD", "LEGIT",
    "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL",
    "18-25", "26-35", "36-45", "46-59", "60+",
    "LOGIN", "DEVICE_CHANGE", "SIM_SWAP", "PASSWORD_RESET", "BENEFICIARY_ADD", "TRANSFER",
    "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN", "ANALYST_VERDICT",
}
# numbers that are part of a feature's own definition, not a rule value
FEATURE_INTRINSIC_NUMBERS = {10000, 100}

FILLER_WORDS = set("""
if when whenever then three two four five six things thing come comes together on top of both
those all these and it its it's is the rule matches once that following conditions are met
true hold holds also as well apply applies case cases here so any following: together:
""".split())


@dataclass
class ParseResult:
    outcome: dict | None = None          # {"decision","reason","freeze"} + "stop"
    stop: bool | None = None
    when: dict | None = None
    full: bool = False
    numbers: list = field(default_factory=list)       # value numbers in the condition text
    windows: list = field(default_factory=list)       # window numbers ("N minutes before")
    strings: list = field(default_factory=list)       # quoted strings, exact
    leaves: list = field(default_factory=list)        # leaves the parser is confident about
    notes: list = field(default_factory=list)

    def rule(self) -> dict | None:
        if self.outcome is None or self.stop is None or self.when is None:
            return None
        return {"when": self.when, "then": dict(self.outcome), "stop": self.stop}


QUOTE_RE = re.compile(r'"([^"]*)"')
NUM_RE = re.compile(r"(?<![\w.])-?\d+(?![\w.])")
WINDOW_RE = re.compile(
    r"(?:\b(?:in|during|over|within|from)\s+)?(?:the\s+)?(?:last\s+|past\s+|previous\s+)?"
    r"(-?\d+)\s+minutes?\s+(?:right\s+|immediately\s+)?before\s+(?:this|the current|the present)?"
    r"\s*(?:one|event|payment|transaction|transfer|cash-out)?"
    r"|\b(?:in|during|over|within)\s+the\s+(?:last|past|previous)\s+(-?\d+)\s+minutes?")
OUTKINDS_RE = re.compile(
    r"\(?\s*(?:an?\s+)?transfers?\s*,\s*(?:an?\s+)?mfs\s+cash-?outs?\s*,\s*(?:an?\s+)?card\s+"
    r"payments?\s*,?\s*or\s+(?:an?\s+)?bill\s+payments?\s*\)?")


def _normalize(text: str) -> str:
    t = text.replace("“", '"').replace("”", '"').replace("’", "'")
    t = t.replace("‘", "'")
    return re.sub(r"\s+", " ", t).strip()


def _extract_outcome(low: str, res: ParseResult) -> str:
    """Find decision/reason/freeze/stop; return the text with outcome phrases removed."""
    decisions = set()
    for m in re.finditer(r"\b(approv\w*|hold(?:s|ing)?|held|declin\w*)\b", low):
        w = m.group(1)
        decisions.add("APPROVE" if w.startswith("approv") else
                      "DECLINE" if w.startswith("declin") else "HOLD")
    reasons = {code for pat, code in REASON_PHRASES if re.search(r"\b" + pat + r"\b", low)}
    freeze = bool(re.search(r"\bfreez(?:e|es|ing)\b[^.;]{0,25}\baccount", low))
    stop_true = bool(re.search(
        r"\b(?:don't|do not|does not|doesn't|not|never|no need to|without)\s+(?:to\s+)?check(?:ing)?"
        r"\s+any\s+further\s+rules", low))
    stop_false = bool(re.search(r"\bkeep\s+checking\s+the\s+rest\b", low))

    if len(decisions) == 1 and len(reasons) == 1:
        res.outcome = {"decision": decisions.pop(), "reason": reasons.pop(), "freeze": freeze}
        if res.outcome["decision"] != "DECLINE":
            res.outcome["freeze"] = False
    else:
        res.notes.append(f"outcome ambiguous decisions={decisions} reasons={reasons}")
    if stop_true != stop_false:
        res.stop = stop_true
    else:
        res.notes.append("stop ambiguous")

    # strip outcome phrases
    t = low
    t = re.sub(r"\b(?:then\s+)?(?:approve|hold|decline)\s+(?:it|the\s+\w+)"
               r"(?:\s+for\s+(?:the\s+)?analysts?(?:\s+to\s+review)?)?", " ", t)
    t = re.sub(r"\b(?:as\s+(?:an?\s+)?|with\s+)(?:" + "|".join(p for p, _ in REASON_PHRASES) + r")\b",
               " ", t)
    t = re.sub(r"(?:,\s*|\band\s+)?\bfreez(?:e|es|ing)\b\s+the\s+account", " ", t)
    t = re.sub(r"(?:,\s*|\band\s+)?\b(?:don't|do not|does not|doesn't|no need to)\s+(?:to\s+)?"
               r"check(?:ing)?\s+any\s+further\s+rules", " ", t)
    t = re.sub(r"(?:,\s*|\band\s+)?\bkeep\s+checking\s+the\s+rest\b", " ", t)
    t = re.sub(r"\bonce\s+(?:that|this|it)\s+matches\b", " ", t)
    return t


def _protect(t: str, lists: dict) -> str:
    t = OUTKINDS_RE.sub(" outkinds ", t)
    t = re.sub(r"\bboth\s+ends\s+of\s+the\s+window\s+included\b", " ", t)
    t = re.sub(r"\bit\s+is\s+not\s+the\s+case\s+that\b", " notcase ", t)
    t = re.sub(r"\bis\s+missing\s+or\s+null\b", " ismissing ", t)
    t = re.sub(r"\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\b", " neqop ", t)
    t = re.sub(r"\bcontains?\s+any\s+of\s+these\s*,?\s*ignoring\s+case\s*:?", " containsany ", t)
    t = re.sub(r"\bis\s+none\s+of(?:\s+these)?\s*:?", " isnoneof ", t)
    t = re.sub(r"\bis\s+one\s+of(?:\s+these)?\s*:?", " isoneof ", t)
    t = re.sub(r"\bno\s+more\s+than\b", " nomorethan ", t)
    t = re.sub(r"\bat\s+least\b", " atleast ", t)
    t = re.sub(r"\bmore\s+than\b", " morethan ", t)
    t = re.sub(r"\bless\s+than\b", " lessthan ", t)
    t = re.sub(r"\bor\s+more\b", " ormore ", t)
    t = re.sub(r"\bor\s+less\b", " orless ", t)
    t = re.sub(r"\bor\s+fewer\b", " orless ", t)

    def grab(m):
        k = f"list{len(lists)}"
        lists[k] = re.findall(r"q\d+", m.group(2))
        return f" {m.group(1)} {k} "
    t = re.sub(r"\b(isoneof|isnoneof|containsany)\s+((?:q\d+)(?:\s*(?:,|,?\s*or\b|,?\s*and\b)\s*q\d+)*)",
               grab, t)
    return re.sub(r"\s+", " ", t).strip()


# ---------------------------------------------------------------------------- leaves
def _comparator(seg: str):
    """Return (op, number) from a protected segment, or None."""
    pats = [
        (r"\batleast\s+(-?\d+)", "gte"),
        (r"(-?\d+)(?:\s+[a-z\-']+){0,3}?\s+ormore\b", "gte"),
        (r"\bnomorethan\s+(-?\d+)", "lte"),
        (r"(-?\d+)(?:\s+[a-z\-']+){0,3}?\s+orless\b", "lte"),
        (r"\bmorethan\s+(-?\d+)", "gt"),
        (r"\blessthan\s+(-?\d+)", "lt"),
    ]
    for p, op in pats:
        m = re.search(p, seg)
        if m:
            return op, int(m.group(1))
    m = re.search(r"\b(?:is|was|equals|equal to|of exactly|exactly)\s+(-?\d+)\b", seg)
    if m:
        return "eq", int(m.group(1))
    return None


def _window(seg: str):
    m = WINDOW_RE.search(seg)
    if not m:
        return None, seg
    return int(m.group(1) or m.group(2)), (seg[:m.start()] + " " + seg[m.end():])


def _fact_for(seg: str, W, inc: bool):
    """Map a segment to a fact keyword. Returns (fact, implied_leaf) or (None, None)."""
    s = seg
    if re.search(r"\bsim\b", s) and re.search(r"\bswap", s):
        return "f.mins_since_sim_swap", None
    if re.search(r"\bfail\w*\s+(?:to\s+)?log\s*-?\s*in|\bfailed\s+log\s*-?\s*ins?\b|"
                 r"\bunsuccessful\s+log", s):
        if W is None:
            if re.search(r"\bago\b|\bsince\b", s):
                return "f.mins_since_fail", None
            return None, None
        if re.search(r"\bdevice\b", s):
            return ("f.dev_fail_30m" if W == 30 else f"f.dev_fail_{W}m"), None
        if W == 25:
            return "f.failed_25m", None
        return f"f.failed_logins_{W}m", None
    if re.search(r"\bnever\s+(?:been\s+)?paid\b|\bnever\s+(?:sent|paid)\s+(?:money\s+)?to\b|"
                 r"\bhas\s+not\s+paid\b.*\bbefore\b|\bhave\s+not\s+paid\b.*\bbefore\b", s):
        return "counterparty.is_new", {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if "outkinds" in s or re.search(r"\boutgoing\s+payments?\b", s):
        if W is None:
            if re.search(r"\bago\b|\bsince\b", s):
                return "f.mins_since_out", None
            return None, None
        if re.search(r"\b(?:total|sum|worth|taka|amounts?)\b", s.replace("outkinds", "")):
            if inc:
                return ("f.out_sum_30m_inc" if W == 30 else f"f.out_sum_{W}m_inc"), None
            return f"f.out_sum_{W}m", None
        if W == 60:
            return "f.out_cnt_60m", None
        return f"f.out_count_{W}m", None
    if re.search(r"\bpercent\b|%", s) and re.search(r"\bmonthly\b", s):
        return "txn.amount_pct_of_monthly_avg", None
    if re.search(r"\bbalance\b", s):
        return "account.balance", None
    if re.search(r"\bconfirmed\b.*\bfraud", s):
        return "counterparty.confirmed_fraud", {"fact": "counterparty.confirmed_fraud", "op": "eq",
                                                "value": True}
    m = re.search(r"\b(?:sent|made|going)\s+(?:by|over|via|on|through)\s+(npsb|beftn|rtgs|internal)\b",
                  s)
    if m:
        return "event.rail", {"fact": "event.rail", "op": "eq", "value": m.group(1).upper()}
    m = re.search(r"\b(student|salaried|business|elderly|expat family|expat_family|general)\s+"
                  r"customers?\b", s)
    if m:
        v = SEGMENT_WORDS[m.group(1)]
        return "event.customer.segment", {"fact": "event.customer.segment", "op": "eq", "value": v}
    if re.search(r"\bthe\s+amount\b|\bamount\s+is\b", s) and W is None:
        return "event.amount", None
    if re.search(r"\bmemo\b", s) and W is None and not re.search(r"\b(?:last|previous|latest)\b", s):
        return "event.memo", None
    return None, None


def _parse_leaf(seg: str, quotes: list, lists: dict, res: ParseResult):
    """Parse one protected clause into a leaf. Returns leaf, 'filler' or None (unsure)."""
    seg = seg.strip(" ,.;:")
    if not seg:
        return "filler"
    inc = bool(re.search(r"\b(?:including|counting)\s+this\s+one\b|\bthis\s+one\s+included\b", seg))
    W, rest = _window(seg)
    fact, implied = _fact_for(rest, W, inc)
    words = re.findall(r"[a-z0-9'+\-]+", rest)
    if fact is None:
        if not words or all(w in FILLER_WORDS for w in words):
            return "filler"
        res.notes.append(f"no fact for clause: {seg!r}")
        return None
    if implied is not None:
        if re.search(r"-?\d+|q\d+|list\d+", rest):
            res.notes.append(f"unexpected literal in implied clause: {seg!r}")
            return None
        return implied
    lm = re.search(r"\b(isoneof|isnoneof|containsany)\s+(list\d+)", rest)
    if lm:
        op = {"isoneof": "in", "isnoneof": "not_in", "containsany": "contains_any"}[lm.group(1)]
        vals = [quotes[int(q[1:])] for q in lists[lm.group(2)]]
        return {"fact": fact, "op": op, "value": vals}
    if "ismissing" in rest:
        return {"fact": fact, "op": "is_missing", "value": None}
    cmp_ = _comparator(rest)
    if cmp_ is None:
        res.notes.append(f"no comparator in clause: {seg!r}")
        return None
    op, n = cmp_
    if "neqop" in rest:
        op = "neq"
    nums = [int(x) for x in NUM_RE.findall(rest)]
    if nums.count(n) != len(nums):
        res.notes.append(f"stray numbers in clause: {seg!r}")
        return None
    return {"fact": fact, "op": op, "value": n}


def _split_top(t: str) -> list[str]:
    return [p for p in re.split(r"\s*(?:;|:|\.\s|,\s*and\s+|,\s*|\s+and\s+)\s*", t) if p.strip(" .")]


def parse(text: str) -> ParseResult:
    res = ParseResult()
    # quoted literals are exact (case and spaces): take them before collapsing whitespace
    raw = text.replace("\u201c", '"').replace("\u201d", '"')
    quotes = QUOTE_RE.findall(raw)
    res.strings = list(quotes)
    qi = iter(range(len(quotes)))
    body = _normalize(QUOTE_RE.sub(lambda m: f" q{next(qi)} ", raw))
    low = body.lower()

    cond = _extract_outcome(low, res)
    # value numbers = numbers outside windows
    tmp = cond
    wins = [int(m.group(1) or m.group(2)) for m in WINDOW_RE.finditer(tmp)]
    all_nums = [int(x) for x in NUM_RE.findall(re.sub(r"\bq\d+\b", " ", tmp))]
    vals = list(all_nums)
    for w in wins:
        if w in vals:
            vals.remove(w)
    res.numbers = vals
    res.windows = wins

    lists: dict = {}
    t = _protect(cond, lists)
    if "notcase" in t or re.search(r"\bany\s+(?:one\s+)?of\s+these\b|\ball\s+of\s+these\b", t):
        res.notes.append("complex grouping")
        return _finish(res, None)

    leaves: list = []
    groups: list = []
    ok = True
    for seg in _split_top(t):
        if re.search(r"\beither\b", seg) or re.search(r"\bor\b", seg):
            if re.search(r"\beither\b.*\bboth\b", seg) or len(re.findall(r"\beither\b", seg)) > 1:
                ok = False
                res.notes.append("nested both inside either")
                continue
            inner = re.sub(r"^.*?\beither\b", " ", seg) if "either" in seg else seg
            parts = [p for p in re.split(r"\s+or\s+", inner) if p.strip()]
            g = []
            for p in parts:
                lf = _parse_leaf(p, quotes, lists, res)
                if lf is None or lf == "filler":
                    ok = False
                    break
                g.append(lf)
            if ok and len(g) >= 2:
                groups.append({"any": g})
                res.leaves.extend(g)
            else:
                ok = False
            continue
        lf = _parse_leaf(seg, quotes, lists, res)
        if lf is None:
            ok = False
        elif lf != "filler":
            leaves.append(lf)
            res.leaves.append(lf)
    if not ok or not (leaves or groups):
        return _finish(res, None)
    items = leaves + groups
    when = items[0] if len(items) == 1 else {"all": items}
    # every value number and quoted string must be consumed by a leaf
    used_nums, used_strs = [], []
    _collect_literals(when, used_nums, used_strs)
    if sorted(used_nums) != sorted(res.numbers) or sorted(used_strs) != sorted(quotes):
        res.notes.append("literal coverage mismatch")
        return _finish(res, None)
    return _finish(res, when)


def _collect_literals(cond, nums: list, strs: list):
    if not isinstance(cond, dict):
        return
    for k in ("all", "any"):
        if k in cond:
            for c in cond[k]:
                _collect_literals(c, nums, strs)
            return
    if "not" in cond:
        _collect_literals(cond["not"], nums, strs)
        return
    v = cond.get("value")
    vs = v if isinstance(v, list) else [v]
    for x in vs:
        if type(x) is int:
            nums.append(x)
        elif isinstance(x, str) and x not in ENUM_VALUES:
            strs.append(x)


def _finish(res: ParseResult, when) -> ParseResult:
    res.when = when
    res.full = when is not None and res.outcome is not None and res.stop is not None
    return res


def known_feature(name: str) -> bool:
    return name in FEATURES
