"""Condition evaluation (Rule Language §1.3–1.4): two-valued, strict types, missing => false."""
from __future__ import annotations

import unicodedata

from .util import MISSING, json_kind


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(val, op: str, value) -> bool:
    if op == "is_missing":
        return val is MISSING or val is None
    if val is MISSING or val is None:
        return False
    vk = json_kind(val)
    if op in ("eq", "neq"):
        if vk != json_kind(value):
            return False
        return (val == value) if op == "eq" else (val != value)
    if op in ("gt", "gte", "lt", "lte"):
        if vk != "number" or json_kind(value) != "number":
            return False
        if op == "gt":
            return val > value
        if op == "gte":
            return val >= value
        if op == "lt":
            return val < value
        return val <= value
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(json_kind(e) == vk and e == val for e in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if vk != "string" or not isinstance(value, list):
            return False
        hay = _norm(val)
        return any(isinstance(e, str) and _norm(e) in hay for e in value)
    return False


def eval_cond(cond, ctx) -> bool:
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(c, ctx) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, ctx) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], ctx)
    if "fact" in cond:
        return eval_leaf(ctx.get(cond["fact"]), cond.get("op"), cond.get("value"))
    return False


def cond_facts(cond, out: list) -> list:
    """All fact names read by a condition, in first-appearance order."""
    if isinstance(cond, dict):
        if "all" in cond or "any" in cond:
            for c in cond.get("all", cond.get("any", [])):
                cond_facts(c, out)
        elif "not" in cond:
            cond_facts(cond["not"], out)
        elif "fact" in cond and cond["fact"] not in out:
            out.append(cond["fact"])
    return out
