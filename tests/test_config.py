from __future__ import annotations

from pathlib import Path

from moach.config import load_sources_config, redact_db_url


def test_redact_db_url_masks_password() -> None:
    assert (
        redact_db_url("postgresql+psycopg://troy:supersecret@localhost:5432/moach_dev")
        == "postgresql+psycopg://troy:***@localhost:5432/moach_dev"
    )
    plain = "postgresql+psycopg://localhost:5432/moach_dev"
    assert redact_db_url(plain) == plain


def test_load_default_sources_yaml() -> None:
    cfg = load_sources_config()
    assert "engineering" in cfg.workspaces
    assert "changelog" in cfg.workspaces
    sefer_loader = cfg.workspaces["engineering"].loaders[0]
    assert sefer_loader.type == "markdown"
    assert "research/**" in sefer_loader.exclude
    resolved = cfg.resolve_path(sefer_loader.path or "")
    assert resolved == (Path(__file__).resolve().parents[2] / "sefer").resolve()
