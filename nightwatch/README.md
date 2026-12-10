# Night Watch: real-time fraud rule engine

This is our submission for BYTE CITY AI Hackathon (RUET CSE Fest 2K27), Mission 01. It is a single FastAPI service:

- `GET /health` returns `{"status":"ok"}`.
- `POST /decide` takes one event and returns the one correct response.

## Architecture
```
POST /decide → validate (400s) → session router → sequencer (order, gap timeout, dedupe)
            → processor (strict seq order per night)
                 SESSION_START / RULES_UPDATE → rule compiler → ACK | 422
                 money-in → credit · money-out → frozen → funds → rules → hold cap → freeze → apply
                 ANALYST_VERDICT → release / capture / confirmed-fraud payee
```
| file | role |
|---|---|
| `app/validation.py` | field presence and types → `MISSING_FIELD`, `INVALID_FIELD`, … |
| `app/session.py` | per-night sequencer: buffering, 1500 ms gap give-up, `STALE_SEQ`, `PAYLOAD_MISMATCH`, duplicate replay |
| `app/pipeline.py` | §10.2 decision pipeline, hold capacity per Dhaka hour, freeze, verdicts |
| `app/features.py` | built-in facts plus every `f.*` feature, driven by specs in `app/keywords.py` |
| `app/evaluator.py` | `all`/`any`/`not` and operators with strict JSON types; a missing fact is false |
| `app/regex_parser.py` | deterministic English → rule parser, authoritative for outcomes and literals |
| `app/llm_compiler.py` | Gemini (primary) and Groq (fallback / tie-breaker), one batched call per ruleset |
| `app/reconcile.py` | puts both results in a standard form, checks literal invariants, compares, takes a majority vote |
| `app/compile_cache.py` | cache keyed by exact rule text, in memory and on disk |

**Rule compilation.** The regex parser and the LLM run in parallel. The outcome (decision, reason, freeze, stop) and every literal (numbers, quoted strings) always come from regex. For the condition:

- When regex parses the whole rule and the LLM agrees, the rule is accepted.
- When they disagree, a second LLM breaks the tie.
- When regex can only parse part of the rule, the LLM result is accepted only if it keeps every leaf regex was sure of and uses exactly the text's numbers and strings.

Results are cached by exact text. Memos are never sent to an LLM.

**Concurrency.** Each night is processed strictly in `seq` order on one asyncio loop, so a rush of requests can never overdraw an account. Different nights run concurrently.

## Run
```
cd nightwatch
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # (Linux: .venv/bin/pip)
cp .env.example .env      # add GEMINI_API_KEY / GROQ_API_KEY
.venv/Scripts/python -m uvicorn app.main:app --port 8765
.venv/Scripts/python tests/replay.py --url http://127.0.0.1:8765 ../problem_set/Night_Watch_Night_0.json
.venv/Scripts/python -m pytest -q -p anyio tests
.venv/Scripts/python tests/llm_check.py      # inspect regex vs LLM agreement
```

## Deploy (Railway)
The `Dockerfile` and `railway.json` are at the repository root. Run exactly **one replica with one worker**, because all state lives in memory. Set `GEMINI_API_KEY` and `GROQ_API_KEY` under Variables.

## Known assumption
When several rules match, the final decision is the strictest one (DECLINE > HOLD > APPROVE). `reason_codes` lists, in evaluation order and without duplicates, the reasons of only those matched rules whose decision is the winning one. `matched_rules` still lists every matched rule.
