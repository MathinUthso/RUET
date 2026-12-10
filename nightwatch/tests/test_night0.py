"""Night 0 (P-03) replayed exactly through the HTTP stack, plus duplicate/mismatch variants."""
import asyncio
import copy
import json
import os
import uuid

import pytest

N0 = json.load(open(os.path.join(os.path.dirname(__file__), "..", "..", "problem_set",
                                 "Night_Watch_Night_0.json"), encoding="utf-8"))
GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "error")


def fresh(sid):
    dels = copy.deepcopy(N0["deliveries"])
    for d in dels:
        d["event"]["session_id"] = sid
    return dels


async def play(client, dels):
    """Send in grader order; the ooo wave [4, 3] is sent concurrently, 4 first."""
    got = {}
    i = 0
    while i < len(dels):
        d = dels[i]
        if d["wave"] == "ooo":
            grp = [x for x in dels if x.get("wave") == "ooo" and x.get("block") == d["block"]]
            order = N0["waves"][d["block"]]["order"]
            grp.sort(key=lambda x: order.index(x["event"]["seq"]))

            async def go(k, x):
                await asyncio.sleep(0.02 * k)
                r = await client.post("/decide", json=x["event"])
                return x, r
            for x, r in await asyncio.gather(*(go(k, x) for k, x in enumerate(grp))):
                got[x["event"]["seq"]] = (x, r)
            i += len(grp)
        else:
            r = await client.post("/decide", json=d["event"])
            got[d["event"]["seq"]] = (d, r)
            i += 1
    return got


def check(d, r):
    assert r.status_code == d["status"], (d["event"]["seq"], r.text)
    body = r.json()
    for k in GRADED:
        if k in d["body"]:
            assert body.get(k) == d["body"][k], (d["event"]["seq"], k, body.get(k), d["body"][k])


@pytest.mark.anyio
async def test_night0_exact(client):
    got = await play(client, fresh("N0-" + uuid.uuid4().hex[:6]))
    assert len(got) == 7
    for d, r in got.values():
        check(d, r)
    # explanation of seq 6 is byte-identical to the published one
    d6, r6 = got[6]
    assert r6.json()["explanation"] == d6["body"]["explanation"]
    # non-money events carry exactly the plain ACK
    d2, r2 = got[2]
    assert r2.json() == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


@pytest.mark.anyio
async def test_night0_every_seq_duplicated_replays_same(client):
    dels = fresh("N0d-" + uuid.uuid4().hex[:6])
    got = await play(client, dels)
    for seq, (d, r) in got.items():
        r2 = await client.post("/decide", json=d["event"])
        assert (r2.status_code, r2.json()) == (r.status_code, r.json()), seq
        # different received_at only: same event
        ev = dict(d["event"], received_at="2026-12-11T03:59:59+06:00")
        r3 = await client.post("/decide", json=ev)
        assert (r3.status_code, r3.json()) == (r.status_code, r.json()), seq


@pytest.mark.anyio
async def test_night0_mutated_payload_conflicts(client):
    dels = fresh("N0m-" + uuid.uuid4().hex[:6])
    await play(client, dels)
    ev = copy.deepcopy(dels[5]["event"])        # seq 6 TRANSFER
    ev["amount"] = 15001
    r = await client.post("/decide", json=ev)
    assert (r.status_code, r.json()) == (409, {"error": "PAYLOAD_MISMATCH"})
    ev = copy.deepcopy(dels[1]["event"])        # seq 2 LOGIN
    ev["success"] = True
    r = await client.post("/decide", json=ev)
    assert (r.status_code, r.json()) == (409, {"error": "PAYLOAD_MISMATCH"})


@pytest.mark.anyio
async def test_night0_in_order_and_reversed_wave_same_answers(client):
    """Delivery order must not change any answer."""
    a = await play(client, fresh("N0a-" + uuid.uuid4().hex[:6]))
    dels = fresh("N0b-" + uuid.uuid4().hex[:6])
    for d in dels:                              # send strictly in seq order instead
        d["wave"] = "seq"
    b = await play(client, dels)
    for seq in a:
        assert a[seq][1].json() == b[seq][1].json()


@pytest.mark.anyio
async def test_night0_sessions_isolated_in_parallel(client):
    """Five copies of Night 0 interleaved concurrently all answer exactly."""
    runs = await asyncio.gather(*(play(client, fresh(f"N0p{i}-" + uuid.uuid4().hex[:6]))
                                  for i in range(5)))
    for got in runs:
        for d, r in got.values():
            check(d, r)
