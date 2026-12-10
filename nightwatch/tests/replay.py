"""Replay a night file (Night 0 format) against a running service and diff every answer.

usage: python tests/replay.py [--url http://127.0.0.1:8000] [--session-suffix X] file.json ...

Deliveries are sent in file order. Consecutive deliveries of an out-of-order wave ("ooo", same
block) are sent concurrently with a small stagger so the service has to reorder them.
Graded fields: status, error, decision, reason_codes, matched_rules, actions, balance_after, facts.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "error")


def diff(expected: dict, got: dict) -> list[str]:
    out = []
    for k in GRADED:
        if k not in expected:
            continue
        ev, gv = expected.get(k), got.get(k)
        if k == "facts":
            for fk, fv in (ev or {}).items():
                if (gv or {}).get(fk, "<absent>") != fv:
                    out.append(f"facts.{fk}: expected {fv!r} got {(gv or {}).get(fk, '<absent>')!r}")
        elif ev != gv:
            out.append(f"{k}: expected {ev!r} got {gv!r}")
    return out


async def send(client, url, d, suffix):
    ev = dict(d["event"])
    if suffix and isinstance(ev.get("session_id"), str):
        ev["session_id"] = ev["session_id"] + suffix
    t0 = time.monotonic()
    r = await client.post(url + "/decide", content=json.dumps(ev, ensure_ascii=False).encode(),
                          headers={"content-type": "application/json"}, timeout=10)
    dt = time.monotonic() - t0
    try:
        body = r.json()
    except ValueError:
        body = {"_raw": r.text}
    return d, r.status_code, body, dt


async def replay(url: str, path: str, suffix: str) -> int:
    night = json.load(open(path, encoding="utf-8"))
    dels = night["deliveries"]
    fails = 0
    async with httpx.AsyncClient() as client:
        i = 0
        while i < len(dels):
            d = dels[i]
            if d.get("wave") in ("ooo", "rush", "dup") and "block" in d:
                j = i
                while j < len(dels) and dels[j].get("wave") == d["wave"] and dels[j].get("block") == d["block"]:
                    j += 1
                group = dels[i:j]
                waves = night.get("waves") or []
                b = d["block"]
                if isinstance(b, int) and b < len(waves) and waves[b].get("order"):
                    order = waves[b]["order"]
                    group = sorted(group, key=lambda x: order.index(x["event"]["seq"])
                                   if x["event"]["seq"] in order else len(order))

                async def staggered(k, dd):
                    await asyncio.sleep(0.03 * k)
                    return await send(client, url, dd, suffix)
                results = await asyncio.gather(*(staggered(k, dd) for k, dd in enumerate(group)))
                i = j
            else:
                results = [await send(client, url, d, suffix)]
                i += 1
            for dd, status, body, dt in results:
                problems = []
                if status != dd["status"]:
                    problems.append(f"status: expected {dd['status']} got {status}")
                problems += diff(dd["body"], body)
                seq = dd["event"].get("seq")
                tag = f"seq={seq} {dd['event'].get('type')} ({dt*1000:.0f} ms)"
                if problems:
                    fails += 1
                    print(f"  FAIL {tag}")
                    for p in problems:
                        print(f"       {p}")
                else:
                    print(f"  ok   {tag}")
    return fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--session-suffix", default=None,
                    help="append to session ids (default: random, so reruns use fresh nights)")
    ap.add_argument("files", nargs="+")
    a = ap.parse_args()
    suffix = a.session_suffix if a.session_suffix is not None else "-" + uuid.uuid4().hex[:6]
    total = 0
    for f in a.files:
        print(f"== {f}")
        total += asyncio.run(replay(a.url.rstrip("/"), f, suffix))
    print(f"\n{'ALL PASS' if total == 0 else f'{total} FAILED'}")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
