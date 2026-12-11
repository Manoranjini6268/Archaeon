from __future__ import annotations

import pytest

from archaeon.paths import detect_language, is_ignored, looks_binary, unsafe_reason


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        "a/b/c/d.ts",
        ".github/workflows/ci.yml",
        "dir with spaces/file.py",
    ],
)
def test_safe_paths(path):
    assert unsafe_reason(path) is None


@pytest.mark.parametrize(
    "path",
    [
        "",
        "../etc/passwd",
        "a/../b",
        "/abs/path",
        "C:/windows",
        "a\\b",
        "x/.git/config",
        "x/.GIT/hooks",
        "bad\nname.py",
        "aux.py",
        "dir./file",
        "a//b",
        "bad\ufffdutf8",
    ],
)
def test_unsafe_paths(path):
    assert unsafe_reason(path) is not None


def test_ignores_secrets_by_default():
    assert is_ignored(".env")
    assert is_ignored("config/.env.production")
    assert is_ignored("deploy/server.pem")
    assert is_ignored("web/node_modules/x/index.js")
    assert not is_ignored("src/environment.py")


def test_language_detection():
    assert detect_language("a/b.py") == "python"
    assert detect_language("a/b.tsx") == "tsx"
    for name in ("a/b.js", "a/B.JSX", "a/b.mjs", "a/b.cjs"):
        assert detect_language(name) == "javascript"
    assert detect_language("Makefile") is None
    assert detect_language("dir.py/README") is None


def test_binary_detection():
    assert looks_binary(b"abc\x00def")
    assert not looks_binary(b"def f():\n    pass\n")
