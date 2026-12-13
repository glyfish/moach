"""Shared ingestion dataclasses returned by all pluggable loaders."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class IngestedChunk:
    chunk_index: int
    raw_text: str
    heading_path: list[str] = field(default_factory=list)
    line_start: int | None = None
    line_end: int | None = None
    context_prefix: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def content_hash(self) -> str:
        prefix = self.context_prefix or ""
        return sha256_text(f"{prefix}\n{self.raw_text}")


@dataclass
class IngestedDocument:
    workspace: str
    source_type: str
    uri: str
    title: str
    content_hash: str
    visibility: str = "internal"
    status: str | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    source_updated_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    chunks: list[IngestedChunk] = field(default_factory=list)


@dataclass
class IngestedEntity:
    workspace: str
    entity_type: str
    canonical_key: str
    name: str
    aliases: list[str] = field(default_factory=list)
    doc_uri: str | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class IngestedEdge:
    src_workspace: str
    src_type: str
    src_key: str
    dst_workspace: str
    dst_type: str
    dst_key: str
    rel_type: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    source_doc_uri: str | None = None
    source_chunk_index: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class LoadBatch:
    documents: list[IngestedDocument] = field(default_factory=list)
    entities: list[IngestedEntity] = field(default_factory=list)
    edges: list[IngestedEdge] = field(default_factory=list)
    active_doc_uris: set[str] | None = None
    cursor_updates: dict[str, str] = field(default_factory=dict)
