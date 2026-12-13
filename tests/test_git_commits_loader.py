from __future__ import annotations

import subprocess
from pathlib import Path

from moach.loaders.git_commits import load_git_commits


def test_git_commits_loader_incremental_cursor(tmp_path: Path) -> None:
    repo = tmp_path / "yada"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.com"], check=True, capture_output=True)

    (repo / "server.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "server.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "First commit\n\nWhy we did this."], check=True, capture_output=True)

    batch1 = load_git_commits(workspace="changelog", visibility="internal", repo_name="yada", repo_path=repo)
    assert len(batch1.documents) == 1
    assert "Why we did this." in batch1.documents[0].chunks[0].raw_text
    cursor = batch1.cursor_updates["git_commits:changelog:yada"]
    assert len(cursor) == 40
    assert any(e.rel_type == "modified_in" and e.src_key == "yada:server.py" for e in batch1.edges)

    # No new commits -> empty documents, cursor preserved
    batch2 = load_git_commits(
        workspace="changelog", visibility="internal", repo_name="yada", repo_path=repo, since_sha=cursor
    )
    assert batch2.documents == []
    assert batch2.cursor_updates["git_commits:changelog:yada"] == cursor
