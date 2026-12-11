"""Rebuilding the workbench UI when it is older than its source (source checkouts)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from archaeon import webbuild
from archaeon.cli import app


def _checkout(tmp_path: Path) -> tuple[Path, Path]:
    """A fake checkout: <root>/web with sources, <root>/backend/src/archaeon/web_dist."""
    web = tmp_path / "web"
    (web / "src").mkdir(parents=True)
    (web / "package.json").write_text("{}")
    (web / "src" / "main.tsx").write_text("x")
    dist = tmp_path / "backend" / "src" / "archaeon" / "web_dist"
    dist.mkdir(parents=True)
    return web, dist


def _age(path: Path, seconds: float) -> None:
    t = path.stat().st_mtime - seconds
    os.utime(path, (t, t))


def test_outside_a_checkout_nothing_is_checked(tmp_path):
    dist = tmp_path / "site-packages" / "archaeon" / "web_dist"
    dist.mkdir(parents=True)
    assert webbuild.check(dist) is None


def test_missing_and_stale_builds_are_detected(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCHAEON_WEB_DIST", raising=False)
    web, dist = _checkout(tmp_path)
    state = webbuild.check(dist)
    assert state is not None and state.web == web
    assert state.reason == "the workbench UI has not been built"

    (dist / "index.html").write_text("<html>")
    assert webbuild.check(dist).reason is None

    _age(dist / "index.html", 60)
    assert webbuild.check(dist).reason == "web/src/main.tsx changed after the UI was last built"

    monkeypatch.setenv("ARCHAEON_WEB_DIST", str(dist))
    assert webbuild.check(dist) is None  # a build chosen by hand is served as it is


def test_rebuild_needs_npm_and_installed_packages(tmp_path, monkeypatch):
    web, dist = _checkout(tmp_path)
    state = webbuild.BuildState(web, dist, "stale")
    monkeypatch.setattr(webbuild.shutil, "which", lambda _: None)
    assert webbuild.rebuild(state) == (False, "npm was not found")

    monkeypatch.setattr(webbuild.shutil, "which", lambda _: "npm")
    ok, message = webbuild.rebuild(state)
    assert not ok and "npm ci" in message

    (web / "node_modules").mkdir()
    calls = []

    def fake_run(cmd, cwd, **_):
        calls.append((cmd, cwd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(webbuild.subprocess, "run", fake_run)
    assert webbuild.rebuild(state) == (True, "rebuilt the workbench UI")
    assert calls == [(["npm", "run", "build"], web)]


def _serve_without_server(monkeypatch):
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)


def test_serve_rebuilds_a_stale_ui_first(tmp_path, monkeypatch):
    _serve_without_server(monkeypatch)
    web, dist = _checkout(tmp_path)
    state = webbuild.BuildState(web, dist, "web/src/main.tsx changed after the UI was last built")
    monkeypatch.setattr(webbuild, "check", lambda: state)
    rebuilt = []
    monkeypatch.setattr(
        webbuild, "rebuild", lambda s: rebuilt.append(s) or (True, "rebuilt the workbench UI")
    )
    result = CliRunner().invoke(app, ["serve", "--db", str(tmp_path / "a.sqlite3")])
    assert result.exit_code == 0, result.output
    assert rebuilt == [state]
    assert "rebuilding it" in result.output and "rebuilt the workbench UI" in result.output


def test_serve_warns_when_it_cannot_or_should_not_rebuild(tmp_path, monkeypatch):
    _serve_without_server(monkeypatch)
    web, dist = _checkout(tmp_path)
    (dist / "index.html").write_text("<html>")
    state = webbuild.BuildState(web, dist, "web/src/main.tsx changed after the UI was last built")
    monkeypatch.setattr(webbuild, "check", lambda: state)
    monkeypatch.setattr(webbuild, "rebuild", lambda s: (False, "npm was not found"))
    out = CliRunner().invoke(app, ["serve", "--db", str(tmp_path / "a.sqlite3")]).output
    assert "could not rebuild the UI: npm was not found" in out
    assert "Serving the previous build" in out and "npm run build" in out

    monkeypatch.setattr(webbuild, "rebuild", lambda s: (_ for _ in ()).throw(AssertionError))
    out = CliRunner().invoke(app, ["serve", "--no-build", "--db", str(tmp_path / "b.sqlite3")])
    assert out.exit_code == 0, out.output
    assert "warning: web/src/main.tsx changed" in out.output
