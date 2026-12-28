-- 370: a dropped FTS row that is, or may be, a natural person keeps an empty search text (28 Dec 2026).
--
-- scripts/sync_fts_commitments.py clears search_vector when it marks such a row removed (owner
-- decision: the stored values stay, masked). The trigger rebuilds search_vector whenever title,
-- summary or body_txt is written, so any later job editing the row would make the name searchable
-- again. The same rule as the writer's: removed, and not known to be other than a private person.
-- The function body is the live one of 28 Dec 2026 plus that condition.
--
-- Depends on 313 (fts_commitments) and 360 (economy_items.removed_at). Function only: no rows change.
CREATE OR REPLACE FUNCTION public.economy_items_tsv_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    IF NEW.removed_at IS NOT NULL AND NEW.item_type = 'funding_recipient' AND NOT EXISTS (
            SELECT 1 FROM public.fts_commitments c
            WHERE c.economy_item_id = NEW.id AND c.beneficiary_type <> 'Private Persons') THEN
        NEW.search_vector := NULL;
        RETURN NEW;
    END IF;
    NEW.search_vector := to_tsvector('english',
        coalesce(NEW.title, '') || ' ' || coalesce(NEW.summary, '') || ' '
        || left(coalesce(NEW.body_txt, ''), 200000));
    RETURN NEW;
END $function$;
