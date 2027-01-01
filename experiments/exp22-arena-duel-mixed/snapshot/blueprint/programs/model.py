"""One chat call to an OpenAI-compatible endpoint for a seat (1, 2) or the judge, with its usage.

Who plays is in players/players.json (the arm): `seat_1`, `seat_2` and `judge`, each with `model`
and `base_url`, and optionally `temperature` ("none" sends no temperature), `max_response_tokens`,
`request_extra` (an object of extra request fields for this provider, such as its thinking flag, merged
into the request body; it cannot replace `model`, `messages`, `max_tokens` or `stream`) and
the three prices per million tokens. A key is never in a file: seat 1 reads AGENT_API_KEY_1, seat 2
AGENT_API_KEY_2 and the judge AGENT_API_KEY_JUDGE. Stdlib plus httpx.

STUB_SCRIPT names a JSON file (relative to the workspace) that maps a key such as "3:2:ask" to a
canned reply, for offline runs: the reply goes through the same parsing as a real one.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from common import env_int, read_json


_OWN_FIELDS = {"model", "messages", "max_tokens", "stream"}


def name_of(label: str) -> str:
    return "judge" if label == "judge" else f"seat_{label}"


def player(ws: Path, label: str) -> dict[str, Any]:
    """The player of a label; ValueError when the arm did not set one (an operator mistake)."""
    cfg = (read_json(ws / "players" / "players.json") or {}).get(name_of(label))
    if not isinstance(cfg, dict) or not cfg.get("model"):
        raise ValueError(f"players/players.json has no '{name_of(label)}' with a model")
    extra = cfg.get("request_extra")
    if extra is not None and (not isinstance(extra, dict) or set(extra) & _OWN_FIELDS):
        raise ValueError(f"'{name_of(label)}' request_extra must be an object without {', '.join(sorted(_OWN_FIELDS))}")
    return cfg


def normalize_base_url(base_url: str) -> str:
    cleaned = base_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc.rsplit('@', 1)[-1]}{parsed.path.rstrip('/')}"
    return cleaned.rstrip("/")


def key_of(label: str) -> str:
    return "AGENT_API_KEY_" + ("JUDGE" if label == "judge" else label)


def _post(cfg: dict[str, Any], label: str, system: str, prompt: str) -> dict[str, Any]:
    temp = str(cfg.get("temperature", "none"))
    body: dict[str, Any] = {
        "model": cfg["model"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "max_tokens": int(cfg.get("max_response_tokens") or env_int("MAX_RESPONSE_TOKENS", 16000)),
    }
    if temp.lower() != "none":
        body["temperature"] = float(temp)
    body.update(cfg.get("request_extra") or {})
    headers = {"Content-Type": "application/json"}
    if os.environ.get(key_of(label)):
        headers["Authorization"] = f"Bearer {os.environ[key_of(label)]}"
    url = f"{normalize_base_url(str(cfg.get('base_url', '')))}/chat/completions"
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


def usage_of(payload: dict[str, Any], cfg: dict[str, Any], suffix: str) -> dict[str, Any]:
    """Tokens and cost of one reply, one column per name and seat. `cost` only with all three prices."""
    use = payload.get("usage") or {}
    tin, tout = int(use.get("prompt_tokens", 0) or 0), int(use.get("completion_tokens", 0) or 0)
    details = use.get("prompt_tokens_details") or {}
    cached = min(int(details.get("cached_tokens", use.get("cached_tokens", 0)) or 0), tin)
    out: dict[str, Any] = {f"tokens_in_{suffix}": tin, f"tokens_out_{suffix}": tout, f"cached_tokens_{suffix}": cached}
    reasoning = (use.get("completion_tokens_details") or {}).get("reasoning_tokens")
    if reasoning is not None:
        out[f"reasoning_tokens_{suffix}"] = int(reasoning)
    prices = [cfg.get(k) for k in ("price_input_uncached", "price_input_cached", "price_output")]
    if all(p is not None for p in prices):
        a, b, c = (float(p) for p in prices)
        out[f"cost_{suffix}"] = ((tin - cached) * a + cached * b + tout * c) / 1_000_000.0
    return out


def reply(ws: Path, label: str, stub_key: str, system: str, prompt: str) -> dict[str, Any]:
    """One reply: from the stub script when STUB_SCRIPT is set, else from the model.

    Returns ok, text (None when nothing came), error, seconds, usage, served_model, finish_reason.
    A provider that cannot be reached is `ok: False` (recorded as a provider error, never a crash)."""
    suffix = name_of(label)
    stub = os.environ.get("STUB_SCRIPT", "").strip()
    if stub:
        text = (read_json(ws / stub) or {}).get(stub_key)
        return {"ok": True, "text": text, "error": None, "seconds": 0.0, "usage": {f"calls_{suffix}": 1},
                "served_model": "stub", "finish_reason": "stop"}
    cfg = player(ws, label)
    started = time.monotonic()
    try:
        payload = _post(cfg, label, system, prompt)
    except RuntimeError as exc:
        return {"ok": False, "text": None, "error": str(exc)[:200], "seconds": time.monotonic() - started,
                "usage": {f"calls_{suffix}": 1, f"infra_errors_{suffix}": 1}, "served_model": None,
                "finish_reason": None}
    choice = (payload.get("choices") or [{}])[0]
    text = str((choice.get("message") or {}).get("content") or "")
    usage = {f"calls_{suffix}": 1, **usage_of(payload, cfg, suffix)}
    return {"ok": True, "text": text, "error": None, "seconds": time.monotonic() - started, "usage": usage,
            "served_model": payload.get("model"), "finish_reason": choice.get("finish_reason")}
