"""Rule compiler orchestrator: cache -> regex || LLMs -> reconcile -> cache.

Never raises for an unparsable rule: such a rule is returned with failed=True and the session
degrades it (reuse the previous same-id rule, else never-match) and still answers ACK, because a
422 is never the expected answer. STRICT_422=1 restores literal 422 behaviour.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time

import httpx

from . import llm_compiler, regex_parser
from .compile_cache import CACHE, ruleset_key, text_key
from .reconcile import reconcile

log = logging.getLogger("nightwatch.compiler")

NEVER = {"any": []}
NO_OUTCOME = {"decision": "APPROVE", "reason": "NONE", "freeze": False}


def placeholder_rule(r: dict, failed: bool) -> dict:
    """A rule with no compiled condition: it never matches. finalize() may replace it."""
    return {"id": r.get("id"), "priority": r.get("priority", 0),
            "enabled": bool(r.get("enabled", True)), "failed": failed,
            "when": NEVER, "then": dict(NO_OUTCOME), "stop": False}


def budget() -> float:
    return float(os.environ.get("COMPILE_BUDGET_S", "5.5"))


def llm_timeout() -> float:
    return float(os.environ.get("LLM_TIMEOUT_S", "4.5"))


def strict_422() -> bool:
    return os.environ.get("STRICT_422", "0") == "1"


_client: httpx.AsyncClient | None = None
_inflight_rs: dict[str, asyncio.Task] = {}
_inflight_text: dict[str, asyncio.Future] = {}


def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient()
    return _client


def _sort_key(r: dict):
    return (r.get("priority", 0), r.get("id", ""))


def prefetch(rs: dict) -> asyncio.Task:
    """Start (or join) compilation of a ruleset. Concurrent callers share one task."""
    key = ruleset_key(rs)
    t = _inflight_rs.get(key)
    if t is None:
        t = asyncio.get_running_loop().create_task(_compile_ruleset(rs))
        _inflight_rs[key] = t
        t.add_done_callback(lambda _t, k=key: _inflight_rs.pop(k, None))
    return t


async def _compile_ruleset(rs: dict) -> dict:
    rules = sorted(rs.get("rules", []), key=_sort_key)
    texts = sorted({r["text"] for r in rules if r.get("enabled", True) and isinstance(r.get("text"), str)})
    mine, waits = [], []
    loop = asyncio.get_running_loop()
    for t in texts:
        if CACHE.get(t) is not None:
            continue
        k = text_key(t)
        if k in _inflight_text:                    # another night is compiling this text
            waits.append(_inflight_text[k])
        else:
            _inflight_text[k] = loop.create_future()
            mine.append(t)
    if mine:
        try:
            compiled = await compile_texts(mine)
        except Exception:
            log.exception("compile_texts crashed")
            compiled = {}
        for t in mine:
            if t in compiled:
                rule, src, conf = compiled[t]
                CACHE.put(t, rule, src, conf)
            fut = _inflight_text.pop(text_key(t), None)
            if fut is not None and not fut.done():
                fut.set_result(None)
    for w in waits:
        try:
            await asyncio.wait_for(asyncio.shield(w), budget())
        except asyncio.TimeoutError:
            pass

    out_rules = []
    for r in rules:
        enabled = bool(r.get("enabled", True))
        c = CACHE.get(r["text"]) if enabled and isinstance(r.get("text"), str) else None
        if c is None:
            out_rules.append(placeholder_rule(r, failed=enabled))
        else:
            out_rules.append({"id": r["id"], "priority": r.get("priority", 0), "enabled": True,
                              "failed": False, "when": c["when"], "then": c["then"],
                              "stop": c["stop"]})
    return {"version": rs.get("version"), "default": rs.get("default"), "rules": out_rules}


def finalize(compiled: dict, previous: dict | None) -> tuple[dict, list[str]]:
    """Degrade failed rules: reuse the previous ruleset's same-id rule, else never-match."""
    prev = {r["id"]: r for r in (previous or {}).get("rules", []) if not r.get("failed")}
    degraded = []
    rules = []
    for r in compiled["rules"]:
        if r.get("failed"):
            degraded.append(r["id"])
            p = prev.get(r["id"])
            if p is not None:
                r = dict(r, when=p["when"], then=p["then"], stop=p["stop"], failed=False,
                         reused=True)
        rules.append(r)
    return dict(compiled, rules=rules), degraded


