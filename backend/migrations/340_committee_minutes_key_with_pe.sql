-- 340: committee minutes are keyed by committee, day AND paper number (ODP reform, 27 Dec 2026).
--
-- Either order: the minutes code works with or without this migration.
--
-- A committee can approve two sets of minutes for one day (its own meeting and a joint
-- committee procedure, Rule 59): 82 such sets are listed by eMeeting and the old key
-- (committee_code, meeting_date) could hold only one of each pair.
-- NULLS NOT DISTINCT (PostgreSQL 15+): two rows without a PE number on one day still collide.

-- One transaction: if the new index cannot be built, the old key is not dropped.
BEGIN;

SET LOCAL lock_timeout = '10s';

ALTER TABLE public.committee_minutes DROP CONSTRAINT IF EXISTS uq_committee_minutes_code_date;

CREATE UNIQUE INDEX IF NOT EXISTS uq_committee_minutes_code_date_pe
    ON public.committee_minutes (committee_code, meeting_date, pe_reference) NULLS NOT DISTINCT;

COMMIT;
