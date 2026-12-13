"""Pure retrieval utilities: visibility gating, identifier extraction, and RRF fusion."""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Sequence

from moach.config import VISIBILITY_ORDER

IDENT_SPLIT_RE = re.compile(r"\s+")
PUNCT_STRIP = ",;:!?()[]'\"`"


def allowed_visibilities(max_visibility: str = "internal") -> list[str]:
    """Return visibility levels readable up to ``max_visibility``."""
    ceiling = VISIBILITY_ORDER.get(max_visibility.lower(), VISIBILITY_ORDER["internal"])
    return [name for name, rank in VISIBILITY_ORDER.items() if rank <= ceiling]


def extract_identifiers(query: str) -> list[str]:
    """Return identifier-shaped tokens (``_``, ``/``, ``.``, digits, CamelCase).

    Outer punctuation is stripped before classification so trailing periods on
    all-caps acronyms (e.g., ``FRED.``) do not misroute prose into trigram search.
    """
    out: list[str] = []
    seen: set[str] = set()
    for raw in IDENT_SPLIT_RE.split(query.strip()):
        tok = raw.strip(PUNCT_STRIP).strip(".")
        if len(tok) < 3:
            continue
        is_ident = bool(re.search(r"[_/.]|\d", tok) or re.search(r"[a-z][A-Z]", tok))
        if is_ident and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def reciprocal_rank_fusion(
    ranked_lists: dict[str, Sequence[str]],
    *,
    k: int = 60,
) -> list[tuple[str, float, list[str]]]:
    """Merge multiple ranked ID lists via RRF. Returns ``[(id, score, channels)]``."""
    scores: dict[str, float] = defaultdict(float)
    channels: dict[str, list[str]] = defaultdict(list)
    for channel, ids in ranked_lists.items():
        for rank, item_id in enumerate(ids, start=1):
            scores[item_id] += 1.0 / (k + rank)
            if channel not in channels[item_id]:
                channels[item_id].append(channel)
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [(item_id, score, sorted(channels[item_id])) for item_id, score in ordered]
