"""Incremental workspace sync and re-embedding orchestrator."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from moach.config import SourcesConfig, get_settings, load_sources_config
from moach.db.store import DocumentStore, SyncStats
from moach.embeddings import EmbeddingClient
from moach.loaders.code_traces import load_code_traces
from moach.loaders.git_commits import load_git_commits
from moach.loaders.markdown import load_markdown_tree


@dataclass
class SyncReport:
    workspaces: dict[str, dict[str, int]] = field(default_factory=dict)
    embeddings_written: int = 0
    errors: list[str] = field(default_factory=list)


def sync_all(
    *,
    sources_path: Path | None = None,
    workspace_filter: str | None = None,
    skip_embed: bool = False,
    force: bool = False,
    store: DocumentStore | None = None,
    embedder: EmbeddingClient | None = None,
) -> SyncReport:
    """Sync configured workspaces incrementally into Postgres and embed new chunks."""
    cfg: SourcesConfig = load_sources_config(sources_path)
    db = store or DocumentStore()
    settings = get_settings()
    report = SyncReport()
    pending_embed: list[tuple] = []

    for ws_name, ws_spec in cfg.workspaces.items():
        if workspace_filter and ws_name != workspace_filter:
            continue
        ws_totals = {
            "docs_updated": 0,
            "docs_unchanged": 0,
            "docs_removed": 0,
            "chunks_written": 0,
            "entities_upserted": 0,
            "edges_upserted": 0,
        }

        for loader in ws_spec.loaders:
            if loader.type == "markdown":
                if not loader.path:
                    continue
                root = cfg.resolve_path(loader.path)
                source_name = loader.name or root.name
                batch = load_markdown_tree(
                    workspace=ws_name,
                    visibility=ws_spec.visibility,
                    source_name=source_name,
                    root=root,
                    exclude=loader.exclude,
                )
                st = db.upsert_batch(
                    batch,
                    prune_workspace=ws_name,
                    prune_source_type="markdown",
                    prune_source_name=source_name,
                    force=force,
                )
                _accumulate(ws_totals, st)
                pending_embed.extend(st.chunks_to_embed)

            elif loader.type == "git_commits":
                for repo in loader.repos:
                    repo_path = cfg.resolve_path(repo.path)
                    cursor_key = f"git_commits:{ws_name}:{repo.name}"
                    since_sha = db.get_cursor(cursor_key)
                    batch = load_git_commits(
                        workspace=ws_name,
                        visibility=ws_spec.visibility,
                        repo_name=repo.name,
                        repo_path=repo_path,
                        since_sha=since_sha,
                    )
                    st = db.upsert_batch(batch)
                    _accumulate(ws_totals, st)
                    pending_embed.extend(st.chunks_to_embed)

            elif loader.type == "code_traces":
                for repo in loader.repos:
                    repo_path = cfg.resolve_path(repo.path)
                    batch = load_code_traces(
                        workspace=ws_name,
                        repo_name=repo.name,
                        repo_path=repo_path,
                    )
                    st = db.upsert_batch(batch)
                    present_keys = [
                        e.canonical_key for e in batch.entities if e.entity_type == "code_file"
                    ]
                    db.mark_missing_code_files(ws_name, repo.name, present_keys)
                    _accumulate(ws_totals, st)

            else:
                report.errors.append(f"Unknown loader type {loader.type!r} in workspace {ws_name!r}")

        report.workspaces[ws_name] = ws_totals

    if not skip_embed:
        emb_client = embedder or EmbeddingClient(settings=settings)
        # Pick up both newly written chunks and any prior chunks missing embeddings
        # for the active model (e.g., if a previous run used --skip-embed).
        missing = db.chunks_missing_embeddings(emb_client.model)
        by_id = {cid: text for cid, text in pending_embed}
        for cid, text in missing:
            by_id.setdefault(cid, text)
        if by_id:
            ordered_ids = list(by_id.keys())
            vectors = emb_client.embed_texts([by_id[cid] for cid in ordered_ids])
            report.embeddings_written = db.upsert_embeddings(
                emb_client.model,
                list(zip(ordered_ids, vectors)),
            )

    return report


def reembed_all(
    *,
    model: str | None = None,
    dims: int | None = None,
    store: DocumentStore | None = None,
    embedder: EmbeddingClient | None = None,
) -> int:
    """Re-embed every stored chunk under ``model`` / ``dims`` without re-ingesting docs."""
    db = store or DocumentStore()
    settings = get_settings()
    emb_client = embedder or EmbeddingClient(settings=settings, model=model, dims=dims)
    rows = db.all_chunks_for_embedding()
    if not rows:
        return 0
    chunk_ids = [cid for cid, _ in rows]
    vectors = emb_client.embed_texts([text for _, text in rows])
    return db.upsert_embeddings(emb_client.model, list(zip(chunk_ids, vectors)))


def _accumulate(totals: dict[str, int], st: SyncStats) -> None:
    totals["docs_updated"] += st.docs_added_or_updated
    totals["docs_unchanged"] += st.docs_unchanged
    totals["docs_removed"] += st.docs_removed
    totals["chunks_written"] += st.chunks_written
    totals["entities_upserted"] += st.entities_upserted
    totals["edges_upserted"] += st.edges_upserted
