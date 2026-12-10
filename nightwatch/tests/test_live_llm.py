"""Gold corpus through the real LLM providers. Skipped unless RUN_LIVE=1 (needs keys in .env).

    RUN_LIVE=1 .venv/Scripts/python -m pytest -q -p anyio tests/test_live_llm.py
"""
import os

import pytest

from app import compiler
from app.reconcile import ckey

pytestmark = [pytest.mark.anyio,
              pytest.mark.skipif(os.environ.get("RUN_LIVE") != "1", reason="set RUN_LIVE=1")]


def L(f, op, v):
    return {"fact": f, "op": op, "value": v}


GOLD = {
    "If the customer is aged 60 or more and the memo contains any of these, ignoring case: "
    "\"urgent\", \"জরুরি\", \"taka pathao\", then hold it as a social engineering scam and keep "
    "checking the rest.":
        {"all": [L("event.customer.age_band", "eq", "60+"),
                 L("event.memo", "contains_any", ["urgent", "জরুরি", "taka pathao"])]},
    "If it is not the case that the payee is new, approve it with no fraud reason and keep "
    "checking the rest.":
        {"not": L("counterparty.is_new", "eq", True)},
    "If the amount is the string \"7000\", decline it as card testing and keep checking the rest.":
        L("event.amount", "eq", "7000"),
    "If the rail is one of \"RTGS\", \"BEFTN\", hold it as mule activity and keep checking the "
    "rest.":
        L("event.rail", "in", ["RTGS", "BEFTN"]),
    "If the amount is something other than 500, hold it as dormant reactivation and keep "
    "checking the rest.":
        L("event.amount", "neq", 500),
    "If the customer segment is elderly, hold it as a social engineering scam and keep checking "
    "the rest.":
        L("event.customer.segment", "eq", "ELDERLY"),
}


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    from dotenv import dotenv_values
    env = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
    for k in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        v = env.get(k) or os.environ.get(f"NW_{k.split('_')[0]}_KEY_SAVED")
        if v:
            monkeypatch.setenv(k, v)
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GROQ_API_KEY")):
        pytest.skip("no API keys")


async def test_live_gold_corpus():
    out = await compiler.compile_texts(list(GOLD))
    wrong = {t[:60]: (out.get(t) or (None,))[0] for t, want in GOLD.items()
             if t not in out or ckey(out[t][0]["when"]) != ckey(want)}
    assert not wrong, wrong
