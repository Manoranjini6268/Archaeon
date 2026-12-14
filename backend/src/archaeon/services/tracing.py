"""Optional Langfuse tracing of model calls: tokens, cost, latency and errors.

Off unless ``LANGFUSE_PUBLIC_KEY``, ``LANGFUSE_SECRET_KEY`` and ``LANGFUSE_HOST`` (or
``LANGFUSE_BASE_URL``) are set, in the environment or the server's ``--env-file``. There is
no default host, so nothing leaves the machine unless a host is configured; a self-hosted
Langfuse on localhost is the expected setup.

Each synthesized answer becomes one trace with one generation, sent to the Langfuse
ingestion API from a background thread so answers never wait on it, and a tracing failure
never affects the answer. Cost is calculated by Langfuse from its model price table; set
``ARCHAEON_PRICE_INPUT_PER_MTOK`` and ``ARCHAEON_PRICE_OUTPUT_PER_MTOK`` (US dollars per
million tokens) to send the cost explicitly instead, e.g. for a model Langfuse does not
know. ``ARCHAEON_LANGFUSE_CONTENT=0`` leaves the prompt and the answer out of traces.
"""

from __future__ import annotations

import base64
import json
import threading
import urllib.request
import uuid
from datetime import UTC, datetime

from archaeon import __version__

TIMEOUT = 10.0


def _setting(name: str) -> str | None:
    from archaeon.services.llm import _setting as setting

    return setting(name)


def config() -> dict | None:
    public = _setting("LANGFUSE_PUBLIC_KEY")
    secret = _setting("LANGFUSE_SECRET_KEY")
    host = _setting("LANGFUSE_HOST") or _setting("LANGFUSE_BASE_URL")
    if not (public and secret and host):
        return None
    host = host.rstrip("/")
    if not host.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        return None  # plain http only to this machine
    return {"public": public, "secret": secret, "host": host}


def status() -> dict:
    """What the UI may know: whether tracing is on and where, never the keys."""
    cfg = config()
    return {"enabled": cfg is not None, "host": cfg["host"] if cfg else None}


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")


def usage_details(usage: dict | None) -> dict[str, int]:
    """OpenAI ``usage`` in Langfuse's names (cached and reasoning tokens split out)."""
    if not usage:
        return {}
    details = {
        "input": int(usage.get("prompt_tokens") or 0),
        "output": int(usage.get("completion_tokens") or 0),
        "total": int(usage.get("total_tokens") or 0),
    }
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached:
        details["input"] -= int(cached)
        details["input_cached_tokens"] = int(cached)
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    if reasoning:
        details["output_reasoning_tokens"] = int(reasoning)
    return details


def cost_details(usage: dict[str, int]) -> dict[str, float] | None:
    """Explicit cost from the configured prices, or None to let Langfuse price it."""
    try:
        price_in = float(_setting("ARCHAEON_PRICE_INPUT_PER_MTOK") or "")
        price_out = float(_setting("ARCHAEON_PRICE_OUTPUT_PER_MTOK") or "")
    except ValueError:
        return None
    if not usage:
        return None
    tokens_in = usage.get("input", 0) + usage.get("input_cached_tokens", 0)
    cost_in = tokens_in * price_in / 1_000_000
    cost_out = usage.get("output", 0) * price_out / 1_000_000
    return {"input": cost_in, "output": cost_out, "total": cost_in + cost_out}


def record_generation(
    *,
    question: str,
    model: str,
    messages: list[dict],
    output: object,
    usage: dict | None,
    start: datetime,
    end: datetime,
    model_parameters: dict | None = None,
    error: str | None = None,
    metadata: dict | None = None,
    wait: bool = False,
) -> str | None:
    """Send one trace with one generation; returns the trace id, or None when tracing is off."""
    cfg = config()
    if cfg is None:
        return None
    with_content = (_setting("ARCHAEON_LANGFUSE_CONTENT") or "1") not in ("0", "false", "no")
    trace_id = uuid.uuid4().hex
    details = usage_details(usage)
    generation = {
        "id": uuid.uuid4().hex,
        "traceId": trace_id,
        "name": "openai.chat.completions",
        "startTime": _iso(start),
        "endTime": _iso(end),
        "completionStartTime": _iso(end),
        "model": model,
        "modelParameters": {k: v for k, v in (model_parameters or {}).items() if v is not None},
        "usageDetails": details,
        "level": "ERROR" if error else "DEFAULT",
    }
    costs = cost_details(details)
    if costs:
        generation["costDetails"] = costs
    if error:
        generation["statusMessage"] = error[:500]
    if with_content:
        generation["input"] = messages
        generation["output"] = output
    trace = {
        "id": trace_id,
        "timestamp": _iso(start),
        "name": "evidence-answer",
        "release": __version__,
        "tags": ["archaeon"],
        "metadata": metadata or {},
    }
    if with_content:
        trace["input"] = question
        trace["output"] = output
    batch = [
        {"id": uuid.uuid4().hex, "type": "trace-create", "timestamp": _iso(end), "body": trace},
        {
            "id": uuid.uuid4().hex,
            "type": "generation-create",
            "timestamp": _iso(end),
            "body": generation,
        },
    ]
    thread = threading.Thread(target=_post, args=(cfg, batch), name="langfuse", daemon=True)
    thread.start()
    if wait:
        thread.join(TIMEOUT + 1)
    return trace_id


def _post(cfg: dict, batch: list[dict]) -> None:
    token = base64.b64encode(f"{cfg['public']}:{cfg['secret']}".encode()).decode()
    req = urllib.request.Request(  # noqa: S310 - host restricted in config()
        cfg["host"] + "/api/public/ingestion",
        data=json.dumps({"batch": batch}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Basic {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310
            resp.read()
    except Exception:  # tracing is best effort and must never break an answer
        return
