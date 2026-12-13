from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from moach.repos.git_provider import LocalGitProvider, is_denied_path


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "demo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    return repo


def test_denied_paths() -> None:
    assert is_denied_path(".env")
    assert is_denied_path("subdir/.env.local")
    assert is_denied_path("certs/server.pem")
    assert is_denied_path("research/enforcement-cycle.md")
    assert not is_denied_path("yada/architecture.md")
    assert is_denied_path("drafts/wip.md", extra_exclude=("drafts/**",))


def test_local_git_provider_commits_merges_and_diffs(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "app.py").write_text("def hello():\n    return 1\n")
    (repo / ".env").write_text("SECRET=123\n")
    _git(repo, "add", "app.py", ".env")
    _git(repo, "commit", "-m", "Initial commit")
    first_sha = _git(repo, "rev-parse", "HEAD")

    # Branch + merge commit to verify `-m` preserves merge-commit changed files
    _git(repo, "checkout", "-b", "feat")
    (repo / "feature.py").write_text("def feat():\n    return 2\n")
    _git(repo, "add", "feature.py")
    _git(repo, "commit", "-m", "Add feature")
    _git(repo, "checkout", "main")
    (repo / "other.py").write_text("x = 1\n")
    _git(repo, "add", "other.py")
    _git(repo, "commit", "-m", "Add other")
    _git(repo, "merge", "--no-ff", "feat", "-m", "Merge feat")

    provider = LocalGitProvider("demo", repo)
    files = provider.list_files()
    assert files == ["app.py", "feature.py", "other.py"]
    assert ".env" not in files

    with pytest.raises(PermissionError):
        provider.read_lines(".env")
    with pytest.raises(PermissionError):
        provider.read_lines("../outside.txt")

    assert provider.read_lines("app.py", 1, 1) == "def hello():"

    all_commits = provider.log_commits()
    assert len(all_commits) == 4
    merge_commit = all_commits[-1]
    assert merge_commit.subject == "Merge feat"
    merge_paths = {c.path for c in merge_commit.changes}
    assert "feature.py" in merge_paths

    incremental = provider.log_commits(since_sha=first_sha)
    assert len(incremental) == 3
    assert all(c.sha != first_sha for c in incremental)

    # Working-tree diff
    (repo / "app.py").write_text("def hello():\n    return 42\n")
    assert provider.diff_files("working") == ["app.py"]
    assert "+    return 42" in provider.diff_text("working", "app.py")
