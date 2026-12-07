# Nativo cercato: vincoli PostgreSQL e stati DailyStore, #638/#681 — manca: transizione vincolata alla prova della fonte.
"""Atomic transitions out of CANDIDATE for the original source version."""

HOLD_FOR_LOSS = """
UPDATE daily_statement statement
SET status = :'status', status_reason = 'BODY_LOST:' || event.id
FROM daily_capture original
JOIN content_capture body ON body.id = original.content_capture_id
JOIN capture_lifecycle_event event ON event.capture_id = body.id
WHERE statement.id = :'statement_id' AND statement.status = 'CANDIDATE'
  AND statement.capture_id = original.id AND body.status = 'QUARANTINED'
  AND event.id = :'loss_event_id' AND event.event_type = 'BODY_LOST'
RETURNING statement.id;
"""

HOLD_FOR_CHANGE = """
UPDATE daily_statement statement
SET status = :'status', status_reason = 'SOURCE_CHANGED:' || replacement.id
FROM daily_capture original
JOIN content_capture old_body ON old_body.id = original.content_capture_id,
     daily_capture replacement
JOIN content_capture body ON body.id = replacement.content_capture_id
WHERE statement.id = :'statement_id' AND statement.status = 'CANDIDATE'
  AND statement.quote = :'quote' AND statement.capture_id = original.id
  AND replacement.id = :'capture_id' AND body.id = :'content_capture_id'
  AND replacement.content_id = :'content_id'
  AND replacement.content_id = original.content_id
  AND replacement.source_id = :'source_id'
  AND replacement.source_id = original.source_id
  AND replacement.url = :'url' AND replacement.url = original.url
  AND body.observed_at > old_body.observed_at
  AND replacement.content_sha256 <> original.content_sha256
  AND replacement.content_sha256 = :'content_sha256'
  AND replacement.text_sha256 = :'text_sha256'
  AND replacement.char_count = :'char_count'::integer
  AND body.parser_method = 'STDLIB_VISIBLE_TEXT'
  AND body.parser_method = old_body.parser_method
  AND body.parser_version = old_body.parser_version
  AND body.media_type IS NOT DISTINCT FROM NULLIF(:'media_type', '')
  AND body.rights_status = 'CLEARED' AND body.hold_status = 'NONE'
  AND body.status = 'CAPTURED' AND body.body_ref IS NOT NULL
  AND body.body_purged_at IS NULL
  AND body.retention_class IN ('DURABLE_PRIVATE', 'DURABLE_PROVENANCE')
RETURNING statement.id;
"""
