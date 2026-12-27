-- NNN: eu_general_publications keeps a change signal (27 Dec 2026).
--
-- Why: the table had first_seen and fetched_at only, so /general-publications served
-- updated_date = null on every item and could not be synced incrementally. Columns follow
-- council_feed_meetings (331): first_seen / last_updated / scraped_at.
--
-- APPLY BEFORE deploying the commit that adds the columns to models/general_publication.py:
-- without them every read of the table fails.

SET LOCAL lock_timeout = '10s';

ALTER TABLE public.eu_general_publications
    ADD COLUMN IF NOT EXISTS last_updated timestamptz,
    ADD COLUMN IF NOT EXISTS scraped_at   timestamptz;

-- Existing rows: their last change known to us is when they were written. Using now() would
-- make all of them look changed today.
UPDATE public.eu_general_publications
   SET last_updated = COALESCE(last_updated, first_seen),
       scraped_at   = COALESCE(scraped_at, fetched_at)
 WHERE last_updated IS NULL OR scraped_at IS NULL;

ALTER TABLE public.eu_general_publications
    ALTER COLUMN last_updated SET DEFAULT now(),
    ALTER COLUMN last_updated SET NOT NULL,
    ALTER COLUMN scraped_at SET DEFAULT now(),
    ALTER COLUMN scraped_at SET NOT NULL;

CREATE INDEX IF NOT EXISTS ix_eu_general_publications_last_updated
    ON public.eu_general_publications (last_updated, id);
CREATE INDEX IF NOT EXISTS ix_eu_general_publications_first_seen
    ON public.eu_general_publications (first_seen, id);

DROP TRIGGER IF EXISTS trg_eu_general_publications_touch ON public.eu_general_publications;
CREATE TRIGGER trg_eu_general_publications_touch
    BEFORE UPDATE ON public.eu_general_publications
    FOR EACH ROW EXECUTE FUNCTION brubru_touch_if_changed('last_updated', 'scraped_at', 'first_seen');
