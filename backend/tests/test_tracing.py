"""Langfuse tracing of model calls (no network: both endpoints are faked)."""

from __future__ import annotations

import base64
import io
import json

import pytest
from test_llm import _gathered

from archaeon.services import llm, tracing

PK, SK = "pk-lf-test", "sk-lf-test"


class _SyncThread:
    def __init__(self, target, args=(), **_kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)

    def join(self, *_a):
        pass


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for name in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ARCHAEON_OPENAI_MODEL",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_HOST",
        "LANGFUSE_BASE_URL",
        "ARCHAEON_PRICE_INPUT_PER_MTOK",
        "ARCHAEON_PRICE_OUTPUT_PER_MTOK",
        "ARCHAEON_LANGFUSE_CONTENT",
    ):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "OPENAI_API_KEY=sk-test\n"
        f"LANGFUSE_PUBLIC_KEY={PK}\nLANGFUSE_SECRET_KEY={SK}\n"
        "LANGFUSE_HOST=http://localhost:3100/\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ARCHAEON_ENV_FILE", str(env))
    monkeypatch.setattr(tracing.threading, "Thread", _SyncThread)
    sent: list = []

    def fake_urlopen(req, timeout):
        sent.append(req)
        if req.full_url.endswith("/api/public/ingestion"):
            return io.BytesIO(b'{"successes": [], "errors": []}')
        answer = {"answer": "a", "abstain": False, "claims": [], "uncertainty": []}
        payload = {
            "model": "gpt-5.4-nano",
            "usage": {
                "prompt_tokens": 1200,
                "completion_tokens": 300,
                "total_tokens": 1500,
                "prompt_tokens_details": {"cached_tokens": 200},
                "completion_tokens_details": {"reasoning_tokens": 100},
            },
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}],
        }
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(tracing.urllib.request, "urlopen", fake_urlopen)
    return env, sent


def _ingested(sent):
    [req] = [r for r in sent if r.full_url.endswith("/ingestion")]
    return req, {e["type"]: e["body"] for e in json.loads(req.data)["batch"]}


def test_answer_is_traced_with_tokens_and_model(setup):
    _env, sent = setup
    out = llm.synthesize("Why?", _gathered(), {"status": "documented"}, {"allow_remote": True})
    assert out["ok"] and out["usage"] == {"input": 1200, "output": 300, "total": 1500}
    req, events = _ingested(sent)
    assert req.full_url == "http://localhost:3100/api/public/ingestion"
    assert (
        req.headers["Authorization"] == "Basic " + base64.b64encode(f"{PK}:{SK}".encode()).decode()
    )
    trace, gen = events["trace-create"], events["generation-create"]
    assert out["trace_id"] == trace["id"] == gen["traceId"]
    assert trace["name"] == "evidence-answer" and trace["input"] == "Why?"
    assert gen["model"] == "gpt-5.4-nano" and gen["level"] == "DEFAULT"
    assert gen["usageDetails"] == {
        "input": 1000,
        "input_cached_tokens": 200,
        "output": 300,
        "output_reasoning_tokens": 100,
        "total": 1500,
    }
    assert "costDetails" not in gen  # Langfuse prices known models itself
    assert gen["input"][1]["role"] == "user" and gen["output"]["answer"] == "a"


def test_configured_prices_send_cost_and_content_can_be_left_out(setup):
    env, sent = setup
    env.write_text(
        env.read_text()
        + "ARCHAEON_PRICE_INPUT_PER_MTOK=2\nARCHAEON_PRICE_OUTPUT_PER_MTOK=10\n"
        + "ARCHAEON_LANGFUSE_CONTENT=0\n",
        encoding="utf-8",
    )
    llm.synthesize("Why?", _gathered(), {"status": "documented"}, {"allow_remote": True})
    _req, events = _ingested(sent)
    gen = events["generation-create"]
    assert gen["costDetails"] == pytest.approx({"input": 0.0024, "output": 0.003, "total": 0.0054})
    assert "input" not in gen and "output" not in gen
    assert "input" not in events["trace-create"]


def test_failed_call_is_traced_as_an_error(setup, monkeypatch):
    _env, sent = setup

    def refuse(req, timeout):
        sent.append(req)
        if req.full_url.endswith("/ingestion"):
            return io.BytesIO(b"{}")
        raise llm.urllib.error.HTTPError(req.full_url, 429, "busy", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(llm.urllib.request, "urlopen", refuse)
    monkeypatch.setattr(tracing.urllib.request, "urlopen", refuse)
    out = llm.synthesize("Why?", _gathered(), {"status": "x"}, {"allow_remote": True})
    assert not out["ok"] and out["trace_id"]
    _req, events = _ingested(sent)
    assert events["generation-create"]["level"] == "ERROR"
    assert "429" in events["generation-create"]["statusMessage"]


def test_off_without_keys_and_nothing_sent_before_a_model_call(setup, monkeypatch):
    env, sent = setup
    # No consent: no model call, so no trace either.
    llm.synthesize("Why?", _gathered(), {"status": "x"}, {})
    assert sent == []
    env.write_text("OPENAI_API_KEY=sk-test\n", encoding="utf-8")
    assert tracing.status() == {"enabled": False, "host": None}
    out = llm.synthesize("Why?", _gathered(), {"status": "x"}, {"allow_remote": True})
    assert out["ok"] and "trace_id" not in out
    assert not [r for r in sent if r.full_url.endswith("/ingestion")]
    # Plain http is only accepted for this machine.
    env.write_text(
        f"LANGFUSE_PUBLIC_KEY={PK}\nLANGFUSE_SECRET_KEY={SK}\nLANGFUSE_HOST=http://example.com\n",
        encoding="utf-8",
    )
    assert tracing.config() is None


def test_tracing_failure_never_breaks_the_answer(setup, monkeypatch):
    openai = llm.urllib.request.urlopen  # the fake from the fixture

    def langfuse_down(req, timeout):
        if req.full_url.endswith("/ingestion"):
            raise OSError("connection refused")
        return openai(req, timeout)

    monkeypatch.setattr(llm.urllib.request, "urlopen", langfuse_down)
    out = llm.synthesize("Why?", _gathered(), {"status": "x"}, {"allow_remote": True})
    assert out["ok"]


def test_model_status_reports_tracing_without_keys(setup):
    from fastapi.testclient import TestClient

    from archaeon.api import create_app

    status = TestClient(create_app(":memory:")).get("/api/model").json()
    assert status["tracing"] == {"enabled": True, "host": "http://localhost:3100"}
    assert SK not in json.dumps(status) and PK not in json.dumps(status)
