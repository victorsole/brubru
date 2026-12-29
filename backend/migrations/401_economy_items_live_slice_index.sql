-- 401: the exact count of an economy list, read from an index (B170, 29 Dec 2026).
--
-- Every economy list (economy_items, one body and type) answers with `total`, an exact count of the
-- live rows. No index held removed_at or superseded_by, so the count read every row of the slice from
-- the table: /api/v2/eu-financial-institutions/esma/financial-instruments (269,228 rows) took 89.6 s
-- and never answered; commission funding_recipient 70 s; tariff_ruling 41 s. The page itself takes
-- 5 ms (migration 308).
--
-- The predicate is exactly what api/v2/_removed_column.live_where adds. The three date columns are
-- the ones the list's date and change windows filter on, so those counts stay in the index too.
--
-- CONCURRENTLY, so the syncs keep writing while it builds: it cannot run inside a transaction. Apply
-- with autocommit (psql), NOT with scripts/apply_migration.py, which wraps a file in one transaction.

CREATE INDEX CONCURRENTLY IF NOT EXISTS economy_items_live_slice
    ON economy_items (body_code, item_type)
    INCLUDE (document_date, creation_date, updated_at)
    WHERE removed_at IS NULL AND superseded_by IS NULL;
