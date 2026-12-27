-- NNN: eurovoc_concepts marks deprecated concepts and moves updated_at only on change (27 Dec 2026).
--
-- Why: all 107 deprecated EuroVoc concepts were served as current ones. They keep resolving by
-- notation; these columns say so and name the replacement (101 of the 107 have one).
--
-- APPLY BEFORE deploying the commit that reads these columns in api/v2/legislative/eurovoc.py.

SET LOCAL lock_timeout = '10s';

ALTER TABLE public.eurovoc_concepts
    ADD COLUMN IF NOT EXISTS deprecated  boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS replaced_by text;

CREATE INDEX IF NOT EXISTS idx_eurovoc_updated ON public.eurovoc_concepts (updated_at, id);

DROP TRIGGER IF EXISTS trg_eurovoc_concepts_touch ON public.eurovoc_concepts;
CREATE TRIGGER trg_eurovoc_concepts_touch
    BEFORE UPDATE ON public.eurovoc_concepts
    FOR EACH ROW EXECUTE FUNCTION brubru_touch_if_changed('updated_at', '', 'created_at');
