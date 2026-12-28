-- 400: cohesiondata drops datasets; a held one its catalogue no longer lists is marked, never deleted.
--
-- On 28 Dec 2026, 13 of 1,515 held datasets were no longer in the catalogue and were served as current.
-- DEPLOY ORDER: any. The routes and the weekly job work before and after; the job marks nothing until
-- the column exists. Adds one column; no rows change.
BEGIN;
ALTER TABLE public.eu_cohesion_datasets ADD COLUMN IF NOT EXISTS removed_at timestamptz;
COMMIT;
