"""Section-aware Markdown loader.

Parses Markdown into ``##`` / ``###`` sections (splitting oversized sections on
paragraph boundaries), extracts optional YAML front matter, relative Markdown
links (``links_to`` edges), and backticked code-path citations (``describes``
edges). Imposes no rigid folder allowlist or mandatory front matter.
"""
from __future__ import annotations

import posixpath
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import yaml

from moach.loaders.base import (
    IngestedChunk,
    IngestedDocument,
    IngestedEdge,
    IngestedEntity,
    LoadBatch,
    sha256_text,
)
from moach.repos.git_provider import LocalGitProvider, is_denied_path

FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
MD_LINK_RE = re.compile(r"(?<!\!)(?<!`)\[([^\]]+)\]\(([^)]+)\)(?!`)")
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
STATUS_LINE_RE = re.compile(r"^\s*(?:>\s*)?\*\*Status:?\*\*\s*(.+)$", re.I)
CODE_EXT_RE = re.compile(r"\.(py|sql|js|ts|tsx|jsx|sh|toml|ya?ml|json|ini|cfg|rb|go|rs|java)$", re.I)
KNOWN_REPOS = ("meida", "yada", "alef", "navi", "sefer", "moach")

MAX_CHUNK_CHARS = 8_000


def parse_front_matter(text: str) -> tuple[dict[str, Any], int]:
    """Parse optional YAML front matter at top of file.

    Returns ``(front_matter_dict, body_start_line_0based)``. Never raises on
    malformed YAML — degrades gracefully to empty metadata.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, 0
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            raw = "\n".join(lines[1:idx])
            try:
                parsed = yaml.safe_load(raw)
                if isinstance(parsed, dict):
                    return parsed, idx + 1
            except yaml.YAMLError:
                return {}, idx + 1
            return {}, idx + 1
    return {}, 0


def _split_long_section(
    raw_text: str,
    heading_path: list[str],
    line_start: int,
    line_end: int,
) -> list[IngestedChunk]:
    if len(raw_text) <= MAX_CHUNK_CHARS:
        return [
            IngestedChunk(
                chunk_index=0,
                raw_text=raw_text,
                heading_path=heading_path,
                line_start=line_start,
                line_end=line_end,
            )
        ]

    paragraphs = raw_text.split("\n\n")
    parts: list[IngestedChunk] = []
    buf: list[str] = []
    buf_len = 0
    cur_start = line_start

    for para in paragraphs:
        para_len = len(para)
        if buf and buf_len + para_len + 2 > MAX_CHUNK_CHARS:
            joined = "\n\n".join(buf)
            line_span = joined.count("\n")
            parts.append(
                IngestedChunk(
                    chunk_index=0,
                    raw_text=joined,
                    heading_path=heading_path,
                    line_start=cur_start,
                    line_end=min(line_end, cur_start + line_span),
                    metadata={"part": len(parts) + 1},
                )
            )
            cur_start = min(line_end, cur_start + line_span + 2)
            buf = [para]
            buf_len = para_len
        else:
            buf.append(para)
            buf_len += para_len + 2

    if buf:
        joined = "\n\n".join(buf)
        parts.append(
            IngestedChunk(
                chunk_index=0,
                raw_text=joined,
                heading_path=heading_path,
                line_start=cur_start,
                line_end=line_end,
                metadata={"part": len(parts) + 1} if parts else {},
            )
        )
    return parts


def parse_markdown_sections(text: str, rel_path: str) -> tuple[str, dict[str, Any], list[IngestedChunk]]:
    """Split a Markdown file into section-aware chunks with line ranges."""
    fm, start_idx = parse_front_matter(text)
    lines = text.splitlines()

    title = str(fm.get("title") or "").strip()
    h2: str | None = None
    h3: str | None = None
    in_fence = False
    fence_char = ""

    raw_sections: list[tuple[list[str], int, int, list[str]]] = []
    cur_path: list[str] = []
    cur_start = start_idx + 1
    cur_lines: list[str] = []

    for i in range(start_idx, len(lines)):
        line = lines[i]
        lineno = i + 1
        fm_match = FENCE_RE.match(line)
        if fm_match:
            ch = fm_match.group(1)[0]
            if not in_fence:
                in_fence, fence_char = True, ch
            elif ch == fence_char:
                in_fence = False
            cur_lines.append(line)
            continue

        if not in_fence:
            hm = HEADING_RE.match(line)
            if hm:
                level = len(hm.group(1))
                heading_text = hm.group(2).strip()
                if level == 1:
                    if not title:
                        title = heading_text
                    cur_lines.append(line)
                    continue
                # Flush previous section before starting a new ## or ### section.
                if cur_lines and any(ln.strip() for ln in cur_lines):
                    raw_sections.append((list(cur_path), cur_start, lineno - 1, cur_lines))
                if level == 2:
                    h2 = heading_text
                    h3 = None
                    cur_path = [h2]
                else:
                    h3 = heading_text
                    cur_path = [h2, h3] if h2 else [h3]
                cur_start = lineno
                cur_lines = [line]
                continue

        cur_lines.append(line)

    if cur_lines and any(ln.strip() for ln in cur_lines):
        raw_sections.append((list(cur_path), cur_start, len(lines), cur_lines))

    if not title:
        title = Path(rel_path).stem.replace("-", " ").replace("_", " ")

    chunks: list[IngestedChunk] = []
    for heading_path, l_start, l_end, sec_lines in raw_sections:
        body = "\n".join(sec_lines).strip()
        if not body:
            continue
        for part in _split_long_section(body, heading_path, l_start, l_end):
            part.chunk_index = len(chunks)
            chunks.append(part)

    if not chunks:
        chunks.append(
            IngestedChunk(
                chunk_index=0,
                raw_text=text.strip() or title,
                heading_path=[],
                line_start=1,
                line_end=max(1, len(lines)),
            )
        )

    return title, fm, chunks


def _infer_status(fm: dict[str, Any], text: str) -> str | None:
    if fm.get("status"):
        return str(fm["status"]).strip().lower()
    for line in text.splitlines()[:40]:
        m = STATUS_LINE_RE.match(line)
        if m:
            raw = m.group(1).strip().lower()
            for token in ("proposed", "active", "in progress", "deferred", "complete", "done", "historical", "superseded"):
                if token in raw:
                    return "active" if token == "in progress" else ("done" if token == "complete" else token)
            return raw[:40]
    return None


def _parse_optional_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).strip())
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _extract_links_and_citations(
    chunk: IngestedChunk,
    source_name: str,
    rel_path: str,
    default_repo_hint: str | None,
) -> tuple[list[tuple[str, str]], list[tuple[str | None, str]]]:
    """Return ``(relative_md_links, code_path_citations)`` outside code fences."""
    md_links: list[tuple[str, str]] = []
    code_cites: list[tuple[str | None, str]] = []

    doc_dir = posixpath.dirname(rel_path)
    in_fence = False
    fence_char = ""
    for line in chunk.raw_text.splitlines():
        fm = FENCE_RE.match(line)
        if fm:
            ch = fm.group(1)[0]
            if not in_fence:
                in_fence, fence_char = True, ch
            elif ch == fence_char:
                in_fence = False
            continue
        if in_fence:
            continue

        for m in MD_LINK_RE.finditer(line):
            target = m.group(2).strip()
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.partition("#")[0]
            if not path_part or not path_part.endswith(".md"):
                continue
            resolved = posixpath.normpath(posixpath.join(doc_dir, path_part))
            if not resolved.startswith(".."):
                md_links.append((target, resolved))

        for m in BACKTICK_RE.finditer(line):
            token = m.group(1).strip()
            if any(ch in token for ch in (" ", "*", "{", "}", "<", ">", "$")) or len(token) < 4:
                continue
            # Strip trailing :line or #anchor
            clean = re.sub(r"[:#].*$", "", token)
            while clean.startswith("./"):
                clean = clean[2:]
            clean = clean.lstrip("/")
            if not clean or clean.endswith(".md") or "/" not in clean:
                continue
            if not CODE_EXT_RE.search(clean):
                continue
            parts = clean.split("/", 1)
            if parts[0] in KNOWN_REPOS:
                code_cites.append((parts[0], parts[1]))
            else:
                code_cites.append((default_repo_hint, clean))

    return md_links, code_cites


def load_markdown_tree(
    *,
    workspace: str,
    visibility: str,
    source_name: str,
    root: Path,
    exclude: Sequence[str] = (),
) -> LoadBatch:
    """Load all Markdown files under ``root`` into a ``LoadBatch``."""
    provider = LocalGitProvider(source_name, root)
    all_files = provider.list_files(exclude=exclude)
    md_files = [p for p in all_files if p.endswith(".md") and not is_denied_path(p, exclude)]

    # Include untracked non-denied markdown files in local working tree too so newly
    # authored docs are immediately searchable before committing.
    if root.exists():
        seen = set(md_files)
        for p in root.rglob("*.md"):
            rel = p.relative_to(root).as_posix()
            if rel not in seen and not is_denied_path(rel, exclude):
                md_files.append(rel)
                seen.add(rel)
        md_files.sort()

    batch = LoadBatch(active_doc_uris=set())
    md_set = set(md_files)

    for rel_path in md_files:
        full_path = root / rel_path
        if not full_path.is_file():
            continue
        text = full_path.read_text(encoding="utf-8", errors="replace")
        title, fm, chunks = parse_markdown_sections(text, rel_path)
        uri = f"{source_name}:{rel_path}"
        batch.active_doc_uris.add(uri)

        git_dt = provider.file_last_commit_date(rel_path)
        fs_dt = datetime.fromtimestamp(full_path.stat().st_mtime, tz=timezone.utc)
        source_updated = max(git_dt, fs_dt) if git_dt else fs_dt

        top_folder = rel_path.split("/", 1)[0] if "/" in rel_path else "(root)"
        repo_hint = top_folder if top_folder in KNOWN_REPOS and top_folder != source_name else None

        doc_meta: dict[str, Any] = {
            "source": source_name,
            "path": rel_path,
            "folder": top_folder,
            "tags": fm.get("tags", []) if isinstance(fm.get("tags"), list) else [],
        }
        if fm.get("type"):
            doc_meta["doc_type"] = str(fm["type"])
        if fm.get("repos"):
            doc_meta["repos"] = fm["repos"]

        doc = IngestedDocument(
            workspace=workspace,
            source_type="markdown",
            uri=uri,
            title=title,
            content_hash=sha256_text(text),
            visibility=str(fm.get("visibility") or visibility),
            status=_infer_status(fm, text),
            valid_from=_parse_optional_dt(fm.get("valid_from")),
            valid_to=_parse_optional_dt(fm.get("valid_to")),
            source_updated_at=source_updated,
            metadata=doc_meta,
            provenance={"source": source_name, "abs_path": str(full_path), "rel_path": rel_path},
            chunks=chunks,
        )
        batch.documents.append(doc)

        # Canonical doc entity
        batch.entities.append(
            IngestedEntity(
                workspace=workspace,
                entity_type="doc",
                canonical_key=uri,
                name=title,
                aliases=[rel_path, Path(rel_path).name],
                doc_uri=uri,
                valid_from=doc.valid_from,
                valid_to=doc.valid_to,
                metadata={"path": rel_path, "status": doc.status},
            )
        )

        # Extract relative markdown links and backticked code path citations
        for chunk in chunks:
            md_links, code_cites = _extract_links_and_citations(
                chunk, source_name, rel_path, repo_hint
            )
            for raw_target, resolved_rel in md_links:
                dst_uri = f"{source_name}:{resolved_rel}"
                batch.entities.append(
                    IngestedEntity(
                        workspace=workspace,
                        entity_type="doc",
                        canonical_key=dst_uri,
                        name=Path(resolved_rel).name,
                        metadata={"path": resolved_rel, "exists": resolved_rel in md_set},
                    )
                )
                batch.edges.append(
                    IngestedEdge(
                        src_workspace=workspace,
                        src_type="doc",
                        src_key=uri,
                        dst_workspace=workspace,
                        dst_type="doc",
                        dst_key=dst_uri,
                        rel_type="links_to",
                        source_doc_uri=uri,
                        source_chunk_index=chunk.chunk_index,
                        metadata={"raw_target": raw_target, "target_exists": resolved_rel in md_set},
                    )
                )

            for cited_repo, cited_path in code_cites:
                key = f"{cited_repo}:{cited_path}" if cited_repo else f"unknown:{cited_path}"
                batch.entities.append(
                    IngestedEntity(
                        workspace=workspace,
                        entity_type="code_file",
                        canonical_key=key,
                        name=Path(cited_path).name,
                        metadata={"repo": cited_repo, "path": cited_path},
                    )
                )
                batch.edges.append(
                    IngestedEdge(
                        src_workspace=workspace,
                        src_type="doc",
                        src_key=uri,
                        dst_workspace=workspace,
                        dst_type="code_file",
                        dst_key=key,
                        rel_type="describes",
                        source_doc_uri=uri,
                        source_chunk_index=chunk.chunk_index,
                        metadata={"cited_repo": cited_repo, "cited_path": cited_path},
                    )
                )

    return batch
