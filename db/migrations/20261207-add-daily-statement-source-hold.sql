-- Nativo cercato: vincolo daily_statement_status_check e registro capture_lifecycle_event, #638/#681 — manca: stato privato per la fonte non più verificabile.
BEGIN;
ALTER TABLE daily_statement
    DROP CONSTRAINT daily_statement_status_check,
    ADD CONSTRAINT daily_statement_status_check CHECK (
        status IN ('CANDIDATE', 'HELD_NO_SPEAKER', 'HELD_NO_VERDICT', 'HELD_DUPLICATE')
        OR (status = 'HELD_SOURCE_UNAVAILABLE'
            AND status_reason ~ '^(SOURCE_CHANGED:|BODY_LOST:)[^[:space:]]+$')
    );
COMMIT;
