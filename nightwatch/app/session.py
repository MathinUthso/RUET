"""Per-night sequencer: ordering, gap timeout, idempotency, and dispatch (plan §3)."""
from __future__ import annotations

import asyncio
import logging
import time

from . import compiler
from .pipeline import ack, process_event
from .state import Night

log = logging.getLogger("nightwatch.session")


def err(status: int, code: str) -> tuple[int, dict]:
    return status, {"error": code}


class Session:
    def __init__(self, night: Night):
        self.night = night
        self.next_seq = 1
        self.pending: dict[int, tuple] = {}        # seq -> (ev, hash, future, arrived)
        self.responses: dict[int, tuple] = {}      # seq -> (status, body, hash)
        self.given_up: set[int] = set()
        self.draining = False
        self.timer: asyncio.TimerHandle | None = None
        self.head_since = time.monotonic()
        self.ended_at: float | None = None
        self.last_activity = time.monotonic()
        self.compile_tasks: dict[int, asyncio.Task] = {}

    # ---------------------------------------------------------------- intake
    async def submit(self, ev: dict, h: str) -> tuple[int, dict]:
        self.last_activity = time.monotonic()
        s = ev["seq"]
        if s in self.responses:
            status, body, h0 = self.responses[s]
            return (status, body) if h0 == h else err(409, "PAYLOAD_MISMATCH")
        if s in self.pending:
            _, h0, fut, _ = self.pending[s]
            if h0 != h:
                return err(409, "PAYLOAD_MISMATCH")
            return await asyncio.shield(fut)
        if s in self.given_up or s < self.next_seq:
            return err(409, "STALE_SEQ")
        fut = asyncio.get_running_loop().create_future()
        self.pending[s] = (ev, h, fut, time.monotonic())
        if ev["type"] == "RULES_UPDATE":
            # start compiling right away so the 8 s budget is not spent waiting in the queue
            self.compile_tasks[s] = compiler.prefetch(ev["rules"])
        await self._drain()
        return await asyncio.shield(fut)

    # ---------------------------------------------------------------- ordering
    async def _drain(self) -> None:
        if self.draining:
            return
        self.draining = True
        try:
            while self.next_seq in self.pending:
                s = self.next_seq
                ev, h, fut, _ = self.pending[s]
                try:
                    status, body = await self._process(ev)
                except Exception:  # never let one event wedge the night
                    log.exception("processing failed seq=%s", s)
                    status, body = 500, {"error": "INTERNAL"}
                self.responses[s] = (status, body, h)
                del self.pending[s]
                self.next_seq = s + 1
                self.head_since = time.monotonic()
                if not fut.done():
                    fut.set_result((status, body))
        finally:
            self.draining = False
        self._arm()

    def _arm(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if not self.pending or self.next_seq in self.pending:
            return
        earliest = min(p[3] for p in self.pending.values())
        deadline = max(self.head_since, earliest) + self.night.gap_timeout_ms / 1000.0
        delay = max(0.0, deadline - time.monotonic())
        self.timer = asyncio.get_running_loop().call_later(delay, self._on_gap)

    def _on_gap(self) -> None:
        self.timer = None
        if self.draining:
            return  # drain loop re-arms when it finishes
        if not self.pending or self.next_seq in self.pending:
            self._arm()
            return
        lowest = min(self.pending)
        for s in range(self.next_seq, lowest):
            self.given_up.add(s)
        log.info("session %s gave up seqs %s..%s", self.night.session_id, self.next_seq, lowest - 1)
        self.next_seq = lowest
        self.head_since = time.monotonic()
        asyncio.get_running_loop().create_task(self._drain())

    # ---------------------------------------------------------------- dispatch
    async def _process(self, ev: dict) -> tuple[int, dict]:
        t = ev["type"]
        night = self.night
        if t == "RULES_UPDATE":
            task = self.compile_tasks.pop(ev["seq"], None) or compiler.prefetch(ev["rules"])
            status, body = await self._install(task, ev["rules"], night.ruleset)
            night.record(ev)
            return status, body
        if t == "SESSION_START":
            return await self.start(ev)
        if t == "SESSION_END":
            self.ended_at = time.monotonic()
            night.record(ev)
            return 200, ack()
        return 200, process_event(night, ev)

    async def _install(self, task, rs: dict, previous: dict | None) -> tuple[int, dict]:
        """Install a compiled ruleset. Degrades failed rules; 422 only when STRICT_422=1."""
        night = self.night
        try:
            compiled = await task
        except Exception:
            log.exception("ruleset compile crashed")
            compiled = {"version": rs.get("version"), "default": rs.get("default"),
                        "rules": [{"id": r.get("id"), "priority": r.get("priority", 0),
                                   "enabled": bool(r.get("enabled", True)), "failed": True,
                                   "when": compiler.NEVER, "then": {"decision": "APPROVE",
                                   "reason": "NONE", "freeze": False}, "stop": False}
                                  for r in rs.get("rules", [])]}
        final, degraded = compiler.finalize(compiled, previous)
        if degraded:
            log.error("session %s ruleset %s degraded rules %s", night.session_id,
                      rs.get("version"), degraded)
            if compiler.strict_422():
                if previous is None:   # failed SESSION_START: default only
                    night.ruleset = {"version": rs.get("version"), "default": rs.get("default"),
                                     "rules": []}
                return err(422, "COMPILATION_FAILED")
        night.ruleset = final
        return 200, ack()

    async def start(self, ev: dict) -> tuple[int, dict]:
        rs = ev["config"]["rules"]
        status, body = await self._install(compiler.prefetch(rs), rs, None)
        self.night.record(ev)
        return status, body

    async def start_session(self, ev: dict, h: str) -> tuple[int, dict]:
        """Process seq 1 (SESSION_START) immediately and store its answer."""
        fut = asyncio.get_running_loop().create_future()
        self.pending[ev["seq"]] = (ev, h, fut, time.monotonic())
        await self._drain()
        return await asyncio.shield(fut)
