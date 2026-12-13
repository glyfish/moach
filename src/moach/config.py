"""Configuration and sources.yaml loading for moach.

Nothing here connects to Postgres or Ollama at import time.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parents[2]

VISIBILITY_ORDER = {"public": 0, "internal": 1, "private": 2}


def redact_db_url(url: str) -> str:
    """Mask any password in a SQLAlchemy/Postgres URL before logging."""
    parts = urlsplit(url)
    if not parts.password:
        return url
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    userinfo = f"{parts.username}:***" if parts.username else "***"
    return urlunsplit((parts.scheme, f"{userinfo}@{host}", parts.path, parts.query, parts.fragment))


@dataclass(frozen=True)
class Settings:
    env: str = "dev"
    db_url: str = "postgresql+psycopg://localhost:5432/moach_dev"
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_api_key: str = "ollama"
    planner_model: str = "qwen3:14b"
    synth_model: str = "qwen3:14b"
    audit_model: str = "qwen3:32b"
    embed_model: str = "qwen3-embedding:4b"
    embed_dims: int = 1024
    sources_file: Path = field(default_factory=lambda: REPO_ROOT / "sources.yaml")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_dotenv(REPO_ROOT / ".env")
    sources_raw = os.getenv("MOACH_SOURCES_FILE")
    sources_path = Path(sources_raw).expanduser() if sources_raw else REPO_ROOT / "sources.yaml"
    if not sources_path.is_absolute():
        sources_path = (REPO_ROOT / sources_path).resolve()

    env = os.getenv("MOACH_ENV", "dev").strip().lower()
    default_db = (
        "postgresql+psycopg://localhost:5432/moach"
        if env == "prod"
        else "postgresql+psycopg://localhost:5432/moach_dev"
    )
    return Settings(
        env=env,
        db_url=os.getenv("MOACH_DB_URL", default_db),
        llm_base_url=os.getenv("MOACH_LLM_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/"),
        llm_api_key=os.getenv("MOACH_LLM_API_KEY", "ollama"),
        planner_model=os.getenv("MOACH_PLANNER_MODEL", "qwen3:14b"),
        synth_model=os.getenv("MOACH_SYNTH_MODEL", "qwen3:14b"),
        audit_model=os.getenv("MOACH_AUDIT_MODEL", "qwen3:32b"),
        embed_model=os.getenv("MOACH_EMBED_MODEL", "qwen3-embedding:4b"),
        embed_dims=int(os.getenv("MOACH_EMBED_DIMS", "1024")),
        sources_file=sources_path,
    )


def clear_settings_cache() -> None:
    get_settings.cache_clear()


class RepoSpec(BaseModel):
    name: str
    path: str


class LoaderSpec(BaseModel):
    type: str
    name: str | None = None
    path: str | None = None
    exclude: list[str] = Field(default_factory=list)
    repos: list[RepoSpec] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)


class WorkspaceSpec(BaseModel):
    visibility: str = "internal"
    loaders: list[LoaderSpec] = Field(default_factory=list)


class SourcesConfig(BaseModel):
    workspaces: dict[str, WorkspaceSpec] = Field(default_factory=dict)
    base_dir: Path = REPO_ROOT

    def resolve_path(self, raw: str) -> Path:
        p = Path(raw).expanduser()
        return p.resolve() if p.is_absolute() else (self.base_dir / p).resolve()


def load_sources_config(path: Path | None = None) -> SourcesConfig:
    cfg_path = (path or get_settings().sources_file).resolve()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    cfg = SourcesConfig.model_validate(raw)
    cfg.base_dir = cfg_path.parent
    return cfg
