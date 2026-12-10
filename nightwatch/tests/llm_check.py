"""Compile sample rule texts through regex + every configured LLM and show how they reconcile.

usage: python tests/llm_check.py          (reads keys from .env; does not touch the cache)
"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
from app import llm_compiler, regex_parser  # noqa: E402
from app.compiler import client  # noqa: E402
from app.reconcile import reconcile, ckey  # noqa: E402

NIGHT0 = json.load(open(os.path.join(os.path.dirname(__file__), "..", "..", "problem_set",
                                     "Night_Watch_Night_0.json"), encoding="utf-8"))
TEXTS = [r["text"] for r in NIGHT0["deliveries"][4]["event"]["rules"]["rules"]] + [
    "If the amount is more than 20000 Taka and the customer is aged 60 or more, decline it as a social engineering scam, and don't check any further rules.",
    "Hold it for the analysts as mule activity and keep checking the rest when the number of different accounts that sent transfers to this payee in the 15 minutes before this one, counting this one, is 3 or more.",
    "If it is not the case that the customer's SIM was swapped 60 minutes ago or less, approve it with no fraud reason, and keep checking the rest.",
    "If the amount is the number 1, approve it with no fraud reason and keep checking the rest.",
    "If the customer has failed to log in 2 or more times in the 40 minutes before this event, hold it for the analysts as an account takeover, and keep checking the rest.",
    "Decline it as a social engineering scam when the memo contains any of these, ignoring case: \"lottery\", \"পুরস্কার\", \"prize\", and keep checking the rest.",
]


async def main():
    provs = llm_compiler.providers()
    print("providers:", [p.name for p in provs] or "NONE (set GEMINI_API_KEY / GROQ_API_KEY)")
    items = [(f"r{i}", t) for i, t in enumerate(TEXTS)]
    outs = {}
    for p in provs:
        t0 = time.monotonic()
        try:
            outs[p.name] = await p.compile(client(), items, 20)
            print(f"{p.name}: {time.monotonic() - t0:.2f}s")
        except Exception as e:
            print(f"{p.name} ERROR: {e}")
            outs[p.name] = {}
    for k, t in items:
        rx = regex_parser.parse(t)
        cands = [(name, o.get(k)) for name, o in outs.items()]
        v = reconcile(rx, cands, final=True)
        print("\n" + t[:110])
        print(f"  regex {'FULL' if rx.full else 'partial'}: {json.dumps(rx.when, ensure_ascii=False) if rx.when else '-'}")
        for name, r in cands:
            same = r and rx.when and ckey(r.get('when')) == ckey(rx.when)
            print(f"  {name}{' (=regex)' if same else ''}: {json.dumps(r, ensure_ascii=False)}")
        print(f"  => {v.source} [{v.confidence}] {json.dumps(v.rule, ensure_ascii=False) if v.rule else 'FAIL ' + v.note}")


if __name__ == "__main__":
    asyncio.run(main())
