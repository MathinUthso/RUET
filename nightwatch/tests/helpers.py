"""Event builders shared by the tests."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from app.compile_cache import CACHE

BASE = datetime.fromisoformat("2026-12-10T22:00:00+06:00")

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Rajshahi", "account_age_days": 100, "last_active_days": 1}
CUST2 = dict(CUST, id="C-2", home_geo="Dhaka")


def ts(m: float = 0, s: int = 0) -> str:
    return (BASE + timedelta(minutes=m, seconds=s)).isoformat()


def put_rule(text: str, when, decision="HOLD", reason="ACCOUNT_TAKEOVER", freeze=False, stop=False):
    """Pre-compile a rule text into the shared cache (no LLM needed)."""
    CACHE.put(text, {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze},
                     "stop": stop}, "test", "high")
    return text


def uniq(prefix="T") -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def ruleset(rules, default=("APPROVE", "NONE"), version="t"):
    """rules: [(id, priority, text) or (id, priority, text, enabled)]"""
    out = []
    for r in rules:
        rid, pr, text = r[:3]
        en = r[3] if len(r) > 3 else True
        out.append({"id": rid, "priority": pr, "enabled": en, "text": text})
    return {"version": version, "default": {"decision": default[0], "reason": default[1]},
            "rules": out}


class NightClient:
    """Builds and posts events for one night through the ASGI client."""

    def __init__(self, client, rules=(), accounts=(("A-1", "C-1", 100000), ("A-2", "C-2", 5000)),
                 cap=5, gap_ms=300, default=("APPROVE", "NONE")):
        self.c = client
        self.sid = "S-" + uuid.uuid4().hex[:10]
        self.seq = 0
        self.rules = list(rules)
        self.accounts = accounts
        self.cap = cap
        self.gap_ms = gap_ms
        self.default = default

    def next(self) -> int:
        self.seq += 1
        return self.seq

    def ev(self, type_, minute=0.0, seq=None, **kw):
        seq = self.next() if seq is None else seq
        e = {"session_id": self.sid, "seq": seq, "type": type_, "ts": ts(minute),
             "received_at": ts(minute, 3)}
        e.update(kw)
        return e

    def start_ev(self, **cfg_over):
        cfg = {"night_start": ts(0), "night_end": ts(330), "hold_capacity_per_hour": self.cap,
               "gap_timeout_ms": self.gap_ms,
               "accounts": [{"account_id": a, "customer_id": c, "balance": b}
                            for a, c, b in self.accounts],
               "rules": ruleset(self.rules, self.default)}
        cfg.update(cfg_over)
        return self.ev("SESSION_START", 0, config=cfg)

    async def post(self, e):
        r = await self.c.post("/decide", json=e)
        return r.status_code, r.json()

    async def post_raw(self, raw: bytes):
        r = await self.c.post("/decide", content=raw, headers={"content-type": "application/json"})
        return r.status_code, r.json()

    async def start(self, **cfg_over):
        status, body = await self.post(self.start_ev(**cfg_over))
        assert status == 200, body
        return status, body

    # --- event shortcuts -------------------------------------------------------------
    def transfer(self, minute, amount, payee="X-9", rail="NPSB", account="A-1", cust=CUST,
                 first_seen=None, memo=None, device="D-1", geo="Dhaka", seq=None):
        e = self.ev("TRANSFER", minute, seq=seq, customer=cust, account_id=account, amount=amount,
                    rail=rail, device_id=device, geo=geo,
                    counterparty={"account_id": payee, "bank": "B", "name": "N",
                                  "first_seen": first_seen})
        if memo is not None:
            e["memo"] = memo
        return e

    def cashout(self, minute, amount, account="A-1", cust=CUST, agent="AG-1", memo=None, seq=None):
        e = self.ev("MFS_CASHOUT", minute, seq=seq, customer=cust, account_id=account,
                    amount=amount, agent_id=agent, geo="Dhaka")
        if memo is not None:
            e["memo"] = memo
        return e

    def card(self, minute, amount, account="A-1", cust=CUST, card="K-1", seq=None):
        return self.ev("CARD_TXN", minute, seq=seq, customer=cust, account_id=account,
                       amount=amount, card_id=card, entry_mode="ONLINE",
                       merchant={"id": "M-1", "category": "GROCERY", "country": "BD"})

    def bill(self, minute, amount, account="A-1", cust=CUST, seq=None):
        return self.ev("BILL_PAY", minute, seq=seq, customer=cust, account_id=account,
                       amount=amount, biller_category="ELECTRICITY")

    def salary(self, minute, amount, account="A-1", cust=CUST, seq=None):
        return self.ev("SALARY_CREDIT", minute, seq=seq, customer=cust, account_id=account,
                       amount=amount, source="ACME")

    def remit(self, minute, amount, account="A-1", cust=CUST, seq=None):
        return self.ev("REMITTANCE_IN", minute, seq=seq, customer=cust, account_id=account,
                       amount=amount, source_country="AE")

    def login(self, minute, success, cust=CUST, device="D-1", seq=None):
        return self.ev("LOGIN", minute, seq=seq, customer=cust, device_id=device, geo="Dhaka",
                       success=success)

    def sim_swap(self, minute, cust=CUST, seq=None):
        return self.ev("SIM_SWAP", minute, seq=seq, customer=cust)

    def verdict(self, minute, ref, verdict, seq=None):
        return self.ev("ANALYST_VERDICT", minute, seq=seq, ref_seq=ref, verdict=verdict)

    def rules_update(self, minute, rules, default=None, seq=None):
        return self.ev("RULES_UPDATE", minute, seq=seq,
                       rules=ruleset(rules, default or self.default))

    def end(self, minute, seq=None):
        return self.ev("SESSION_END", minute, seq=seq)
