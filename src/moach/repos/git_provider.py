"""Read-only RepoProvider protocol and LocalGitProvider implementation.

All git calls pass ``--no-optional-locks`` so moach never contends with active
editors or developer git commands. Untracked files and secret patterns are
excluded by default.
"""
from __future__ import annotations

import fnmatch
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol, Sequence

DEFAULT_DENY_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_rsa.*",
    "id_ed25519",
    "id_ed25519.*",
    ".git/**",
    "research/**",
)


@dataclass(frozen=True)
class CommitChange:
    status: str  # A, M, D, R, C, T
    path: str
    old_path: str | None = None


@dataclass(frozen=True)
class CommitInfo:
    repo: str
    sha: str
    date: datetime
    subject: str
    body: str
    changes: list[CommitChange] = field(default_factory=list)


class RepoProvider(Protocol):
    name: str
    root: Path

    def head_sha(self) -> str | None: ...
    def list_files(self, exclude: Sequence[str] = ()) -> list[str]: ...
    def file_last_commit_date(self, rel_path: str) -> datetime | None: ...
    def read_lines(self, rel_path: str, start: int = 1, end: int | None = None) -> str: ...
    def diff_files(self, git_ref: str = "working") -> list[str]: ...
    def diff_text(self, git_ref: str, rel_path: str) -> str: ...
    def log_commits(self, since_sha: str | None = None) -> list[CommitInfo]: ...


def is_denied_path(rel_path: str, extra_exclude: Sequence[str] = ()) -> bool:
    """Return True if ``rel_path`` matches any secret or exclusion pattern."""
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    parts = norm.split("/")
    basename = parts[-1]
    for pattern in (*DEFAULT_DENY_PATTERNS, *extra_exclude):
        pat = pattern.rstrip("/")
        if pat.endswith("/**"):
            prefix = pat[:-3]
            if norm == prefix or norm.startswith(prefix + "/"):
                return True
        if fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(basename, pat):
            return True
    return False


