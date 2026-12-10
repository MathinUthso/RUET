<div align="center">

# 🌙 Night Watch

### Real-time fraud rule engine

[![Live](https://img.shields.io/badge/live-ruet.mathin.dev-2ea44f?style=for-the-badge)](https://ruet.mathin.dev)
[![Health](https://img.shields.io/badge/health-%2Fhealth-blue?style=for-the-badge)](https://ruet.mathin.dev/health)
[![API Docs](https://img.shields.io/badge/API_docs-Swagger-85EA2D?style=for-the-badge&logo=swagger&logoColor=black)](https://ruet.mathin.dev/docs)

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)
![Railway](https://img.shields.io/badge/deploy-Railway-0B0D0E?logo=railway&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-python%3A3.12--slim-2496ED?logo=docker&logoColor=white)
![LLMs](https://img.shields.io/badge/LLMs-Gemini_%7C_Groq-8E75B2)

</div>

Submission for **BYTE CITY AI Hackathon, RUET CSE Fest 2K27, Mission 01 "Night Watch"**.

Night Watch is Byte City Bank's real-time fraud rule engine. It receives one event at a time, out of order and sometimes twice. It keeps exact balances, holds and freezes, compiles rules spoken in plain English into exact rule trees, and returns the one correct decision for every event.

| | |
|---|---|
| **Base URL** | **https://ruet.mathin.dev** |
| Health | https://ruet.mathin.dev/health |
| Interactive API docs (Swagger) | https://ruet.mathin.dev/docs |
| Hosting | Railway, 1 replica × 1 uvicorn worker, Docker (`python:3.12-slim`) |
| Stack | Python 3.12, FastAPI, asyncio, httpx; all state in memory |

---

## 1. API

All bodies are UTF-8 JSON. Enum strings are upper-case and exact.

### `GET /health`

`200 {"status":"ok"}`. It never depends on an LLM or any other outside service.

### `POST /decide`

The request is **one event**. The response is **one JSON object**: a decision, an `ACK`, or an error.

**Request envelope.** Every event has these fields. The other fields depend on `type`.

| field | type | notes |
|---|---|---|
| `session_id` | string | one night |
| `seq` | positive int | order within the night, starting at 1 (`SESSION_START`) |
| `type` | string | one of the 15 event types below |
| `ts` | `YYYY-MM-DDTHH:MM:SS+06:00` | event time (Dhaka) |
| `received_at` | same format, ≥ `ts` | ignored when comparing duplicates |

Event types:
- Night control: `SESSION_START`, `RULES_UPDATE`, `SESSION_END`
- Money out: `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`
- Money in: `SALARY_CREDIT`, `REMITTANCE_IN`
- Account activity: `LOGIN`, `PASSWORD_RESET`, `DEVICE_CHANGE`, `SIM_SWAP`, `BENEFICIARY_ADD`
- Analyst: `ANALYST_VERDICT`

Unknown extra fields are ignored. `memo` is optional and may be Bangla, English or Banglish.

**Response: money events**

| field | meaning |
|---|---|
| `decision` | `APPROVE`, `HOLD` or `DECLINE` |
| `reason_codes` | reasons of the matched rules whose decision won; `["NONE"]` if there is nothing to report |
| `matched_rules` | ids of every matched rule, in evaluation order |
| `actions` | `[{"type":"FREEZE","account_id":...}]` or `[]` |
| `balance_after` | available balance (balance − open holds) after the event |
| `facts` | every non-`event.*` fact read by an enabled rule; a missing value is `null`. Only present when rules were evaluated |
| `explanation` | one human-readable sentence |

**Response: all other events.** `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`

**Errors.** The body is `{"error": CODE}`.

| status | code | when |
|---|---|---|
| 400 | `MALFORMED_JSON` | not JSON, not UTF-8, not an object, `NaN`/`Infinity`, a lone surrogate escape (a leading BOM is allowed) |
| 400 | `MISSING_FIELD` | a required field is absent or `null` (checked before types) |
| 400 | `INVALID_FIELD` | wrong type, bad enum, non-positive `amount`/`seq`, bad timestamp, `received_at < ts` |
| 400 | `UNKNOWN_TYPE` | `type` is not one of the 15 |
| 400 | `UNKNOWN_SESSION` | no `SESSION_START` seen for this `session_id` |
| 400 | `UNKNOWN_ACCOUNT` | `account_id`, or an `INTERNAL` counterparty, is not in the night's accounts |
| 409 | `STALE_SEQ` | the seq was already passed or given up after the gap timeout |
| 409 | `PAYLOAD_MISMATCH` | same `session_id` + `seq` but a different payload (ignoring `received_at`) |
| 422 | `COMPILATION_FAILED` | only with `STRICT_422=1`; by default a rule that fails to compile is degraded instead (see §3) |

A 400 never takes the seq's turn, so a corrected resend is processed normally.

### Example (Night 0, seq 6)

Request:
```json
{"session_id":"S-014","seq":6,"type":"TRANSFER","ts":"2026-12-10T23:20:00+06:00",
 "received_at":"2026-12-10T23:20:03+06:00",
 "customer":{"id":"C-113","segment":"SALARIED","age_band":"26-35","avg_monthly_out":30000,
             "home_geo":"Rajshahi","account_age_days":1460,"last_active_days":1},
 "account_id":"A-113","rail":"NPSB","device_id":"D-ff02","geo":"Dhaka","amount":15000,
 "counterparty":{"account_id":"X-771","bank":"Eastern Bank","name":"Rakib Traders","first_seen":null},
 "memo":"invest bonus"}
```
Response `200`:
```json
{"decision":"HOLD","reason_codes":["ACCOUNT_TAKEOVER"],"matched_rules":["R-ATO-03"],"actions":[],
 "balance_after":65000,
 "facts":{"f.mins_since_sim_swap":15,"counterparty.is_new":true,"f.out_count_10m":0,"f.failed_logins_45m":2},
 "explanation":"HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."}
```

To try it in a browser, open https://ruet.mathin.dev/docs, choose `POST /decide`, then **Try it out**, and run the three examples in order. Use a fresh `session_id` for each run.

---

## 2. Architecture

```mermaid
flowchart LR
    C([Client]) -->|POST /decide| V[Validation]
    V -->|bad input| E400[[400 error code]]
    V --> R[Session router]
    R --> S[Sequencer<br/>seq order, replay,<br/>gap timer]
    S -->|dup / stale| E409[[409 / stored replay]]
    S --> P[Pipeline]
    P --> F[Features &amp; facts]
    F --> EV[Rule evaluator]
    EV --> L[(Ledger<br/>balances, holds,<br/>freezes)]
    L --> D([Decision JSON])

    RU[RULES_UPDATE /<br/>SESSION_START] -.->|compile on arrival| CC{Compile cache}
    CC -->|miss| RX[Regex parser]
    CC -->|miss| LLM[LLMs in parallel chunks<br/>Gemini · Groq]
    RX --> REC[Reconcile]
    LLM --> REC
    REC --> CC
    CC -.->|compiled rules| EV
```

Request path in detail:

```
POST /decide
  │ parse raw body + validate ──────────────► 400 (no state change, no seq turn)
  │ session router (session_id → Session)
  │ sequencer   stored seq → replay or 409 PAYLOAD_MISMATCH
  │             given-up / passed seq → 409 STALE_SEQ
  │             in-flight duplicate → shares the same Future
  │             otherwise buffer, drain in seq order; gap timer gives up holes
  └ processor (strictly one event at a time per night)
      SESSION_START / RULES_UPDATE → rule compiler → install ruleset → ACK
      ANALYST_VERDICT → release (FRAUD) / capture (LEGIT) a held payment; FRAUD marks the payee
      money in  → credit (even into a frozen account) → APPROVE
      money out → frozen? → funds? → rules → hold capacity → freeze → apply money effect
```

| module (`nightwatch/app/`) | role |
|---|---|
| `main.py` | FastAPI app, raw-body parsing, payload hash, session eviction |
| `validation.py` | presence before types → exact 400 codes |
| `session.py` | per-night sequencer: buffering, gap timeout, `STALE_SEQ`, `PAYLOAD_MISMATCH`, duplicate replay |
| `pipeline.py` | decision pipeline, multi-rule combine, hold capacity per Dhaka hour, freeze, verdicts |
| `state.py` | accounts, holds, history, confirmed-fraud payees |
| `keywords.py` | the keyword table as data: event types, reasons, operators, 49 `f.*` feature specs |
| `features.py` | built-in facts (`account.*`, `txn.*`, `counterparty.*`) and the spec-driven feature engine |
| `evaluator.py` | `all`/`any`/`not` trees, strict JSON typing, missing ⇒ false |
| `regex_parser.py` | deterministic English → rule parser |
| `llm_compiler.py` | Gemini and Groq clients, chunked parallel JSON calls, per-provider model fallback, 429 warnings |
| `reconcile.py` | compares regex and LLM results, checks invariants, majority vote |
| `compiler.py` | orchestration: cache → regex ∥ LLMs → reconcile → cache; degrades failed rules |
| `compile_cache.py` | cache keyed by exact rule text (memory + JSON file), seeded from `seed_cache.json` |
| `openapi_examples.py` | runnable examples for the Swagger page only |

**Bank mechanics, briefly.**
- Available balance is balance minus open holds; both `account.balance` and the funds check use it.
- A final HOLD uses up one slot of `hold_capacity_per_hour`, per Dhaka (date, hour) of the event `ts`. When no slot is left, the payment is approved with `HOLD_CAPACITY_EXCEEDED` and the money moves.
- An account is frozen only when the final decision is DECLINE and a matched DECLINE rule says to freeze it. The freeze lasts for the rest of the night.
- An `INTERNAL` approval credits the receiving account immediately. An `INTERNAL` hold credits it only on a LEGIT verdict.

**Several matched rules (organiser clarification).**
- The strictest decision wins: DECLINE > HOLD > APPROVE.
- `reason_codes` contains only the reasons of matched rules whose decision is the winning one, in evaluation order and without duplicates.
- Rules are evaluated by `(priority, id)`, and a matched rule with `stop` ends evaluation.

**Concurrency.** Each night is processed strictly in `seq` order, so a burst of 30 requests on one account cannot overdraw it. Different nights run concurrently on one asyncio loop. All state is in memory, so the service must run as exactly **one replica with one worker**.

---

## 3. Rule compilation: regex + LLM, compared, then cached

Each spoken rule is compiled once and cached by its exact text. A `RULES_UPDATE` starts compiling **as soon as it arrives**, even if earlier seqs are still missing, so the compile time is spent in parallel with waiting.

1. **Regex parser (deterministic, instant).** It always decides the *outcome* (decision, reason, freeze, stop) and every *literal* (numbers and quoted strings, exact including case and spaces). When it understands the whole condition it also produces a full rule.
2. **LLMs (chunked, in parallel).** A ruleset is split into chunks of `LLM_CHUNK` rules (default 3) and every chunk is sent as its own request, all at once. One request for a whole 22-rule ruleset produced a response too long to finish inside `LLM_TIMEOUT_S`, so every rule regex could not parse was lost; with chunks, a slow or failed chunk loses only its own rules. The primary and the checker run in parallel. The prompt holds the rule grammar, the wording conventions, the full keyword table and a worked example. It contains only rule texts: **event data and memos are never sent to an LLM.**
3. **Reconcile.**
   - Results are put in canonical form (groups flattened and sorted).
   - Invariants are checked: the numbers and quoted strings used must be exactly those in the text, and feature windows must be ones the text states.
   - Regex full parse + an agreeing LLM → accepted (high confidence). The slower LLM is then cancelled (*early stop*), which brought a new rule from about 4.3 s down to about 1.2 s.
   - When regex only partly understood the rule, two LLMs must agree and keep every condition and literal regex was sure of. Otherwise the tie-breaker LLM is asked and a majority wins.
   - An undefined window or concept maps to an unknown fact, which never matches. It is never mapped to the "nearest" keyword.
4. **Degrade, don't fail.** If a rule still cannot be compiled, the previous ruleset's rule with the same id is reused; failing that, the rule never matches. The event still gets `ACK`. `STRICT_422=1` switches to a literal 422 instead.

### LLM models used

| role | provider | model (fallbacks in order) | settings |
|---|---|---|---|
| primary | Google Gemini API | `gemini-3.8-flash` → `gemini-3.5-flash` → `gemini-3.7-flash` | temperature 0, JSON output, thinking level `low` |
| checker | Groq API | `openai/gpt-oss-120b` → `qwen/qwen3.8-27b` | temperature 0, JSON mode, low reasoning effort |
| tie-breaker | Google Gemini API | `gemini-3.7-flash` → `gemini-3.5-flash` | as primary |

Each provider moves to its next model on 404, 429 or 5xx (this happened in practice: Gemini returned 503 "high demand" during the build). Every HTTP 429 is logged at WARNING with the provider and model name, so rate limits show up in the Railway logs. The chain is configurable with `LLM_MODELS`. The total compile budget is 5.5 s, inside the 8 s request limit. If no LLM is reachable, regex full parses still work, as do the shipped seed cache and every rule already cached.

**Free-tier keys.** Free quotas are per model (Gemini: 5 requests/minute per flash model; Groq: 8,000 tokens/minute and 1,000 requests/day per model), and each request carries the ~2,850-token prompt. A long fallback chain spreads the load over more models. In a one-shot black-box run with free keys this list raised STRICT from 2677 to 2726 of 2770:

```
LLM_MODELS=gemini:gemini-3.8-flash|gemini-3.7-flash|gemini-3.6-flash|gemini-3.5-flash|gemini-3-flash-preview|gemini-2.5-flash,groq:openai/gpt-oss-120b|qwen/qwen3.8-27b|openai/gpt-oss-20b,gemini:gemini-3.5-flash-lite|gemini-3.1-flash-lite|gemini-2.5-flash-lite|gemini-flash-lite-latest
```

### Memos: Bangla, English, Banglish
Memos are data and are matched literally; there is no translation or transliteration. `contains_any` compares Unicode-NFC-normalised, lower-cased text, so composed and decomposed Bangla letters (য়, ড়, ঢ়) match. `eq`/`in` stay exact. An absent or `null` memo is missing; `""` is present.

---

## 4. Testing

```
cd nightwatch
.venv/Scripts/python -m pytest -q -p anyio tests        # offline, ~7 s (test_night0.py needs ../problem_set/)
RUN_LIVE=1 .venv/Scripts/python -m pytest -q -p anyio tests/test_live_llm.py   # real LLMs
.venv/Scripts/python tests/replay.py --url https://ruet.mathin.dev ../problem_set/Night_Watch_Night_0.json
.venv/Scripts/python tests/nightwatch_blackbox.py https://ruet.mathin.dev --serial    # black-box suite
```

`tests/nightwatch_blackbox.py` is a black-box edge-case suite (65 scenarios, 2770 STRICT checks) that runs against any deployed URL, with fresh session ids on each run. `--only facts` runs a subset, `--list` lists scenarios, `--print-gold` prints the expected compiled rule for every rule text. On Windows set `PYTHONUTF8=1` first. `[core]` scenarios test the engine; `[compiler]` scenarios also depend on the LLMs answering. With correct LLM answers all 2770 STRICT checks pass. It sends many LLM requests, so do not run it against production right before an evaluation on free-tier keys.

| file | what it pins down |
|---|---|
| `test_night0.py` | exact Night 0 replay, every seq duplicated, wave order, parallel nights |
| `test_validation.py` | every event type × every required field (absent / null), wrong types, nested objects, ruleset internals, raw-JSON edge cases |
| `test_sequencer.py` | out-of-order bursts, in-flight duplicates, gap give-up, `STALE_SEQ`, slow compiles, compile on arrival, 5 nights × 30-request rush with no overdraft |
| `test_ledger.py` | funds, combine rule, priority/id order, `stop`, hold capacity buckets, freeze, every verdict case, `INTERNAL` transfers |
| `test_features.py` | hand-computed reference values for all 49 features and 8 built-ins, window edges, midnight dates |
| `test_evaluator.py` | strict typing (`true` ≠ `1`), missing under `neq`/`not_in`/`not`, Bangla NFC/NFD |
| `test_bangla.py` | Bangla / English / Banglish / code-mixed memos: every operator, NFC/NFD nukta letters (য় ড় ঢ়), zero-width joiners, Bangla vs ASCII digits, emoji, whitespace, no transliteration, raw UTF-8 responses, escaped vs raw duplicates, lone surrogates, BOM, Bangla ids and home geo, memos never reaching the LLM |
| `test_regex_parser.py`, `test_reconcile.py`, `test_compiler.py` | exact parses, safe partial parses, early stop, chunked parallel LLM calls, in-flight dedupe across nights, memos never reach an LLM, degrade vs `STRICT_422` |
| `test_live_llm.py` | hard rules through the real providers (`RUN_LIVE=1` only) |

The tests drive the app in-process through `httpx.ASGITransport`, with API keys removed and rules pre-seeded in the cache, so they never call an LLM.

---

## 5. How an AI assistant was used for rapid development

The service was built inside the 4-hour window with **Claude Code** (Anthropic's coding agent, model **Claude Opus 5.5**) running in VS Code as a pair programmer. The team made every design decision and reviewed the results; the assistant did most of the typing and checking.

- **Reading the spec.** The assistant read both PDFs and Night 0, explained the rule language, and wrote a build plan. The plan included a checklist of 48 pitfalls (bool vs int, inclusive windows, "latest" with no fallback, capacity per Dhaka hour, freeze only on a final DECLINE…). Each pitfall later became a test.
- **Architecture discussion.** The team chose regex + LLM with comparison and caching, free Gemini and Groq models, Railway, and literal handling of Bangla memos. The assistant turned these choices into the module layout above.
- **Implementation.** It wrote the modules step by step, starting with the Night 0 replay passing exactly and then adding the compiler.
- **Test-first checking.** It wrote about 900 tests, including feature values computed by hand on a fixed timeline. The tests caught real bugs:
  - quoted rule literals losing their exact spacing;
  - `reason_codes` taken from every matched rule instead of only the winning ones (fixed after the organisers' clarification);
  - a compile waiting on an overloaded LLM when the answer was already settled.
- **Live LLM evaluation.** Scripts compared regex and LLM output on tricky phrasings. This found retired or overloaded models and led to the per-provider fallback lists.
- **Deployment and hygiene.**
  - It drove the Railway CLI: project, variables, deploy, domain.
  - It replayed Night 0 against the live URL after every deploy.
  - Twice it stopped API keys from being committed: they had been pasted into the tracked `.env.example` and were moved to the git-ignored `.env`. It scanned the git history for keys before the first push.
- **Refactoring.** It removed dead code, merged duplicate logic, and ran a lint pass, with the full test suite green after each step.

The runtime LLM use (rule compilation) is separate from this: the deployed service calls only Gemini and Groq, as described in §3.

---

## 6. Run locally and deploy

```
cd nightwatch
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # Linux: .venv/bin/pip
.venv/Scripts/pip install pytest anyio                                   # for the tests
cp .env.example .env            # fill in GEMINI_API_KEY and GROQ_API_KEY (never commit .env)
.venv/Scripts/python -m uvicorn app.main:app --port 8765
```

**Deploy.** The repo root has a `Dockerfile` and `railway.json`. Deploy with `railway up`, and set `GEMINI_API_KEY` and `GROQ_API_KEY` under the service's Variables. Run exactly one replica and one worker. A restart loses every live night, so never redeploy during an evaluation.

| variable | default | purpose |
|---|---|---|
| `GEMINI_API_KEY`, `GROQ_API_KEY` | — | LLM access (either is optional; the regex parser and cache still work without them) |
| `LLM_MODELS` | see §3 | provider/model chain |
| `GEMINI_THINKING_LEVEL` | `low` | Gemini thinking level |
| `COMPILE_BUDGET_S` / `LLM_TIMEOUT_S` | `5.5` / `4.5` | compile time limits |
| `LLM_CHUNK` | `3` | rules per LLM request (chunks run in parallel) |
| `STRICT_422` | `0` | `1` = answer 422 when a rule cannot be compiled |
| `CACHE_PATH` | `compile_cache.json` | on-disk compile cache |
| `LOG_LEVEL` | `INFO` | logging |

```
.
├── Dockerfile, railway.json      deployment
├── README.md
└── nightwatch/
    ├── app/                      the service (modules in §2)
    ├── tests/                    pytest suite, Night 0 replay, LLM comparison script
    ├── requirements.txt
    └── .env.example
```
