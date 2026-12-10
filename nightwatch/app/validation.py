"""Request validation (Problem Statement §7, §8.4). Returns an error code or None."""
from __future__ import annotations

import re

from .keywords import EVENT_TYPES, MONEY_TYPES
from .util import parse_ts, parse_date, is_int


class Invalid(Exception):
    def __init__(self, code: str):
        self.code = code


SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}

STR = "str"
INT = "int"
POS_INT = "pos_int"
NONNEG_INT = "nonneg_int"
BOOL = "bool"
TS = "ts"
OBJ = "obj"
LIST = "list"


def _check(val, kind) -> bool:
    if kind == STR:
        return isinstance(val, str)
    if kind == INT:
        return is_int(val)
    if kind == POS_INT:
        return is_int(val) and val > 0
    if kind == NONNEG_INT:
        return is_int(val) and val >= 0
    if kind == BOOL:
        return type(val) is bool
    if kind == TS:
        return parse_ts(val) is not None
    if kind == OBJ:
        return isinstance(val, dict)
    if kind == LIST:
        return isinstance(val, list)
    if isinstance(kind, set):
        return isinstance(val, str) and val in kind
    return True


def _fields(obj: dict, spec: list[tuple[str, object]]):
    """Presence first (MISSING_FIELD), then types (INVALID_FIELD)."""
    for name, _ in spec:
        if obj.get(name) is None:
            raise Invalid("MISSING_FIELD")
    for name, kind in spec:
        if not _check(obj[name], kind):
            raise Invalid("INVALID_FIELD")


CUSTOMER = [("id", STR), ("segment", SEGMENTS), ("age_band", AGE_BANDS),
            ("account_age_days", NONNEG_INT), ("last_active_days", NONNEG_INT),
            ("avg_monthly_out", NONNEG_INT),
            ("home_geo", STR)]

TYPE_FIELDS: dict[str, list[tuple[str, object]]] = {
    "ANALYST_VERDICT": [("ref_seq", POS_INT), ("verdict", VERDICTS)],
    "BENEFICIARY_ADD": [("customer", OBJ), ("beneficiary", OBJ)],
    "BILL_PAY": [("customer", OBJ), ("account_id", STR), ("amount", POS_INT),
                 ("biller_category", STR)],
    "CARD_TXN": [("customer", OBJ), ("account_id", STR), ("amount", POS_INT), ("card_id", STR),
                 ("merchant", OBJ), ("entry_mode", ENTRY_MODES)],
    "DEVICE_CHANGE": [("customer", OBJ), ("old_device_id", STR), ("new_device_id", STR)],
    "LOGIN": [("customer", OBJ), ("device_id", STR), ("geo", STR), ("success", BOOL)],
    "MFS_CASHOUT": [("customer", OBJ), ("account_id", STR), ("amount", POS_INT),
                    ("agent_id", STR), ("geo", STR)],
    "PASSWORD_RESET": [("customer", OBJ), ("device_id", STR), ("method", STR)],
    "REMITTANCE_IN": [("customer", OBJ), ("account_id", STR), ("amount", POS_INT),
                      ("source_country", STR)],
    "RULES_UPDATE": [("rules", OBJ)],
    "SALARY_CREDIT": [("customer", OBJ), ("account_id", STR), ("amount", POS_INT),
                      ("source", STR)],
    "SESSION_END": [],
    "SESSION_START": [("config", OBJ)],
    "SIM_SWAP": [("customer", OBJ)],
    "TRANSFER": [("customer", OBJ), ("account_id", STR), ("amount", POS_INT), ("rail", RAILS),
                 ("device_id", STR), ("geo", STR), ("counterparty", OBJ)],
}

CONFIG = [("night_start", TS), ("night_end", TS), ("hold_capacity_per_hour", INT),
          ("gap_timeout_ms", INT), ("accounts", LIST), ("rules", OBJ)]


DECISION_SET = {"APPROVE", "HOLD", "DECLINE"}
REASON_SET = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
              "DORMANT_REACTIVATION", "NONE"}


def _ruleset(rs: dict):
    for name, kind in [("default", OBJ), ("rules", LIST)]:
        if rs.get(name) is None:
            raise Invalid("MISSING_FIELD")
        if not _check(rs[name], kind):
            raise Invalid("INVALID_FIELD")
    d = rs["default"]
    if d.get("decision") is None or d.get("reason") is None:
        raise Invalid("MISSING_FIELD")
    if d["decision"] not in DECISION_SET or d["reason"] not in REASON_SET:
        raise Invalid("INVALID_FIELD")
    for r in rs["rules"]:
        if not isinstance(r, dict):
            raise Invalid("INVALID_FIELD")
        if any(r.get(n) is None for n in ("id", "priority", "enabled", "text")):
            raise Invalid("MISSING_FIELD")
        if not (isinstance(r["id"], str) and is_int(r["priority"])
                and type(r["enabled"]) is bool and isinstance(r["text"], str)):
            raise Invalid("INVALID_FIELD")


