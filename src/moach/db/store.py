"""Postgres DocumentStore: upserts, hybrid RRF search, staleness, impact & hygiene."""
from __future__ import annotations

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine

from moach.db.engine import get_engine
from moach.db.schema import (
    chunk_embeddings,
    chunks,
    documents,
    edges,
    entities,
    sync_cursors,
)
from moach.loaders.base import LoadBatch
from moach.retrieval import (
    allowed_visibilities,
    extract_identifiers,
    reciprocal_rank_fusion,
)


@dataclass
class SyncStats:
    docs_added_or_updated: int = 0
    docs_unchanged: int = 0
    docs_removed: int = 0
    chunks_written: int = 0
    entities_upserted: int = 0
    edges_upserted: int = 0
    chunks_to_embed: list[tuple[uuid.UUID, str]] = field(default_factory=list)


@dataclass
class SearchHit:
    chunk_id: str
    doc_id: str
    workspace: str
    source_type: str
    uri: str
    title: str
    heading_path: list[str]
    line_start: int | None
    line_end: int | None
    raw_text: str
    rrf_score: float
    matched_by: list[str]
    source_updated_at: str | None
    stale_warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


class DocumentStore:
    """Repository layer over moach's PostgreSQL tables."""

    def __init__(self, engine: Engine | None = None) -> None:
        self._engine = engine or get_engine()

    @property
    def engine(self) -> Engine:
        return self._engine

    def get_cursor(self, source_key: str) -> str | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.select(sync_cursors.c.cursor_value).where(sync_cursors.c.source_key == source_key)
            ).first()
            return str(row[0]) if row else None

    def upsert_batch(
        self,
        batch: LoadBatch,
        *,
        prune_workspace: str | None = None,
        prune_source_type: str | None = None,
        prune_source_name: str | None = None,
        force: bool = False,
    ) -> SyncStats:
        """Atomically upsert documents, chunks, entities, edges, and cursors."""
        stats = SyncStats()
        doc_ids_by_uri: dict[str, uuid.UUID] = {}
        chunk_ids_by_doc_idx: dict[tuple[str, int], uuid.UUID] = {}
        entity_ids_by_key: dict[tuple[str, str, str], uuid.UUID] = {}

        with self._engine.begin() as conn:
            # 1. Load existing document hashes for incremental skip
            existing_docs: dict[str, tuple[uuid.UUID, str]] = {}
            if batch.documents:
                uris = [d.uri for d in batch.documents]
                rows = conn.execute(
                    sa.select(documents.c.uri, documents.c.doc_id, documents.c.content_hash).where(
                        documents.c.uri.in_(uris)
                    )
                ).all()
                existing_docs = {r.uri: (r.doc_id, r.content_hash) for r in rows}

            # 2. Upsert documents + chunks when content_hash changed (or forced)
            for doc in batch.documents:
                prev = existing_docs.get(doc.uri)
                if not force and prev and prev[1] == doc.content_hash:
                    doc_id = prev[0]
                    doc_ids_by_uri[doc.uri] = doc_id
                    stats.docs_unchanged += 1
                    c_rows = conn.execute(
                        sa.select(chunks.c.chunk_index, chunks.c.chunk_id).where(chunks.c.doc_id == doc_id)
                    ).all()
                    for cr in c_rows:
                        chunk_ids_by_doc_idx[(doc.uri, cr.chunk_index)] = cr.chunk_id
                    continue

                base_doc_stmt = pg_insert(documents).values(
                    workspace=doc.workspace,
                    source_type=doc.source_type,
                    uri=doc.uri,
                    title=doc.title,
                    content_hash=doc.content_hash,
                    visibility=doc.visibility,
                    status=doc.status,
                    valid_from=doc.valid_from,
                    valid_to=doc.valid_to,
                    source_updated_at=doc.source_updated_at,
                    indexed_at=sa.func.now(),
                    metadata=doc.metadata,
                    provenance=doc.provenance,
                )
                stmt = base_doc_stmt.on_conflict_do_update(
                    index_elements=[documents.c.uri],
                    set_={
                        "workspace": base_doc_stmt.excluded.workspace,
                        "source_type": base_doc_stmt.excluded.source_type,
                        "title": base_doc_stmt.excluded.title,
                        "content_hash": base_doc_stmt.excluded.content_hash,
                        "visibility": base_doc_stmt.excluded.visibility,
                        "status": base_doc_stmt.excluded.status,
                        "valid_from": base_doc_stmt.excluded.valid_from,
                        "valid_to": base_doc_stmt.excluded.valid_to,
                        "source_updated_at": base_doc_stmt.excluded.source_updated_at,
                        "indexed_at": sa.func.now(),
                        "metadata": base_doc_stmt.excluded.metadata,
                        "provenance": base_doc_stmt.excluded.provenance,
                    },
                ).returning(documents.c.doc_id)
                doc_id = conn.execute(stmt).scalar_one()
                doc_ids_by_uri[doc.uri] = doc_id
                stats.docs_added_or_updated += 1

                # Remove edges originating from previous chunks of this doc before replacing chunks
                conn.execute(
                    sa.text("""
                        DELETE FROM edges
                        WHERE source_chunk_id IN (
                            SELECT chunk_id FROM chunks WHERE doc_id = :doc_id
                        )
                    """),
                    {"doc_id": doc_id},
                )
                # Replace chunks for updated document
                conn.execute(sa.delete(chunks).where(chunks.c.doc_id == doc_id))
                for ch in doc.chunks:
                    ch_id = conn.execute(
                        sa.insert(chunks)
                        .values(
                            doc_id=doc_id,
                            chunk_index=ch.chunk_index,
                            heading_path=ch.heading_path,
                            line_start=ch.line_start,
                            line_end=ch.line_end,
                            raw_text=ch.raw_text,
                            context_prefix=ch.context_prefix,
                            content_hash=ch.content_hash,
                            metadata=ch.metadata,
                        )
                        .returning(chunks.c.chunk_id)
                    ).scalar_one()
                    chunk_ids_by_doc_idx[(doc.uri, ch.chunk_index)] = ch_id
                    embed_text = f"{ch.context_prefix}\n{ch.raw_text}" if ch.context_prefix else ch.raw_text
                    stats.chunks_to_embed.append((ch_id, embed_text))
                    stats.chunks_written += 1

            # 3. Prune deleted documents (e.g., deleted Markdown files)
            if batch.active_doc_uris is not None and prune_workspace and prune_source_type:
                q = sa.select(documents.c.doc_id, documents.c.uri).where(
                    documents.c.workspace == prune_workspace,
                    documents.c.source_type == prune_source_type,
                )
                if prune_source_name:
                    q = q.where(documents.c.metadata["source"].astext == prune_source_name)
                stale_ids = [r.doc_id for r in conn.execute(q).all() if r.uri not in batch.active_doc_uris]
                if stale_ids:
                    conn.execute(sa.delete(documents).where(documents.c.doc_id.in_(stale_ids)))
                    stats.docs_removed += len(stale_ids)

            # 4. Upsert entities (merge JSONB metadata so `exists: true` is preserved)
            dedup_entities: dict[tuple[str, str, str], Any] = {}
            for ent in batch.entities:
                key = (ent.workspace, ent.entity_type, ent.canonical_key)
                prev_ent = dedup_entities.get(key)
                if prev_ent is None:
                    dedup_entities[key] = ent
                else:
                    merged_meta = {**prev_ent.metadata, **ent.metadata}
                    prev_ent.metadata = merged_meta
                    if ent.doc_uri and not prev_ent.doc_uri:
                        prev_ent.doc_uri = ent.doc_uri

            for key, ent in dedup_entities.items():
                linked_doc_id = doc_ids_by_uri.get(ent.doc_uri) if ent.doc_uri else None
                base_ent_stmt = pg_insert(entities).values(
                    workspace=ent.workspace,
                    entity_type=ent.entity_type,
                    canonical_key=ent.canonical_key,
                    name=ent.name,
                    aliases=ent.aliases,
                    doc_id=linked_doc_id,
                    valid_from=ent.valid_from,
                    valid_to=ent.valid_to,
                    metadata=ent.metadata,
                )
                stmt = base_ent_stmt.on_conflict_do_update(
                    index_elements=[
                        entities.c.workspace,
                        entities.c.entity_type,
                        entities.c.canonical_key,
                    ],
                    set_={
                        "name": sa.func.coalesce(base_ent_stmt.excluded.name, entities.c.name),
                        "doc_id": sa.func.coalesce(base_ent_stmt.excluded.doc_id, entities.c.doc_id),
                        "metadata": entities.c.metadata.op("||")(base_ent_stmt.excluded.metadata),
                    },
                ).returning(entities.c.entity_id)
                entity_ids_by_key[key] = conn.execute(stmt).scalar_one()
                stats.entities_upserted += 1

            # 5. Upsert edges
            for edge in batch.edges:
                src_id = entity_ids_by_key.get((edge.src_workspace, edge.src_type, edge.src_key))
                dst_id = entity_ids_by_key.get((edge.dst_workspace, edge.dst_type, edge.dst_key))
                if src_id is None or dst_id is None:
                    continue
                src_chunk_id = (
                    chunk_ids_by_doc_idx.get((edge.source_doc_uri, edge.source_chunk_index))
                    if edge.source_doc_uri is not None and edge.source_chunk_index is not None
                    else None
                )
                conn.execute(
                    sa.text("""
                        INSERT INTO edges (
                            src_entity_id, dst_entity_id, rel_type,
                            valid_from, valid_to, source_chunk_id, metadata
                        )
                        VALUES (
                            :src_id, :dst_id, :rel_type,
                            :valid_from, :valid_to, :source_chunk_id, CAST(:metadata AS jsonb)
                        )
                        ON CONFLICT (
                            src_entity_id, dst_entity_id, rel_type,
                            coalesce(source_chunk_id, '00000000-0000-0000-0000-000000000000'::uuid)
                        ) DO NOTHING
                    """),
                    {
                        "src_id": src_id,
                        "dst_id": dst_id,
                        "rel_type": edge.rel_type,
                        "valid_from": edge.valid_from,
                        "valid_to": edge.valid_to,
                        "source_chunk_id": src_chunk_id,
                        "metadata": _json_dumps(edge.metadata),
                    },
                )
                stats.edges_upserted += 1

            # 6. Update sync cursors
            for source_key, cursor_val in batch.cursor_updates.items():
                conn.execute(
                    pg_insert(sync_cursors)
                    .values(source_key=source_key, cursor_value=cursor_val, updated_at=sa.func.now())
                    .on_conflict_do_update(
                        index_elements=[sync_cursors.c.source_key],
                        set_={"cursor_value": cursor_val, "updated_at": sa.func.now()},
                    )
                )

        return stats

    def mark_missing_code_files(
        self, workspace: str, repo_name: str, present_keys: Sequence[str]
    ) -> int:
        """Mark previously-existing ``code_file`` entities for ``repo_name`` as gone when deleted."""
        with self._engine.begin() as conn:
            res = conn.execute(
                sa.text("""
                    UPDATE entities
                    SET metadata = metadata || '{"exists": false}'::jsonb
                    WHERE workspace = :ws
                      AND entity_type = 'code_file'
                      AND metadata->>'repo' = :repo
                      AND coalesce(metadata->>'exists', 'false') = 'true'
                      AND NOT (canonical_key = ANY(:present))
                """).bindparams(sa.bindparam("present", type_=sa.ARRAY(sa.Text))),
                {"ws": workspace, "repo": repo_name, "present": list(present_keys)},
            )
            return int(res.rowcount or 0)

    def upsert_embeddings(
        self,
        model_name: str,
        items: Sequence[tuple[uuid.UUID, list[float]]],
    ) -> int:
        if not items:
            return 0
        dims = len(items[0][1])
        with self._engine.begin() as conn:
            for chunk_id, vec in items:
                base_emb_stmt = pg_insert(chunk_embeddings).values(
                    chunk_id=chunk_id,
                    model_name=model_name,
                    dims=dims,
                    embedding=vec,
                    created_at=sa.func.now(),
                )
                conn.execute(
                    base_emb_stmt.on_conflict_do_update(
                        index_elements=[chunk_embeddings.c.chunk_id, chunk_embeddings.c.model_name],
                        set_={
                            "dims": base_emb_stmt.excluded.dims,
                            "embedding": base_emb_stmt.excluded.embedding,
                            "created_at": sa.func.now(),
                        },
                    )
                )
        self.ensure_vector_index(model_name, dims)
        return len(items)

    def ensure_vector_index(self, model_name: str, dims: int) -> None:
        """Create a partial HNSW index for ``(model_name, dims)`` if <= 2000 dims."""
        if dims <= 0 or dims > 2000:
            return
        safe = re.sub(r"[^a-z0-9_]", "_", model_name.lower())
        idx_name = f"idx_emb_hnsw_{safe}_{dims}"[:63]
        escaped_model = model_name.replace("'", "''")
        with self._engine.begin() as conn:
            conn.execute(
                sa.text(
                    f"CREATE INDEX IF NOT EXISTS {idx_name} "
                    f"ON chunk_embeddings USING hnsw ((embedding::vector({int(dims)})) vector_cosine_ops) "
                    f"WHERE model_name = '{escaped_model}' AND dims = {int(dims)}"
                )
            )

    def chunks_missing_embeddings(self, model_name: str) -> list[tuple[uuid.UUID, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text("""
                    SELECT c.chunk_id,
                           coalesce(c.context_prefix || E'\n', '') || c.raw_text AS text
                    FROM chunks c
                    LEFT JOIN chunk_embeddings e
                      ON e.chunk_id = c.chunk_id AND e.model_name = :model
                    WHERE e.chunk_id IS NULL
                    ORDER BY c.chunk_id
                """),
                {"model": model_name},
            ).all()
            return [(r.chunk_id, r.text) for r in rows]

    def all_chunks_for_embedding(self) -> list[tuple[uuid.UUID, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text("""
                    SELECT chunk_id,
                           coalesce(context_prefix || E'\n', '') || raw_text AS text
                    FROM chunks
                    ORDER BY chunk_id
                """)
            ).all()
            return [(r.chunk_id, r.text) for r in rows]

    def search(
        self,
        query: str,
        *,
        query_embedding: list[float] | None = None,
        embed_model: str | None = None,
        workspaces: Sequence[str] | None = None,
        source_types: Sequence[str] | None = None,
        max_visibility: str = "internal",
        only_current: bool = True,
        since: datetime | None = None,
        limit: int = 8,
        candidate_depth: int = 50,
    ) -> list[SearchHit]:
        """Hybrid search (lexical tsvector + identifier pg_trgm + pgvector) fused with RRF."""
        vis_list = allowed_visibilities(max_visibility)
        where_clauses = ["d.visibility = ANY(:vis)"]
        params: dict[str, Any] = {"vis": vis_list, "depth": candidate_depth}

        if only_current:
            where_clauses.append("d.valid_to IS NULL")
        if workspaces:
            where_clauses.append("d.workspace = ANY(:workspaces)")
            params["workspaces"] = list(workspaces)
        if source_types:
            where_clauses.append("d.source_type = ANY(:source_types)")
            params["source_types"] = list(source_types)
        if since is not None:
            where_clauses.append("d.source_updated_at >= :since")
            params["since"] = since

        where_sql = " AND ".join(where_clauses)
        ranked_lists: dict[str, list[str]] = {}

        with self._engine.connect() as conn:
            # 1. Lexical channel (Postgres tsvector)
            lex_rows = conn.execute(
                sa.text(f"""
                    SELECT c.chunk_id::text AS id
                    FROM chunks c
                    JOIN documents d ON d.doc_id = c.doc_id
                    WHERE {where_sql}
                      AND c.tsv @@ websearch_to_tsquery('english', :q)
                    ORDER BY ts_rank_cd(c.tsv, websearch_to_tsquery('english', :q)) DESC
                    LIMIT :depth
                """),
                {**params, "q": query},
            ).all()
            if lex_rows:
                ranked_lists["lexical"] = [r.id for r in lex_rows]

            # 2. Identifier channel (pg_trgm ILIKE on identifier-shaped tokens)
            idents = extract_identifiers(query)
            if idents:
                ident_conds = " OR ".join(f"c.raw_text ILIKE :id_{i}" for i in range(len(idents)))
                ident_params = {f"id_{i}": f"%{tok}%" for i, tok in enumerate(idents)}
                id_rows = conn.execute(
                    sa.text(f"""
                        SELECT c.chunk_id::text AS id
                        FROM chunks c
                        JOIN documents d ON d.doc_id = c.doc_id
                        WHERE {where_sql}
                          AND ({ident_conds})
                        ORDER BY d.source_updated_at DESC NULLS LAST
                        LIMIT :depth
                    """),
                    {**params, **ident_params},
                ).all()
                if id_rows:
                    ranked_lists["identifier"] = [r.id for r in id_rows]

            # 3. Dense vector channel (pgvector cosine distance)
            if query_embedding is not None and embed_model:
                dims = len(query_embedding)
                vec_lit = "[" + ",".join(f"{x:.8f}" for x in query_embedding) + "]"
                vec_rows = conn.execute(
                    sa.text(f"""
                        SELECT c.chunk_id::text AS id
                        FROM chunk_embeddings e
                        JOIN chunks c ON c.chunk_id = e.chunk_id
                        JOIN documents d ON d.doc_id = c.doc_id
                        WHERE {where_sql}
                          AND e.model_name = :embed_model
                          AND e.dims = :dims
                        ORDER BY (e.embedding::vector({int(dims)})) <=> CAST(:qvec AS vector({int(dims)})) ASC
                        LIMIT :depth
                    """),
                    {**params, "embed_model": embed_model, "dims": dims, "qvec": vec_lit},
                ).all()
                if vec_rows:
                    ranked_lists["vector"] = [r.id for r in vec_rows]

            fused = reciprocal_rank_fusion(ranked_lists)[:limit]
            if not fused:
                return []

            hit_ids = [uuid.UUID(cid) for cid, _, _ in fused]
            rows = conn.execute(
                sa.text("""
                    SELECT c.chunk_id::text AS chunk_id,
                           d.doc_id::text AS doc_id,
                           d.workspace, d.source_type, d.uri, d.title,
                           c.heading_path, c.line_start, c.line_end, c.raw_text,
                           d.source_updated_at, d.metadata
                    FROM chunks c
                    JOIN documents d ON d.doc_id = c.doc_id
                    WHERE c.chunk_id = ANY(:ids)
                """),
                {"ids": hit_ids},
            ).mappings().all()
            by_id = {r["chunk_id"]: r for r in rows}

            # 4. Staleness warnings for markdown docs whose linked code files moved ahead
            doc_ids = list({uuid.UUID(r["doc_id"]) for r in rows})
            stale_map = _compute_stale_warnings(conn, doc_ids)

        hits: list[SearchHit] = []
        for cid, score, channels in fused:
            row = by_id.get(cid)
            if not row:
                continue
            hits.append(
                SearchHit(
                    chunk_id=row["chunk_id"],
                    doc_id=row["doc_id"],
                    workspace=row["workspace"],
                    source_type=row["source_type"],
                    uri=row["uri"],
                    title=row["title"],
                    heading_path=list(row["heading_path"] or []),
                    line_start=row["line_start"],
                    line_end=row["line_end"],
                    raw_text=row["raw_text"],
                    rrf_score=round(score, 6),
                    matched_by=channels,
                    source_updated_at=(
                        row["source_updated_at"].isoformat() if row["source_updated_at"] else None
                    ),
                    stale_warnings=stale_map.get(row["doc_id"], []),
                    metadata=dict(row["metadata"] or {}),
                )
            )
        return hits

    def describe(self) -> dict[str, Any]:
        with self._engine.connect() as conn:
            ws_rows = conn.execute(
                sa.text("""
                    SELECT workspace, source_type, visibility,
                           count(*) AS docs,
                           max(source_updated_at) AS latest_update
                    FROM documents
                    WHERE valid_to IS NULL
                    GROUP BY 1, 2, 3
                    ORDER BY 1, 2, 3
                """)
            ).mappings().all()
            chunk_count = conn.execute(sa.text("SELECT count(*) FROM chunks")).scalar_one()
            emb_rows = conn.execute(
                sa.text("""
                    SELECT model_name, dims, count(*) AS embeddings
                    FROM chunk_embeddings
                    GROUP BY 1, 2
                    ORDER BY 1, 2
                """)
            ).mappings().all()
            ent_rows = conn.execute(
                sa.text("""
                    SELECT entity_type, count(*) AS count
                    FROM entities
                    GROUP BY 1
                    ORDER BY 2 DESC
                """)
            ).mappings().all()
            edge_rows = conn.execute(
                sa.text("""
                    SELECT rel_type, count(*) AS count
                    FROM edges
                    GROUP BY 1
                    ORDER BY 2 DESC
                """)
            ).mappings().all()
            cursors = conn.execute(
                sa.text("SELECT source_key, cursor_value, updated_at FROM sync_cursors ORDER BY 1")
            ).mappings().all()

        return {
            "workspaces": [
                {
                    "workspace": r["workspace"],
                    "source_type": r["source_type"],
                    "visibility": r["visibility"],
                    "docs": int(r["docs"]),
                    "latest_update": r["latest_update"].isoformat() if r["latest_update"] else None,
                }
                for r in ws_rows
            ],
            "chunks": int(chunk_count),
            "embeddings": [dict(r) for r in emb_rows],
            "entities": [dict(r) for r in ent_rows],
            "edges": [dict(r) for r in edge_rows],
            "cursors": [
                {
                    "source_key": r["source_key"],
                    "cursor_value": r["cursor_value"],
                    "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
                }
                for r in cursors
            ],
        }

    def impact(self, repo_name: str, changed_files: Sequence[str]) -> list[dict[str, Any]]:
        """Find doc sections and requirements impacted by ``changed_files`` in ``repo_name``."""
        if not changed_files:
            return []
        canonical_keys = [f"{repo_name}:{p}" for p in changed_files]
        # Also match suffix-only citations saved as unknown:<path> or repo:<path>
        basenames_or_paths = list(changed_files)
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text("""
                    SELECT DISTINCT
                           d.uri AS doc_uri,
                           d.title AS doc_title,
                           c.heading_path,
                           c.line_start,
                           c.line_end,
                           e.rel_type,
                           code_ent.canonical_key AS code_key,
                           d.source_updated_at
                    FROM entities code_ent
                    JOIN edges e ON (
                        (e.dst_entity_id = code_ent.entity_id AND e.rel_type = 'describes')
                        OR (e.src_entity_id = code_ent.entity_id AND e.rel_type IN ('implements', 'verifies'))
                    )
                    JOIN entities target_ent ON target_ent.entity_id = CASE
                        WHEN e.rel_type = 'describes' THEN e.src_entity_id
                        ELSE e.dst_entity_id
                    END
                    LEFT JOIN documents d ON d.doc_id = target_ent.doc_id
                    LEFT JOIN chunks c ON c.chunk_id = e.source_chunk_id
                    WHERE code_ent.entity_type = 'code_file'
                      AND (
                          code_ent.canonical_key = ANY(:keys)
                          OR (
                              code_ent.metadata->>'repo' IN (:repo, 'unknown')
                              AND code_ent.metadata->>'path' = ANY(:paths)
                          )
                      )
                    ORDER BY d.uri NULLS LAST, c.line_start NULLS LAST
                """),
                {"repo": repo_name, "keys": canonical_keys, "paths": basenames_or_paths},
            ).mappings().all()

        grouped: dict[tuple[str, tuple[str, ...], int | None], dict[str, Any]] = {}
        for r in rows:
            uri = r["doc_uri"] or "(unlinked requirement)"
            hp = tuple(r["heading_path"] or [])
            gk = (uri, hp, r["line_start"])
            if gk not in grouped:
                grouped[gk] = {
                    "doc_uri": uri,
                    "doc_title": r["doc_title"] or "",
                    "heading_path": list(hp),
                    "line_start": r["line_start"],
                    "line_end": r["line_end"],
                    "rel_type": r["rel_type"],
                    "matched_files": [],
                    "doc_updated_at": r["source_updated_at"].isoformat() if r["source_updated_at"] else None,
                }
            if r["code_key"] not in grouped[gk]["matched_files"]:
                grouped[gk]["matched_files"].append(r["code_key"])
        return list(grouped.values())

    def check(self, *, embed_model: str | None = None) -> dict[str, Any]:
        """Run deterministic link, citation, traceability, and embedding hygiene checks."""
        with self._engine.connect() as conn:
            broken_links = conn.execute(
                sa.text("""
                    SELECT src.canonical_key AS doc_uri,
                           c.line_start,
                           e.metadata->>'raw_target' AS target
                    FROM edges e
                    JOIN entities src ON src.entity_id = e.src_entity_id
                    LEFT JOIN chunks c ON c.chunk_id = e.source_chunk_id
                    WHERE e.rel_type = 'links_to'
                      AND coalesce(e.metadata->>'target_exists', 'false') = 'false'
                    ORDER BY 1, 2 NULLS LAST
                """)
            ).mappings().all()

            missing_code_cites = conn.execute(
                sa.text("""
                    SELECT src.canonical_key AS doc_uri,
                           c.line_start,
                           dst.canonical_key AS cited_code
                    FROM edges e
                    JOIN entities src ON src.entity_id = e.src_entity_id
                    JOIN entities dst ON dst.entity_id = e.dst_entity_id
                    LEFT JOIN chunks c ON c.chunk_id = e.source_chunk_id
                    WHERE e.rel_type = 'describes'
                      AND dst.entity_type = 'code_file'
                      AND coalesce(dst.metadata->>'exists', 'false') <> 'true'
                      AND NOT EXISTS (
                          SELECT 1 FROM entities real_ent
                          WHERE real_ent.entity_type = 'code_file'
                            AND coalesce(real_ent.metadata->>'exists', 'false') = 'true'
                            AND (
                                real_ent.metadata->>'path' = dst.metadata->>'path'
                                OR real_ent.metadata->>'path' LIKE '%/' || (dst.metadata->>'path')
                            )
                      )
                    ORDER BY 1, 2 NULLS LAST
                """)
            ).mappings().all()

            uncovered_reqs = conn.execute(
                sa.text("""
                    SELECT r.canonical_key AS req_id, r.name
                    FROM entities r
                    WHERE r.entity_type = 'requirement'
                      AND r.valid_to IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM edges e
                          WHERE e.dst_entity_id = r.entity_id
                            AND e.rel_type = 'implements'
                      )
                    ORDER BY 1
                """)
            ).mappings().all()

            missing_emb = 0
            if embed_model:
                missing_emb = conn.execute(
                    sa.text("""
                        SELECT count(*)
                        FROM chunks c
                        LEFT JOIN chunk_embeddings e
                          ON e.chunk_id = c.chunk_id AND e.model_name = :model
                        WHERE e.chunk_id IS NULL
                    """),
                    {"model": embed_model},
                ).scalar_one()

        return {
            "broken_markdown_links": [dict(r) for r in broken_links],
            "missing_code_citations": [dict(r) for r in missing_code_cites],
            "unimplemented_requirements": [dict(r) for r in uncovered_reqs],
            "chunks_missing_embeddings": int(missing_emb),
        }


def _compute_stale_warnings(conn: sa.Connection, doc_ids: list[uuid.UUID]) -> dict[str, list[str]]:
    """Return staleness warnings where linked code files have newer commits than the doc."""
    if not doc_ids:
        return {}
    rows = conn.execute(
        sa.text("""
            SELECT d.doc_id::text AS doc_id,
                   code_ent.canonical_key AS code_key,
                   max(mod.valid_from) AS latest_code_commit,
                   d.source_updated_at AS doc_updated_at
            FROM documents d
            JOIN entities doc_ent ON doc_ent.doc_id = d.doc_id
            JOIN edges desc_e ON desc_e.src_entity_id = doc_ent.entity_id
                              AND desc_e.rel_type = 'describes'
            JOIN entities code_ent ON code_ent.entity_id = desc_e.dst_entity_id
                                   AND code_ent.entity_type = 'code_file'
            JOIN edges mod ON mod.src_entity_id = code_ent.entity_id
                           AND mod.rel_type = 'modified_in'
            WHERE d.doc_id = ANY(:doc_ids)
              AND d.source_updated_at IS NOT NULL
            GROUP BY d.doc_id, code_ent.canonical_key, d.source_updated_at
            HAVING max(mod.valid_from) > d.source_updated_at
            ORDER BY max(mod.valid_from) DESC
        """),
        {"doc_ids": doc_ids},
    ).mappings().all()

    warnings: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        code_day = r["latest_code_commit"].date().isoformat()
        doc_day = r["doc_updated_at"].date().isoformat()
        warnings[r["doc_id"]].append(
            f"{r['code_key']} changed on {code_day} (doc last updated {doc_day})"
        )
    return dict(warnings)


def _json_dumps(data: dict[str, Any]) -> str:
    import json

    return json.dumps(data, default=str)
