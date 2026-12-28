-- Migration 381: the Publications Office's own identifier of a summary of EU legislation,
-- so sync_legissum_cellar.py matches a held row once and then by number, not by title.
ALTER TABLE public.legissum_summaries ADD COLUMN IF NOT EXISTS legissum_id text;
-- Every act the summary covers (celex keeps the main one; 569 summaries name more than one).
ALTER TABLE public.legissum_summaries ADD COLUMN IF NOT EXISTS acts text[];
CREATE UNIQUE INDEX IF NOT EXISTS legissum_summaries_legissum_id_key
    ON public.legissum_summaries (legissum_id) WHERE legissum_id IS NOT NULL;
