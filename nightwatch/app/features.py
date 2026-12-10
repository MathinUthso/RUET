"""Facts: event.* fields, built-in facts and spec-driven f.* features over the night's history."""
from __future__ import annotations

from .keywords import FEATURES, BUILTIN_FACTS, MONEY_OUT_TYPES, EVENT_FIELDS, FeatureSpec

_EVENT_FIELDS = frozenset(EVENT_FIELDS)
from .state import Night
from .util import MISSING, get_path, parse_ts, epoch, dhaka, parse_date, json_kind


def _key(v):
    """Typed key so values of different JSON types never compare equal."""
    return (json_kind(v), v)


def compute_feature(name: str, ev: dict, t: int, night: Night):
    spec: FeatureSpec | None = FEATURES.get(name)
    if spec is None:
        return MISSING
    kv = get_path(ev, spec.key)
    if kv is MISSING:
        return MISSING
    kk = _key(kv)

    def qualifies(e: dict, etype: str) -> bool:
        if etype not in spec.types:
            return False
        k = get_path(e, spec.key)
        if k is MISSING or _key(k) != kk:
            return False
        return spec.filter(e) if spec.filter else True

    if spec.agg in ("mins_since", "latest_field"):
        for rec in reversed(night.history):
            if qualifies(rec.ev, rec.type):
                if spec.agg == "mins_since":
                    return (t - rec.t) // 60
                return get_path(rec.ev, spec.field)
        return MISSING

    lo = t - spec.window * 60
    items = [rec.ev for rec in night.history if lo <= rec.t <= t and qualifies(rec.ev, rec.type)]
    if spec.include_current and qualifies(ev, ev.get("type")):
        items.append(ev)

    if spec.agg == "count":
        return len(items)
    if spec.agg == "distinct":
        vals = {_key(v) for v in (get_path(e, spec.field) for e in items) if v is not MISSING}
        return len(vals)
    if spec.agg == "sum":
        total = 0
        for e in items:
            a = get_path(e, spec.field)
            if json_kind(a) == "number":
                total += a
        return total
    if spec.agg == "max":
        vals = [a for a in (get_path(e, spec.field) for e in items) if json_kind(a) == "number"]
        return max(vals) if vals else MISSING
    return MISSING


def compute_builtin(name: str, ev: dict, t: int, night: Night):
    etype = ev.get("type")
    is_out = etype in MONEY_OUT_TYPES
    if name == "account.balance":
        if not is_out:
            return MISSING
        acct = night.accounts.get(ev.get("account_id"))
        return acct.available if acct else MISSING
    if name == "txn.hour":
        return dhaka(parse_ts(ev["ts"])).hour if is_out else MISSING
    if name == "txn.geo_is_home":
        if not is_out:
            return MISSING
        geo = get_path(ev, "geo")
        home = get_path(ev, "customer.home_geo")
        if geo is MISSING or home is MISSING:
            return MISSING
        return geo == home
    if name == "txn.amount_pct_of_monthly_avg":
        if not is_out:
            return MISSING
        amt = get_path(ev, "amount")
        avg = get_path(ev, "customer.avg_monthly_out")
        if json_kind(amt) != "number" or json_kind(avg) != "number":
            return MISSING
        return int(amt * 100 // max(1, avg))
    if etype != "TRANSFER":
        return MISSING
    cp = ev.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        d = parse_date(cp.get("first_seen"))
        if d is None:
            return MISSING
        return (dhaka(parse_ts(ev["ts"])).date() - d).days
    if name == "counterparty.confirmed_fraud":
        payee = cp.get("account_id")
        return payee in night.fraud_payees
    if name == "counterparty.mins_since_beneficiary_add":
        payee = cp.get("account_id")
        cust = get_path(ev, "customer.id")
        if payee is None or cust is MISSING:
            return MISSING
        for rec in reversed(night.history):
            if (rec.type == "BENEFICIARY_ADD" and get_path(rec.ev, "customer.id") == cust
                    and get_path(rec.ev, "beneficiary.account_id") == payee):
                return (t - rec.t) // 60
        return MISSING
    return MISSING


class FactContext:
    """Lazily resolves and memoises facts for one event."""

    def __init__(self, ev: dict, night: Night):
        self.ev = ev
        self.night = night
        self.t = epoch(parse_ts(ev["ts"]))
        self._cache: dict[str, object] = {}

    def get(self, name: str):
        if name in self._cache:
            return self._cache[name]
        if not isinstance(name, str):
            v = MISSING
        elif name in _EVENT_FIELDS:
            v = get_path(self.ev, name[len("event."):])
            if isinstance(v, (dict, list)):
                v = MISSING
        elif name in BUILTIN_FACTS:
            v = compute_builtin(name, self.ev, self.t, self.night)
        elif name.startswith("f."):
            v = compute_feature(name, self.ev, self.t, self.night)
        else:
            v = MISSING
        self._cache[name] = v
        return v