class LocalGitProvider:
    """Read-only git provider backed by a local checkout."""

    def __init__(self, name: str, root: Path) -> None:
        self.name = name
        self.root = Path(root).resolve()

    def _run_git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            check=check,
        )

    def is_git_repo(self) -> bool:
        if not self.root.exists():
            return False
        res = self._run_git("rev-parse", "--is-inside-work-tree", check=False)
        return res.returncode == 0 and res.stdout.strip() == "true"

    def head_sha(self) -> str | None:
        if not self.is_git_repo():
            return None
        res = self._run_git("rev-parse", "--verify", "HEAD", check=False)
        return res.stdout.strip() if res.returncode == 0 else None

    def list_files(self, exclude: Sequence[str] = ()) -> list[str]:
        if not self.root.exists():
            return []
        if self.is_git_repo():
            res = self._run_git("ls-files", "-z", check=False)
            if res.returncode != 0:
                return []
            candidates = [p for p in res.stdout.split("\0") if p]
        else:
            candidates = [
                p.relative_to(self.root).as_posix()
                for p in self.root.rglob("*")
                if p.is_file()
            ]
        return sorted(
            p for p in candidates
            if not is_denied_path(p, exclude) and (self.root / p).is_file()
        )

    def file_last_commit_date(self, rel_path: str) -> datetime | None:
        if not self.is_git_repo():
            return None
        res = self._run_git("log", "-1", "--format=%aI", "--", rel_path, check=False)
        raw = res.stdout.strip()
        if res.returncode != 0 or not raw:
            return None
        return datetime.fromisoformat(raw)

    def read_lines(self, rel_path: str, start: int = 1, end: int | None = None) -> str:
        if is_denied_path(rel_path):
            raise PermissionError(f"Refusing to read denied path: {rel_path}")
        target = (self.root / rel_path).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise PermissionError(f"Path escapes repo root: {rel_path}") from exc
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        lo = max(0, start - 1)
        hi = len(lines) if end is None else min(len(lines), end)
        return "\n".join(lines[lo:hi])

    def diff_files(self, git_ref: str = "working") -> list[str]:
        if not self.is_git_repo():
            return []
        if git_ref == "working":
            res = self._run_git("diff", "--name-only", "HEAD", check=False)
            if res.returncode != 0:
                res = self._run_git("diff", "--name-only", check=False)
        elif git_ref == "staged":
            res = self._run_git("diff", "--cached", "--name-only", check=False)
        elif ".." in git_ref:
            res = self._run_git("diff", "--name-only", git_ref, check=False)
        else:
            res = self._run_git(
                "diff-tree", "--no-commit-id", "--name-only", "-r", "-m", git_ref, check=False
            )
        if res.returncode != 0:
            return []
        return sorted(
            {p.strip() for p in res.stdout.splitlines() if p.strip() and not is_denied_path(p.strip())}
        )

    def diff_text(self, git_ref: str, rel_path: str) -> str:
        if is_denied_path(rel_path) or not self.is_git_repo():
            return ""
        if git_ref == "working":
            res = self._run_git("diff", "HEAD", "--", rel_path, check=False)
        elif git_ref == "staged":
            res = self._run_git("diff", "--cached", "--", rel_path, check=False)
        elif ".." in git_ref:
            res = self._run_git("diff", git_ref, "--", rel_path, check=False)
        else:
            res = self._run_git("show", "-m", "--format=", git_ref, "--", rel_path, check=False)
        return res.stdout if res.returncode == 0 else ""

    def log_commits(self, since_sha: str | None = None) -> list[CommitInfo]:
        """Return commits in chronological (oldest -> newest) order.

        Uses ``-m`` so merge commits include their changed paths, and ``-M`` for
        rename detection. If ``since_sha`` is no longer an ancestor (e.g., rebase),
        falls back to full history.
        """
        if not self.is_git_repo():
            return []
        head = self.head_sha()
        if not head:
            return []

        rev_range = "HEAD"
        if since_sha:
            if since_sha == head:
                return []
            anc = self._run_git("merge-base", "--is-ancestor", since_sha, "HEAD", check=False)
            if anc.returncode == 0:
                rev_range = f"{since_sha}..HEAD"

        res = self._run_git(
            "log",
            "--reverse",
            "-m",
            "-M",
            "--name-status",
            "--format=%x1e%H%x1f%aI%x1f%s%x1f%b%x1f",
            rev_range,
            check=False,
        )
        if res.returncode != 0 or not res.stdout:
            return []

        commits: dict[str, CommitInfo] = {}
        order: list[str] = []
        for record in res.stdout.split("\x1e"):
            if not record.strip():
                continue
            parts = record.split("\x1f")
            if len(parts) < 5:
                continue
            sha = parts[0].strip()
            date_str = parts[1].strip()
            subject = parts[2].strip()
            body = parts[3].strip()
            files_blob = parts[4]

            changes = _parse_name_status(files_blob)
            if sha in commits:
                # `-m` emits one record per merge parent; merge unique changes.
                existing = commits[sha]
                seen = {(c.status, c.path, c.old_path) for c in existing.changes}
                merged = list(existing.changes)
                for ch in changes:
                    key = (ch.status, ch.path, ch.old_path)
                    if key not in seen:
                        seen.add(key)
                        merged.append(ch)
                commits[sha] = CommitInfo(
                    repo=self.name,
                    sha=sha,
                    date=existing.date,
                    subject=existing.subject,
                    body=existing.body,
                    changes=merged,
                )
            else:
                commits[sha] = CommitInfo(
                    repo=self.name,
                    sha=sha,
                    date=datetime.fromisoformat(date_str),
                    subject=subject,
                    body=body,
                    changes=changes,
                )
                order.append(sha)

        return [commits[sha] for sha in order]


def _parse_name_status(blob: str) -> list[CommitChange]:
    changes: list[CommitChange] = []
    for raw_line in blob.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        code = fields[0][0]
        if code in ("R", "C") and len(fields) >= 3:
            old_p, new_p = fields[1], fields[2]
            if not is_denied_path(new_p):
                changes.append(CommitChange(status=code, path=new_p, old_path=old_p))
        else:
            p = fields[1]
            if not is_denied_path(p):
                changes.append(CommitChange(status=code, path=p))
    return changes
