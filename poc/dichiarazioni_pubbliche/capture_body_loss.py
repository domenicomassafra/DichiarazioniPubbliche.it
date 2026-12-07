"""Quarantine a proven missing capture without pretending it was purged."""
from __future__ import annotations

import argparse
import json
import os
import stat
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dichiarazioni_pubbliche.capture_pipeline import (
    CaptureBodyStore, CapturePipelineError, CapturePipelineStore,
)
from dichiarazioni_pubbliche.corpus_retention import lifecycle_event_id


_RECORD_LOSS = """
WITH current AS (
    SELECT id, status FROM content_capture
    WHERE id=:'id' AND content_id=:'content_id'
      AND content_sha256=:'sha' AND body_ref=:'body_ref'
      AND body_purged_at IS NULL
    FOR UPDATE
), event_insert AS (
    INSERT INTO capture_lifecycle_event (
        id, capture_id, event_type, actor_ref, previous_state, new_state, receipt
    )
    SELECT :'event_id', id, 'BODY_LOST', 'capture-body-loss',
           jsonb_build_object('status', status),
           jsonb_build_object('status', 'QUARANTINED'), :'receipt'::jsonb
    FROM current WHERE status='CAPTURED'
    ON CONFLICT (id) DO NOTHING RETURNING capture_id
), event_ok AS (
    SELECT capture_id FROM event_insert
    UNION ALL
    SELECT capture_id FROM capture_lifecycle_event
    WHERE id=:'event_id' AND capture_id=:'id' AND event_type='BODY_LOST'
      AND receipt=:'receipt'::jsonb
), updated AS (
    UPDATE content_capture SET status='QUARANTINED'
    WHERE id=:'id' AND status='CAPTURED'
      AND EXISTS(SELECT 1 FROM current)
      AND EXISTS(SELECT 1 FROM event_ok)
    RETURNING id
)
SELECT CASE
    WHEN EXISTS(SELECT 1 FROM updated) THEN 'QUARANTINED'
    WHEN (SELECT status FROM current)='QUARANTINED'
         AND EXISTS(SELECT 1 FROM event_ok) THEN 'QUARANTINED'
    ELSE 'CONFLICT'
END;
"""


def record_body_loss(store, body_store, *, capture_id: str, content_id: str,
                     sha256: str, incident_date: date, evidence_ref: str) -> str:
    if not evidence_ref.strip() or incident_date > datetime.now(ZoneInfo("Europe/Rome")).date():
        raise ValueError("BODY_LOSS_EVIDENCE_OR_DATE_INVALID")
    row = store.find_capture(content_id, sha256)
    if (not row or row["id"] != capture_id or not row["body_ref"]
            or row["body_purged_at"] is not None
            or row["status"] not in {"CAPTURED", "QUARANTINED"}):
        raise ValueError("BODY_LOSS_CAPTURE_NOT_ELIGIBLE")
    if datetime.fromisoformat(row["observed_at"]).astimezone(ZoneInfo("Europe/Rome")).date() > incident_date:
        raise ValueError("BODY_LOSS_INCIDENT_BEFORE_CAPTURE")
    try:
        body_store.read(row["body_ref"], expected_sha256=sha256)
    except CapturePipelineError as error:
        if error.code != "BODY_FILE_MISSING":
            raise
        # The reader also reports non-regular files as missing; prove absence.
        try:
            if not stat.S_ISDIR(body_store.root.lstat().st_mode):
                raise CapturePipelineError("BODY_STORE_ROOT_UNAVAILABLE")
        except OSError as exc:
            raise CapturePipelineError("BODY_STORE_ROOT_UNAVAILABLE") from exc
        target = body_store.root
        for part in Path(row["body_ref"]).parts:
            target = target / part
            try:
                mode = target.lstat().st_mode
            except FileNotFoundError:
                break
            if not stat.S_ISDIR(mode):
                raise CapturePipelineError("BODY_LOSS_PATH_NOT_MISSING")
        else:
            raise CapturePipelineError("BODY_LOSS_PATH_NOT_MISSING")
    else:
        raise ValueError("BODY_LOSS_BODY_PRESENT")
    receipt = json.dumps({
        "reason": "BODY_FILE_MISSING", "incident_date": incident_date.isoformat(),
        "evidence_ref": evidence_ref, "content_sha256": sha256, "body_ref": row["body_ref"],
    }, sort_keys=True)
    result = store.run(
        _RECORD_LOSS, id=capture_id, content_id=content_id, sha=sha256,
        body_ref=row["body_ref"], receipt=receipt,
        event_id=lifecycle_event_id(capture_id, "BODY_LOST", incident_date.isoformat()),
    ).strip()
    if result != "QUARANTINED":
        raise ValueError("BODY_LOSS_RECORD_CONFLICT")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-id", required=True)
    parser.add_argument("--content-id", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--incident-date", type=date.fromisoformat, required=True)
    parser.add_argument("--evidence-ref", required=True)
    parser.add_argument("--database-url", default=os.environ.get("DICHIARAZIONI_PUBBLICHE_DATABASE_URL"))
    parser.add_argument("--storage-root", type=Path, default=Path(os.environ.get(
        "DICHIARAZIONI_PUBBLICHE_CAPTURE_STORAGE_ROOT",
        "~/.local/share/dichiarazioni-pubbliche-captures",
    )).expanduser())
    args = parser.parse_args(argv)
    print(record_body_loss(
        CapturePipelineStore(args.database_url), CaptureBodyStore.open_existing_readonly(args.storage_root),
        capture_id=args.capture_id, content_id=args.content_id, sha256=args.sha256,
        incident_date=args.incident_date, evidence_ref=args.evidence_ref,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
