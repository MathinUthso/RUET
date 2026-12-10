"""Ordering, gap timeout, idempotency and concurrency (Problem Statement §6, §8)."""
import asyncio
import random
import time

import pytest

import app.compiler as compiler
from app.main import SESSIONS
from tests.helpers import NightClient, put_rule, uniq

pytestmark = pytest.mark.anyio


async def test_reverse_order_burst_is_processed_in_seq_order(client):
    n = NightClient(client, accounts=(("A-1", "C-1", 1000),))
    await n.start()
    evs = [n.transfer(i, 300) for i in range(1, 6)]          # seqs 2..6
    res = await asyncio.gather(*(n.post(e) for e in reversed(evs)))
    by_seq = {e["seq"]: r for e, r in zip(reversed(evs), res)}
    got = [(by_seq[s][1]["decision"], by_seq[s][1]["balance_after"]) for s in range(2, 7)]
    assert got == [("APPROVE", 700), ("APPROVE", 400), ("APPROVE", 100),
                   ("DECLINE", 100), ("DECLINE", 100)]


async def test_duplicate_in_flight_shares_one_result(client):
    n = NightClient(client, accounts=(("A-1", "C-1", 1000),))
    await n.start()
    e3 = n.transfer(2, 600, seq=3)
    t1 = asyncio.create_task(n.post(e3))
    t2 = asyncio.create_task(n.post(dict(e3, received_at=e3["ts"])))   # copy, other received_at
    await asyncio.sleep(0.05)
    assert not t1.done() and not t2.done()
    r2 = await n.post(n.transfer(1, 10, seq=2))
    a, b = await t1, await t2
    assert a == b and a[1]["balance_after"] == 390 and r2[1]["balance_after"] == 990
    acct = SESSIONS[n.sid].night.accounts["A-1"]
    assert acct.balance == 390                                 # processed exactly once


async def test_pending_duplicate_with_different_payload_is_mismatch(client):
    n = NightClient(client)
    await n.start()
    e3 = n.transfer(2, 600, seq=3)
    t1 = asyncio.create_task(n.post(e3))
    await asyncio.sleep(0.02)
    assert await n.post(dict(e3, amount=601)) == (409, {"error": "PAYLOAD_MISMATCH"})
    await n.post(n.transfer(1, 10, seq=2))
    assert (await t1)[0] == 200


async def test_gap_give_up_then_stale_and_late_dup(client):
    n = NightClient(client, gap_ms=200)
    await n.start()
    lost = n.login(1, False, seq=2)
    t0 = time.monotonic()
    s, b = await n.post(n.login(2, True, seq=3))
    assert s == 200 and b["decision"] == "ACK" and 0.15 < time.monotonic() - t0 < 2.0
    assert await n.post(lost) == (409, {"error": "STALE_SEQ"})
    assert await n.post(lost) == (409, {"error": "STALE_SEQ"})
    # the given-up seq never entered history
    assert 2 not in SESSIONS[n.sid].night.by_seq


async def test_consecutive_holes_given_up_together(client):
    n = NightClient(client, gap_ms=250)
    await n.start()
    t0 = time.monotonic()
    s, _ = await n.post(n.login(5, True, seq=5))               # 2,3,4 never come
    elapsed = time.monotonic() - t0
    assert s == 200 and elapsed < 0.6                          # one deadline, not three
    for q in (2, 3, 4):
        assert (await n.post(n.login(1, True, seq=q)))[1] == {"error": "STALE_SEQ"}


async def test_hole_filled_before_deadline_is_not_given_up(client):
    n = NightClient(client, gap_ms=400)
    await n.start()
    t = asyncio.create_task(n.post(n.login(2, True, seq=3)))
    await asyncio.sleep(0.1)
    r2 = await n.post(n.login(1, True, seq=2))
    r3 = await t
    assert r2[0] == 200 and r3[0] == 200


async def test_below_next_seq_new_payload_is_mismatch_not_stale(client):
    n = NightClient(client)
    await n.start()
    e = n.login(1, True)
    await n.post(e)
    assert await n.post(dict(e, success=False)) == (409, {"error": "PAYLOAD_MISMATCH"})
    assert (await n.post(dict(e, received_at=e["ts"])))[0] == 200


