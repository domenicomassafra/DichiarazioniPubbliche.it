-- Keep the historical private generation and create the reviewed foundation.
-- Run with psql -v ON_ERROR_STOP=1 --single-transaction -f this-file.sql.
DO $$
BEGIN
    IF to_regclass('public.daily_capture') IS NOT NULL AND EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'daily_capture'
          AND column_name = 'body'
    ) THEN
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'daily_capture'
              AND column_name = 'content_capture_id'
        ) THEN
            RAISE EXCEPTION 'DP638_CAPTURE_SCHEMA_MIXED';
        END IF;
        CREATE SCHEMA dp638_legacy;
        ALTER TABLE public.daily_capture SET SCHEMA dp638_legacy;
        ALTER TABLE public.daily_statement SET SCHEMA dp638_legacy;
        ALTER TABLE public.daily_verdict SET SCHEMA dp638_legacy;
        ALTER TABLE public.daily_run SET SCHEMA dp638_legacy;
    END IF;
END;
$$;

SET LOCAL search_path TO public;
\ir 20261112-add-dp638-daily-machine.sql
