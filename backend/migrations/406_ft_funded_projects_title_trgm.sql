-- 406: trigram index on ft_funded_projects.title (B258, 30 Dec 2026).
-- The Tenderator feed filters funded projects with title ILIKE '%q%'. Without a trigram index the planner
-- walks ix_ftp_start_date and filters all 83,531 rows of a 754 MB table: 9.8 s for one search, and the
-- whole "All sources" search waited 16 s in-process, 26-105 s in the browser. pg_trgm GIN serves ILIKE.
-- CONCURRENTLY: no lock on writers; it cannot run inside a transaction block.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ftp_title_trgm ON public.ft_funded_projects USING gin (title gin_trgm_ops);
