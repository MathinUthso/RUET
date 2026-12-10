"""End-to-end engine tests through the ASGI app (no network, no LLM: rules are pre-cached)."""
import asyncio
import os
import tempfile
import uuid

os.environ["CACHE_PATH"] = os.path.join(tempfile.mkdtemp(), "cache.json")
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("GROQ_API_KEY", None)

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.compile_cache import CACHE  # noqa: E402
from app.evaluator import eval_leaf  # noqa: E402
from app.main import app  # noqa: E402
from app.util import MISSING  # noqa: E402

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Rajshahi", "account_age_days": 100, "last_active_days": 1}
CUST2 = dict(CUST, id="C-2")


def ts(m: int, s: int = 0) -> str:
    from datetime import datetime, timedelta
    base = datetime.fromisoformat("2026-12-10T22:00:00+06:00")
    return (base + timedelta(minutes=m, seconds=s)).isoformat()


def rule(text, when, decision="HOLD", reason="ACCOUNT_TAKEOVER", freeze=False, stop=False):
    CACHE.put(text, {"when": when, "then": {"decision": decision, "reason": reason,
                                            "freeze": freeze}, "stop": stop}, "test", "high")
    return text


class Night:
    def __init__(self, client, rules, balances=(("A-1", "C-1", 100000), ("A-2", "C-2", 5000)),
                 cap=5, default=("APPROVE", "NONE")):
        self.c = client
        self.sid = "T-" + uuid.uuid4().hex[:8]
        self.seq = 0
        self.rules = rules
        self.balances = balances
        self.cap = cap
        self.default = default

    def ruleset(self, rules):
        return {"version": "t", "default": {"decision": self.default[0], "reason": self.default[1]},
                "rules": [{"id": rid, "priority": p, "enabled": True, "text": t} for rid, p, t in rules]}

    def ev(self, type_, minute, seq=None, **kw):
        if seq is None:
            self.seq += 1
            seq = self.seq
        e = {"session_id": self.sid, "seq": seq, "type": type_, "ts": ts(minute),
             "received_at": ts(minute, 5)}
        e.update(kw)
        return e

    async def post(self, e):
        r = await self.c.post("/decide", json=e)
        return r.status_code, r.json()

    async def start(self):
        e = self.ev("SESSION_START", 0, config={
            "night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": self.cap,
            "gap_timeout_ms": 300,
            "accounts": [{"account_id": a, "customer_id": c, "balance": b} for a, c, b in self.balances],
            "rules": self.ruleset(self.rules)})
        return await self.post(e)

    def transfer(self, minute, amount, payee="X-9", rail="NPSB", account="A-1", cust=CUST,
                 first_seen=None, memo=None, seq=None):
        e = self.ev("TRANSFER", minute, seq=seq, customer=cust, account_id=account, amount=amount,
                    rail=rail, device_id="D-1", geo="Dhaka",
                    counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen})
        if memo is not None:
            e["memo"] = memo
        return e


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


AMT_BIG = rule("T big amount hold", {"fact": "event.amount", "op": "gte", "value": 50000})


# ----------------------------------------------------------------------------- tests
@pytest.mark.anyio
async def test_duplicate_after_rules_update_replays_original(client):
    n = Night(client, [("R1", 10, AMT_BIG)])
    assert (await n.start())[0] == 200
    t = n.transfer(5, 60000)
    s1, b1 = await n.post(t)
    assert b1["decision"] == "HOLD" and b1["balance_after"] == 40000
    approve_all = rule("T approve all", {"all": []}, decision="APPROVE", reason="NONE")
    await n.post(n.ev("RULES_UPDATE", 6, rules=n.ruleset([("R2", 1, approve_all)])))
    s2, b2 = await n.post(dict(t, received_at=ts(9)))       # duplicate, different received_at
    assert (s2, b2) == (s1, b1)
    s3, b3 = await n.post(dict(t, amount=1))                   # same seq, different payload
    assert (s3, b3) == (409, {"error": "PAYLOAD_MISMATCH"})


@pytest.mark.anyio
async def test_gap_timeout_and_stale_seq(client):
    n = Night(client, [])
    await n.start()
    lost = n.transfer(2, 100)                                   # seq 2 is "dropped"
    later = n.ev("SIM_SWAP", 3, customer=CUST)                  # seq 3
    s, b = await n.post(later)                                  # waits ~300 ms, then gives up 2
    assert s == 200 and b["decision"] == "ACK"
    assert await n.post(lost) == (409, {"error": "STALE_SEQ"})