async def test_session_start_duplicate_and_mismatch(client):
    n = NightClient(client)
    start = n.start_ev()
    s1 = await n.post(start)
    assert s1 == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [],
                        "actions": []})
    assert await n.post(start) == s1
    assert await n.post(dict(start, received_at=start["ts"])) == s1
    changed = dict(start, config=dict(start["config"], hold_capacity_per_hour=9))
    assert await n.post(changed) == (409, {"error": "PAYLOAD_MISMATCH"})


async def test_session_end_and_after(client):
    n = NightClient(client)
    await n.start()
    end = n.end(10)
    assert (await n.post(end))[1]["decision"] == "ACK"
    assert (await n.post(end))[1]["decision"] == "ACK"
    s, b = await n.post(n.login(11, True))                     # later seqs are still ordered
    assert s == 200


async def test_sessions_are_isolated(client):
    a = NightClient(client, accounts=(("A-1", "C-1", 100),))
    b = NightClient(client, accounts=(("A-1", "C-1", 100),))
    a.sid = b.sid[:-1] + ("x" if b.sid[-1] != "x" else "y")
    await a.start()
    await b.start()
    assert (await a.post(a.transfer(1, 100)))[1]["balance_after"] == 0
    assert (await b.post(b.transfer(1, 60)))[1]["balance_after"] == 40
    # same seq number in another night is not a duplicate
    assert a.seq == b.seq == 2


async def test_rush_many_sessions_no_overdraft(client):
    nights = [NightClient(client, accounts=(("A-1", "C-1", 1000),)) for _ in range(5)]
    for n in nights:
        await n.start()
    jobs = []
    for n in nights:
        evs = [n.transfer(1 + i // 10, 100) for i in range(30)]
        random.Random(n.sid).shuffle(evs)
        jobs += [n.post(e) for e in evs]
    res = await asyncio.gather(*jobs)
    assert all(s == 200 for s, _ in res), {(s, str(b)[:80]) for s, b in res if s != 200}
    for n in nights:
        acct = SESSIONS[n.sid].night.accounts["A-1"]
        assert acct.balance == 0
    approves = sum(1 for _, b in res if b["decision"] == "APPROVE")
    assert approves == 50


async def test_slow_compile_is_not_given_up_and_next_event_sees_new_rules(client, monkeypatch):
    text = uniq("slow rule")
    calls = []

    async def slow_compile(texts):
        calls.append(list(texts))
        await asyncio.sleep(0.8)
        return {t: ({"when": {"fact": "event.amount", "op": "gte", "value": 1},
                     "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
                     "stop": False}, "fake", "high") for t in texts}

    monkeypatch.setattr(compiler, "compile_texts", slow_compile)
    n = NightClient(client, gap_ms=200)
    await n.start()
    upd = n.rules_update(1, [("R-1", 1, text)])
    nxt = n.transfer(2, 10)
    t_upd = asyncio.create_task(n.post(upd))
    await asyncio.sleep(0.05)
    r_next = await n.post(nxt)
    r_upd = await t_upd
    assert r_upd[0] == 200 and r_upd[1]["decision"] == "ACK"
    assert r_next[1]["decision"] == "DECLINE" and r_next[1]["matched_rules"] == ["R-1"]
    assert len(calls) == 1


async def test_rules_update_compile_starts_on_arrival_before_its_turn(client, monkeypatch):
    text = uniq("prefetch rule")
    started = asyncio.Event()

    async def fake(texts):
        started.set()
        return {t: ({"when": {"all": []}, "then": {"decision": "HOLD",
                     "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}, "fake", "high")
                for t in texts}

    monkeypatch.setattr(compiler, "compile_texts", fake)
    n = NightClient(client, gap_ms=2000)
    await n.start()
    upd = n.rules_update(2, [("R-1", 1, text)], seq=3)
    t = asyncio.create_task(n.post(upd))                       # seq 2 still missing
    await asyncio.wait_for(started.wait(), 1.0)
    assert not t.done()
    await n.post(n.login(1, True, seq=2))
    assert (await t)[0] == 200


async def test_duplicate_after_later_rules_update_replays_original(client):
    text = put_rule(uniq("dup"), {"fact": "event.amount", "op": "gte", "value": 1},
                    decision="DECLINE", reason="MULE_ACTIVITY")
    n = NightClient(client)
    await n.start()
    e = n.transfer(1, 10)
    first = await n.post(e)
    assert first[1]["decision"] == "APPROVE"
    await n.post(n.rules_update(2, [("R-1", 1, text)]))
    assert await n.post(e) == first
    assert (await n.post(n.transfer(3, 10)))[1]["decision"] == "DECLINE"
