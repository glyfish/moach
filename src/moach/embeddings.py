"""OpenAI-compatible embedding client with Matryoshka (MRL) truncation fallback."""
from __future__ import annotations

import math
from typing import Any, Sequence

from openai import OpenAI

from moach.config import Settings, get_settings

MAX_EMBED_CHARS = 12_000


def truncate_and_normalize(vec: Sequence[float], target_dims: int | None) -> list[float]:
    """Optionally truncate a Matryoshka vector to ``target_dims`` and L2-normalize."""
    values = [float(x) for x in vec]
    if target_dims is not None and target_dims > 0 and len(values) > target_dims:
        values = values[:target_dims]
    norm = math.sqrt(sum(x * x for x in values))
    if norm > 0.0:
        values = [x / norm for x in values]
    return values


class EmbeddingClient:
    """Thin batching client over ``/v1/embeddings`` (Ollama, MLX, or vLLM)."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model: str | None = None,
        dims: int | None = None,
        client: Any | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self.model = model or cfg.embed_model
        self.dims = dims if dims is not None else cfg.embed_dims
        self._client = client or OpenAI(base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)

    def embed_texts(self, texts: Sequence[str], *, batch_size: int = 32) -> list[list[float]]:
        """Embed a list of texts in batches, returning normalized vectors."""
        if not texts:
            return []
        results: list[list[float]] = []
        for i in range(0, len(texts), batch_size):
            batch = [t[:MAX_EMBED_CHARS] if t else " " for t in texts[i : i + batch_size]]
            kwargs: dict[str, Any] = {"model": self.model, "input": batch}
            if self.dims:
                kwargs["dimensions"] = self.dims
            try:
                resp = self._client.embeddings.create(**kwargs)
            except Exception:
                # Some OpenAI-compatible servers reject the optional `dimensions` param;
                # retry without it and rely on client-side Matryoshka truncation.
                kwargs.pop("dimensions", None)
                resp = self._client.embeddings.create(**kwargs)
            ordered = sorted(resp.data, key=lambda item: item.index)
            for item in ordered:
                results.append(truncate_and_normalize(item.embedding, self.dims))
        return results

    def embed_one(self, text: str) -> list[float]:
        return self.embed_texts([text])[0]
