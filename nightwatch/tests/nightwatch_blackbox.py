#!/usr/bin/env python3
"""
Night Watch black-box edge-case suite.

    pip install httpx
    python nightwatch_blackbox.py https://your-service.example.com
    python nightwatch_blackbox.py https://... --only gap,facts      # subset (scenario name substrings)
    python nightwatch_blackbox.py https://... --list                 # list scenarios
    python nightwatch_blackbox.py --print-gold                       # expected compiled AST of every rule text

Every expectation was derived by hand from the official Problem Statement + Rule Language, then
cross-checked against an independent reference implementation fed the gold ASTs below.

Check kinds
  STRICT  - follows directly from the spec text. A failure is a real bug (or a mistranslated rule).
  AMBIG   - the spec does not pin this down (e.g. how several matching rules combine). Reported
            separately; the expected value is the most defensible reading, not a certainty.
  WARN    - not graded by the official grader as far as the spec says (e.g. extra fact keys),
            but worth looking at.
Checks inside scenarios marked [compiler] also depend on your English->rule compiler: if those fail
while the [core] scenarios pass, look at the compiled rule first (--print-gold shows the target).

Each run uses fresh session ids, so you can run it again and again against the same deployment.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import random
import sys
import time
import uuid
from dataclasses import dataclass, field

import httpx

RUN = uuid.uuid4().hex[:6]

# ============================================================================ helpers: time & events
def ts(m: int, s: int = 0) -> str:
    """Minutes after 2026-12-10 22:30:00 +06:00 (rolls over midnight)."""
    total = 22 * 60 + 30 + m
    day = 10 + total // (24 * 60)
    h, mm = divmod(total % (24 * 60), 60)
    return f"2026-12-{day:02d}T{h:02d}:{mm:02d}:{s:02d}+06:00"


def cust(cid="C-1", **over):
    c = {"id": cid, "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
         "home_geo": "Rajshahi", "account_age_days": 1000, "last_active_days": 1}
    c.update(over)
    return c


C1, C2 = cust("C-1"), cust("C-2")


def env(sid, seq, m, typ, **kw):
    return copy.deepcopy({"session_id": sid, "seq": seq, "type": typ, "ts": ts(m), "received_at": ts(m, 2), **kw})


def transfer(sid, seq, m, amount, acct="A-1", c=None, payee="X-1", rail="NPSB", first_seen=None,
             memo="__absent__", device="D-1", geo="Dhaka"):
    e = env(sid, seq, m, "TRANSFER", customer=c or C1, account_id=acct, amount=amount, rail=rail,
            device_id=device, geo=geo,
            counterparty={"account_id": payee, "bank": "Eastern Bank", "name": "Payee", "first_seen": first_seen})
    if memo != "__absent__":
        e["memo"] = memo
    return e


def cashout(sid, seq, m, amount, acct="A-1", c=None, agent="AG-1", memo="__absent__"):
    e = env(sid, seq, m, "MFS_CASHOUT", customer=c or C1, account_id=acct, amount=amount, agent_id=agent, geo="Dhaka")
    if memo != "__absent__":
        e["memo"] = memo
    return e


def card(sid, seq, m, amount, acct="A-1", c=None, card_id="K-1", country="BD"):
    return env(sid, seq, m, "CARD_TXN", customer=c or C1, account_id=acct, amount=amount, card_id=card_id,
               merchant={"id": "M-1", "category": "GROCERY", "country": country}, entry_mode="ONLINE")


def bill(sid, seq, m, amount, acct="A-1", c=None):
    return env(sid, seq, m, "BILL_PAY", customer=c or C1, account_id=acct, amount=amount, biller_category="ELECTRICITY")


def salary(sid, seq, m, amount, acct="A-1", c=None):
    return env(sid, seq, m, "SALARY_CREDIT", customer=c or C1, account_id=acct, amount=amount, source="ACME")


def remit(sid, seq, m, amount, acct="A-1", c=None):
    return env(sid, seq, m, "REMITTANCE_IN", customer=c or C1, account_id=acct, amount=amount, source_country="AE")


def login(sid, seq, m, ok, c=None, device="D-1"):
    return env(sid, seq, m, "LOGIN", customer=c or C1, device_id=device, geo="Dhaka", success=ok)


def simswap(sid, seq, m, c=None):
    return env(sid, seq, m, "SIM_SWAP", customer=c or C1)


def benef(sid, seq, m, payee, c=None):
    return env(sid, seq, m, "BENEFICIARY_ADD", customer=c or C1,
               beneficiary={"account_id": payee, "bank": "Eastern Bank", "name": "Payee"})


def verdict(sid, seq, m, ref, v):
    return env(sid, seq, m, "ANALYST_VERDICT", ref_seq=ref, verdict=v)


def end(sid, seq, m):
    return env(sid, seq, m, "SESSION_END")


# ============================================================================ rules with gold ASTs
GOLD: dict[str, dict] = {}   # rule text -> expected compiled {when, then, stop}


def L(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def ALL(*c): return {"all": list(c)}
def ANY(*c): return {"any": list(c)}
def NOT(c): return {"not": c}


def R(rid, prio, text, when, decision, reason, stop, freeze=False, enabled=True):
    GOLD[text] = {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}
    return {"id": rid, "priority": prio, "enabled": enabled, "text": text}


def ruleset(rules, version="v1", default=("APPROVE", "NONE")):
    return {"version": version, "default": {"decision": default[0], "reason": default[1]}, "rules": rules}


def start(sid, rules=None, accounts=None, cap=5, default=("APPROVE", "NONE")):
    accounts = accounts or [("A-1", "C-1", 100000), ("A-2", "C-2", 50000)]
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": ts(330), "hold_capacity_per_hour": cap,
                       "gap_timeout_ms": 1500,
                       "accounts": [{"account_id": a, "customer_id": c, "balance": b} for a, c, b in accounts],
                       "rules": ruleset(rules or [], default=default)}}


def rules_update(sid, seq, m, rules, version="v2", default=("APPROVE", "NONE")):
    return env(sid, seq, m, "RULES_UPDATE", rules=ruleset(rules, version, default))


ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def ok(decision, reasons=("NONE",), matched=(), balance=None, actions=(), facts=None, **extra):
    e = {"status": 200, "decision": decision, "reason_codes": list(reasons), "matched_rules": list(matched),
         "actions": list(actions)}
    if balance is not None:
        e["balance_after"] = balance
    if facts is not None:
        e["facts"] = facts
    e.update(extra)
    return e


def err(status, code):
    return {"status": status, "error": code}


def freeze(acct):
    return [{"type": "FREEZE", "account_id": acct}]


# ============================================================================ scenario model
@dataclass
class Scenario:
    name: str
    dim: str
    needs_compiler: bool
    build: callable          # sid -> list of steps
    doc: str = ""


SCENARIOS: list[Scenario] = []


def scenario(name, dim, compiler=False, doc=""):
    def deco(fn):
        SCENARIOS.append(Scenario(name, dim, compiler, fn, doc))
        return fn
    return deco


# A step is one of:
#   {"ev": event, "exp": {...}, "label": str}                    send and check
#   {"raw": bytes, "exp": {...}}                                  send raw bytes
#   {"ev": event, "same_as": label}                               response must equal the stored response of label
#   {"burst": [step, ...], "stagger": seconds, "shuffle": bool}   send concurrently
#   {"sleep": seconds}
#   {"timing": (min_s, max_s)} attached to a step = latency bound (max is STRICT 8 s, tighter ones WARN)
#   "ambig": set of fields whose check is AMBIG instead of STRICT


# ---------------------------------------------------------------------------- 1. validation
VALID_BASE = lambda sid: transfer(sid, 2, 1, 1000, memo="rent")


def _mut(path, value=None, delete=False):
    def f(e):
        e = copy.deepcopy(e)
        o = e
        for p in path[:-1]:
            o = o[p]
        if delete:
            o.pop(path[-1], None)
        else:
            o[path[-1]] = value
        return e
    return f


MUTATIONS = [
    ("amount missing", _mut(["amount"], delete=True), "MISSING_FIELD"),
    ("amount null", _mut(["amount"], None), "MISSING_FIELD"),
    ("amount 0", _mut(["amount"], 0), "INVALID_FIELD"),
    ("amount negative", _mut(["amount"], -100), "INVALID_FIELD"),
    ("amount float 100.5", _mut(["amount"], 100.5), "INVALID_FIELD"),
    ("amount string", _mut(["amount"], "1000"), "INVALID_FIELD"),
    ("amount boolean true", _mut(["amount"], True), "INVALID_FIELD"),
    ("rail unknown", _mut(["rail"], "SWIFT"), "INVALID_FIELD"),
    ("rail lowercase", _mut(["rail"], "npsb"), "INVALID_FIELD"),
    ("ts with space", _mut(["ts"], "2026-12-10 22:31:00"), "INVALID_FIELD"),
    ("ts impossible date", _mut(["ts"], "2026-02-30T22:31:00+06:00"), "INVALID_FIELD"),
    ("ts garbage", _mut(["ts"], "yesterday"), "INVALID_FIELD"),
    ("ts number", _mut(["ts"], 1765384260), "INVALID_FIELD"),
    ("received_at missing", _mut(["received_at"], delete=True), "MISSING_FIELD"),
    ("counterparty.first_seen key missing", _mut(["counterparty", "first_seen"], delete=True), "MISSING_FIELD"),
    ("counterparty.first_seen bad date", _mut(["counterparty", "first_seen"], "10/12/2026"), "INVALID_FIELD"),
    ("counterparty missing", _mut(["counterparty"], delete=True), "MISSING_FIELD"),
    ("counterparty.account_id null", _mut(["counterparty", "account_id"], None), "MISSING_FIELD"),
    ("customer missing", _mut(["customer"], delete=True), "MISSING_FIELD"),
    ("customer.segment unknown", _mut(["customer", "segment"], "VIP"), "INVALID_FIELD"),
    ("customer.age_band unknown", _mut(["customer", "age_band"], "60"), "INVALID_FIELD"),
    ("customer.avg_monthly_out string", _mut(["customer", "avg_monthly_out"], "30000"), "INVALID_FIELD"),
    ("device_id missing", _mut(["device_id"], delete=True), "MISSING_FIELD"),
    ("memo number", _mut(["memo"], 123), "INVALID_FIELD"),
    ("type unknown", _mut(["type"], "WIRE"), "UNKNOWN_TYPE"),
    ("type missing", _mut(["type"], delete=True), "MISSING_FIELD"),
    ("seq string", _mut(["seq"], "2"), "INVALID_FIELD"),
    ("seq float", _mut(["seq"], 2.5), "INVALID_FIELD"),
    ("session_id missing", _mut(["session_id"], delete=True), "MISSING_FIELD"),
    ("account_id not in config", _mut(["account_id"], "A-999"), "UNKNOWN_ACCOUNT"),
    ("INTERNAL payee not in config", lambda e: (e.__setitem__("rail", "INTERNAL"),
                                                e["counterparty"].__setitem__("account_id", "A-999"), e)[-1],
     "UNKNOWN_ACCOUNT"),
]

OTHER_TYPE_MUTATIONS = [
    ("LOGIN success as string", lambda sid: {**login(sid, 2, 1, False), "success": "false"}, "INVALID_FIELD"),
    ("LOGIN success missing", lambda sid: {k: v for k, v in login(sid, 2, 1, False).items() if k != "success"},
     "MISSING_FIELD"),
    ("VERDICT unknown verdict", lambda sid: verdict(sid, 2, 1, 1, "MAYBE"), "INVALID_FIELD"),
    ("VERDICT ref_seq string", lambda sid: {**verdict(sid, 2, 1, 1, "FRAUD"), "ref_seq": "1"}, "INVALID_FIELD"),
    ("CARD entry_mode unknown", lambda sid: {**card(sid, 2, 1, 50), "entry_mode": "TAP"}, "INVALID_FIELD"),
    ("CARD merchant missing", lambda sid: {k: v for k, v in card(sid, 2, 1, 50).items() if k != "merchant"},
     "MISSING_FIELD"),
    ("CASHOUT agent_id missing", lambda sid: {k: v for k, v in cashout(sid, 2, 1, 50).items() if k != "agent_id"},
     "MISSING_FIELD"),
    ("SALARY amount zero", lambda sid: salary(sid, 2, 1, 0), "INVALID_FIELD"),
    ("BILL account unknown", lambda sid: bill(sid, 2, 1, 10, acct="A-777"), "UNKNOWN_ACCOUNT"),
    ("BENEFICIARY_ADD beneficiary missing", lambda sid: {k: v for k, v in benef(sid, 2, 1, "X-1").items()
                                                          if k != "beneficiary"}, "MISSING_FIELD"),
]


def _validation_one(label, bad_event_fn, code):
    def build(sid):
        bad = bad_event_fn(sid)
        return [
            {"ev": start(sid), "exp": dict(ACK, status=200)},
            {"ev": bad, "exp": err(400, code), "label": label},
            # the invalid event must not take seq 2's turn: the valid seq 2 is processed normally
            {"ev": VALID_BASE(sid), "exp": ok("APPROVE", balance=99000), "label": "valid seq 2 after invalid"},
            {"ev": end(sid, 3, 2), "exp": dict(ACK, status=200)},
        ]
    return build


for _lbl, _fn, _code in MUTATIONS:
    scenario(f"validation: {_lbl}", "Validation")(
        _validation_one(_lbl, (lambda fn: lambda sid: fn(VALID_BASE(sid)))(_fn), _code))
for _lbl, _fn, _code in OTHER_TYPE_MUTATIONS:
    scenario(f"validation: {_lbl}", "Validation")(_validation_one(_lbl, _fn, _code))


@scenario("validation: raw bodies + unknown session", "Validation")
def _(sid):
    return [
        {"raw": b"{\"session_id\": ", "exp": err(400, "MALFORMED_JSON"), "label": "truncated JSON"},
        {"raw": b"[1, 2, 3]", "exp": err(400, "MALFORMED_JSON"), "label": "array body"},
        {"raw": b"\"just a string\"", "exp": err(400, "MALFORMED_JSON"), "label": "string body"},
        {"raw": b"", "exp": err(400, "MALFORMED_JSON"), "label": "empty body"},
        {"raw": b"null", "exp": err(400, "MALFORMED_JSON"), "label": "null body"},
        {"raw": b"{\"a\": NaN}", "exp": err(400, "MALFORMED_JSON"), "label": "NaN literal"},
        {"ev": transfer(f"NEVER-STARTED-{RUN}", 2, 1, 10), "exp": err(400, "UNKNOWN_SESSION"),
         "label": "valid event, session never started"},
    ]


@scenario("validation: accepted shapes (null/absent memo, unknown fields, avg_monthly_out 0)", "Validation")
def _(sid):
    e2 = transfer(sid, 2, 1, 1000, memo=None)
    e3 = transfer(sid, 3, 2, 1000)                                    # memo absent
    e3["some_new_field"] = {"x": [1, 2]}
    e3["counterparty"]["iban"] = "XX00"
    e3["customer"]["loyalty"] = "gold"
    e4 = cashout(sid, 4, 3, 1000, c=cust("C-1", avg_monthly_out=0))
    e5 = transfer(sid, 5, 4, 1000, first_seen="2026-11-30")
    e6 = login(sid, 6, 5, True)
    return [
        {"ev": start(sid), "exp": dict(ACK, status=200)},
        {"ev": e2, "exp": ok("APPROVE", balance=99000), "label": "memo null"},
        {"ev": e3, "exp": ok("APPROVE", balance=98000), "label": "memo absent + unknown fields"},
        {"ev": e4, "exp": ok("APPROVE", balance=97000), "label": "avg_monthly_out 0"},
        {"ev": e5, "exp": ok("APPROVE", balance=96000), "label": "first_seen date"},
        {"ev": e6, "exp": dict(ACK, status=200), "label": "non-money event: plain ACK"},
        {"ev": end(sid, 7, 6), "exp": dict(ACK, status=200)},
    ]


# ---------------------------------------------------------------------------- 2. ordering / gaps
@scenario("ooo: wave [5,3,6,2,4] processed in seq order", "Out-of-order")
def _(sid):
    s = [{"ev": transfer(sid, q, q, 3000), "exp": e, "label": f"seq{q}"} for q, e in [
        (2, ok("APPROVE", balance=7000)), (3, ok("APPROVE", balance=4000)), (4, ok("APPROVE", balance=1000)),
        (5, ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=1000)), (6, ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=1000))]]
    order = [3, 1, 4, 0, 2]
    return [
        {"ev": start(sid, accounts=[("A-1", "C-1", 10000)]), "exp": dict(ACK, status=200)},
        {"burst": [s[i] for i in order], "stagger": 0.03},
        {"ev": salary(sid, 7, 8, 5000), "exp": ok("APPROVE", balance=6000)},
        {"ev": end(sid, 8, 9), "exp": dict(ACK, status=200)},
    ]


@scenario("gap: lost seq given up after gap timeout, late copy is STALE", "Out-of-order")
def _(sid):
    return [
        {"ev": start(sid, accounts=[("A-1", "C-1", 10000)]), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 2, 1, 1000), "exp": ok("APPROVE", balance=9000)},
        # seq 3 is "lost"; seq 4 must be answered after ~1.5 s, never hang
        {"ev": transfer(sid, 4, 3, 1000), "exp": ok("APPROVE", balance=8000), "timing": (1.2, 3.5),
         "label": "seq4 behind lost seq3"},
        {"sleep": 4.2},
        {"ev": transfer(sid, 3, 2, 5000), "exp": err(409, "STALE_SEQ"), "label": "late seq3"},
        {"ev": transfer(sid, 5, 4, 1000), "exp": ok("APPROVE", balance=7000), "label": "seq5 (late seq3 had no effect)"},
        # three consecutive drops
        {"ev": transfer(sid, 9, 8, 1000), "exp": ok("APPROVE", balance=6000), "timing": (1.2, 3.5),
         "label": "seq9 behind lost 6,7,8"},
        {"sleep": 4.2},
        {"ev": transfer(sid, 6, 5, 1000), "exp": err(409, "STALE_SEQ")},
        {"ev": transfer(sid, 7, 6, 1000), "exp": err(409, "STALE_SEQ")},
        {"ev": transfer(sid, 8, 7, 1000), "exp": err(409, "STALE_SEQ")},
        {"ev": transfer(sid, 3, 2, 5000), "exp": err(409, "STALE_SEQ"), "label": "late seq3 again"},
        {"ev": end(sid, 10, 9), "exp": dict(ACK, status=200)},
    ]


@scenario("gap: invalid event does not take its turn; its seq is later given up", "Out-of-order")
def _(sid):
    bad = transfer(sid, 2, 1, 1000)
    bad["rail"] = "PIGEON"
    return [
        {"ev": start(sid, accounts=[("A-1", "C-1", 10000)]), "exp": dict(ACK, status=200)},
        {"ev": bad, "exp": err(400, "INVALID_FIELD")},
        {"ev": transfer(sid, 3, 2, 1000), "exp": ok("APPROVE", balance=9000), "timing": (1.2, 3.5),
         "label": "seq3 waits for seq2, which never comes validly"},
        {"sleep": 4.2},
        {"ev": transfer(sid, 2, 1, 1000), "exp": err(409, "STALE_SEQ"), "label": "valid seq2 too late"},
        {"ev": end(sid, 4, 3), "exp": dict(ACK, status=200)},
    ]


@scenario("ooo: RULES_UPDATE arrives after the transfer that follows it", "Out-of-order", compiler=True)
def _(sid):
    upd = rules_update(sid, 2, 1, [R("RU-1", 10, "If the amount is 100 Taka or more, hold it for the analysts as "
                                     "mule activity, and keep checking the rest.",
                                     L("event.amount", "gte", 100), "HOLD", "MULE_ACTIVITY", False)])
    return [
        {"ev": start(sid), "exp": dict(ACK, status=200)},
        {"burst": [{"ev": transfer(sid, 3, 2, 500), "exp": ok("HOLD", ["MULE_ACTIVITY"], ["RU-1"], 99500),
                    "label": "seq3 sent first, must use the seq2 rules"},
                   {"ev": upd, "exp": dict(ACK, status=200), "label": "seq2 RULES_UPDATE"}], "stagger": 0.05},
        {"ev": end(sid, 4, 3), "exp": dict(ACK, status=200)},
    ]


# ---------------------------------------------------------------------------- 3. idempotency
T_I1 = "If the amount is 5000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."
T_I2 = "Decline it as mule activity and keep checking the rest when the amount is at least 500 Taka."


@scenario("idempotency: replay after state and rules changed, mismatch, SESSION_START dup", "Idempotency", compiler=True)
def _(sid):
    st = start(sid, [R("I-1", 10, T_I1, L("event.amount", "gte", 5000), "HOLD", "MULE_ACTIVITY", False)],
               accounts=[("A-1", "C-1", 50000)])
    e2 = transfer(sid, 2, 1, 6000)
    e3 = transfer(sid, 3, 2, 1000)
    upd = rules_update(sid, 4, 3, [R("I-2", 10, T_I2, L("event.amount", "gte", 500), "DECLINE", "MULE_ACTIVITY", False)])
    e5 = transfer(sid, 5, 4, 600)
    e2_changed = copy.deepcopy(e2); e2_changed["amount"] = 6001
    e2_memo = copy.deepcopy(e2); e2_memo["memo"] = "added later"
    st_changed = copy.deepcopy(st); st_changed["config"]["accounts"][0]["balance"] = 1
    e7 = transfer(sid, 7, 6, 200)
    e2_late_recv = copy.deepcopy(e2); e2_late_recv["received_at"] = ts(50)
    return [
        {"ev": st, "exp": dict(ACK, status=200), "label": "start"},
        {"ev": e2, "exp": ok("HOLD", ["MULE_ACTIVITY"], ["I-1"], 44000), "label": "e2"},
        {"ev": e2, "same_as": "e2", "label": "dup e2 immediately"},
        {"ev": e3, "exp": ok("APPROVE", balance=43000), "label": "e3"},
        {"ev": upd, "exp": dict(ACK, status=200), "label": "upd"},
        {"ev": e2, "same_as": "e2", "label": "dup e2 after RULES_UPDATE (old answer, old balance)"},
        {"ev": e3, "same_as": "e3", "label": "dup e3 after RULES_UPDATE"},
        {"ev": e5, "exp": ok("DECLINE", ["MULE_ACTIVITY"], ["I-2"], 43000), "label": "e5"},
        {"ev": e2_changed, "exp": err(409, "PAYLOAD_MISMATCH"), "label": "seq2 with different amount"},
        {"ev": e2_memo, "exp": err(409, "PAYLOAD_MISMATCH"), "label": "seq2 with an added memo"},
        {"ev": st, "same_as": "start", "label": "dup SESSION_START"},
        {"ev": st_changed, "exp": err(409, "PAYLOAD_MISMATCH"), "label": "SESSION_START seq1 different payload"},
        {"ev": transfer(sid, 6, 5, 100), "exp": ok("APPROVE", balance=42900),
         "label": "state not reset by dup SESSION_START"},
        {"burst": [{"ev": e7, "exp": ok("APPROVE", balance=42700), "label": "e7 copy A"},
                   {"ev": e7, "exp": ok("APPROVE", balance=42700), "label": "e7 copy B"},
                   {"ev": e7, "exp": ok("APPROVE", balance=42700), "label": "e7 copy C"}], "stagger": 0.0},
        {"ev": transfer(sid, 8, 7, 100), "exp": ok("APPROVE", balance=42600), "label": "proves e7 debited once"},
        {"ev": e2_late_recv, "same_as": "e2", "ambig": True,
         "label": "dup e2 with only received_at different (AMBIG: treated as same payload)"},
        {"ev": end(sid, 9, 8), "exp": dict(ACK, status=200), "label": "end"},
        {"ev": end(sid, 9, 8), "same_as": "end", "label": "dup SESSION_END"},
        {"ev": e5, "same_as": "e5", "label": "dup e5 after SESSION_END"},
    ]


@scenario("idempotency: duplicate of a buffered (not yet processed) event", "Idempotency")
def _(sid):
    e3 = transfer(sid, 3, 2, 1000)
    return [
        {"ev": start(sid, accounts=[("A-1", "C-1", 10000)]), "exp": dict(ACK, status=200)},
        {"burst": [{"ev": e3, "exp": ok("APPROVE", balance=8000), "label": "seq3 copy A (buffered)"},
                   {"ev": e3, "exp": ok("APPROVE", balance=8000), "label": "seq3 copy B (buffered)"},
                   {"ev": transfer(sid, 2, 1, 1000), "exp": ok("APPROVE", balance=9000), "label": "seq2"}],
         "stagger": 0.04},
        {"ev": transfer(sid, 4, 3, 1000), "exp": ok("APPROVE", balance=7000), "label": "seq3 debited exactly once"},
        {"ev": end(sid, 5, 4), "exp": dict(ACK, status=200)},
    ]


# ---------------------------------------------------------------------------- 4. concurrency / isolation
@scenario("concurrency: 30 simultaneous withdrawals, shuffled, one account", "Concurrency")
def _(sid):
    steps = []
    for q in range(2, 32):
        bal = max(0, 10000 - (q - 1) * 1000)
        exp = ok("APPROVE", balance=bal) if q <= 11 else ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=0)
        steps.append({"ev": transfer(sid, q, q, 1000), "exp": exp, "label": f"seq{q}"})
    return [
        {"ev": start(sid, accounts=[("A-1", "C-1", 10000)]), "exp": dict(ACK, status=200)},
        {"burst": steps, "stagger": 0.0, "shuffle": True},
        {"ev": end(sid, 32, 40), "exp": dict(ACK, status=200)},
    ]


@scenario("concurrency: mixed money-in and money-out burst", "Concurrency")
def _(sid):
    # seq order: -4000 ok(1000), -2000 insufficient, +5000 (6000), -6000 ok (0), +1 (1)
    steps = [
        {"ev": transfer(sid, 2, 1, 4000), "exp": ok("APPROVE", balance=1000)},
        {"ev": cashout(sid, 3, 2, 2000), "exp": ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=1000)},
        {"ev": remit(sid, 4, 3, 5000), "exp": ok("APPROVE", balance=6000)},
        {"ev": bill(sid, 5, 4, 6000), "exp": ok("APPROVE", balance=0)},
        {"ev": salary(sid, 6, 5, 1), "exp": ok("APPROVE", balance=1)},
    ]
    return [
        {"ev": start(sid, accounts=[("A-1", "C-1", 5000)]), "exp": dict(ACK, status=200)},
        {"burst": steps, "stagger": 0.0, "shuffle": True},
        {"ev": end(sid, 7, 6), "exp": dict(ACK, status=200)},
    ]


@scenario("isolation: two nights, same account ids and same seqs, interleaved", "Isolation")
def _(sid):
    a, b = sid + "-a", sid + "-b"
    burst = []
    for q in (2, 3, 4):
        burst.append({"ev": transfer(a, q, q, 2000), "exp": ok("APPROVE", balance=5000 - 2000 * (q - 1))
                      if q < 4 else ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=1000), "label": f"night-a seq{q}"})
        burst.append({"ev": transfer(b, q, q, 3000), "exp": ok("APPROVE", balance=100000 - 3000 * (q - 1)),
                      "label": f"night-b seq{q}"})
    return [
        {"burst": [{"ev": start(a, accounts=[("A-1", "C-1", 5000)]), "exp": dict(ACK, status=200)},
                   {"ev": start(b, accounts=[("A-1", "C-1", 100000)]), "exp": dict(ACK, status=200)}], "stagger": 0},
        {"burst": burst, "stagger": 0.0, "shuffle": True},
        {"ev": end(a, 5, 5), "exp": dict(ACK, status=200)},
        {"ev": transfer(b, 5, 5, 1), "exp": ok("APPROVE", balance=90999), "label": "night-b unaffected by end of a"},
    ]


# ---------------------------------------------------------------------------- 5. ledger: holds, capacity, verdicts
T_C1 = "If the amount is 1000 Taka or more, hold it for the analysts as an account takeover, and keep checking the rest."


@scenario("ledger: hold capacity per Dhaka hour, verdict release/capture/no-ops", "Ledger", compiler=True)
def _(sid):
    rs = [R("C-1", 10, T_C1, L("event.amount", "gte", 1000), "HOLD", "ACCOUNT_TAKEOVER", False)]
    HOLDX = lambda bal: ok("HOLD", ["ACCOUNT_TAKEOVER"], ["C-1"], bal)
    HCE = lambda bal: ok("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["C-1"], bal)
    return [
        {"ev": start(sid, rs, accounts=[("A-1", "C-1", 100000)], cap=2), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 2, 1, 2000), "exp": HOLDX(98000), "label": "22:31 hold 1/2"},
        {"ev": transfer(sid, 3, 2, 3000), "exp": HOLDX(95000), "label": "22:32 hold 2/2"},
        {"ev": transfer(sid, 4, 3, 4000), "exp": HCE(91000), "label": "22:33 capacity full -> APPROVE (debited)"},
        {"ev": verdict(sid, 5, 4, 2, "FRAUD"), "exp": dict(ACK, status=200), "label": "FRAUD on seq2 releases 2000"},
        {"ev": transfer(sid, 6, 5, 1500), "exp": HCE(91500), "label": "resolved hold does NOT return capacity"},
        {"ev": verdict(sid, 7, 6, 3, "LEGIT"), "exp": dict(ACK, status=200), "label": "LEGIT on seq3 captures"},
        {"ev": verdict(sid, 8, 7, 3, "FRAUD"), "exp": dict(ACK, status=200), "label": "seq3 already resolved"},
        {"ev": verdict(sid, 9, 8, 4, "FRAUD"), "exp": dict(ACK, status=200), "label": "seq4 was not a hold"},
        {"ev": verdict(sid, 10, 9, 99, "LEGIT"), "exp": dict(ACK, status=200), "label": "future ref_seq"},
        {"ev": verdict(sid, 11, 10, 2, "LEGIT"), "exp": dict(ACK, status=200), "label": "seq2 already released"},
        {"ev": verdict(sid, 12, 11, 1, "FRAUD"), "exp": dict(ACK, status=200), "label": "ref to SESSION_START"},
        {"ev": transfer(sid, 13, 30, 500), "exp": ok("APPROVE", balance=91000),
         "label": "23:00 below threshold; proves only the first FRAUD moved money"},
        {"ev": transfer(sid, 14, 31, 1000), "exp": HOLDX(90000), "label": "23:01 new hour, hold 1/2"},
        {"ev": transfer(sid, 15, 32, 1000), "exp": HOLDX(89000), "label": "23:02 hold 2/2"},
        {"ev": transfer(sid, 16, 33, 1000), "exp": HCE(88000), "label": "23:03 full"},
        {"ev": transfer(sid, 17, 95, 1000), "exp": HOLDX(87000), "label": "00:05 next day, new hour"},
        {"ev": verdict(sid, 18, 96, 17, "FRAUD"), "exp": dict(ACK, status=200)},
        {"ev": salary(sid, 19, 97, 1), "exp": ok("APPROVE", balance=88001), "label": "release visible"},
        {"ev": end(sid, 20, 98), "exp": dict(ACK, status=200)},
    ]


T_N1 = "If the amount is 4000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."


@scenario("ledger: INTERNAL transfers, reservations reduce available funds", "Ledger", compiler=True)
def _(sid):
    rs = [R("N-1", 10, T_N1, L("event.amount", "gte", 4000), "HOLD", "MULE_ACTIVITY", False)]
    H = lambda bal: ok("HOLD", ["MULE_ACTIVITY"], ["N-1"], bal)
    return [
        {"ev": start(sid, rs, accounts=[("A-1", "C-1", 10000), ("A-2", "C-2", 0)]), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 2, 1, 3000, payee="A-2", rail="INTERNAL"), "exp": ok("APPROVE", balance=7000),
         "label": "approved INTERNAL"},
        {"ev": bill(sid, 3, 2, 3000, acct="A-2", c=C2), "exp": ok("APPROVE", balance=0),
         "label": "receiver was credited immediately"},
        {"ev": transfer(sid, 4, 3, 5000, payee="A-2", rail="INTERNAL"), "exp": H(2000), "label": "held INTERNAL"},
        {"ev": bill(sid, 5, 4, 1, acct="A-2", c=C2), "exp": ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=0),
         "label": "held INTERNAL not credited yet"},
        {"ev": transfer(sid, 6, 5, 2500), "exp": ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=2000),
         "label": "reservation lowers available balance"},
        {"ev": transfer(sid, 7, 6, 2000), "exp": ok("APPROVE", balance=0), "label": "amount == available is fine"},
        {"ev": verdict(sid, 8, 7, 4, "LEGIT"), "exp": dict(ACK, status=200), "label": "LEGIT credits receiver"},
        {"ev": bill(sid, 9, 8, 5000, acct="A-2", c=C2), "exp": H(0), "label": "A-2 got 5000"},
        {"ev": verdict(sid, 10, 9, 9, "FRAUD"), "exp": dict(ACK, status=200)},
        {"ev": salary(sid, 11, 10, 1, acct="A-2", c=C2), "exp": ok("APPROVE", balance=5001)},
        {"ev": salary(sid, 12, 11, 10000), "exp": ok("APPROVE", balance=10000)},
        {"ev": transfer(sid, 13, 12, 4000, payee="A-2", rail="INTERNAL"), "exp": H(6000)},
        {"ev": verdict(sid, 14, 13, 13, "FRAUD"), "exp": dict(ACK, status=200), "label": "FRAUD on held INTERNAL"},
        {"ev": salary(sid, 15, 14, 1), "exp": ok("APPROVE", balance=10001), "label": "sender got it back"},
        {"ev": salary(sid, 16, 15, 1, acct="A-2", c=C2), "exp": ok("APPROVE", balance=5002),
         "label": "receiver got nothing"},
        {"ev": end(sid, 17, 16), "exp": dict(ACK, status=200)},
    ]


# ---------------------------------------------------------------------------- 6. freeze + pipeline order
T_F1 = ("If the amount is 15000 Taka or more, decline it as an account takeover, freeze the account, "
        "and don't check any further rules.")
T_F2 = "If the amount is 8000 Taka or more, decline it as mule activity, and keep checking the rest."


@scenario("pipeline: freeze, stop, frozen before funds, money-in to frozen", "Ledger", compiler=True)
def _(sid):
    rs = [R("F-1", 10, T_F1, L("event.amount", "gte", 15000), "DECLINE", "ACCOUNT_TAKEOVER", True, freeze=True),
          R("F-2", 20, T_F2, L("event.amount", "gte", 8000), "DECLINE", "MULE_ACTIVITY", False)]
    return [
        {"ev": start(sid, rs, accounts=[("A-1", "C-1", 20000), ("A-2", "C-2", 5000)]), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 2, 1, 9000), "exp": ok("DECLINE", ["MULE_ACTIVITY"], ["F-2"], 20000),
         "label": "decline without freeze"},
        {"ev": transfer(sid, 3, 2, 1000), "exp": ok("APPROVE", balance=19000), "label": "not frozen"},
        {"ev": transfer(sid, 4, 3, 16000), "exp": ok("DECLINE", ["ACCOUNT_TAKEOVER"], ["F-1"], 19000,
                                                     actions=freeze("A-1")),
         "label": "stop rule matched: F-2 not evaluated; freeze"},
        {"ev": transfer(sid, 5, 4, 10), "exp": ok("DECLINE", ["ACCOUNT_FROZEN"], balance=19000), "label": "frozen"},
        {"ev": salary(sid, 6, 5, 500), "exp": ok("APPROVE", balance=19500), "label": "money-in into frozen account"},
        {"ev": cashout(sid, 7, 6, 999999), "exp": ok("DECLINE", ["ACCOUNT_FROZEN"], balance=19500),
         "label": "frozen is checked before funds"},
        {"ev": card(sid, 8, 7, 99999, acct="A-2", c=C2), "exp": ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=5000),
         "label": "funds checked before rules (F-1 would match)"},
        {"ev": bill(sid, 9, 8, 5000, acct="A-2", c=C2), "exp": ok("APPROVE", balance=0), "label": "spend to exactly 0"},
        {"ev": remit(sid, 10, 9, 20000, acct="A-2", c=C2), "exp": ok("APPROVE", balance=20000)},
        {"ev": card(sid, 11, 10, 15000, acct="A-2", c=C2),
         "exp": ok("DECLINE", ["ACCOUNT_TAKEOVER"], ["F-1"], 20000, actions=freeze("A-2")), "label": "card freeze"},
        {"ev": transfer(sid, 12, 11, 1, acct="A-2", c=C2), "exp": ok("DECLINE", ["ACCOUNT_FROZEN"], balance=20000)},
        {"ev": end(sid, 13, 12), "exp": dict(ACK, status=200)},
    ]


@scenario("pipeline: default HOLD uses capacity; default DECLINE never freezes", "Rule engine")
def _(sid):
    a, b = sid + "-h", sid + "-d"
    return [
        {"ev": start(a, [], cap=1, default=("HOLD", "DORMANT_REACTIVATION")), "exp": dict(ACK, status=200)},
        {"ev": transfer(a, 2, 1, 100), "exp": ok("HOLD", ["DORMANT_REACTIVATION"], [], 99900), "label": "default HOLD"},
        {"ev": transfer(a, 3, 2, 100), "exp": ok("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], [], 99800),
         "label": "default HOLD, capacity full"},
        {"ev": salary(a, 4, 3, 100), "exp": ok("APPROVE", balance=99900), "label": "money-in skips rules/default"},
        {"ev": start(b, [], default=("DECLINE", "ACCOUNT_TAKEOVER")), "exp": dict(ACK, status=200)},
        {"ev": transfer(b, 2, 1, 100), "exp": ok("DECLINE", ["ACCOUNT_TAKEOVER"], [], 100000)},
        {"ev": transfer(b, 3, 2, 100), "exp": ok("DECLINE", ["ACCOUNT_TAKEOVER"], [], 100000),
         "label": "still not frozen"},
    ]


# ---------------------------------------------------------------------------- 7. rule semantics (compiler)
@scenario("rules: priority, id code-point tie-break, disabled rule, non-matching stop rule", "Rule engine", compiler=True)
def _(sid):
    rs = [
        R("R-Z", 1, "If the amount is 900000 Taka or more, approve it with no fraud reason, and don't check any "
                    "further rules.", L("event.amount", "gte", 900000), "APPROVE", "NONE", True),
        R("R-A", 5, "If the amount is 100 Taka or more, approve it with no fraud reason, and don't check any "
                    "further rules.", L("event.amount", "gte", 100), "APPROVE", "NONE", True, enabled=False),
        R("R-9", 10, "If the amount is 100 Taka or more, hold it for the analysts as card testing, and don't check "
                     "any further rules.", L("event.amount", "gte", 100), "HOLD", "CARD_TESTING", True),
        R("R-10", 10, "If the amount is 100 Taka or more, decline it as mule activity, and don't check any further "
                      "rules.", L("event.amount", "gte", 100), "DECLINE", "MULE_ACTIVITY", True),
    ]
    return [
        {"ev": start(sid, rs), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 2, 1, 500), "exp": ok("DECLINE", ["MULE_ACTIVITY"], ["R-10"], 100000),
         "label": "'R-10' < 'R-9' in code-point order; R-A disabled; R-Z stop but not matching"},
        {"ev": transfer(sid, 3, 2, 50), "exp": ok("APPROVE", balance=99950), "label": "nothing matches -> default"},
    ]


T_NEQ = "If the merchant's country is something other than \"BD\", decline it as card testing, and keep checking the rest."
T_NOTIN = ("If it is not the case that the merchant's country is one of these: \"BD\", hold it for the analysts as "
           "card testing, and keep checking the rest.")


@scenario("rules: missing fact makes neq false, but not(...) true", "Rule engine", compiler=True)
def _(sid):
    a, b = sid + "-neq", sid + "-not"
    return [
        {"ev": start(a, [R("NQ", 10, T_NEQ, L("event.merchant.country", "neq", "BD"), "DECLINE", "CARD_TESTING", False)]),
         "exp": dict(ACK, status=200)},
        {"ev": transfer(a, 2, 1, 100), "exp": ok("APPROVE", balance=99900), "label": "TRANSFER: merchant missing -> neq false"},
        {"ev": card(a, 3, 2, 100, country="IN"), "exp": ok("DECLINE", ["CARD_TESTING"], ["NQ"], 99900)},
        {"ev": card(a, 4, 3, 100, country="BD"), "exp": ok("APPROVE", balance=99800)},
        {"ev": card(a, 5, 4, 100, country="bd"), "exp": ok("DECLINE", ["CARD_TESTING"], ["NQ"], 99800),
         "label": "strings are case-sensitive"},
        {"ev": start(b, [R("NI", 10, T_NOTIN, NOT(L("event.merchant.country", "in", ["BD"])), "HOLD", "CARD_TESTING",
                           False)]), "exp": dict(ACK, status=200)},
        {"ev": transfer(b, 2, 1, 100), "exp": ok("HOLD", ["CARD_TESTING"], ["NI"], 99900),
         "label": "TRANSFER: in on missing is false, not() makes it true"},
        {"ev": card(b, 3, 2, 100, country="BD"), "exp": ok("APPROVE", balance=99800)},
    ]


@scenario("rules: strict types, undefined facts, undefined windows", "Rule engine", compiler=True)
def _(sid):
    a, b, c = sid + "-t", sid + "-u", sid + "-w"
    T1 = "If whether the payee is new equals the number 1, decline it as an account takeover, and keep checking the rest."
    T2 = "If the customer's risk score is 80 or more, decline it as an account takeover, and keep checking the rest."
    T3 = ("If it is not the case that the customer's risk score is 80 or more, hold it for the analysts as an "
          "account takeover, and keep checking the rest.")
    T4 = ("If the customer has failed to log in 1 or more times in the 50 minutes before this event, decline it as "
          "an account takeover, and keep checking the rest.")
    return [
        {"ev": start(a, [R("TY", 10, T1, L("counterparty.is_new", "eq", 1), "DECLINE", "ACCOUNT_TAKEOVER", False)]),
         "exp": dict(ACK, status=200)},
        {"ev": transfer(a, 2, 1, 100), "exp": ok("APPROVE", balance=99900, facts={"counterparty.is_new": True}),
         "label": "true is not the number 1"},
        {"ev": start(b, [R("U-1", 10, T2, L("undefined:risk_score", "gte", 80), "DECLINE", "ACCOUNT_TAKEOVER", False),
                         R("U-2", 20, T3, NOT(L("undefined:risk_score", "gte", 80)), "HOLD", "ACCOUNT_TAKEOVER",
                           False)]), "exp": dict(ACK, status=200), "label": "start with undefined fact (must ACK, not 422)"},
        {"ev": transfer(b, 2, 1, 100), "exp": ok("HOLD", ["ACCOUNT_TAKEOVER"], ["U-2"], 99900),
         "label": "undefined fact reads missing; not() of false is true"},
        {"ev": start(c, [R("W-1", 10, T4, L("undefined:failed_logins_50m", "gte", 1), "DECLINE", "ACCOUNT_TAKEOVER",
                           False)]), "exp": dict(ACK, status=200)},
        {"ev": login(c, 2, 1, False), "exp": dict(ACK, status=200)},
        {"ev": transfer(c, 3, 2, 100), "exp": ok("APPROVE", balance=99900,
                                                 facts_absent=["f.failed_logins_45m", "f.failed_logins_60m"]),
         "label": "50-minute window is not defined: never mapped to 45/60"},
    ]


T_MEMO = ("If the memo contains any of these, ignoring case: \"LOTTERY\", \"পুরস্কার\", decline it as a social "
          "engineering scam, and don't check any further rules.")
T_CASH = "If the memo is \"Cash\", hold it for the analysts as mule activity, and keep checking the rest."


@scenario("rules: contains_any (case, Bangla, null memo) and exact eq", "Rule engine", compiler=True)
def _(sid):
    rs = [R("MM", 10, T_MEMO, L("event.memo", "contains_any", ["LOTTERY", "পুরস্কার"]), "DECLINE",
            "SOCIAL_ENGINEERING_SCAM", True),
          R("MC", 20, T_CASH, L("event.memo", "eq", "Cash"), "HOLD", "MULE_ACTIVITY", False)]
    SES = lambda bal: ok("DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["MM"], bal)
    return [
        {"ev": start(sid, rs), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 2, 1, 100, memo="You won the Lottery!"), "exp": SES(100000)},
        {"ev": transfer(sid, 3, 2, 100, memo="আপনি পুরস্কার পেয়েছেন"), "exp": SES(100000), "label": "Bangla substring"},
        {"ev": cashout(sid, 4, 3, 100, memo="lott ery"), "exp": ok("APPROVE", balance=99900)},
        {"ev": transfer(sid, 5, 4, 100, memo=None), "exp": ok("APPROVE", balance=99800), "label": "memo null"},
        {"ev": transfer(sid, 6, 5, 100), "exp": ok("APPROVE", balance=99700), "label": "memo absent"},
        {"ev": transfer(sid, 7, 6, 100, memo="cash"), "exp": ok("APPROVE", balance=99600), "label": "eq is case-sensitive"},
        {"ev": transfer(sid, 8, 7, 100, memo="Cash "), "exp": ok("APPROVE", balance=99500), "label": "eq does not trim"},
        {"ev": transfer(sid, 9, 8, 100, memo="Cash"), "exp": ok("HOLD", ["MULE_ACTIVITY"], ["MC"], 99400)},
        {"ev": card(sid, 10, 9, 100), "exp": ok("APPROVE", balance=99300), "label": "card has no memo field"},
    ]


@scenario("rules: empty lists / empty groups, enum plain words, age band", "Rule engine", compiler=True)
def _(sid):
    a, b = sid + "-e", sid + "-n"
    TE1 = ("If the payee's bank is one of an empty list of values, which is never true, decline it as mule activity, "
           "and don't check any further rules.")
    TE2 = ("If all of an empty list of conditions are met, which is always true, hold it for the analysts with no "
           "fraud reason, and keep checking the rest.")
    TN1 = ("If both the customer is elderly and the transfer is sent by RTGS, decline it as a social engineering scam, "
           "freeze the account, and don't check any further rules.")
    TN2 = "If the customer is aged 60 or more, hold it for the analysts as a social engineering scam, and keep checking the rest."
    old = cust("C-1", segment="ELDERLY", age_band="60+")
    return [
        {"ev": start(a, [R("E-1", 10, TE1, L("event.counterparty.bank", "in", []), "DECLINE", "MULE_ACTIVITY", True),
                         R("E-2", 20, TE2, ALL(), "HOLD", "NONE", False)]), "exp": dict(ACK, status=200)},
        {"ev": transfer(a, 2, 1, 100), "exp": ok("HOLD", ["NONE"], ["E-2"], 99900)},
        {"ev": start(b, [R("N-1", 10, TN1, ALL(L("event.customer.segment", "eq", "ELDERLY"), L("event.rail", "eq", "RTGS")),
                           "DECLINE", "SOCIAL_ENGINEERING_SCAM", True, freeze=True),
                         R("N-2", 20, TN2, L("event.customer.age_band", "eq", "60+"), "HOLD", "SOCIAL_ENGINEERING_SCAM",
                           False)]), "exp": dict(ACK, status=200)},
        {"ev": transfer(b, 2, 1, 100, c=old, rail="NPSB"), "exp": ok("HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["N-2"], 99900),
         "label": "elderly but NPSB -> only age rule"},
        {"ev": transfer(b, 3, 2, 100, c=cust("C-1", age_band="46-59")), "exp": ok("APPROVE", balance=99800)},
        {"ev": transfer(b, 4, 3, 100, c=old, rail="RTGS"),
         "exp": ok("DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["N-1"], 99800, actions=freeze("A-1"))},
    ]


@scenario("rules: several rules match, none stops (combination policy)", "Rule engine", compiler=True)
def _(sid):
    rs = [R("M-1", 10, "If the amount is 100 Taka or more, hold it for the analysts as an account takeover, and keep "
                       "checking the rest.", L("event.amount", "gte", 100), "HOLD", "ACCOUNT_TAKEOVER", False),
          R("M-2", 20, "If the amount is 1000 Taka or more, decline it as mule activity, freeze the account, and keep "
                       "checking the rest.", L("event.amount", "gte", 1000), "DECLINE", "MULE_ACTIVITY", False,
            freeze=True)]
    return [
        {"ev": start(sid, rs), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 2, 1, 500), "exp": ok("HOLD", ["ACCOUNT_TAKEOVER"], ["M-1"], 99500), "label": "one match"},
        {"ev": transfer(sid, 3, 2, 5000),
         "exp": ok("DECLINE", ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"], ["M-1", "M-2"], 99500, actions=freeze("A-1")),
         "ambig": {"decision", "reason_codes", "actions", "balance_after"},
         "label": "both match: matched_rules order is STRICT; decision/reasons/freeze are AMBIG (most-severe policy)"},
    ]


# ---------------------------------------------------------------------------- 8. rules update + history
T_U1 = "If the amount is 100 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."
T_U2 = ("If the customer has failed to log in 2 or more times in the 20 minutes before this event, decline it as an "
        "account takeover, and keep checking the rest.")


@scenario("rules update: full replacement, disabled rule, new feature sees old history", "Facts & features", compiler=True)
def _(sid):
    return [
        {"ev": start(sid, [R("U-1", 10, T_U1, L("event.amount", "gte", 100), "HOLD", "MULE_ACTIVITY", False)]),
         "exp": dict(ACK, status=200)},
        {"ev": login(sid, 2, 1, False), "exp": dict(ACK, status=200)},
        {"ev": login(sid, 3, 2, False), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 4, 3, 200), "exp": ok("HOLD", ["MULE_ACTIVITY"], ["U-1"], 99800, facts={}),
         "label": "facts: event.* never echoed"},
        {"ev": rules_update(sid, 5, 4, [
            R("U-1", 10, T_U1, L("event.amount", "gte", 100), "HOLD", "MULE_ACTIVITY", False, enabled=False),
            R("U-2", 20, T_U2, L("f.failed_logins_20m", "gte", 2), "DECLINE", "ACCOUNT_TAKEOVER", False)]),
         "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 6, 10, 200), "exp": ok("DECLINE", ["ACCOUNT_TAKEOVER"], ["U-2"], 99800,
                                                    facts={"f.failed_logins_20m": 2}),
         "label": "22:40: both failed logins (22:31, 22:32) inside [22:20, 22:40]"},
        {"ev": transfer(sid, 7, 22, 200), "exp": ok("APPROVE", balance=99600, facts={"f.failed_logins_20m": 1}),
         "label": "22:52: window [22:32, 22:52] includes 22:32 exactly (both ends inclusive)"},
        {"ev": transfer(sid, 8, 23, 200), "exp": ok("APPROVE", balance=99400, facts={"f.failed_logins_20m": 0}),
         "label": "22:53: 22:32 is now outside"},
        {"ev": rules_update(sid, 9, 24, [], version="v3", default=("HOLD", "NONE")), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 10, 25, 200), "exp": ok("HOLD", ["NONE"], [], 99200, facts={}),
         "label": "empty ruleset -> default"},
        {"ev": end(sid, 11, 26), "exp": dict(ACK, status=200)},
    ]


T_CF = "If the payee has been confirmed as a fraudster by the bank's analysts, decline it as mule activity, and don't check any further rules."


@scenario("verdicts: FRAUD confirms the payee for everyone, whatever was decided", "Facts & features", compiler=True)
def _(sid):
    rs = [R("CF", 10, T_CF, L("counterparty.confirmed_fraud", "eq", True), "DECLINE", "MULE_ACTIVITY", True)]
    F = lambda v: {"counterparty.confirmed_fraud": v}
    return [
        {"ev": start(sid, rs, accounts=[("A-1", "C-1", 10000), ("A-2", "C-2", 500)]), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 2, 1, 100, payee="X-7"), "exp": ok("APPROVE", balance=9900, facts=F(False))},
        {"ev": verdict(sid, 3, 2, 2, "FRAUD"), "exp": dict(ACK, status=200), "label": "FRAUD on an approved transfer"},
        {"ev": salary(sid, 4, 3, 100), "exp": ok("APPROVE", balance=10000), "label": "no money effect"},
        {"ev": transfer(sid, 5, 4, 100, payee="X-7", acct="A-2", c=C2),
         "exp": ok("DECLINE", ["MULE_ACTIVITY"], ["CF"], 500, facts=F(True)), "label": "other customer, same payee"},
        {"ev": transfer(sid, 6, 5, 100, payee="X-8"), "exp": ok("APPROVE", balance=9900, facts=F(False))},
        {"ev": verdict(sid, 7, 6, 6, "LEGIT"), "exp": dict(ACK, status=200)},
        {"ev": transfer(sid, 8, 7, 100, payee="X-8"), "exp": ok("APPROVE", balance=9800, facts=F(False))},
        {"ev": transfer(sid, 9, 8, 999999, payee="X-9", acct="A-2", c=C2),
         "exp": ok("DECLINE", ["INSUFFICIENT_FUNDS"], balance=500)},
        {"ev": verdict(sid, 10, 9, 9, "FRAUD"), "exp": dict(ACK, status=200), "label": "FRAUD on a declined transfer"},
        {"ev": transfer(sid, 11, 10, 100, payee="X-9"), "exp": ok("DECLINE", ["MULE_ACTIVITY"], ["CF"], 9800, facts=F(True))},
        {"ev": cashout(sid, 12, 11, 100), "exp": ok("APPROVE", balance=9700, facts=F(None)),
         "label": "confirmed_fraud is missing (null) on non-transfers"},
        {"ev": end(sid, 13, 12), "exp": dict(ACK, status=200)},
    ]


# ---------------------------------------------------------------------------- 9. facts & features
BIG = "99999999"
FEATURE_RULES = [
    ("FR-01", "f.out_count_10m", "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
     "payments) from the same account in the 10 minutes before this one is 1000 or more", 1000, "gte"),
    ("FR-02", "f.out_sum_30m_inc", "If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or "
     "bill payments) from the same account in the 30 minutes before this one, counting this one too, is "
     f"{BIG} or more", int(BIG), "gte"),
    ("FR-03", "f.payers_60m", "If the number of different sending accounts among earlier transfers to the same payee "
     "account in the 60 minutes before this one, not counting this one, is 1000 or more", 1000, "gte"),
    ("FR-04", "f.senders_to_cp_60m", "If the number of different sending accounts among transfers to the same payee "
     "account in the 60 minutes before this one, counting this transfer too, is 1000 or more", 1000, "gte"),
    ("FR-05", "f.tr_max_60m", "If the largest amount among earlier transfers from the same account in the 60 minutes "
     f"before this one is {BIG} or more", int(BIG), "gte"),
    ("FR-06", "f.last_memo", "If the memo of the latest earlier transfer from the same account is \"zzzz\"", "zzzz", "eq"),
    ("FR-07", "f.mins_since_out", "If the whole minutes since the latest earlier outgoing payment (a transfer, MFS "
     "cash-out, card payment or bill payment) from the same account are less than -5", -5, "lt"),
    ("FR-08", "f.card_30m", "If the number of earlier card payments with the same card in the 30 minutes before this "
     "one is 1000 or more", 1000, "gte"),
    ("FR-09", "f.out_new_sum_90m", "If the total amount of earlier transfers from the same account to payees never paid "
     f"before, in the 90 minutes before this one, is {BIG} or more", int(BIG), "gte"),
    ("FR-10", "counterparty.first_seen_days", "If the customer first paid this payee more than 100000 days ago",
     100000, "gt"),
    ("FR-11", "txn.hour", "If the hour a clock in Dhaka showed when the event happened is 25 or more", 25, "gte"),
    ("FR-12", "txn.geo_is_home", "If whether the event was made in the customer's usual city or district equals the "
     "number 1", 1, "eq"),
    ("FR-13", "txn.amount_pct_of_monthly_avg", "If the amount as a percentage of the customer's average monthly "
     "outgoing amount is 1000000 or more", 1000000, "gte"),
    ("FR-14", "account.balance", "If what the customer could still spend from the account just before this event is "
     "less than -1", -1, "lt"),
    ("FR-15", "counterparty.mins_since_beneficiary_add", "If the full minutes since this customer last added this payee "
     "as a beneficiary are less than -1", -1, "lt"),
    ("FR-16", "f.cust_amt_60m", "If the total amount of earlier transfers or logins of the same customer in the 60 "
     f"minutes before this one is {BIG} or more", int(BIG), "gte"),
    ("FR-17", "f.dev_people_60m", "If the number of different customers among earlier logins or transfers on the same "
     "device in the 60 minutes before this one is 1000 or more", 1000, "gte"),
    ("FR-18", "f.dev_big_60m", "If the number of earlier transfers or MFS cash-outs of 10000 Taka or more from the same "
     "device in the 60 minutes before this one is 1000 or more", 1000, "gte"),
    ("FR-19", "f.failed_25m", "If the number of earlier failed logins of the same customer in the 25 minutes before "
     "this one is 1000 or more", 1000, "gte"),
    ("FR-20", "f.mins_since_sim_swap", "If the whole minutes since the customer's latest earlier SIM swap are less "
     "than -1", -1, "lt"),
    ("FR-21", "f.agents_90m", "If the number of different MFS agents among MFS cash-outs from the same account in the "
     "90 minutes before this one, counting this one too, is 1000 or more", 1000, "gte"),
    ("FR-22", "counterparty.confirmed_fraud", "If the payee has been confirmed as a fraudster by the bank's analysts "
     "equals the number 1", 1, "eq"),
]
OUTCOME = ", hold it for the analysts as mule activity, and keep checking the rest."


def feature_rules():
    return [R(rid, i, text + OUTCOME, L(fact, op, val), "HOLD", "MULE_ACTIVITY", False)
            for i, (rid, fact, text, val, op) in enumerate(FEATURE_RULES)]


@scenario("facts: 22 built-ins/features on a hand-computed night", "Facts & features", compiler=True)
def _(sid):
    s = sid
    home = cust("C-1")
    f8 = {  # TRANSFER 4000 at 22:41 from A-1 to X-1 (first_seen 2026-12-01), geo Rajshahi (home), device D-1
        "f.out_count_10m": 2,            # [22:31, 22:41]: transfer 22:31 + cash-out 22:34 (22:30 is outside)
        "f.out_sum_30m_inc": 7500,       # 1000 + 2000 + 500 + current 4000
        "f.payers_60m": 2,               # A-1 and A-2 sent to X-1 earlier
        "f.senders_to_cp_60m": 2,        # current sender A-1 already among them
        "f.tr_max_60m": 2000,
        "f.last_memo": None,             # latest earlier transfer (22:31) has no memo: missing, no fallback to "hello"
        "f.mins_since_out": 7,           # cash-out at 22:34
        "f.card_30m": None,              # TRANSFER has no card_id -> missing (not 0)
        "f.out_new_sum_90m": 1000,       # only the 22:30 transfer had first_seen null
        "counterparty.first_seen_days": 9,
        "txn.hour": 22,
        "txn.geo_is_home": True,
        "txn.amount_pct_of_monthly_avg": 13,
        "account.balance": 96500,
        "counterparty.mins_since_beneficiary_add": 9,
        "f.cust_amt_60m": 3000,          # transfers 1000 + 2000; the login has no amount; A-2's 700 is C-2
        "f.dev_people_60m": 2,           # C-1 and C-2 on D-1
        "f.dev_big_60m": 0,
        "f.failed_25m": 1,               # failed login 22:35
        "f.mins_since_sim_swap": None,
        "f.agents_90m": 1,               # AG-1 (current is a transfer, does not qualify)
        "counterparty.confirmed_fraud": False,
    }
    f9 = {  # CARD_TXN 50 at 22:45, card K-1
        "f.out_count_10m": 1, "f.out_sum_30m_inc": 7550, "f.payers_60m": None, "f.senders_to_cp_60m": None,
        "f.tr_max_60m": 4000, "f.last_memo": None, "f.mins_since_out": 4, "f.card_30m": 0,
        "f.out_new_sum_90m": 1000, "counterparty.first_seen_days": None, "txn.hour": 22, "txn.geo_is_home": None,
        "txn.amount_pct_of_monthly_avg": 0, "account.balance": 92500, "counterparty.mins_since_beneficiary_add": None,
        "f.cust_amt_60m": 7000, "f.dev_people_60m": None, "f.dev_big_60m": None, "f.failed_25m": 1,
        "f.mins_since_sim_swap": None, "f.agents_90m": 1, "counterparty.confirmed_fraud": None,
    }
    f11 = {  # TRANSFER 100 at 22:52 to X-2 (new), memo "", device D-2, geo Dhaka
        "f.out_count_10m": 2,            # [22:42, 22:52]: card 22:45 + cash-out 22:51
        "f.mins_since_sim_swap": 2, "f.payers_60m": 0, "f.senders_to_cp_60m": 1, "f.dev_people_60m": 0,
        "f.tr_max_60m": 4000, "txn.geo_is_home": False, "f.last_memo": None, "f.mins_since_out": 1,
        "f.agents_90m": 2,               # AG-1 (22:34) and AG-2 (22:51)
        "f.out_sum_30m_inc": 7950,       # [22:22, 22:52]: 1000+2000+500+4000+50+300 + current 100
        "f.out_new_sum_90m": 1000, "counterparty.mins_since_beneficiary_add": None, "account.balance": 92150,
        "f.card_30m": None, "counterparty.first_seen_days": None, "txn.hour": 22, "txn.amount_pct_of_monthly_avg": 0,
        "f.cust_amt_60m": 7000, "f.dev_big_60m": 0, "f.failed_25m": 1, "counterparty.confirmed_fraud": False,
    }
    f12 = {  # TRANSFER 100 at 22:53 to X-2, memo "x"
        "f.last_memo": "", "f.payers_60m": 1, "f.senders_to_cp_60m": 1, "f.out_new_sum_90m": 1100,
        "f.mins_since_out": 1, "f.mins_since_sim_swap": 3, "f.out_count_10m": 3, "account.balance": 92050,
        "f.out_sum_30m_inc": 8050, "f.tr_max_60m": 4000, "f.card_30m": None, "counterparty.first_seen_days": None,
        "txn.hour": 22, "txn.geo_is_home": False, "txn.amount_pct_of_monthly_avg": 0,
        "counterparty.mins_since_beneficiary_add": None, "f.cust_amt_60m": 7100, "f.dev_people_60m": 1,
        "f.dev_big_60m": 0, "f.failed_25m": 1, "f.agents_90m": 2, "counterparty.confirmed_fraud": False,
    }
    return [
        {"ev": start(s, feature_rules()), "exp": dict(ACK, status=200), "label": "start (22 feature rules)"},
        {"ev": transfer(s, 2, 0, 1000, payee="X-1", memo="hello"), "exp": ok("APPROVE", balance=99000)},
        {"ev": transfer(s, 3, 1, 2000, payee="X-1", first_seen="2026-12-01"), "exp": ok("APPROVE", balance=97000)},
        {"ev": benef(s, 4, 2, "X-1"), "exp": dict(ACK, status=200)},
        {"ev": transfer(s, 5, 3, 700, acct="A-2", c=C2, payee="X-1"), "exp": ok("APPROVE", balance=49300)},
        {"ev": cashout(s, 6, 4, 500, agent="AG-1"), "exp": ok("APPROVE", balance=96500)},
        {"ev": login(s, 7, 5, False), "exp": dict(ACK, status=200)},
        {"ev": transfer(s, 8, 11, 4000, payee="X-1", first_seen="2026-12-01", geo="Rajshahi", c=home),
         "exp": ok("APPROVE", balance=92500, facts=f8), "label": "transfer 22:41"},
        {"ev": card(s, 9, 15, 50), "exp": ok("APPROVE", balance=92450, facts=f9), "label": "card 22:45"},
        {"ev": simswap(s, 10, 20), "exp": dict(ACK, status=200)},
        {"ev": cashout(s, 11, 21, 300, agent="AG-2"), "exp": ok("APPROVE", balance=92150)},
        {"ev": transfer(s, 12, 22, 100, payee="X-2", memo="", device="D-2"),
         "exp": ok("APPROVE", balance=92050, facts=f11), "label": "transfer 22:52"},
        {"ev": transfer(s, 13, 23, 100, payee="X-2", memo="x", device="D-2"),
         "exp": ok("APPROVE", balance=91950, facts=f12), "label": "transfer 22:53 (empty-string memo is present)"},
        {"ev": end(s, 14, 24), "exp": dict(ACK, status=200)},
    ]


# ============================================================================ runner
@dataclass
class Check:
    scenario: str
    step: str
    field: str
    kind: str
    ok: bool
    detail: str = ""


@dataclass
class Report:
    checks: list = field(default_factory=list)
    lat: list = field(default_factory=list)

    def add(self, *a, **k):
        self.checks.append(Check(*a, **k))


def same(a, b):
    """JSON equality where true != 1 and 1 != 1.0 is tolerated only for numbers."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return type(a) in (int, float) and type(b) in (int, float) and a == b or (type(a) is type(b) and a == b)


