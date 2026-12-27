-- 360: an item its source no longer serves is marked, not deleted (Open Data reform, 27 Dec 2026).
--
-- Why: the writers only insert and update. A committee that was abolished, an expert group the register
-- dropped or a state aid case withdrawn from DG COMP's file stayed in the API as current.
--
-- Either order: the factory (api/v2/economy_endpoints.py) works without the column and takes it up
-- within ten minutes of this migration, with no restart (api/v2/_removed_column.py).
--
-- Owner rule. Only the job that owns a type's COMPLETE source listing may set or clear removed_at:
--   * only after it has read the source completely (source count at or above the type's floor);
--   * at most 5% of the type's rows in one run; above that it marks nothing and exits non-zero;
--   * with a backup of the rows it is about to mark;
--   * never a news scraper or any partial listing (most recent N, a search, one page).
-- Lists hide marked rows unless include_removed=true; item routes still resolve them and say removed_date.
-- A closed or abolished item the source still serves is NOT removed: it is served with its source status.
--
-- No default and no index: NULL means "served by its source when last read". The change trigger
-- (brubru_touch_if_changed) moves updated_at when removed_at is set or cleared, so incremental
-- sync sees it.

-- WHO MAY MARK (coordinator, 27 Dec 2026): a job marks removed only rows of its own type AND
-- source_kind whose full listing it reads. A rotating or partial job (such as the MEP declarations
-- job, 30 MEPs a day) never marks anything.
BEGIN;

SET LOCAL lock_timeout = '10s';

ALTER TABLE public.economy_items ADD COLUMN IF NOT EXISTS removed_at timestamptz;

COMMENT ON COLUMN public.economy_items.removed_at IS
  'When the job owning this type''s full source listing found the item gone; NULL while the source serves it.';

COMMIT;
