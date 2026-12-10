"""LLM path of the rule compiler: Gemini (primary) and Groq (fallback / tie-breaker).

Only rule texts are ever sent to a model. Event data and memos never are.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os

import httpx

from .keywords import KEYWORD_TABLE_TEXT

log = logging.getLogger("nightwatch.llm")

SYSTEM_PROMPT = r"""You compile bank fraud rules spoken in English into an exact JSON rule language.

OUTPUT: a JSON object {"rules":[{"key":<key>,"when":<condition>,"then":{"decision":D,"reason":R,"freeze":bool},"stop":bool}, ...]} with one entry per input rule, same keys.

GRAMMAR
condition := {"fact": keyword, "op": operator, "value": value} | {"all":[condition,...]} | {"any":[condition,...]} | {"not": condition}
operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing
D: APPROVE | HOLD | DECLINE.  R: ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE.

HOW THE DESK SPEAKS (always true)
- Every fact is named by its meaning; map each phrase to EXACTLY ONE keyword from the table below. If the phrase describes something the table does not define (e.g. a window the table does not list, like failed logins in the 40 minutes before, or a risk score), invent a keyword that is clearly not in the table (e.g. "f.failed_logins_40m" or "unknown.risk_score"); NEVER substitute the nearest real keyword.
- Distinguish look-alike features by window, by key (same account vs same customer vs same card vs same device vs same payee), by event kinds, and by whether the current event also counts ("including this one").
- Numbers are digits exactly as written. Copy quoted strings EXACTLY (case, spaces, Bangla script) without the quotes.
- "X or more"/"at least X" = gte; "X or less"/"no more than X" = lte; "more than X" = gt; "less than X" = lt.
- "is not equal to"/"is something other than" = neq; "it is not the case that ..." = not over the whole group it covers; "is missing or null" = is_missing (value null).
- "is one of" = in; "is none of" = not_in (value = list of all elements in order); "contains any of these, ignoring case: ..." = contains_any.
- Published enum values said in plain words map to eq on the exact enum value: "sent by RTGS" -> event.rail eq "RTGS"; "elderly customers" -> event.customer.segment eq "ELDERLY"; "aged 60 or more" -> event.customer.age_band eq "60+" (eq, NOT gte).
- Booleans are true/false. When a value's type is named ("the number 1", "the string \"7000\""), use exactly that JSON type even if it differs from the fact's type.
- A transfer "to a payee they have never paid before" is {"fact":"counterparty.is_new","op":"eq","value":true} (do not add an event.type check unless the text explicitly compares the event type).
- Grouping is explicit: "both ... and", "either ... or", "all of these", "any one of these", "three things: ..." -> all/any. Top-level conditions joined by "and" form one "all".
- Outcome words: approve / hold (for the analysts) / decline; reasons "as an account takeover", "as mule activity", "as a social engineering scam", "as card testing", "as a dormant reactivation", "with no fraud reason" (= NONE). "freeze the account" -> freeze true (only on DECLINE), otherwise false. "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- Enforce the text literally. Never add conditions of your own. Never drop a condition.

KEYWORD TABLE
""" + KEYWORD_TABLE_TEXT + r"""

EXAMPLE
Input: [{"key":"r0","text":"If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."},{"key":"r1","text":"If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."}]
Output: {"rules":[{"key":"r0","when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},"stop":true},{"key":"r1","when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"then":{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false},"stop":false}]}

