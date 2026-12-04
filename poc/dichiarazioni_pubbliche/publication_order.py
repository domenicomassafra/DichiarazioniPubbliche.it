"""One dossier order for the written bundle and the public read model."""

from __future__ import annotations

from typing import Any

from dichiarazioni_pubbliche.public_api import parse_instant


def publication_ordered(dossiers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Newest publication first, finding id as the tie-breaker (DP-402).

    ``build_index`` serves dossiers in this order; a bundle written in another
    order re-derives a different ``dataset_sha256`` and the public RDF fails.
    """
    return sorted(dossiers, key=lambda row: (
        -(parse_instant(row["finding"].get("published_at")) or 0), str(row["finding_id"]),
    ))


__all__ = ["publication_ordered"]
