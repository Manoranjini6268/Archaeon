from __future__ import annotations

import pytest

from archaeon.gitio import GitError, GitRepository, NotARepositoryError


def test_not_a_repository(tmp_path):
    with pytest.raises(NotARepositoryError):
        GitRepository(tmp_path)


def test_commits_refs_and_trees(repo_builder):
    rb = repo_builder
    rb.write("pkg/a.py", "def f():\n    return 1\n")
    c1 = rb.commit("add f")
    rb.write("pkg/a.py", "def f():\n    return 2\n")
    rb.write("pkg/b.py", "X = 1\n")
    c2 = rb.commit("change f\n\nBody line.")
    rb.git("tag", "-a", "v1", "-m", "annotated")

    repo = GitRepository(rb.path)
    assert not repo.is_shallow()
    assert repo.resolve("HEAD") == c2
    assert repo.root_commits() == [c1]

    commits = list(repo.iter_commits(["HEAD"]))
    assert [c.sha for c in commits] == [c1, c2]
    assert commits[1].parents == (c1,)
    assert commits[1].message.startswith("change f\n\nBody line.")

    refs = {r.name: r for r in repo.refs()}
    assert refs["refs/heads/main"].sha == c2
    assert refs["refs/tags/v1"].sha == c2  # annotated tag peeled to its commit
    assert refs["refs/tags/v1"].kind == "tag"

    paths = {e.path for e in repo.ls_tree(c2)}
    assert paths == {"pkg/a.py", "pkg/b.py"}


def test_max_count_selects_newest(repo_builder):
    shas = []
    for i in range(5):
        repo_builder.write("f.txt", f"{i}\n")
        shas.append(repo_builder.commit(f"c{i}"))
    repo = GitRepository(repo_builder.path)
    picked = [c.sha for c in repo.iter_commits(["HEAD"], max_count=2)]
    assert picked == shas[-2:]


def test_diff_tree_detects_renames(repo_builder):
    rb = repo_builder
    body = "".join(f"def f{i}():\n    return {i}\n\n" for i in range(20))
    rb.write("old/mod.py", body)
    c1 = rb.commit("add")
    rb.move("old/mod.py", "new/mod.py")
    rb.write("new/extra.py", "Y = 2\n")
    c2 = rb.commit("move")

    repo = GitRepository(rb.path)
    root = repo.diff_tree(None, c1)
    assert [(c.status, c.new_path) for c in root] == [("A", "old/mod.py")]

    changes = {c.status: c for c in repo.diff_tree(c1, c2)}
    assert changes["R"].old_path == "old/mod.py"
    assert changes["R"].new_path == "new/mod.py"
    assert changes["R"].similarity == 100
    assert changes["A"].new_path == "new/extra.py"


def test_blob_reader(repo_builder):
    rb = repo_builder
    rb.write("a.py", "print('hi')\n")
    c1 = rb.commit("add")
    repo = GitRepository(rb.path)
    entry = repo.ls_tree(c1)[0]
    with repo.blob_reader() as reader:
        assert reader.read(entry.sha) == b"print('hi')\n"
        assert reader.read("0" * 40) is None
        # Repeated reads reuse the same process.
        assert reader.read(entry.sha) == b"print('hi')\n"


def test_rejects_option_like_revisions(repo_builder):
    repo_builder.write("a", "1")
    repo_builder.commit("c")
    repo = GitRepository(repo_builder.path)
    with pytest.raises(GitError):
        repo.resolve("--output=/tmp/x")
    with pytest.raises(GitError):
        list(repo.iter_commits(["--all"]))


def test_hostile_fsmonitor_config_is_not_executed(repo_builder, tmp_path):
    rb = repo_builder
    rb.write("a.py", "x = 1\n")
    rb.commit("c")
    marker = tmp_path / "pwned"
    rb.git("config", "core.fsmonitor", f"touch {marker.as_posix()}")
    rb.git("config", "core.pager", f"touch {marker.as_posix()}")
    repo = GitRepository(rb.path)
    list(repo.iter_commits(["HEAD"]))
    repo.ls_tree("HEAD")
    assert not marker.exists()
