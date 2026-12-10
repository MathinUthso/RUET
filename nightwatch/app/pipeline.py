"""Problem Statement §10: money mechanics and the decision pipeline (steps 1–7)."""
from __future__ import annotations

import os

from .evaluator import eval_cond, cond_facts
from .features import FactContext
from .keywords import MONEY_IN_TYPES, MONEY_OUT_TYPES, is_reported_fact
from .state import Night, Hold
from .util import MISSING

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def ack() -> dict:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def combine(matched: list[dict], default: dict) -> tuple[str, list[str]]:
    """Final decision + reason codes from the matched rules (see plan §11)."""
    if not matched:
        return default.get("decision", "APPROVE"), [default.get("reason", "NONE")]
    policy = os.environ.get("DECISION_POLICY", os.environ.get("COMBINE_POLICY", "severity"))
    if policy == "first":
        decider = matched[0]
    elif policy == "last":
        decider = matched[-1]
    else:  # severity: most severe; ties -> first in evaluation order
        decider = max(matched, key=lambda r: SEVERITY.get(r["then"]["decision"], 0))
    decision = decider["then"]["decision"]
    rpol = os.environ.get("REASON_POLICY", "all_dedup")
    if rpol == "deciding":
        reasons = [decider["then"].get("reason", "NONE")]
    else:
        reasons = [r["then"].get("reason", "NONE") for r in matched]
        if rpol == "all_dedup":
            reasons = list(dict.fromkeys(reasons))
            if len(reasons) > 1:
                reasons = [x for x in reasons if x != "NONE"]
    return decision, reasons or ["NONE"]


def _fmt(v) -> str:
    if v is MISSING or v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    return str(v)


def _explain(decision, reasons, matched_ids, facts, stage: str) -> str:
    if stage == "credit":
        return "APPROVE: incoming money is always credited; no rules are evaluated."
    if stage == "frozen":
        return "DECLINE (ACCOUNT_FROZEN): the source account is frozen."
    if stage == "funds":
        return "DECLINE (INSUFFICIENT_FUNDS): available balance is lower than the amount."
    fact_txt = ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
    by = f" by {', '.join(matched_ids)}" if matched_ids else " by ruleset default (no rule matched)"
    s = f"{decision}{by} ({', '.join(reasons)})"
    if fact_txt:
        s += f"; facts: {fact_txt}"
    return s + "."


def run_rules(night: Night, ev: dict):
    """Step 4. Returns (decision, reasons, matched_rules list, facts dict)."""
    rs = night.ruleset or {"default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}
    ctx = FactContext(ev, night)
    enabled = [r for r in rs["rules"] if r.get("enabled", True)]
    # facts: every non-event fact read by an enabled rule of the live ruleset
    names: list[str] = []
    for r in enabled:
        cond_facts(r["when"], names)
    facts = {n: (None if (v := ctx.get(n)) is MISSING else v) for n in names if is_reported_fact(n)}
    matched = []
    for r in enabled:
        if eval_cond(r["when"], ctx):
            matched.append(r)
            if r.get("stop"):
                break
    decision, reasons = combine(matched, rs["default"])
    return decision, reasons, matched, facts


def process_money(night: Night, ev: dict) -> dict:
    etype = ev["type"]
    acct = night.accounts[ev["account_id"]]
    amount = ev["amount"]

    if etype in MONEY_IN_TYPES:                                   # step 1
        acct.balance += amount
        night.decisions[ev["seq"]] = "APPROVE"
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                "balance_after": acct.available,
                "explanation": _explain("APPROVE", ["NONE"], [], {}, "credit")}

    if acct.frozen:                                               # step 2
        night.decisions[ev["seq"]] = "DECLINE"
        return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                "actions": [], "balance_after": acct.available,
                "explanation": _explain("DECLINE", [], [], {}, "frozen")}
    if acct.available < amount:                                   # step 3
        night.decisions[ev["seq"]] = "DECLINE"
        return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                "actions": [], "balance_after": acct.available,
                "explanation": _explain("DECLINE", [], [], {}, "funds")}

    decision, reasons, matched, facts = run_rules(night, ev)      # step 4
    matched_ids = [r["id"] for r in matched]

    if decision == "HOLD":                                        # step 5
        bucket = night.hour_bucket(ev["ts"])
        used = night.hold_counts.get(bucket, 0)
        if used >= night.hold_capacity:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
        else:
            night.hold_counts[bucket] = used + 1

    actions = []                                                  # step 6
    if decision == "DECLINE" and any(
            r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched):
        actions = [{"type": "FREEZE", "account_id": acct.account_id}]
        acct.frozen = True

    internal_to = None                                            # step 7
    if etype == "TRANSFER" and ev.get("rail") == "INTERNAL":
        internal_to = (ev.get("counterparty") or {}).get("account_id")
    if decision == "APPROVE":
        acct.balance -= amount
        if internal_to in night.accounts:
            night.accounts[internal_to].balance += amount
    elif decision == "HOLD":
        acct.held += amount
        night.holds[ev["seq"]] = Hold(ev["seq"], acct.account_id, amount, internal_to)
    night.decisions[ev["seq"]] = decision

    return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
            "actions": actions, "balance_after": acct.available, "facts": facts,
            "explanation": _explain(decision, reasons, matched_ids, facts, "rules")}


def process_verdict(night: Night, ev: dict) -> dict:
    ref = ev["ref_seq"]
    if ref >= ev["seq"]:
        return ack()
    hold = night.holds.get(ref)
    if hold and hold.open and night.decisions.get(ref) == "HOLD":
        acct = night.accounts[hold.account_id]
        acct.held -= hold.amount
        hold.open = False
        if ev["verdict"] == "LEGIT":
            acct.balance -= hold.amount
            if hold.internal_to in night.accounts:
                night.accounts[hold.internal_to].balance += hold.amount
    if ev["verdict"] == "FRAUD":
        rec = night.by_seq.get(ref)
        if rec is not None and rec.type == "TRANSFER":
            payee = (rec.ev.get("counterparty") or {}).get("account_id")
            if payee is not None:
                night.fraud_payees.add(payee)
    return ack()


def process_event(night: Night, ev: dict) -> dict:
    """Non-ruleset events. Records the event in history after deciding."""
    etype = ev["type"]
    if etype in MONEY_IN_TYPES or etype in MONEY_OUT_TYPES:
        body = process_money(night, ev)
    elif etype == "ANALYST_VERDICT":
        body = process_verdict(night, ev)
    else:
        body = ack()
    night.record(ev)
    return body
