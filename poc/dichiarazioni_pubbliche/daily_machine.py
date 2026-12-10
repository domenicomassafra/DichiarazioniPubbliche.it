"""Run the DP-638 daily pipeline: feeds, captures, factual verdicts and holds.

The daily release service calls this before it exports the projection, so a
verified factual statement can reach the site in the same run that discovered it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dichiarazioni_pubbliche.capture_pipeline import (
    CaptureBodyStore,
    CapturePipelineStore,
)
from dichiarazioni_pubbliche.daily_capture import discover
from dichiarazioni_pubbliche.daily_config import load_config
from dichiarazioni_pubbliche.daily_ingest import (
    IngestOutcome,
    content_identifier,
    ingest_item,
)
from dichiarazioni_pubbliche.daily_model import (
    CliProxyModelClient,
    route_from_environment,
)
from dichiarazioni_pubbliche.daily_store import DailyStore
from dichiarazioni_pubbliche.daily_transcript import (
    TranscriptUnavailable,
    transcript_fetcher,
)
from dichiarazioni_pubbliche.daily_verdict import process_unverdict_candidates
from dichiarazioni_pubbliche.rights_registry import PrivateRightsRegistryStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DICHIARAZIONI_PUBBLICHE_DATABASE_URL"))
    parser.add_argument("--limit", type=int, default=0, help="Items in this run; 0 uses the config.")
    parser.add_argument("--verdict-limit", type=int, default=5,
                        help="Unverdict factual candidates to consider; default 5.")
    parser.add_argument("--statements-per-item", type=int, default=4)
    parser.add_argument("--skip-source", action="append", default=[])
    parser.add_argument(
        "--body-root", default=os.environ.get("DICHIARAZIONI_PUBBLICHE_CAPTURE_STORAGE_ROOT")
        or "~/.local/share/dichiarazioni-pubbliche-captures",
    )
    args = parser.parse_args(argv)

    started = datetime.now(timezone.utc)
    run_date = started.astimezone(ZoneInfo("Europe/Rome")).date().isoformat()
    verdict_created_since = (
        started.astimezone(ZoneInfo("Europe/Rome")).date() - timedelta(days=30)
    ).isoformat()
    body_root_path = Path(args.body_root).expanduser()
    store = DailyStore(args.database_url)
    previous_run = store.read_run(run_date)
    history = list((previous_run.get("report") or {}).get("attempt_history") or [])
    if previous_run:
        previous_report = dict(previous_run.get("report") or {})
        previous_report.pop("attempt_history", None)
        history.append({
            "started_at": previous_run.get("started_at"),
            "finished_at": previous_run.get("finished_at"),
            "status": previous_run.get("status"),
            "items": previous_run.get("items", 0),
            "captures": previous_run.get("captures", 0),
            "statements": previous_run.get("statements", 0),
            "verdicts": previous_run.get("verdicts", 0),
            "held_statements": previous_run.get("held_statements", 0),
            "report": previous_report,
        })
    report = dict(
        items=0, captures=0, statements=0, verdicts=0, verdicts_saved=0,
        held_statements=0, held_source_unavailable=0, skipped_existing_captures=0,
        verdict_created_since=verdict_created_since,
        attempt_history=history[-10:],
    )
    statuses = Counter()
    store.record_run(run_date, report, finished=False, started_at=started.isoformat())
    status = "FAILED"
    try:
        config = load_config()
        base_url, model, api_key = route_from_environment()
        report["model"] = model
        client = CliProxyModelClient(base_url=base_url, api_key=api_key, store=store)
        capture_store = CapturePipelineStore(args.database_url)
        body_store = CaptureBodyStore(body_root_path)
        registry = PrivateRightsRegistryStore(args.database_url)

        items, failures = discover(config, skip_sources=args.skip_source)
        limit = args.limit or config.limit("max_items_per_run", 20)
        report.update(discovered=len(items), discovery_failures=failures)
        captured_today = store.captured_content_ids_today(run_date)
        for item in items[:limit]:
            report["items"] += 1
            content_id = content_identifier(item.source.id, item.content.external_id)
            if content_id in captured_today:
                report["skipped_existing_captures"] += 1
                statuses["SKIPPED_EXISTING_CAPTURE"] += 1
                continue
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
                outcome = IngestOutcome("TRANSCRIPT_UNAVAILABLE",
                                        content_id=item.content.external_id, reason=str(error))
            report["captures"] += bool(outcome.capture_id)
            report["statements"] += len(outcome.statements)
            report["held_statements"] += outcome.held_statements
            if outcome.capture_id:
                captured_today.add(content_id)
            statuses[outcome.status] += 1
            print(
                f"{item.source.id} {outcome.status} statements={len(outcome.statements)}"
                + (f" reason={outcome.reason}" if outcome.reason else ""),
                file=sys.stderr,
            )
        intake_held = report["held_statements"]
        verdict_report = process_unverdict_candidates(
            store,
            client,
            verdict_model=model,
            created_since=verdict_created_since,
            body_root_path=body_root_path,
            limit=args.verdict_limit,
        )
        report["verdicts"] = verdict_report["verdicts"]
        report["verdicts_saved"] = verdict_report["verdicts_saved"]
        report["verdict_failures"] = verdict_report["verdict_failures"]
        report["verdict_skipped"] = verdict_report["verdict_skipped"]
        report["verdict_candidates_considered"] = verdict_report["verdict_candidates_considered"]
        report["verdict_reasons"] = verdict_report["verdict_reasons"]
        report["held_source_unavailable"] = verdict_report.get("held_source_unavailable", 0)
        report["held_statements"] = intake_held + verdict_report["held_statements"]
        status = "COMPLETED"
    finally:
        report["statuses"] = dict(statuses)
        store.record_run(run_date, report, finished=True, status=status,
                         started_at=started.isoformat())
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
