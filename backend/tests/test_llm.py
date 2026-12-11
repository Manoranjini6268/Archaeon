"""OpenAI synthesis: key loading, consent and response handling (no network)."""

from __future__ import annotations

import io
import json

import pytest

from archaeon.services import llm

FAKE_KEY = "sk-test-not-a-real-key"


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("ARCHAEON_OPENAI_MODEL", raising=False)
    path = tmp_path / ".env"
    path.write_text(
        "# comment\n"
        f'export OPENAI_API_KEY="{FAKE_KEY}"\n'
        "ARCHAEON_OPENAI_MODEL=openai/gpt-5.4-nano  # inline comment\n"
        "OTHER='x=y'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ARCHAEON_ENV_FILE", str(path))
    return path


def test_env_file_parsing(env_file):
    values = llm.read_env_file(env_file)
    assert values["OPENAI_API_KEY"] == FAKE_KEY
    assert values["ARCHAEON_OPENAI_MODEL"] == "openai/gpt-5.4-nano"
    assert values["OTHER"] == "x=y"
    assert llm.read_env_file(env_file.parent / "missing.env") == {}


def test_status_never_reveals_the_key(env_file, monkeypatch):
    status = llm.openai_status()
    assert status == {
        "provider": "openai",
        "configured": True,
        "default_model": "gpt-5.4-nano",
        "key_source": "env_file",
    }
    assert FAKE_KEY not in json.dumps(status)
    monkeypatch.delenv("ARCHAEON_ENV_FILE")
    assert llm.openai_status()["configured"] is False


def _gathered():
    from archaeon.services.evidence import EvidenceItem

    item = EvidenceItem(
        label="E1",
        evidence_id="commit:abc",
        kind="commit",
        commit_sha="abc",
        path=None,
        span=None,
        text="Cap clamp\n\nTo prevent overflow.",
        text_hash="h",
        permalink=None,
        why="",
        weight=1.0,
        meta={},
    )
    return {"evidence": [item], "subject": None}


def test_synthesis_sends_schema_and_key(env_file, monkeypatch):
    sent = {}

    def fake_urlopen(req, timeout):
        sent["url"] = req.full_url
        sent["auth"] = req.headers["Authorization"]
        sent["body"] = json.loads(req.data)
        answer = {"answer": "a", "abstain": False, "claims": [], "uncertainty": []}
        payload = {
            "model": "gpt-5.4-nano",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}],
        }
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    out = llm.synthesize("Why?", _gathered(), {"status": "documented"}, {"allow_remote": True})
    assert out["ok"] and out["provider"] == "openai" and out["model"] == "gpt-5.4-nano"
    assert sent["url"] == "https://api.openai.com/v1/chat/completions"
    assert sent["auth"] == f"Bearer {FAKE_KEY}"
    assert sent["body"]["model"] == "gpt-5.4-nano"
    assert sent["body"]["response_format"]["json_schema"]["strict"] is True
    assert "To prevent overflow." in sent["body"]["messages"][1]["content"]


def test_synthesis_needs_consent_and_key(env_file, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("nothing may be sent")

    monkeypatch.setattr(llm.urllib.request, "urlopen", boom)
    no_consent = llm.synthesize("Why?", _gathered(), {"status": "x"}, {})
    assert not no_consent["ok"] and "allow_remote" in no_consent["error"]
    monkeypatch.delenv("ARCHAEON_ENV_FILE")
    no_key = llm.synthesize("Why?", _gathered(), {"status": "x"}, {"allow_remote": True})
    assert not no_key["ok"] and "OPENAI_API_KEY" in no_key["error"]
    other = llm.synthesize("Why?", _gathered(), {"status": "x"}, {"provider": "anthropic"})
    assert not other["ok"]
