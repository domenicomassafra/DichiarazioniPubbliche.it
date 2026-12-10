"""Public API for the DP-638 daily factual-verdict pipeline."""

from dichiarazioni_pubbliche.daily_verdict_batch import process_unverdict_candidates
from dichiarazioni_pubbliche.daily_verdict_evidence import (
    evidence_for_statement,
)
from dichiarazioni_pubbliche.daily_verdict_persist import DailyVerdictOutcome, persist_verdict

__all__ = [
    "DailyVerdictOutcome",
    "evidence_for_statement",
    "persist_verdict",
    "process_unverdict_candidates",
]
