from __future__ import annotations

import subprocess
from pathlib import Path

from moach.loaders.code_traces import load_code_traces


def test_code_traces_extracts_ast_and_requirement_edges(tmp_path: Path) -> None:
    repo = tmp_path / "trading"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "sql").mkdir()

    (repo / "src" / "risk.py").write_text(
        "# @doc trading/risk-spec.md\n"
        "# @implements REQ-RISK-04\n"
        "class DrawdownGuard:\n"
        "    pass\n\n"
        "def check_limit(x):\n"
        "    return x < 0.1\n"
    )
    (repo / "tests" / "test_risk.py").write_text(
        "# @req REQ-RISK-04\n"
        "def test_drawdown():\n"
        "    assert True\n"
    )
    (repo / "sql" / "arr.sql").write_text(
        "-- @implements BI-ARR-01\n"
        "SELECT 1;\n"
    )

    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    batch = load_code_traces(workspace="engineering", repo_name="trading", repo_path=repo)

    sym_keys = {e.canonical_key for e in batch.entities if e.entity_type == "code_symbol"}
    assert "trading:src/risk.py:DrawdownGuard" in sym_keys
    assert "trading:src/risk.py:check_limit" in sym_keys

    edge_triples = {(e.src_key, e.rel_type, e.dst_key) for e in batch.edges}
    assert ("sefer:trading/risk-spec.md", "describes", "trading:src/risk.py") in edge_triples
    assert ("trading:src/risk.py", "implements", "REQ-RISK-04") in edge_triples
    assert ("trading:tests/test_risk.py", "verifies", "REQ-RISK-04") in edge_triples
    assert ("trading:sql/arr.sql", "implements", "BI-ARR-01") in edge_triples
