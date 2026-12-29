-- 402: indexes for the Tenderator feed's first page (B186, 29 Dec 2026).
--
-- /api/tenders/unified-feed?source=all passed the statement timeout once `tenders` reached 317k rows:
-- the TED page walked the deadline index through every past notice. The query now asks for dated open
-- notices first; these indexes keep that page and its count small as TED grows.
--
-- No INCLUDE of the title: it is unbounded text, and a value too long for a btree entry (about 2,700
-- bytes) would make the INSERT fail, and the TED sync batch with it.
--
-- Run each statement ON ITS OWN, outside a transaction (no psql -1), between refill slices:
-- CONCURRENTLY locks no writes but waits for every older transaction.
--
-- After each CREATE, check the index is usable. A build that fails or is cancelled leaves an INVALID
-- index, which IF NOT EXISTS then skips silently:
--     SELECT indisvalid FROM pg_index WHERE indexrelid = 'public.ix_tenders_open_deadline'::regclass;
--     SELECT indisvalid FROM pg_index WHERE indexrelid = 'public.ix_ftp_start_date'::regclass;
-- If false:  DROP INDEX CONCURRENTLY public.<name>;  then run its CREATE again.

-- statement 1
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_tenders_open_deadline ON public.tenders (submission_deadline, id)
    WHERE status IN ('open', 'forthcoming');

-- statement 2
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ftp_start_date ON public.ft_funded_projects (start_date DESC NULLS LAST, id)
    WHERE is_test = false;

-- statement 3: the same column indexed twice; ix_tenders_submission_deadline stays.
DROP INDEX CONCURRENTLY IF EXISTS public.idx_tenders_submission_deadline;