def validate(ev) -> None:
    """Shape/type validation that needs no session. Raises Invalid(code)."""
    if not isinstance(ev, dict):
        raise Invalid("MALFORMED_JSON")
    if ev.get("type") is None:
        raise Invalid("MISSING_FIELD")
    if not isinstance(ev["type"], str):
        raise Invalid("INVALID_FIELD")
    if ev["type"] not in EVENT_TYPES:
        raise Invalid("UNKNOWN_TYPE")
    t = ev["type"]
    envelope = [("session_id", STR), ("seq", POS_INT), ("ts", TS), ("received_at", TS)]
    spec = TYPE_FIELDS[t]
    # presence across envelope + type fields first, then types
    for name, _ in envelope + spec:
        if ev.get(name) is None:
            raise Invalid("MISSING_FIELD")
    sub_missing = _sub_presence(ev, t)
    if sub_missing:
        raise Invalid("MISSING_FIELD")
    for name, kind in envelope + spec:
        if not _check(ev[name], kind):
            raise Invalid("INVALID_FIELD")
    if parse_ts(ev["received_at"]) < parse_ts(ev["ts"]):
        raise Invalid("INVALID_FIELD")
    _sub_types(ev, t)


def _sub_presence(ev: dict, t: str) -> bool:
    if isinstance(ev.get("customer"), dict):
        if any(ev["customer"].get(n) is None for n, _ in CUSTOMER):
            return True
    if t == "TRANSFER" and isinstance(ev.get("counterparty"), dict):
        cp = ev["counterparty"]
        if any(cp.get(n) is None for n in ("account_id", "bank", "name")):
            return True
        if "first_seen" not in cp:
            return True
    if t == "CARD_TXN" and isinstance(ev.get("merchant"), dict):
        if any(ev["merchant"].get(n) is None for n in ("id", "category", "country")):
            return True
    if t == "BENEFICIARY_ADD" and isinstance(ev.get("beneficiary"), dict):
        if any(ev["beneficiary"].get(n) is None for n in ("account_id", "bank", "name")):
            return True
    if t == "SESSION_START" and isinstance(ev.get("config"), dict):
        if any(ev["config"].get(n) is None for n, _ in CONFIG):
            return True
    return False


def _sub_types(ev: dict, t: str) -> None:
    if "customer" in ev:
        for n, k in CUSTOMER:
            if not _check(ev["customer"][n], k):
                raise Invalid("INVALID_FIELD")
    if t in ("TRANSFER", "MFS_CASHOUT") and ev.get("memo") is not None:
        if not isinstance(ev["memo"], str):
            raise Invalid("INVALID_FIELD")
    if t == "TRANSFER":
        cp = ev["counterparty"]
        if not all(isinstance(cp[n], str) for n in ("account_id", "bank", "name")):
            raise Invalid("INVALID_FIELD")
        fs = cp["first_seen"]
        if fs is not None and (not isinstance(fs, str)
                               or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fs) or parse_date(fs) is None):
            raise Invalid("INVALID_FIELD")
    if t == "CARD_TXN":
        if not all(isinstance(ev["merchant"][n], str) for n in ("id", "category", "country")):
            raise Invalid("INVALID_FIELD")
    if t == "BENEFICIARY_ADD":
        if not all(isinstance(ev["beneficiary"][n], str) for n in ("account_id", "bank", "name")):
            raise Invalid("INVALID_FIELD")
    if t == "SESSION_START":
        cfg = ev["config"]
        for n, k in CONFIG:
            if not _check(cfg[n], k):
                raise Invalid("INVALID_FIELD")
        if cfg["gap_timeout_ms"] < 0 or cfg["hold_capacity_per_hour"] < 0:
            raise Invalid("INVALID_FIELD")
        for a in cfg["accounts"]:
            if not isinstance(a, dict):
                raise Invalid("INVALID_FIELD")
            for n in ("account_id", "customer_id", "balance"):
                if a.get(n) is None:
                    raise Invalid("MISSING_FIELD")
            if not (isinstance(a["account_id"], str) and isinstance(a["customer_id"], str)
                    and is_int(a["balance"])):
                raise Invalid("INVALID_FIELD")
        _ruleset(cfg["rules"])
    if t == "RULES_UPDATE":
        _ruleset(ev["rules"])


def validate_accounts(ev: dict, accounts: dict) -> None:
    if ev["type"] in MONEY_TYPES or ev["type"] in ("TRANSFER",):
        if ev["account_id"] not in accounts:
            raise Invalid("UNKNOWN_ACCOUNT")
    if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
        if ev["counterparty"]["account_id"] not in accounts:
            raise Invalid("UNKNOWN_ACCOUNT")
