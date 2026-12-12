-- Nativo cercato: schema.v1 finding, daily_verdict_value_check, domain_vocabulary — manca: il campo versionato phrase_verdict sul finding canonico (ADR 0012).
-- DP-638 stage 3: the owner's six-label sentence verdict on the canonical finding.
-- Additive and repeatable: existing findings keep NULL; assessment is untouched.
BEGIN;

ALTER TABLE finding ADD COLUMN IF NOT EXISTS phrase_verdict text;
ALTER TABLE finding ADD COLUMN IF NOT EXISTS phrase_verdict_version text;

ALTER TABLE finding DROP CONSTRAINT IF EXISTS finding_phrase_verdict_check;
ALTER TABLE finding ADD CONSTRAINT finding_phrase_verdict_check CHECK (
    (phrase_verdict IS NULL AND phrase_verdict_version IS NULL)
    -- IS NOT NULL is explicit: a NULL operand would make the check pass.
    OR (
        phrase_verdict IS NOT NULL
        AND phrase_verdict_version IS NOT NULL
        AND phrase_verdict_version = 'phrase-verdict-v1'
        AND phrase_verdict IN (
            'TRUE',
            'MOSTLY_TRUE',
            'MISLEADING',
            'FALSE',
            'NOT_VERIFIABLE',
            'CONTRADICTORY_WITH_ITSELF'
        )
    )
);

COMMIT;
