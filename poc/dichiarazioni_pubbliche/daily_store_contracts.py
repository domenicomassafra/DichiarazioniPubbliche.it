"""Shared DP-638 persistence vocabulary."""

SOURCE_UNAVAILABLE = "HELD_SOURCE_UNAVAILABLE"
STATEMENT_STATUSES = frozenset({
    SOURCE_UNAVAILABLE,
    "CANDIDATE",
    "HELD_NO_SPEAKER",
    "HELD_NO_VERDICT",
    "HELD_DUPLICATE",
})
CLAIM_NATURES = frozenset({"FACTUAL", "OPINION"})
FACTUAL_VERDICTS = frozenset({
    "TRUE",
    "MOSTLY_TRUE",
    "MISLEADING",
    "FALSE",
    "NOT_VERIFIABLE",
    "CONTRADICTORY_WITH_ITSELF",
})


def candidate_use(source_kind: str | None) -> str:
    if source_kind in {"public_rss", "rss", "youtube_channel"}:
        return "PARSE_TEXT"
    return "EXTRACT_CANDIDATES"
