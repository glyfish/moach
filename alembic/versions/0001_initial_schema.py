"""Initial moach schema: documents, chunks, embeddings, entities, edges, traces.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-13
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.execute("""
        CREATE TABLE documents (
            doc_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace         TEXT NOT NULL,
            source_type       TEXT NOT NULL,
            uri               TEXT NOT NULL UNIQUE,
            title             TEXT NOT NULL,
            content_hash      TEXT NOT NULL,
            visibility        TEXT NOT NULL DEFAULT 'internal',
            status            TEXT,
            valid_from        TIMESTAMPTZ,
            valid_to          TIMESTAMPTZ,
            superseded_by     UUID REFERENCES documents(doc_id) ON DELETE SET NULL,
            source_updated_at TIMESTAMPTZ,
            indexed_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            metadata          JSONB NOT NULL DEFAULT '{}'::jsonb,
            provenance        JSONB NOT NULL DEFAULT '{}'::jsonb
        )
    """)
    op.execute("CREATE INDEX idx_documents_workspace_type ON documents (workspace, source_type)")
    op.execute("CREATE INDEX idx_documents_visibility ON documents (visibility)")
    op.execute("CREATE INDEX idx_documents_valid_to ON documents (valid_to)")
    op.execute("CREATE INDEX idx_documents_metadata_gin ON documents USING gin (metadata)")

    op.execute("""
        CREATE TABLE chunks (
            chunk_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            doc_id         UUID NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
            chunk_index    INT NOT NULL,
            heading_path   TEXT[] NOT NULL DEFAULT '{}',
            line_start     INT,
            line_end       INT,
            raw_text       TEXT NOT NULL,
            context_prefix TEXT,
            content_hash   TEXT NOT NULL,
            tsv            TSVECTOR GENERATED ALWAYS AS (
                to_tsvector('english', coalesce(context_prefix, '') || ' ' || raw_text)
            ) STORED,
            metadata       JSONB NOT NULL DEFAULT '{}'::jsonb,
            UNIQUE (doc_id, chunk_index)
        )
    """)
    op.execute("CREATE INDEX idx_chunks_doc_id ON chunks (doc_id)")
    op.execute("CREATE INDEX idx_chunks_tsv_gin ON chunks USING gin (tsv)")
    op.execute("CREATE INDEX idx_chunks_raw_trgm ON chunks USING gin (raw_text gin_trgm_ops)")

    op.execute("""
        CREATE TABLE chunk_embeddings (
            chunk_id   UUID NOT NULL REFERENCES chunks(chunk_id) ON DELETE CASCADE,
            model_name TEXT NOT NULL,
            dims       INT NOT NULL,
            embedding  VECTOR NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (chunk_id, model_name)
        )
    """)
    op.execute("CREATE INDEX idx_chunk_embeddings_model_dims ON chunk_embeddings (model_name, dims)")

    op.execute("""
        CREATE TABLE entities (
            entity_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace     TEXT NOT NULL,
            entity_type   TEXT NOT NULL,
            canonical_key TEXT NOT NULL,
            name          TEXT NOT NULL,
            aliases       TEXT[] NOT NULL DEFAULT '{}',
            doc_id        UUID REFERENCES documents(doc_id) ON DELETE SET NULL,
            valid_from    TIMESTAMPTZ,
            valid_to      TIMESTAMPTZ,
            metadata      JSONB NOT NULL DEFAULT '{}'::jsonb,
            UNIQUE (workspace, entity_type, canonical_key)
        )
    """)
    op.execute("CREATE INDEX idx_entities_type_key ON entities (entity_type, canonical_key)")
    op.execute("CREATE INDEX idx_entities_doc_id ON entities (doc_id)")

    op.execute("""
        CREATE TABLE edges (
            edge_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            src_entity_id   UUID NOT NULL REFERENCES entities(entity_id) ON DELETE CASCADE,
            dst_entity_id   UUID NOT NULL REFERENCES entities(entity_id) ON DELETE CASCADE,
            rel_type        TEXT NOT NULL,
            valid_from      TIMESTAMPTZ,
            valid_to        TIMESTAMPTZ,
            source_chunk_id UUID REFERENCES chunks(chunk_id) ON DELETE SET NULL,
            metadata        JSONB NOT NULL DEFAULT '{}'::jsonb
        )
    """)
    op.execute("CREATE INDEX idx_edges_src_rel ON edges (src_entity_id, rel_type)")
    op.execute("CREATE INDEX idx_edges_dst_rel ON edges (dst_entity_id, rel_type)")
    op.execute(
        "CREATE UNIQUE INDEX uq_edges_src_dst_rel_chunk "
        "ON edges (src_entity_id, dst_entity_id, rel_type, coalesce(source_chunk_id, '00000000-0000-0000-0000-000000000000'::uuid))"
    )

    op.execute("""
        CREATE TABLE query_examples (
            example_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace   TEXT,
            question    TEXT NOT NULL,
            plan_json   JSONB NOT NULL,
            model_name  TEXT NOT NULL,
            embedding   VECTOR NOT NULL,
            verified_by TEXT,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)

    op.execute("""
        CREATE TABLE agent_traces (
            trace_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            operation        TEXT NOT NULL,
            workspace        TEXT,
            models           JSONB NOT NULL,
            question         TEXT NOT NULL,
            plan_json        JSONB,
            retrieval_debug  JSONB,
            retries          INT NOT NULL DEFAULT 0,
            tokens_in        INT,
            tokens_out       INT,
            stage_timings_ms JSONB,
            status           TEXT NOT NULL
        )
    """)
    op.execute("CREATE INDEX idx_agent_traces_created ON agent_traces (created_at DESC)")

    op.execute("""
        CREATE TABLE sync_cursors (
            source_key   TEXT PRIMARY KEY,
            cursor_value TEXT NOT NULL,
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS sync_cursors")
    op.execute("DROP TABLE IF EXISTS agent_traces")
    op.execute("DROP TABLE IF EXISTS query_examples")
    op.execute("DROP TABLE IF EXISTS edges")
    op.execute("DROP TABLE IF EXISTS entities")
    op.execute("DROP TABLE IF EXISTS chunk_embeddings")
    op.execute("DROP TABLE IF EXISTS chunks")
    op.execute("DROP TABLE IF EXISTS documents")
