"""Command-line interface for moach (Slice 1: sync, describe, search, impact, check, reembed)."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from moach.config import get_settings, load_sources_config
from moach.db.store import DocumentStore
from moach.embeddings import EmbeddingClient
from moach.repos.git_provider import LocalGitProvider
from moach.sync import reembed_all, sync_all


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="moach",
        description="Qwen-managed hybrid knowledge, metadata, and traceability agent",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="Incrementally sync configured workspaces into Postgres")
    p_sync.add_argument("--workspace", help="Only sync one named workspace")
    p_sync.add_argument("--skip-embed", action="store_true", help="Skip generating vector embeddings")
    p_sync.add_argument("--force", action="store_true", help="Re-parse and rewrite markdown docs even if unchanged")
    p_sync.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_reembed = sub.add_parser("reembed", help="Re-embed all chunks with a chosen embedding model")
    p_reembed.add_argument("--model", help="Override MOACH_EMBED_MODEL")
    p_reembed.add_argument("--dims", type=int, help="Override MOACH_EMBED_DIMS")

    p_desc = sub.add_parser("describe", help="Summarize workspaces, chunks, embeddings, entities, and edges")
    p_desc.add_argument("--json", action="store_true", dest="as_json")

    p_search = sub.add_parser("search", help="Run deterministic hybrid search (lexical + trigram + vector RRF)")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--workspace", action="append", help="Filter by workspace (repeatable)")
    p_search.add_argument("--source-type", action="append", help="Filter by source_type (repeatable)")
    p_search.add_argument("--limit", type=int, default=8)
    p_search.add_argument("--no-vector", action="store_true", help="Run lexical + identifier channels only")
    p_search.add_argument("--json", action="store_true", dest="as_json")

    p_impact = sub.add_parser("impact", help="Find doc/requirement sections affected by git changes")
    p_impact.add_argument("repo", help="Configured repo name (e.g. yada, meida)")
    p_impact.add_argument("git_ref", nargs="?", default="working", help="working | staged | SHA | BASE..HEAD")
    p_impact.add_argument("--json", action="store_true", dest="as_json")

    p_check = sub.add_parser("check", help="Run deterministic link, citation, and traceability checks")
    p_check.add_argument("--json", action="store_true", dest="as_json")

    return parser


def _resolve_repo_path(repo_name: str) -> Path:
    cfg = load_sources_config()
    for ws in cfg.workspaces.values():
        for loader in ws.loaders:
            for r in loader.repos:
                if r.name == repo_name:
                    return cfg.resolve_path(r.path)
            if loader.name == repo_name and loader.path:
                return cfg.resolve_path(loader.path)
    raise SystemExit(f"Unknown repo {repo_name!r} in {cfg.base_dir / 'sources.yaml'}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    settings = get_settings()

    if args.command == "sync":
        report = sync_all(
            workspace_filter=args.workspace,
            skip_embed=args.skip_embed,
            force=args.force,
        )
        if args.as_json:
            print(json.dumps(asdict(report), indent=2))
        else:
            for ws, stats in report.workspaces.items():
                print(
                    f"[{ws}] docs: +{stats['docs_updated']} updated, "
                    f"{stats['docs_unchanged']} unchanged, -{stats['docs_removed']} removed | "
                    f"chunks: {stats['chunks_written']} | entities: {stats['entities_upserted']} | "
                    f"edges: {stats['edges_upserted']}"
                )
            print(f"Embeddings written ({settings.embed_model}): {report.embeddings_written}")
            for err in report.errors:
                print(f"ERROR: {err}", file=sys.stderr)
        return 0 if not report.errors else 1

    if args.command == "reembed":
        count = reembed_all(model=args.model, dims=args.dims)
        print(f"Re-embedded {count} chunks with {args.model or settings.embed_model}.")
        return 0

    store = DocumentStore()

    if args.command == "describe":
        info = store.describe()
        if args.as_json:
            print(json.dumps(info, indent=2))
        else:
            print("Workspaces:")
            for row in info["workspaces"]:
                print(
                    f"  {row['workspace']:14s} {row['source_type']:12s} "
                    f"({row['visibility']})  {row['docs']:4d} docs  latest={row['latest_update'] or '-'}"
                )
            print(f"\nChunks: {info['chunks']}")
            print("Embeddings:", info["embeddings"] or "none")
            print("Entities:", {e["entity_type"]: e["count"] for e in info["entities"]})
            print("Edges:", {e["rel_type"]: e["count"] for e in info["edges"]})
        return 0

    if args.command == "search":
        qvec = None
        embed_model = None
        if not args.no_vector:
            embedder = EmbeddingClient(settings=settings)
            qvec = embedder.embed_one(args.query)
            embed_model = embedder.model
        hits = store.search(
            args.query,
            query_embedding=qvec,
            embed_model=embed_model,
            workspaces=args.workspace,
            source_types=args.source_type,
            limit=args.limit,
        )
        if args.as_json:
            print(json.dumps([asdict(h) for h in hits], indent=2))
        else:
            if not hits:
                print("No matches.")
                return 0
            for idx, h in enumerate(hits, 1):
                loc = f"L{h.line_start}-{h.line_end}" if h.line_start else ""
                heading = " > ".join(h.heading_path)
                print(f"{idx}. [{h.rrf_score:.4f} via {','.join(h.matched_by)}] {h.uri} {loc}")
                if heading:
                    print(f"   {h.title} :: {heading}")
                else:
                    print(f"   {h.title}")
                for warn in h.stale_warnings[:2]:
                    print(f"   STALE_WARNING: {warn}")
                snippet = " ".join(h.raw_text.split())[:220]
                print(f"   {snippet}...")
        return 0

    if args.command == "impact":
        repo_path = _resolve_repo_path(args.repo)
        provider = LocalGitProvider(args.repo, repo_path)
        changed = provider.diff_files(args.git_ref)
        impacts = store.impact(args.repo, changed)
        if args.as_json:
            print(json.dumps({"repo": args.repo, "git_ref": args.git_ref, "changed_files": changed, "impacted": impacts}, indent=2))
        else:
            print(f"{args.repo} ({args.git_ref}): {len(changed)} changed file(s) -> {len(impacts)} impacted section(s)")
            for item in impacts:
                loc = f"L{item['line_start']}-{item['line_end']}" if item["line_start"] else ""
                heading = " > ".join(item["heading_path"])
                print(f"  - {item['doc_uri']} {loc} ({heading or item['doc_title']}) <- {', '.join(item['matched_files'])}")
        return 0

    if args.command == "check":
        result = store.check(embed_model=settings.embed_model)
        if args.as_json:
            print(json.dumps(result, indent=2))
        else:
            print(f"Broken markdown links:       {len(result['broken_markdown_links'])}")
            for b in result["broken_markdown_links"][:15]:
                print(f"  - {b['doc_uri']} L{b['line_start']}: {b['target']}")
            print(f"Missing code citations:      {len(result['missing_code_citations'])}")
            for m in result["missing_code_citations"][:15]:
                print(f"  - {m['doc_uri']} L{m['line_start']}: {m['cited_code']}")
            print(f"Unimplemented requirements:  {len(result['unimplemented_requirements'])}")
            for u in result["unimplemented_requirements"][:15]:
                print(f"  - {u['req_id']} ({u['name']})")
            print(f"Chunks missing embeddings:   {result['chunks_missing_embeddings']}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
