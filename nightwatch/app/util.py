"""Small shared helpers: the MISSING sentinel, dotted-path access, timestamps, JSON typing."""
from __future__ import annotations

import re
from datetime import datetime, date, timezone, timedelta

DHAKA = timezone(timedelta(hours=6))
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")


class _Missing:
    _inst = None

    def __new__(cls):
        if cls._inst is None:
            cls._inst = super().__new__(cls)
        return cls._inst

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()


def get_path(obj, path: str):
    """Dotted-path lookup. Absent key, non-object hop or null value -> MISSING."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


def is_missing(v) -> bool:
    return v is MISSING or v is None


def parse_ts(s) -> datetime | None:
    if not isinstance(s, str) or not TS_RE.match(s):
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def epoch(dt: datetime) -> int:
    return int(dt.timestamp())


def dhaka(dt: datetime) -> datetime:
    return dt.astimezone(DHAKA)


def parse_date(s) -> date | None:
    if not isinstance(s, str):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def is_int(v) -> bool:
    """A JSON integer: Python int but never bool."""
    return type(v) is int


def is_num(v) -> bool:
    return (type(v) is int) or (type(v) is float)


def json_kind(v) -> str:
    """JSON type name. Booleans are not numbers."""
    if v is None:
        return "null"
    if type(v) is bool:
        return "bool"
    if type(v) in (int, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "other"


def typed_eq(a, b) -> bool:
    return json_kind(a) == json_kind(b) and a == b