def llm_chunk() -> int:
    try:
        return max(1, int(os.environ.get("LLM_CHUNK", "3")))
    except ValueError:
        return 3


async def _call(provider, items, timeout) -> dict:
    """Compile items with one provider, LLM_CHUNK rules per request, all chunks in parallel.

    One request for a whole large ruleset produces a response too long to finish within the
    timeout. Each chunk has its own timeout and error handling, so a failed chunk loses only
    its own rules."""
    t0 = time.monotonic()
    n = llm_chunk()
    chunks = [items[i:i + n] for i in range(0, len(items), n)]

    async def one(chunk) -> dict:
        try:
            return await asyncio.wait_for(provider.compile(client(), chunk, timeout), timeout)
        except Exception as e:
            log.warning("%s failed on %d rules after %.2fs: %r", provider.name, len(chunk),
                        time.monotonic() - t0, e)
            return {}

    out: dict = {}
    for part in await asyncio.gather(*(one(c) for c in chunks)):
        out.update(part)
    log.info("%s compiled %d/%d rules in %.2fs (%d chunks)", provider.name, len(out), len(items),
             time.monotonic() - t0, len(chunks))
    return out


async def compile_texts(texts: list[str]) -> dict[str, tuple]:
    """Compile rule texts. Returns {text: (rule, source, confidence)}; failed texts are absent."""
    start = time.monotonic()
    rx = {t: regex_parser.parse(t) for t in texts}
    items = [(f"r{i}", t) for i, t in enumerate(texts)]
    provs = llm_compiler.providers()
    cands: dict[str, list] = {t: [] for t in texts}
    results: dict[str, tuple] = {}

    def remaining() -> float:
        return budget() - (time.monotonic() - start)

    def all_settled() -> bool:
        """Every text already has a high-confidence verdict from what we have so far."""
        for t in texts:
            v = reconcile(rx[t], cands[t], final=False)
            if v.rule is None or v.need_more or v.confidence != "high":
                return False
        return True

    # round 1: primary + checker in parallel; stop early once every text is settled with high
    # confidence (e.g. regex full parse + one agreeing LLM), so a slow/overloaded provider
    # does not eat the 8 s budget.
    first = provs[:2]
    if first:
        tasks = {asyncio.ensure_future(_call(p, items, min(llm_timeout(), remaining()))): p
                 for p in first}
        waiting = set(tasks)
        while waiting:
            done, waiting = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                out = task.result()
                for k, t in items:
                    cands[t].append((tasks[task].name, out.get(k)))
            if waiting and all_settled():
                for task in waiting:
                    task.cancel()
                log.info("early stop: settled without %s",
                         ", ".join(tasks[t].name for t in waiting))
                break
    more = provs[2:]
    pending = []
    for t in texts:
        v = reconcile(rx[t], cands[t], final=not more)
        if v.rule is not None and not v.need_more:
            results[t] = (v.rule, v.source, v.confidence)
            log.info("compiled via %s [%s] %s", v.source, v.confidence, v.note)
        else:
            pending.append(t)

    # round 2: tie-breakers, one at a time, while time remains
    for p in more:
        if not pending or remaining() < 1.0:
            break
        sub = [(k, t) for k, t in items if t in pending]
        out = await _call(p, sub, min(llm_timeout(), remaining()))
        for k, t in sub:
            cands[t].append((p.name, out.get(k)))
        pending = [t for t in pending if t not in results]

    for t in pending:
        v = reconcile(rx[t], cands[t], final=True)
        if v.rule is not None:
            results[t] = (v.rule, v.source, v.confidence)
            log.info("compiled (final) via %s [%s] %s", v.source, v.confidence, v.note)
        else:
            log.error("FAILED to compile rule: %r (%s)", t[:160], v.note)
    return results
