-- 390: economy_items.superseded_by
--
-- A publication read from the Publications Office (source_kind cellar_pub) that the body's own
-- website later lists is superseded by the website's row: lists hide it, its id still answers. It
-- is not "removed" (removed_at says the source no longer serves the work, which would be false).
--
-- Additive and idempotent. The readers and the writer check that the column exists, so this and the
-- deploy may land in either order.
BEGIN;
ALTER TABLE economy_items ADD COLUMN IF NOT EXISTS superseded_by bigint;
COMMENT ON COLUMN economy_items.superseded_by IS 'Id of the row that replaces this one in lists (migration 390).';
COMMIT;