@pytest.mark.anyio
async def test_out_of_order_wave(client):
    n = Night(client, [("R1", 1, rule("T failed logins", {"fact": "f.failed_logins_45m", "op": "gte", "value": 2}))])
    await n.start()
    e2 = n.ev("LOGIN", 1, customer=CUST, device_id="D", geo="Dhaka", success=False)
    e3 = n.ev("LOGIN", 2, customer=CUST, device_id="D", geo="Dhaka", success=False)
    t4 = n.transfer(3, 100)
    res = await asyncio.gather(n.post(t4), n.post(e3), n.post(e2))
    assert res[0][1]["decision"] == "HOLD"
    assert res[0][1]["facts"] == {"f.failed_logins_45m": 2}


@pytest.mark.anyio
async def test_rush_no_overdraft(client):
    n = Night(client, [], balances=(("A-1", "C-1", 1000),))
    await n.start()
    evs = [n.transfer(1, 100) for _ in range(30)]
    res = await asyncio.gather(*(n.post(e) for e in reversed(evs)))
    decisions = sorted(b["decision"] for _, b in res)
    assert decisions.count("APPROVE") == 10 and decisions.count("DECLINE") == 20
    assert min(b["balance_after"] for _, b in res) == 0


@pytest.mark.anyio
async def test_hold_capacity_per_hour(client):
    n = Night(client, [("R1", 10, AMT_BIG)], cap=1)
    await n.start()
    _, b1 = await n.post(n.transfer(10, 50000))
    _, b2 = await n.post(n.transfer(20, 50000, payee="X-2"))
    assert b1["decision"] == "HOLD"
    assert b2["decision"] == "APPROVE" and b2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b2["matched_rules"] == ["R1"] and b2["balance_after"] == 0  # 100000-50000 held-50000 debited
    await n.post(n.ev("REMITTANCE_IN", 30, customer=CUST, account_id="A-1", amount=60000,
                      source_country="AE"))
    _, b3 = await n.post(n.transfer(61, 50000, payee="X-3"))     # next hour: capacity again
    assert b3["decision"] == "HOLD"


@pytest.mark.anyio
async def test_freeze_then_money_in(client):
    r = rule("T decline freeze", {"fact": "counterparty.is_new", "op": "eq", "value": True},
             decision="DECLINE", freeze=True, stop=True)
    n = Night(client, [("R1", 10, r)])
    await n.start()
    _, b = await n.post(n.transfer(1, 100))
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["balance_after"] == 100000
    _, b = await n.post(n.transfer(2, 100, first_seen="2025-01-01"))
    assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == [] and "facts" not in b
    _, b = await n.post(n.ev("SALARY_CREDIT", 3, customer=CUST, account_id="A-1", amount=5,
                             source="ACME"))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 100005