async def run_scenario(client, sc: Scenario, rep: Report, verbose):
    sid = f"BB-{RUN}-{uuid.uuid4().hex[:8]}"
    stored: dict[str, tuple] = {}
    steps = sc.build(sid)

    async def do(step):
        label = step.get("label") or f"{step.get('ev', {}).get('type', 'raw')} seq={step.get('ev', {}).get('seq')}"
        t0 = time.monotonic()
        try:
            if "raw" in step:
                r = await client.post("/decide", content=step["raw"], headers={"content-type": "application/json"})
            else:
                r = await client.post("/decide", json=step["ev"])
            dt = time.monotonic() - t0
            try:
                body = r.json()
            except Exception:
                body = {"__not_json__": r.text[:200]}
            status = r.status_code
        except Exception as e:
            dt = time.monotonic() - t0
            status, body = None, {"__exception__": repr(e)}
        rep.lat.append(dt)
        stored[label] = (status, body)
        grade(sc, step, label, status, body, dt, rep, stored)

    for step in steps:
        if "sleep" in step:
            await asyncio.sleep(step["sleep"])
            continue
        if "burst" in step:
            items = list(step["burst"])
            if step.get("shuffle"):
                random.shuffle(items)
            st = step.get("stagger", 0.0)

            async def delayed(k, it):
                await asyncio.sleep(k * st)
                await do(it)
            await asyncio.gather(*(delayed(k, it) for k, it in enumerate(items)))
            continue
        await do(step)


