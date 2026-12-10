"""Night Watch HTTP service: GET /health, POST /decide."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # pragma: no cover
    pass

from .session import Session  # noqa: E402
from .state import Night  # noqa: E402
from .validation import Invalid, validate, validate_accounts  # noqa: E402

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("nightwatch")

SESSIONS: dict[str, Session] = {}
EVICT_AFTER_END_S = int(os.environ.get("SESSION_TTL_AFTER_END_S", 6 * 3600))
EVICT_IDLE_S = int(os.environ.get("SESSION_IDLE_TTL_S", 6 * 3600))


async def _evictor():
    while True:
        await asyncio.sleep(60)
        now = time.monotonic()
        for sid, s in list(SESSIONS.items()):
            if (s.ended_at and now - s.ended_at > EVICT_AFTER_END_S) or now - s.last_activity > EVICT_IDLE_S:
                SESSIONS.pop(sid, None)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(_evictor())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan)


def reply(status: int, body: dict) -> Response:
    return Response(content=json.dumps(body, ensure_ascii=False), status_code=status,
                    media_type="application/json")


def _reject_constant(c):
    raise ValueError(f"non-JSON constant {c}")


def payload_hash(ev: dict) -> str:
    stripped = {k: v for k, v in ev.items() if k != "received_at"}
    return hashlib.sha256(json.dumps(stripped, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


@app.get("/health")
async def health():
    return JSONResponse({"status": "ok"})


_CUSTOMER = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 400,
             "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka"}
_DOC_EXAMPLES = {
    "1_session_start": {"summary": "1. SESSION_START (change session_id for a fresh night)", "value": {
        "session_id": "DEMO-1", "seq": 1, "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:01+06:00",
        "config": {"night_start": "2026-12-10T22:00:00+06:00",
                   "night_end": "2026-12-11T03:30:00+06:00",
                   "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                   "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
                   "rules": {"version": "demo", "default": {"decision": "APPROVE", "reason": "NONE"},
                             "rules": [{"id": "R-BIG", "priority": 1, "enabled": True,
                                        "text": "If the amount is more than 20000 Taka, hold it as "
                                                "a social engineering scam and keep checking the "
                                                "rest."}]}}}},
    "2_transfer": {"summary": "2. TRANSFER (amount > 20000 -> HOLD by R-BIG)", "value": {
        "session_id": "DEMO-1", "seq": 2, "type": "TRANSFER",
        "ts": "2026-12-10T22:05:00+06:00", "received_at": "2026-12-10T22:05:01+06:00",
        "customer": _CUSTOMER, "account_id": "A-1", "amount": 25000, "rail": "NPSB",
        "device_id": "D-1", "geo": "Dhaka", "memo": "rent",
        "counterparty": {"account_id": "X-9", "bank": "B", "name": "N",
                         "first_seen": "2026-11-01"}}},
    "3_session_end": {"summary": "3. SESSION_END", "value": {
        "session_id": "DEMO-1", "seq": 3, "type": "SESSION_END",
        "ts": "2026-12-10T22:10:00+06:00", "received_at": "2026-12-10T22:10:01+06:00"}},
}


# The body is read raw (exact 400 codes), so the schema is declared for the docs page only.
@app.post("/decide", openapi_extra={"requestBody": {"required": True, "content": {
    "application/json": {"schema": {"type": "object"}, "examples": _DOC_EXAMPLES}}}})
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError):
        return reply(400, {"error": "MALFORMED_JSON"})
    try:
        validate(ev)
    except Invalid as e:
        return reply(400, {"error": e.code})

    sid = ev["session_id"]
    h = payload_hash(ev)
    sess = SESSIONS.get(sid)

    if sess is None and ev["type"] == "SESSION_START":
        night = Night.from_config(sid, ev["config"])
        sess = Session(night)
        sess.next_seq = ev["seq"]
        SESSIONS[sid] = sess
        status, body = await sess.start_session(ev, h)
        return reply(status, body)
    if sess is None:
        return reply(400, {"error": "UNKNOWN_SESSION"})
    try:
        validate_accounts(ev, sess.night.accounts)
    except Invalid as e:
        return reply(400, {"error": e.code})
    status, body = await sess.submit(ev, h)
    return reply(status, body)