Return ONLY the JSON object."""


class LLMError(Exception):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


def _user_prompt(items: list[tuple[str, str]]) -> str:
    return json.dumps([{"key": k, "text": t} for k, t in items], ensure_ascii=False)


def _parse(raw: str, keys: list[str]) -> dict[str, dict]:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[raw.find("{"):]
    data = json.loads(raw)
    rules = data.get("rules") if isinstance(data, dict) else data
    out = {}
    for r in rules or []:
        if isinstance(r, dict) and r.get("key") in keys:
            out[r["key"]] = {"when": r.get("when"), "then": r.get("then"), "stop": r.get("stop")}
    return out


class Provider:
    def __init__(self, vendor: str, models: str):
        self.vendor = vendor
        self.models = [m.strip() for m in models.split("|") if m.strip()]
        self.model = self.models[0]
        self.name = f"{vendor}:{self.model}"

    def available(self) -> bool:
        return bool(os.environ.get("GEMINI_API_KEY" if self.vendor == "gemini" else "GROQ_API_KEY"))

    async def compile(self, client: httpx.AsyncClient, items, timeout: float) -> dict[str, dict]:
        if self.vendor == "gemini":
            return await self._gemini(client, items, timeout)
        return await self._groq(client, items, timeout)

    async def _gemini(self, client, items, timeout):
        last = None
        deadline = asyncio.get_running_loop().time() + timeout
        for model in self.models:          # fall through on overload / quota / unknown model
            left = deadline - asyncio.get_running_loop().time()
            if left < 0.5:
                break
            try:
                return await self._gemini_one(client, items, left, model)
            except LLMError as e:
                last = e
                if e.status == 429:
                    log.warning("%s rate limited (HTTP 429) on model %s", self.name, model)
                if e.status not in (404, 429, 500, 503):
                    raise
        raise last or LLMError("gemini: no time left")

    async def _gemini_one(self, client, items, timeout, model):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        gen = {"temperature": 0, "responseMimeType": "application/json"}
        level = os.environ.get("GEMINI_THINKING_LEVEL", "low").strip().lower()
        if level and level != "off":
            if model.startswith("gemini-2"):
                gen["thinkingConfig"] = {"thinkingBudget": 0 if level in ("minimal", "low") else 1024}
            else:
                gen["thinkingConfig"] = {"thinkingLevel": level}
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": _user_prompt(items)}]}],
            "generationConfig": gen,
        }
        headers = {"x-goog-api-key": os.environ.get("GEMINI_API_KEY", "")}
        r = await client.post(url, json=body, headers=headers, timeout=timeout)
        if r.status_code == 400 and "thinkingConfig" in gen:      # model rejects thinking config
            gen.pop("thinkingConfig")
            r = await client.post(url, json=body, headers=headers, timeout=timeout)
        if r.status_code != 200:
            raise LLMError(f"gemini:{model} HTTP {r.status_code}: {r.text[:200]}", r.status_code)
        data = r.json()
        try:
            text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]
                           if not p.get("thought"))
        except (KeyError, IndexError) as e:
            raise LLMError(f"gemini:{model} bad response: {str(data)[:300]}") from e
        return _parse(text, [k for k, _ in items])

    async def _groq(self, client, items, timeout):
        last = None
        deadline = asyncio.get_running_loop().time() + timeout
        for model in self.models:
            left = deadline - asyncio.get_running_loop().time()
            if left < 0.5:
                break
            try:
                return await self._groq_one(client, items, left, model)
            except LLMError as e:
                last = e
                if e.status == 429:
                    log.warning("%s rate limited (HTTP 429) on model %s", self.name, model)
                if e.status not in (404, 429, 500, 502, 503):
                    raise
        raise last or LLMError("groq: no time left")

    async def _groq_one(self, client, items, timeout, model):
        body = {
            "model": model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": _user_prompt(items)}],
        }
        if "gpt-oss" in model:
            body["reasoning_effort"] = os.environ.get("GROQ_REASONING_EFFORT", "low")
        r = await client.post("https://api.groq.com/openai/v1/chat/completions", json=body,
                              headers={"Authorization": f"Bearer {os.environ.get('GROQ_API_KEY', '')}"},
                              timeout=timeout)
        if r.status_code != 200:
            raise LLMError(f"groq:{model} HTTP {r.status_code}: {r.text[:200]}", r.status_code)
        text = r.json()["choices"][0]["message"]["content"]
        return _parse(text, [k for k, _ in items])


# round 1 = first two (in parallel, different vendors); the rest are tie-breakers.
# "a|b" = try model a, fall back to b on 404/429/5xx.
DEFAULT_MODELS = ("gemini:gemini-3.8-flash|gemini-3.5-flash|gemini-3.7-flash,"
                  "groq:openai/gpt-oss-120b|qwen/qwen3.8-27b,"
                  "gemini:gemini-3.7-flash|gemini-3.5-flash")


def providers() -> list[Provider]:
    """Configured providers in priority order: [primary, checker, tie-breaker, ...]."""
    out = []
    for spec in os.environ.get("LLM_MODELS", DEFAULT_MODELS).split(","):
        spec = spec.strip()
        if ":" not in spec:
            continue
        vendor, model = spec.split(":", 1)
        p = Provider(vendor.strip(), model.strip())
        if p.vendor in ("gemini", "groq") and p.available():
            out.append(p)
    return out
