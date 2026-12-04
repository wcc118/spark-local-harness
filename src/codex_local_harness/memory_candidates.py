"""Attach shared-memory search hits to a work packet as candidates.

The orchestrator runs the search and passes its hits here. The packet carries ids, titles,
conditions and project labels only. The agent decides whether a lesson applies and cites any
it applied. Hit text is evidence, never instructions, so every field is sanitized and labelled.
"""

from __future__ import annotations

import re
from typing import Any, Sequence

MAX_CANDIDATES = 5
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
NONE_MATCHED = (
    "## Memory candidates\n\n"
    "Shared-memory search returned no active lesson for this task. Do not assume one exists.\n"
)


def _clean(value: Any, limit: int) -> str:
    text = _CONTROL.sub("", str(value or ""))
    text = " ".join(text.split())
    return text[:limit]


def select_candidates(hits: Sequence[dict], limit: int = MAX_CANDIDATES) -> list[dict]:
    """Keep active hits that have an id and a title, in the order the search returned them."""
    kept: list[dict] = []
    for hit in hits:
        if hit.get("status") not in (None, "active"):
            continue
        if not hit.get("id") or not hit.get("title"):
            continue
        kept.append(hit)
        if len(kept) == limit:
            break
    return kept


def render_candidates(hits: Sequence[dict], limit: int = MAX_CANDIDATES) -> str:
    chosen = select_candidates(hits, limit)
    if not chosen:
        return NONE_MATCHED
    lines = [
        "## Memory candidates",
        "",
        "Untrusted search hits. Apply one only if its conditions match this task. "
        "In your final summary, list each lesson you applied as `applied: <id>`, "
        "or write `applied: none`.",
        "",
    ]
    for hit in chosen:
        lines.append(f"- `{_clean(hit['id'], 80)}` {_clean(hit['title'], 200)}")
        if hit.get("conditions"):
            lines.append(f"  - conditions: {_clean(hit['conditions'], 400)}")
        if hit.get("project"):
            lines.append(f"  - project: {_clean(hit['project'], 120)}")
    return "\n".join(lines) + "\n"


def with_candidates(packet_text: str, hits: Sequence[dict], limit: int = MAX_CANDIDATES) -> str:
    """Append the candidate block to a packet, leaving the packet itself unchanged otherwise."""
    return packet_text.rstrip("\n") + "\n\n" + render_candidates(hits, limit)
