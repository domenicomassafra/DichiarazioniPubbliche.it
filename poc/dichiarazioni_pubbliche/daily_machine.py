"""Run one DP-638 daily intake: discovered feeds to stored candidate quotes.

The daily release service calls this before it exports the projection, so a
new statement reaches the site in the same run that discovered it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

from dichiarazioni_pubbliche.capture_pipeline import CaptureBodyStore, CapturePipelineStore
from dichiarazioni_pubbliche.daily_capture import discover
from dichiarazioni_pubbliche.daily_config import load_config
from dichiarazioni_pubbliche.daily_ingest import ingest_item
from dichiarazioni_pubbliche.daily_model import CliProxyModelClient, route_from_environment
from dichiarazioni_pubbliche.daily_store import DailyStore
from dichiarazioni_pubbliche.daily_transcript import TranscriptUnavailable, transcript_fetcher
from dichiarazioni_pubbliche.rights_registry import PrivateRightsRegistryStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DICHIARAZIONI_PUBBLICHE_DATABASE_URL"))
    parser.add_argument("--limit", type=int, default=0, help="Items in this run; 0 uses the config.")
    parser.add_argument("--statements-per-item", type=int, default=4)
    parser.add_argument("--skip-source", action="append", default=[])
    parser.add_argument(
        "--body-root", default=os.environ.get("DICHIARAZIONI_PUBBLICHE_CAPTURE_STORAGE_ROOT")
        or "~/.local/share/dichiarazioni-pubbliche-captures",
    )
    args = parser.parse_args(argv)

    config = load_config()
    base_url, model, api_key = route_from_environment()
    store = DailyStore(args.database_url)
    client = CliProxyModelClient(base_url=base_url, api_key=api_key, store=store)
    capture_store = CapturePipelineStore(args.database_url)
    body_store = CaptureBodyStore(Path(args.body_root))
    registry = PrivateRightsRegistryStore(args.database_url)

    items, failures = discover(config, skip_sources=args.skip_source)
    limit = args.limit or config.limit("max_items_per_run", 20)
    outcomes = []
    for item in items[:limit]:
        options = {}
        if item.source.kind == "youtube_channel":
            options["fetcher"] = transcript_fetcher
        try:
            outcome = ingest_item(
                store=store, capture_store=capture_store, body_store=body_store,
                registry=registry, daily_store=store, client=client, model=model,
                item=item, limit=args.statements_per_item, **options,
            )
        except TranscriptUnavailable as error:
            outcome = type("Outcome", (), {
                "status": "TRANSCRIPT_UNAVAILABLE", "content_id": item.content.external_id,
                "capture_id": "", "rights_id": "", "statements": [], "reason": str(error),
            })()
        outcomes.append(outcome)
        print(
            f"{item.source.id} {outcome.status} statements={len(outcome.statements)}"
            + (f" reason={outcome.reason}" if outcome.reason else ""),
            file=sys.stderr,
        )
    statuses = Counter(outcome.status for outcome in outcomes)
    print(json.dumps({
        "model": model,
        "discovered": len(items),
        "discovery_failures": failures,
        "statuses": dict(statuses),
        "statements": sum(len(outcome.statements) for outcome in outcomes),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
