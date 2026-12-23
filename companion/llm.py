"""Thin wrapper over the OpenAI-compatible endpoint (OpenRouter)."""
import json
import os
import re
import time

from openai import APIStatusError, OpenAI

MODEL = os.environ.get("COMPANION_MODEL", "anthropic/claude-haiku-5.5")

_client = None


def client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(
            base_url=os.environ.get("OPENAI_BASE_URL", "https://openrouter.ai/api/v1"),
            api_key=os.environ["OPENAI_API_KEY"],
            timeout=60,
            max_retries=3,
        )
    return _client


def _extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON object in model output")
    return json.loads(m.group(0))


def _create(**kw):
    """chat.completions.create with backoff on 402/429 (OpenRouter rejects requests
    while too many are in flight for the remaining credit)."""
    for attempt in range(6):
        try:
            return client().chat.completions.create(**kw)
        except APIStatusError as e:
            if e.status_code not in (402, 429) or attempt == 5:
                raise
            time.sleep(2 * (attempt + 1))


def call_json(system: str, user: str, usage: dict, max_tokens: int = 800,
              temperature: float = 0.4, model: str | None = None,
              fallback_reply: bool = False) -> dict:
    """One chat call that must return a JSON object. Retries once on bad JSON.
    With fallback_reply, plain text from the model becomes {"reply": text} instead of an
    error (the person's message must never be lost because of a format slip).
    Adds token counts and cost to `usage` (persisted in state)."""
    last_err, raw = None, ""
    for attempt in range(2):
        resp = _create(
            model=model or MODEL,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            response_format={"type": "json_object"},
            max_tokens=max_tokens,
            temperature=temperature,
        )
        u = resp.usage
        if u is not None:
            usage["calls"] = usage.get("calls", 0) + 1
            usage["prompt_tokens"] = usage.get("prompt_tokens", 0) + (u.prompt_tokens or 0)
            usage["completion_tokens"] = usage.get("completion_tokens", 0) + (u.completion_tokens or 0)
            cost = getattr(u, "cost", None) or (u.model_extra or {}).get("cost") or 0
            usage["cost"] = round(usage.get("cost", 0) + float(cost), 6)
        raw = resp.choices[0].message.content or ""
        try:
            return _extract_json(raw)
        except (ValueError, json.JSONDecodeError) as e:
            last_err = e
    if fallback_reply and raw.strip() and "{" not in raw:
        return {"reply": raw.strip()}
    raise RuntimeError(f"model did not return valid JSON: {last_err}")
