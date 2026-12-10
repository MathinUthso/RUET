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

from .openapi_examples import DECIDE_EXAMPLES  # noqa: E402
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


app = FastAPI(title="United Cozzy Bank", lifespan=lifespan)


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


# The body is read raw (exact 400 codes), so the schema is declared for the docs page only.
@app.post("/decide", openapi_extra={"requestBody": {"required": True, "content": {
    "application/json": {"schema": {"type": "object"}, "examples": DECIDE_EXAMPLES}}}})
async def decide(request: Request):
    raw = await request.body()
    try:
        # utf-8-sig: a leading BOM is ignored (RFC 8259 allows it)
        ev = json.loads(raw.decode("utf-8-sig"), parse_constant=_reject_constant)
        # escaped lone surrogates ("\ud800") parse in Python but are not valid Unicode text
        json.dumps(ev, ensure_ascii=False).encode("utf-8")
    except (ValueError, UnicodeError):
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
