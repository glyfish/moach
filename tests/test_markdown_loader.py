from __future__ import annotations

from pathlib import Path

from moach.loaders.markdown import load_markdown_tree, parse_markdown_sections


SAMPLE_MD = """---
title: Yada Auth Design
status: current
tags: [auth, mcp]
---
# Yada Auth Design

Intro overview citing `yada/apps/core/identity.py:114` and [other](other.md).

## Middleware

Auth runs inside `mcp_server/request_log.py` and links to [missing](missing.md).
Ignore template paths like `api/views/{id}.json` or `lib/models/{var,vecm}.py`.

```python
# Code fence headings & links must be ignored
## Not A Heading
[fake](fake.md)
```

### Revocation

Tokens are hashed via SHA-256.
"""


def test_parse_markdown_sections_ignores_fences() -> None:
    title, fm, chunks = parse_markdown_sections(SAMPLE_MD, "yada/auth.md")
    assert title == "Yada Auth Design"
    assert fm["status"] == "current"
    assert [c.heading_path for c in chunks] == [
        [],
        ["Middleware"],
        ["Middleware", "Revocation"],
    ]
    assert "Not A Heading" in chunks[1].raw_text


def test_load_markdown_tree_edges_and_exclusions(tmp_path: Path) -> None:
    (tmp_path / "yada").mkdir()
    (tmp_path / "research").mkdir()
    (tmp_path / "yada" / "auth.md").write_text(SAMPLE_MD)
    (tmp_path / "yada" / "other.md").write_text("# Other\n\nBody.\n")
    (tmp_path / "research" / "private.md").write_text("# Secret\n\nNever index.\n")

    batch = load_markdown_tree(
        workspace="engineering",
        visibility="internal",
        source_name="sefer",
        root=tmp_path,
        exclude=("research/**",),
    )

    uris = {d.uri for d in batch.documents}
    assert uris == {"sefer:yada/auth.md", "sefer:yada/other.md"}
    assert all("research" not in u for u in uris)

    link_edges = [e for e in batch.edges if e.rel_type == "links_to"]
    by_target = {e.dst_key: e.metadata["target_exists"] for e in link_edges}
    assert by_target["sefer:yada/other.md"] is True
    assert by_target["sefer:yada/missing.md"] is False
    assert "sefer:yada/fake.md" not in by_target

    code_edges = [e for e in batch.edges if e.rel_type == "describes"]
    code_keys = {e.dst_key for e in code_edges}
    assert "yada:apps/core/identity.py" in code_keys
    assert "yada:mcp_server/request_log.py" in code_keys
    assert all("{" not in k for k in code_keys)
