"""Deterministic code inventory & trace-comment loader.

Indexes tracked file paths, top-level Python AST symbols, and explicit trace
comments (``# @doc ...``, ``# @req ...``, ``# @implements ...``,
``# @verifies ...``) into ``entities`` and ``edges`` without storing full source
code in Postgres.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from moach.loaders.base import IngestedEdge, IngestedEntity, LoadBatch
from moach.repos.git_provider import LocalGitProvider

TRACE_TAG_RE = re.compile(
    r"(?:#|--|//)\s*@(doc|req|implements|verifies)\s+([A-Za-z0-9_./:-]+)",
    re.I,
)
SCANNABLE_EXTS = {".py", ".sql", ".js", ".ts", ".tsx", ".jsx", ".sh", ".rb", ".go", ".rs"}


def _is_test_file(rel_path: str) -> bool:
    parts = rel_path.lower().split("/")
    name = parts[-1]
    return "tests" in parts or name.startswith("test_") or name.endswith("_test.py")


def load_code_traces(
    *,
    workspace: str,
    repo_name: str,
    repo_path: Path,
    doc_source_name: str = "sefer",
) -> LoadBatch:
    """Scan tracked files in ``repo_path`` for file/symbol entities and trace edges."""
    provider = LocalGitProvider(repo_name, repo_path)
    files = provider.list_files()
    head = provider.head_sha()
    batch = LoadBatch()

    for rel_path in files:
        file_key = f"{repo_name}:{rel_path}"
        batch.entities.append(
            IngestedEntity(
                workspace=workspace,
                entity_type="code_file",
                canonical_key=file_key,
                name=Path(rel_path).name,
                aliases=[rel_path],
                metadata={
                    "repo": repo_name,
                    "path": rel_path,
                    "exists": True,
                    "git_sha": head,
                },
            )
        )

        suffix = Path(rel_path).suffix.lower()
        if suffix not in SCANNABLE_EXTS:
            continue
        full = repo_path / rel_path
        try:
            source = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        # 1. Extract top-level Python symbols via AST
        if suffix == ".py":
            try:
                tree = ast.parse(source, filename=rel_path)
            except SyntaxError:
                tree = None
            if tree is not None:
                for node in tree.body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        sym_key = f"{repo_name}:{rel_path}:{node.name}"
                        kind = "class" if isinstance(node, ast.ClassDef) else "function"
                        batch.entities.append(
                            IngestedEntity(
                                workspace=workspace,
                                entity_type="code_symbol",
                                canonical_key=sym_key,
                                name=node.name,
                                metadata={
                                    "repo": repo_name,
                                    "path": rel_path,
                                    "kind": kind,
                                    "line_start": node.lineno,
                                    "line_end": getattr(node, "end_lineno", node.lineno),
                                },
                            )
                        )
                        batch.edges.append(
                            IngestedEdge(
                                src_workspace=workspace,
                                src_type="code_symbol",
                                src_key=sym_key,
                                dst_workspace=workspace,
                                dst_type="code_file",
                                dst_key=file_key,
                                rel_type="defined_in",
                            )
                        )

        # 2. Extract explicit trace comments (# @doc, # @req, # @implements, # @verifies)
        is_test = _is_test_file(rel_path)
        for lineno, line in enumerate(source.splitlines(), 1):
            for match in TRACE_TAG_RE.finditer(line):
                tag = match.group(1).lower()
                target = match.group(2).strip()
                if tag == "doc":
                    clean = target.removeprefix(f"{doc_source_name}/")
                    doc_key = f"{doc_source_name}:{clean}"
                    batch.entities.append(
                        IngestedEntity(
                            workspace=workspace,
                            entity_type="doc",
                            canonical_key=doc_key,
                            name=Path(clean).name,
                            metadata={"path": clean},
                        )
                    )
                    batch.edges.append(
                        IngestedEdge(
                            src_workspace=workspace,
                            src_type="doc",
                            src_key=doc_key,
                            dst_workspace=workspace,
                            dst_type="code_file",
                            dst_key=file_key,
                            rel_type="describes",
                            metadata={"trace_line": lineno, "from_comment": True},
                        )
                    )
                else:
                    rel_type = "verifies" if (tag == "verifies" or (tag == "req" and is_test)) else "implements"
                    batch.entities.append(
                        IngestedEntity(
                            workspace=workspace,
                            entity_type="requirement",
                            canonical_key=target,
                            name=target,
                            metadata={"referenced_by_code": True},
                        )
                    )
                    batch.edges.append(
                        IngestedEdge(
                            src_workspace=workspace,
                            src_type="code_file",
                            src_key=file_key,
                            dst_workspace=workspace,
                            dst_type="requirement",
                            dst_key=target,
                            rel_type=rel_type,
                            metadata={"trace_line": lineno, "tag": tag},
                        )
                    )

    return batch
