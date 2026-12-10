-- Nativo cercato: existing daily_verdict schema/migrations and the 4 December owner contract — manca il vincolo SQL per SINGLE_MODEL con check_pass nullo.
-- Nativo cercato: daily_verdict schema, DP638 store contract and prior migrations — manca: nullable check_pass and an explicit SINGLE_MODEL constraint.
BEGIN;

-- Owner decision 2026-12-04: an ordinary factual claim uses one authorized
-- DeepSeek verdict plus the authenticated dp-auto editorial review. The
-- second model pass is reserved for uncertain cases and is not publishable.
ALTER TABLE daily_verdict
    ALTER COLUMN check_pass DROP NOT NULL;

ALTER TABLE daily_verdict
    DROP CONSTRAINT IF EXISTS daily_verdict_check_pass_check;
ALTER TABLE daily_verdict
    ADD CONSTRAINT daily_verdict_check_pass_check CHECK (
        check_pass IS NULL
        OR (jsonb_typeof(check_pass) = 'object' AND check_pass <> '{}'::jsonb)
    );

ALTER TABLE daily_verdict
    DROP CONSTRAINT IF EXISTS daily_verdict_model_calls_check;
ALTER TABLE daily_verdict
    ADD CONSTRAINT daily_verdict_model_calls_check CHECK (model_calls >= 1);

ALTER TABLE daily_verdict
    DROP CONSTRAINT IF EXISTS daily_verdict_agreement_model_shape_check;
ALTER TABLE daily_verdict
    ADD CONSTRAINT daily_verdict_agreement_model_shape_check CHECK (
        (
            agreement = 'SINGLE_MODEL'
            AND check_pass IS NULL
            AND model_calls = 1
        )
        OR (
            agreement IN ('AGREE', 'AGREED', 'DISAGREE')
            AND check_pass IS NOT NULL
            AND model_calls >= 2
        )
    );

COMMIT;