def grade(sc, step, label, status, body, dt, rep, stored):
    name = sc.name
    amb = step.get("ambig")
    kind_of = lambda f: "AMBIG" if (amb is True or (isinstance(amb, set) and f in amb)) else "STRICT"
    rep.add(name, label, "latency<8s", "STRICT", dt < 8.0, f"{dt:.2f}s")
    if "timing" in step:
        lo, hi = step["timing"]
        rep.add(name, label, f"latency in [{lo},{hi}]s", "WARN", lo <= dt <= hi, f"{dt:.2f}s")
    if "same_as" in step:
        ref = stored.get(step["same_as"])
        good = ref is not None and ref[0] == status and same(ref[1], body)
        rep.add(name, label, "identical to first answer", kind_of("all"), good,
                "" if good else f"first={json.dumps(ref)} now={status} {json.dumps(body, ensure_ascii=False)}")
        return
    exp = step["exp"]
    rep.add(name, label, "status", kind_of("status"), status == exp.get("status", 200),
            f"expected {exp.get('status', 200)}, got {status} {json.dumps(body, ensure_ascii=False)[:300]}")
    if status != exp.get("status", 200):
        return
    if "error" in exp:
        rep.add(name, label, "error", "STRICT", body.get("error") == exp["error"],
                f"expected {exp['error']}, got {body}")
        return
    for f in ("decision", "reason_codes", "matched_rules", "actions", "balance_after"):
        if f in exp:
            g = body.get(f)
            good = same(g, exp[f])
            rep.add(name, label, f, kind_of(f), good, f"expected {json.dumps(exp[f])}, got {json.dumps(g)}")
    if exp.get("decision") == "ACK" and body.get("balance_after") is not None:
        rep.add(name, label, "balance_after absent on non-money", "STRICT", False, f"got {body.get('balance_after')}")
    if exp.get("decision") in ("APPROVE", "HOLD", "DECLINE"):
        rep.add(name, label, "explanation present", "STRICT", isinstance(body.get("explanation"), str) and
                bool(body.get("explanation")), "money events must carry a non-empty explanation string")
    facts = body.get("facts") or {}
    if any(k.startswith("event.") for k in facts):
        rep.add(name, label, "facts: no event.* keys", "STRICT", False, f"got keys {list(facts)}")
    if "facts" in exp:
        for k, v in exp["facts"].items():
            g = facts.get(k, "<absent>")
            rep.add(name, label, f"facts.{k}", kind_of("facts"), g != "<absent>" and same(g, v),
                    f"expected {json.dumps(v, ensure_ascii=False)}, got {json.dumps(g, ensure_ascii=False)}")
        extra = [k for k in facts if k not in exp["facts"]]
        if extra:
            rep.add(name, label, "facts: no extra keys", "WARN", False, f"extra {extra}")
    for k in exp.get("facts_absent", []):
        rep.add(name, label, f"facts: {k} not reported", "WARN", k not in facts, f"got {facts}")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base", nargs="?")
    ap.add_argument("--only", default="")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--print-gold", action="store_true")
    ap.add_argument("--serial", action="store_true", help="run scenarios one by one (default: all at once)")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    for sc in SCENARIOS:            # populate GOLD
        sc.build("x")
    if a.print_gold:
        print(json.dumps(GOLD, indent=1, ensure_ascii=False))
        return 0
    if a.list:
        for sc in SCENARIOS:
            print(f"[{'compiler' if sc.needs_compiler else 'core':8}] {sc.dim:18} {sc.name}")
        return 0
    if not a.base:
        ap.error("base URL required")
    sel = [s for s in SCENARIOS if not a.only or any(x.strip() in s.name for x in a.only.split(","))]
    rep = Report()
    async with httpx.AsyncClient(base_url=a.base.rstrip("/"), timeout=httpx.Timeout(10.0, connect=10.0),
                                 limits=httpx.Limits(max_connections=200)) as client:
        try:
            h = await client.get("/health")
            rep.add("health", "GET /health", "200 {status: ok}", "STRICT",
                    h.status_code == 200 and h.json() == {"status": "ok"}, f"{h.status_code} {h.text[:100]}")
        except Exception as e:
            print(f"cannot reach {a.base}: {e!r}")
            return 2
        t0 = time.monotonic()
        if a.serial:
            for sc in sel:
                await run_scenario(client, sc, rep, a.v)
        else:
            await asyncio.gather(*(run_scenario(client, sc, rep, a.v) for sc in sel))
        wall = time.monotonic() - t0

    # ------------------------------------------------------------------ report
    by_sc: dict[str, list] = {}
    for c in rep.checks:
        by_sc.setdefault(c.scenario, []).append(c)
    meta = {s.name: s for s in SCENARIOS}
    print(f"\nNight Watch black-box suite  run={RUN}  scenarios={len(sel)}  wall={wall:.1f}s\n")
    for name, cs in by_sc.items():
        strict_fail = [c for c in cs if c.kind == "STRICT" and not c.ok]
        amb_fail = [c for c in cs if c.kind == "AMBIG" and not c.ok]
        warn = [c for c in cs if c.kind == "WARN" and not c.ok]
        tag = "PASS" if not strict_fail else "FAIL"
        m = meta.get(name)
        kind = "compiler" if m and m.needs_compiler else "core"
        print(f"{tag}  [{kind:8}] {name}   ({sum(c.ok for c in cs)}/{len(cs)} checks"
              f"{', AMBIG differs: ' + str(len(amb_fail)) if amb_fail else ''}{', warn: ' + str(len(warn)) if warn else ''})")
        for c in strict_fail + amb_fail + (warn if a.v else []):
            print(f"      {c.kind:6} {c.step} :: {c.field}: {c.detail}")
    strict = [c for c in rep.checks if c.kind == "STRICT"]
    dims: dict[str, list] = {}
    for c in strict:
        d = meta[c.scenario].dim if c.scenario in meta else "Health"
        dims.setdefault(d, []).append(c.ok)
    print("\nSTRICT checks by dimension")
    for d, v in sorted(dims.items()):
        print(f"  {d:20} {sum(v):4}/{len(v):<4} {'OK' if all(v) else 'FAIL'}")
    amb = [c for c in rep.checks if c.kind == "AMBIG"]
    lat = sorted(rep.lat)
    p = lambda q: lat[min(len(lat) - 1, int(q * len(lat)))] if lat else 0
    print(f"\nSTRICT {sum(c.ok for c in strict)}/{len(strict)}   AMBIG {sum(c.ok for c in amb)}/{len(amb)}   "
          f"latency p50 {p(.5)*1000:.0f} ms  p95 {p(.95)*1000:.0f} ms  max {lat[-1]*1000 if lat else 0:.0f} ms")
    return 0 if all(c.ok for c in strict) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
