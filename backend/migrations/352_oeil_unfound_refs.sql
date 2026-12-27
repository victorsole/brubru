-- 352: procedure references other tables name that OEIL answered "not found" to (27 Dec 2026).
-- sync_oeil_procedures.py reads such a reference again only after a month. The script works
-- before and after this runs.

BEGIN;

CREATE TABLE IF NOT EXISTS public.oeil_unfound_refs (
    procedure_ref TEXT        PRIMARY KEY,
    first_seen    TIMESTAMPTZ NOT NULL DEFAULT now(),   -- first not-found answer
    last_updated  TIMESTAMPTZ NOT NULL DEFAULT now(),
    scraped_at    TIMESTAMPTZ NOT NULL DEFAULT now()    -- last not-found answer
);

ALTER TABLE public.oeil_unfound_refs ENABLE ROW LEVEL SECURITY;
GRANT ALL ON public.oeil_unfound_refs TO service_role;   -- the writer's own bookkeeping, not served

COMMIT;
