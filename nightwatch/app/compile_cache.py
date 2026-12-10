"""Compiled-rule cache: exact rule text -> compiled rule, in memory and on disk."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from pathlib import Path

log = logging.getLogger("nightwatch.cache")

SEED = Path(__file__).with_name("seed_cache.json")


def text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ruleset_key(rs: dict) -> str:
    parts = [(r.get("id"), r.get("priority"), r.get("enabled"), r.get("text"))
             for r in rs.get("rules", [])]
    blob = json.dumps({"default": rs.get("default"), "rules": parts}, sort_keys=True,
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class CompileCache:
    def __init__(self, path: str | None = None):
        self.path = Path(path or os.environ.get("CACHE_PATH", "compile_cache.json"))
        self.rules: dict[str, dict] = {}
        self.rulesets: dict[str, dict] = {}
        self._lock = threading.Lock()
        for p in (SEED, self.path):
            if p.exists():
                try:
                    self.rules.update(json.loads(p.read_text(encoding="utf-8")))
                except Exception:
                    log.exception("could not load cache %s", p)
        log.info("compile cache loaded: %d rules", len(self.rules))

    def get(self, text: str) -> dict | None:
        e = self.rules.get(text_key(text))
        return e["rule"] if e else None

    def put(self, text: str, rule: dict, source: str, confidence: str) -> None:
        self.rules[text_key(text)] = {"text": text, "rule": rule, "source": source,
                                      "confidence": confidence}
        self._save()

    def _save(self) -> None:
        with self._lock:
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.rules, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(tmp, self.path)
            except Exception:
                log.exception("could not persist cache")


CACHE = CompileCache()
