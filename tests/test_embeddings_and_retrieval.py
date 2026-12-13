from __future__ import annotations

import math
from types import SimpleNamespace

from moach.embeddings import EmbeddingClient, truncate_and_normalize
from moach.retrieval import (
    allowed_visibilities,
    extract_identifiers,
    reciprocal_rank_fusion,
)


def test_extract_identifiers_excludes_all_caps_prose_acronyms() -> None:
    # Trailing period on FRED. must be stripped before checking for '.'
    assert extract_identifiers("Why did we defer FRED.") == []
    assert extract_identifiers("Compare BLS and API limits") == []

    idents = extract_identifiers(
        "Check yada/mcp_server/server.py, CachingFredTool, and series_cache v2.3!"
    )
    assert idents == [
        "yada/mcp_server/server.py",
        "CachingFredTool",
        "series_cache",
        "v2.3",
    ]


def test_rrf_boosts_multi_channel_agreement() -> None:
    merged = reciprocal_rank_fusion(
        {
            "lexical": ["a", "b", "c"],
            "vector": ["b", "d", "a"],
            "identifier": ["b"],
        },
        k=60,
    )
    assert merged[0][0] == "b"
    assert merged[0][2] == ["identifier", "lexical", "vector"]
    assert merged[1][0] == "a"


def test_allowed_visibilities_hierarchy() -> None:
    assert allowed_visibilities("public") == ["public"]
    assert set(allowed_visibilities("internal")) == {"public", "internal"}
    assert set(allowed_visibilities("private")) == {"public", "internal", "private"}


def test_truncate_and_normalize_mrl() -> None:
    vec = truncate_and_normalize([3.0, 4.0, 99.0, 100.0], target_dims=2)
    assert len(vec) == 2
    assert math.isclose(vec[0], 0.6, rel_tol=1e-6)
    assert math.isclose(vec[1], 0.8, rel_tol=1e-6)


class _FakeEmbeddingsAPI:
    def __init__(self, reject_dimensions: bool = False) -> None:
        self.reject_dimensions = reject_dimensions
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.reject_dimensions and "dimensions" in kwargs:
            raise RuntimeError("dimensions unsupported")
        inputs = kwargs["input"]
        data = [
            SimpleNamespace(index=i, embedding=[float(i + 1), 2.0, 3.0, 4.0])
            for i in range(len(inputs))
        ]
        return SimpleNamespace(data=data)


def test_embedding_client_falls_back_when_dimensions_rejected() -> None:
    fake_api = _FakeEmbeddingsAPI(reject_dimensions=True)
    fake_client = SimpleNamespace(embeddings=fake_api)
    emb = EmbeddingClient(model="qwen3-embedding:4b", dims=2, client=fake_client)
    vecs = emb.embed_texts(["first", "second"])
    assert len(vecs) == 2
    assert len(vecs[0]) == 2
    assert math.isclose(math.sqrt(sum(x * x for x in vecs[0])), 1.0, rel_tol=1e-6)
    assert len(fake_api.calls) == 2
