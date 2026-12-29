-- 402: indexes for the Tenderator feed's first page (B186, 29 Dec 2026).
--
-- /api/tenders/unified-feed?source=all passed the statement timeout once `tenders` reached 317k rows:
-- the TED page walked the deadline index through every past notice. The query now asks for dated open
-- notices first; these indexes keep that page and its count small as TED grows.
--
-- The indexes carry the title (and CPV) so that the personalised count is answered from the index.
-- Longest values on production that day: TED title 844 bytes, project title 400; a btree row holds 2,700.
--
-- Sizes measured on a local PostgreSQL with rows of the production width: ix_tenders_open_deadline
-- about 10 MB at 45,000 open or forthcoming notices (30,500 on production that day);
-- ix_ftp_start_date about 11 MB at 83,531 funded projects.
--
-- Run each statement on its own, outside a transaction: CREATE INDEX CONCURRENTLY does not lock writes.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_tenders_open_deadline ON public.tenders (submission_deadline, id)
    INCLUDE (status, form_type, cpv_main, title)
    WHERE status IN ('open', 'forthcoming');
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ftp_start_date ON public.ft_funded_projects (start_date DESC NULLS LAST, id)
    INCLUDE (title)
    WHERE is_test = false;
