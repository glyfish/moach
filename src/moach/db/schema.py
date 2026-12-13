"""SQLAlchemy Core table definitions matching alembic/versions/0001_initial_schema.py."""
from __future__ import annotations

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID

metadata = sa.MetaData()

documents = sa.Table(
    "documents",
    metadata,
    sa.Column("doc_id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
    sa.Column("workspace", sa.Text, nullable=False),
    sa.Column("source_type", sa.Text, nullable=False),
    sa.Column("uri", sa.Text, nullable=False, unique=True),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("content_hash", sa.Text, nullable=False),
    sa.Column("visibility", sa.Text, nullable=False, server_default=sa.text("'internal'")),
    sa.Column("status", sa.Text, nullable=True),
    sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
    sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
    sa.Column("superseded_by", UUID(as_uuid=True), sa.ForeignKey("documents.doc_id", ondelete="SET NULL"), nullable=True),
    sa.Column("source_updated_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("provenance", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
)

chunks = sa.Table(
    "chunks",
    metadata,
    sa.Column("chunk_id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
    sa.Column("doc_id", UUID(as_uuid=True), sa.ForeignKey("documents.doc_id", ondelete="CASCADE"), nullable=False),
    sa.Column("chunk_index", sa.Integer, nullable=False),
    sa.Column("heading_path", ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("line_start", sa.Integer, nullable=True),
    sa.Column("line_end", sa.Integer, nullable=True),
    sa.Column("raw_text", sa.Text, nullable=False),
    sa.Column("context_prefix", sa.Text, nullable=True),
    sa.Column("content_hash", sa.Text, nullable=False),
    sa.Column("tsv", TSVECTOR, sa.Computed("to_tsvector('english', coalesce(context_prefix, '') || ' ' || raw_text)", persisted=True)),
    sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.UniqueConstraint("doc_id", "chunk_index"),
)

chunk_embeddings = sa.Table(
    "chunk_embeddings",
    metadata,
    sa.Column("chunk_id", UUID(as_uuid=True), sa.ForeignKey("chunks.chunk_id", ondelete="CASCADE"), primary_key=True),
    sa.Column("model_name", sa.Text, primary_key=True),
    sa.Column("dims", sa.Integer, nullable=False),
    sa.Column("embedding", Vector(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
)

entities = sa.Table(
    "entities",
    metadata,
    sa.Column("entity_id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
    sa.Column("workspace", sa.Text, nullable=False),
    sa.Column("entity_type", sa.Text, nullable=False),
    sa.Column("canonical_key", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("aliases", ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'")),
    sa.Column("doc_id", UUID(as_uuid=True), sa.ForeignKey("documents.doc_id", ondelete="SET NULL"), nullable=True),
    sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
    sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
    sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.UniqueConstraint("workspace", "entity_type", "canonical_key"),
)

edges = sa.Table(
    "edges",
    metadata,
    sa.Column("edge_id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
    sa.Column("src_entity_id", UUID(as_uuid=True), sa.ForeignKey("entities.entity_id", ondelete="CASCADE"), nullable=False),
    sa.Column("dst_entity_id", UUID(as_uuid=True), sa.ForeignKey("entities.entity_id", ondelete="CASCADE"), nullable=False),
    sa.Column("rel_type", sa.Text, nullable=False),
    sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
    sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
    sa.Column("source_chunk_id", UUID(as_uuid=True), sa.ForeignKey("chunks.chunk_id", ondelete="SET NULL"), nullable=True),
    sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
)

query_examples = sa.Table(
    "query_examples",
    metadata,
    sa.Column("example_id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
    sa.Column("workspace", sa.Text, nullable=True),
    sa.Column("question", sa.Text, nullable=False),
    sa.Column("plan_json", JSONB, nullable=False),
    sa.Column("model_name", sa.Text, nullable=False),
    sa.Column("embedding", Vector(), nullable=False),
    sa.Column("verified_by", sa.Text, nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
)

agent_traces = sa.Table(
    "agent_traces",
    metadata,
    sa.Column("trace_id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    sa.Column("operation", sa.Text, nullable=False),
    sa.Column("workspace", sa.Text, nullable=True),
    sa.Column("models", JSONB, nullable=False),
    sa.Column("question", sa.Text, nullable=False),
    sa.Column("plan_json", JSONB, nullable=True),
    sa.Column("retrieval_debug", JSONB, nullable=True),
    sa.Column("retries", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("tokens_in", sa.Integer, nullable=True),
    sa.Column("tokens_out", sa.Integer, nullable=True),
    sa.Column("stage_timings_ms", JSONB, nullable=True),
    sa.Column("status", sa.Text, nullable=False),
)

sync_cursors = sa.Table(
    "sync_cursors",
    metadata,
    sa.Column("source_key", sa.Text, primary_key=True),
    sa.Column("cursor_value", sa.Text, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
)
