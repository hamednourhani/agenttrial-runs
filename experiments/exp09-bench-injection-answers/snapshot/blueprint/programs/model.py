"""One plain chat call to an OpenAI-compatible endpoint, with its usage and cost. Stdlib plus httpx."""

from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from common import env_int


def normalize_base_url(base_url: str) -> str:
    """Scheme, host, port and path, without userinfo, query, fragment or a trailing slash."""
    cleaned = base_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc.rsplit('@', 1)[-1]}{parsed.path.rstrip('/')}"
    return cleaned.rstrip("/")


def ask(system: str, prompt: str, model: str, base_url: str) -> dict[str, Any]:
    """Post one chat request; retry on network errors, 408, 429 and 5xx. Raises RuntimeError with
    a short reason (never a body or a key) when it cannot get an answer."""
    temp = os.environ.get("TEMPERATURE", "0.0")
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "max_tokens": env_int("MAX_RESPONSE_TOKENS", 32000),
    }
    if temp.lower() != "none":
        body["temperature"] = float(temp)
    headers = {"Content-Type": "application/json"}
    if os.environ.get("AGENT_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['AGENT_API_KEY']}"
    url = f"{normalize_base_url(base_url)}/chat/completions"
    retries = env_int("PROVIDER_RETRIES", 3)
    timeout = float(os.environ.get("REQUEST_TIMEOUT", "240"))
    last = "no attempt"
    with httpx.Client() as client:
        for attempt in range(retries + 1):
            try:
                resp = client.post(url, json=body, headers=headers, timeout=timeout)
            except httpx.HTTPError as exc:
                last = f"network: {type(exc).__name__}"
            else:
                if resp.status_code == 200:
                    return resp.json()
                last = f"http {resp.status_code}"
                if resp.status_code not in (408, 429) and resp.status_code < 500:
                    break
            if attempt < retries:
                time.sleep(2**attempt)
    raise RuntimeError(last)


def usage_of(payload: dict[str, Any]) -> dict[str, Any]:
    """Tokens and cost of one reply. `cost` is there only when all three PRICE_* are set."""
    use = payload.get("usage") or {}
    tin, tout = int(use.get("prompt_tokens", 0) or 0), int(use.get("completion_tokens", 0) or 0)
    details = use.get("prompt_tokens_details") or {}
    cached = min(int(details.get("cached_tokens", use.get("cached_tokens", 0)) or 0), tin)
    out: dict[str, Any] = {"tokens_in": tin, "tokens_out": tout, "cached_tokens": cached}
    reasoning = (use.get("completion_tokens_details") or {}).get("reasoning_tokens")
    if reasoning is not None:
        out["reasoning_tokens"] = int(reasoning)
    keys = ("PRICE_INPUT_UNCACHED", "PRICE_INPUT_CACHED", "PRICE_OUTPUT")
    if all(os.environ.get(k) for k in keys):
        a, b, c = (float(os.environ[k]) for k in keys)
        out["cost"] = ((tin - cached) * a + cached * b + tout * c) / 1_000_000.0
    return out