@pytest.mark.anyio
async def test_internal_hold_verdicts_and_confirmed_fraud(client):
    cf = rule("T confirmed", {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
              decision="DECLINE", reason="MULE_ACTIVITY")
    n = Night(client, [("R0", 5, cf), ("R1", 10, AMT_BIG)])
    await n.start()
    _, b = await n.post(n.transfer(1, 50000, payee="A-2", rail="INTERNAL"))   # seq 2 HOLD
    assert b["decision"] == "HOLD" and b["facts"]["counterparty.confirmed_fraud"] is False
    await n.post(n.ev("ANALYST_VERDICT", 2, ref_seq=2, verdict="LEGIT"))      # capture + credit
    _, b = await n.post(n.ev("SALARY_CREDIT", 3, customer=CUST2, account_id="A-2", amount=1,
                             source="S"))
    assert b["balance_after"] == 5000 + 50000 + 1
    _, b = await n.post(n.transfer(4, 100, payee="X-5"))                     # seq 5 APPROVE
    await n.post(n.ev("ANALYST_VERDICT", 5, ref_seq=5, verdict="FRAUD"))      # marks X-5
    await n.post(n.ev("ANALYST_VERDICT", 6, ref_seq=5, verdict="FRAUD"))      # repeat: no-op
    _, b = await n.post(n.transfer(7, 100, payee="X-5"))
    assert b["decision"] == "DECLINE" and b["reason_codes"] == ["MULE_ACTIVITY"]
    assert b["balance_after"] == 100000 - 50000 - 100


@pytest.mark.anyio
async def test_validation_errors(client):
    n = Night(client, [])
    await n.start()
    r = await client.post("/decide", content=b"{not json")
    assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
    r = await client.post("/decide", content=b"[1,2]")
    assert r.json() == {"error": "MALFORMED_JSON"}
    e = n.transfer(1, 100, seq=2)
    assert (await n.post(dict(e, amount=True)))[1] == {"error": "INVALID_FIELD"}
    assert (await n.post(dict(e, amount=1.5)))[1] == {"error": "INVALID_FIELD"}
    assert (await n.post(dict(e, amount=0)))[1] == {"error": "INVALID_FIELD"}
    assert (await n.post(dict(e, rail="SWIFT")))[1] == {"error": "INVALID_FIELD"}
    assert (await n.post(dict(e, ts="2026-12-10 22:00:00")))[1] == {"error": "INVALID_FIELD"}
    assert (await n.post({k: v for k, v in e.items() if k != "geo"}))[1] == {"error": "MISSING_FIELD"}
    assert (await n.post(dict(e, memo=None)))[0] == 200                       # memo may be null
    e3 = n.transfer(2, 100, seq=3)
    assert (await n.post(dict(e3, type="WIRE")))[1] == {"error": "UNKNOWN_TYPE"}
    assert (await n.post(dict(e3, session_id="nope")))[1] == {"error": "UNKNOWN_SESSION"}
    assert (await n.post(dict(e3, account_id="A-404")))[1] == {"error": "UNKNOWN_ACCOUNT"}
    assert (await n.post(dict(e3, rail="INTERNAL")))[1] == {"error": "UNKNOWN_ACCOUNT"}
    assert (await n.post(e3))[0] == 200                                       # seq turn not taken


@pytest.mark.anyio
async def test_facts_missing_and_window_edges(client):
    r1 = rule("T neq memo", {"fact": "event.memo", "op": "neq", "value": "x"})
    r2 = rule("T out sum", {"fact": "f.out_sum_30m", "op": "gte", "value": 999999})
    r3 = rule("T unknown", {"fact": "f.failed_logins_40m", "op": "gte", "value": 0})
    n = Night(client, [("A", 1, r1), ("B", 2, r2), ("C", 3, r3)])
    await n.start()
    await n.post(n.transfer(0, 100, memo="ভাই টাকা পাঠাও"))       # at t=22:00 exactly
    _, b = await n.post(n.transfer(30, 200))                             # 30 min later: edge included
    assert b["facts"]["f.out_sum_30m"] == 100
    assert b["decision"] == "APPROVE"            # memo missing -> neq false; unknown fact -> false
    assert "f.failed_logins_40m" not in b["facts"]
    _, b = await n.post(n.transfer(61, 200))
    assert b["facts"]["f.out_sum_30m"] == 0


def test_evaluator_semantics():
    assert eval_leaf(True, "eq", 1) is False
    assert eval_leaf(1, "eq", True) is False
    assert eval_leaf(MISSING, "neq", "x") is False
    assert eval_leaf(MISSING, "not_in", ["x"]) is False
    assert eval_leaf(None, "is_missing", None) is True
    assert eval_leaf("a", "in", []) is False and eval_leaf("a", "not_in", []) is True
    assert eval_leaf(5, "gt", "4") is False
    assert eval_leaf(True, "gte", 0) is False
    # Bangla NFC vs NFD + case-insensitive English
    nfd = "য়"     # য + nukta  (decomposed য়)
    nfc = "য়"           # য় precomposed
    assert eval_leaf(f"bhai {nfd} URGENT", "contains_any", [nfc]) is True
    assert eval_leaf("Bhai Taka PATHAO", "contains_any", ["taka pathao"]) is True
    assert eval_leaf("anything", "contains_any", [""]) is True
    assert eval_leaf("abc", "contains_any", []) is False
    assert eval_leaf("Cash", "eq", "cash") is False
    assert eval_leaf(12, "contains_any", ["1"]) is False
