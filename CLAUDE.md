# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Night Watch: a real-time fraud rule engine. It is a hackathon submission (BYTE CITY AI Hackathon, RUET CSE Fest 2K27, Mission 01). The spec lives in `problem_set/`: `Night_Watch_Problem_Statement.pdf` covers event semantics and the §10 decision pipeline, `Night_Watch_Rule_Language.pdf` covers the English rule language and keyword table, and `Night_Watch_Night_0.json` is a sample night for replay. Code comments cite these sections (e.g. "§10.2", "plan §7"). When you change behaviour, check the PDFs first.

All code is in `nightwatch/`. It is one FastAPI app (`app/main.py`) with two endpoints: `GET /health` and `POST /decide`.

## Commands

Run these from `nightwatch/`. The project is developed on Windows with a `.venv`; on Linux use `.venv/bin/` in place of `.venv/Scripts/`.

```
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
cp .env.example .env                                   # GEMINI_API_KEY / GROQ_API_KEY
.venv/Scripts/python -m uvicorn app.main:app --port 8765
.venv/Scripts/python -m pytest -q -p anyio tests       # all tests
.venv/Scripts/python -m pytest -q -p anyio tests/test_engine.py::test_rush_no_overdraft   # one test
.venv/Scripts/python tests/replay.py --url http://127.0.0.1:8765 ../problem_set/Night_Watch_Night_0.json
.venv/Scripts/python tests/llm_check.py                # compare regex vs LLM compilation (needs keys)
```

`pytest` is not in `requirements.txt`, so install `pytest` and `anyio` separately. Tests are async (`@pytest.mark.anyio`) and drive the app in-process through `httpx.ASGITransport`. They clear the LLM API keys, point `CACHE_PATH` at a temp file, and pre-seed compiled rules with the `rule(text, when, ...)` helper that writes straight into `CACHE`. Because of this, tests never call an LLM. New tests should seed rules the same way.

There is no linter or build step. To deploy, use the root `Dockerfile` and `railway.json`.

## Architecture

Request flow: `main.decide` → `validation.validate` (400 error codes) → per-session `Session` (`session.py`) → `pipeline.process_event`.

- **All state is in process memory.** `main.SESSIONS` maps `session_id` → `Session`, which wraps a `state.Night` (accounts, holds, hold-capacity counters, confirmed-fraud payees, history). The deployment must stay at **1 replica × 1 uvicorn worker**. Never add multiple workers or anything that assumes shared state.
- **Sequencer (`session.py`).** Events within a night are processed strictly in `seq` order. Early arrivals are buffered. A gap timer (`gap_timeout_ms` from config, default 1500 ms) gives up on missing seqs, and those seqs later return `STALE_SEQ`. Responses are stored per seq. A duplicate with the same payload hash (`received_at` excluded) replays the stored response; a different payload returns `PAYLOAD_MISMATCH`. Different nights run concurrently on the same asyncio loop. The serialization is what prevents overdrafts under a rush of requests.
- **Pipeline (`pipeline.py`).** Money-in events credit the account. Money-out events go through these checks in order: frozen → funds → rule evaluation → hold cap (per Dhaka-local hour, `Night.hour_bucket`) → freeze → apply. `ANALYST_VERDICT` releases or captures holds and marks confirmed-fraud payees. When several rules match, `combine()` takes the strictest decision (DECLINE > HOLD > APPROVE), and `reason_codes` holds only the reasons of matched rules with that winning decision (organiser clarification). This is fixed behaviour, not configurable.
- **Rules are evaluated, not interpreted at request time.** Compiled rules are JSON trees (`{"all"|"any"|"not": ...}` or leaves `{"fact", "op", "value"}`). `evaluator.py` applies strict JSON typing, and a missing fact evaluates to false. `features.py` computes built-in facts and `f.*` features from specs in `keywords.py`. `keywords.py` is the single source of truth for event types, reasons, ops, and features, and it also produces the keyword table text given to the LLM.
- **Rule compilation (`compiler.py`).** English rule text is compiled by `regex_parser.py` (deterministic) and by LLMs in `llm_compiler.py` (Gemini first, Groq as fallback/tie-breaker, one batched call per ruleset). `reconcile.py` merges the results:
  - The outcome (decision, reason, freeze, stop) and every literal always come from regex.
  - The LLM result is accepted for the condition only when it agrees with regex, or, when regex parsed only part of the rule, when it keeps regex's confident leaves and literals.
  - Memos are never sent to an LLM.
- **Timing.** A compile has `COMPILE_BUDGET_S` (default 6 s) to stay under the 8 s request limit. `Session.submit` starts compiling a `RULES_UPDATE` as soon as it arrives (`compiler.prefetch`), even before its seq is reached.
- **Caching (`compile_cache.py`).** Results are keyed by exact rule text. The cache loads `app/seed_cache.json` (shipped in the image) and then `CACHE_PATH` (default `compile_cache.json`, gitignored). To make rules work offline or without keys, add them to `seed_cache.json`.

Configuration comes from environment variables, loaded via `python-dotenv` in `main.py`. See `.env.example` for the list: model names, timeouts, `STRICT_422`, `LOG_LEVEL`.
