"""Incremental git commit history loader.

Indexes commit messages as searchable decision-log documents and links each
changed file to its commit via ``modified_in`` edges for staleness and impact
queries.
"""
from __future__ import annotations

from pathlib import Path

from moach.loaders.base import (
    IngestedChunk,
    IngestedDocument,
    IngestedEdge,
    IngestedEntity,
    LoadBatch,
    sha256_text,
)
from moach.repos.git_provider import LocalGitProvider


def load_git_commits(
    *,
    workspace: str,
    visibility: str,
    repo_name: str,
    repo_path: Path,
    since_sha: str | None = None,
    code_workspace: str = "engineering",
) -> LoadBatch:
    """Incrementally load git commits from ``repo_path`` since ``since_sha``."""
    provider = LocalGitProvider(repo_name, repo_path)
    commits = provider.log_commits(since_sha=since_sha)
    batch = LoadBatch()
    if not commits:
        head = provider.head_sha()
        if head:
            batch.cursor_updates[f"git_commits:{workspace}:{repo_name}"] = head
        return batch

    for c in commits:
        short_sha = c.sha[:12]
        uri = f"git:{repo_name}:{short_sha}"
        changed_paths = [ch.path for ch in c.changes]
        files_text = "\n".join(f"- {ch.status} {ch.path}" for ch in c.changes[:100])
        raw_parts = [f"{repo_name}@{c.sha[:7]} ({c.date.date().isoformat()}): {c.subject}"]
        if c.body:
            raw_parts.append(c.body)
        if files_text:
            raw_parts.append("Changed files:\n" + files_text)
        raw_text = "\n\n".join(raw_parts)

        doc = IngestedDocument(
            workspace=workspace,
            source_type="git_commit",
            uri=uri,
            title=f"{repo_name}@{c.sha[:7]}: {c.subject}",
            content_hash=sha256_text(raw_text),
            visibility=visibility,
            status="current",
            valid_from=c.date,
            source_updated_at=c.date,
            metadata={
                "repo": repo_name,
                "sha": c.sha,
                "date": c.date.date().isoformat(),
                "files": changed_paths[:50],
                "files_total": len(changed_paths),
            },
            provenance={"repo": repo_name, "sha": c.sha},
            chunks=[
                IngestedChunk(
                    chunk_index=0,
                    raw_text=raw_text,
                    heading_path=[repo_name, c.subject],
                    metadata={"sha": c.sha},
                )
            ],
        )
        batch.documents.append(doc)

        batch.entities.append(
            IngestedEntity(
                workspace=workspace,
                entity_type="commit",
                canonical_key=uri,
                name=f"{repo_name}@{c.sha[:7]}",
                aliases=[c.sha, c.sha[:7]],
                doc_uri=uri,
                valid_from=c.date,
                metadata={"repo": repo_name, "sha": c.sha, "subject": c.subject},
            )
        )

        for ch in c.changes:
            file_key = f"{repo_name}:{ch.path}"
            batch.entities.append(
                IngestedEntity(
                    workspace=code_workspace,
                    entity_type="code_file",
                    canonical_key=file_key,
                    name=Path(ch.path).name,
                    metadata={"repo": repo_name, "path": ch.path},
                )
            )
            batch.edges.append(
                IngestedEdge(
                    src_workspace=code_workspace,
                    src_type="code_file",
                    src_key=file_key,
                    dst_workspace=workspace,
                    dst_type="commit",
                    dst_key=uri,
                    rel_type="modified_in",
                    valid_from=c.date,
                    source_doc_uri=uri,
                    source_chunk_index=0,
                    metadata={"status": ch.status, "old_path": ch.old_path},
                )
            )

    batch.cursor_updates[f"git_commits:{workspace}:{repo_name}"] = commits[-1].sha
    return batch
