"""Shared fixtures. Offline by default: API keys are removed and the cache is a temp file.

Live-LLM tests (tests/test_live_llm.py) run only with RUN_LIVE=1 and load .env themselves.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CACHE_PATH"] = os.path.join(tempfile.mkdtemp(), "cache.json")
os.environ["NW_GEMINI_KEY_SAVED"] = os.environ.pop("GEMINI_API_KEY", "")
os.environ["NW_GROQ_KEY_SAVED"] = os.environ.pop("GROQ_API_KEY", "")
for k in ("DECISION_POLICY", "REASON_POLICY", "COMBINE_POLICY", "STRICT_422"):
    os.environ.pop(k, None)

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture(autouse=True)
def _clean_policy_env(monkeypatch):
    for k in ("DECISION_POLICY", "REASON_POLICY", "COMBINE_POLICY", "STRICT_422", "LLM_MODELS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
