-- 382: the portal drops datasets and catalogues; a held one it no longer lists is marked, never deleted.
--
-- DEPLOY ORDER: this migration BEFORE the code (the open-data routes filter on removed_at).
-- It only adds columns, so the code running today is not affected.
ALTER TABLE public.open_data_datasets ADD COLUMN IF NOT EXISTS removed_at timestamptz;
ALTER TABLE public.open_data_catalogues ADD COLUMN IF NOT EXISTS removed_at timestamptz;
