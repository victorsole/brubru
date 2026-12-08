-- 327_transparency_register_left_and_accredited_persons.sql (O263, 8 Dec 2026)
--
-- 1. eu_transparency_register.removed_from_register_at
--
--    The nightly job loads the register's official daily file and only ever added or updated
--    rows, so an organisation that left the register stayed in the table and was served as if
--    still registered: 1,599 of 19,796 rows on 8 Dec 2026 (official file of 7 Dec: 18,197).
--
--    removed_from_register_at = the date of the first daily file in which the organisation was
--    absent. NULL = in the latest file. Cleared when an organisation comes back.
--    One writer: scripts/backfill_eu_transparency_register.py.
--
--    Backfill for the organisations already gone: until this migration the job stamped
--    updated_at = now() on every row of every nightly file (146 distinct nights since May 2026),
--    so for a row absent from the latest file, updated_at is the last night it was present. The
--    first file without it is the following night. The backfill itself is run by the job's
--    first run (it knows the file); this migration only adds the column.
--
-- 2. eu_transparency_register_accredited_persons
--
--    The register's second daily file (odplastaccreditedxml_en): the persons who hold a European
--    Parliament access pass on behalf of a registered organisation: first name, last name,
--    organisation, start and end date of the accreditation. 8,950 on 7 Dec 2026. Brubru stored
--    only the number of passes per organisation. The file carries no email address or other
--    contact detail, and neither does the organisations file.
--
--    Column trio as elsewhere: first_seen = first file with the row, last_updated = last change of
--    the row, scraped_at = when the job first stored it (the nightly file repeats every person, and
--    the job writes a row only when it changed, so there is no per-night stamp).

ALTER TABLE public.eu_transparency_register
    ADD COLUMN IF NOT EXISTS removed_from_register_at timestamptz;

COMMENT ON COLUMN public.eu_transparency_register.removed_from_register_at IS
    'Date of the first official daily file without this organisation (O263). NULL = in the latest file. Writer: backfill_eu_transparency_register.py.';

CREATE INDEX IF NOT EXISTS idx_etr_removed
    ON public.eu_transparency_register (removed_from_register_at)
    WHERE removed_from_register_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.eu_transparency_register_accredited_persons (
    id                        bigserial   PRIMARY KEY,
    org_identification_code   varchar(64) NOT NULL,
    org_name                  text,
    first_name                text        NOT NULL,
    last_name                 text        NOT NULL,
    accreditation_start_date  date        NOT NULL,
    accreditation_end_date    date,
    removed_from_file_at      timestamptz,
    scraped_at                timestamptz NOT NULL DEFAULT now(),
    first_seen                timestamptz NOT NULL DEFAULT now(),
    last_updated              timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT eu_tr_accredited_persons_key
        UNIQUE (org_identification_code, first_name, last_name, accreditation_start_date)
);

COMMENT ON TABLE public.eu_transparency_register_accredited_persons IS
    'Persons holding a European Parliament access pass for a registered organisation, from the register''s daily accredited-persons file (O263). removed_from_file_at = first file without the row.';

CREATE INDEX IF NOT EXISTS idx_etr_ap_org
    ON public.eu_transparency_register_accredited_persons (org_identification_code);
CREATE INDEX IF NOT EXISTS idx_etr_ap_last_name
    ON public.eu_transparency_register_accredited_persons (lower(last_name));
CREATE INDEX IF NOT EXISTS idx_etr_ap_updated
    ON public.eu_transparency_register_accredited_persons (last_updated DESC);

ALTER TABLE public.eu_transparency_register_accredited_persons ENABLE ROW LEVEL SECURITY;

-- Public read (the Commission publishes the file as open data); only service_role writes.
DROP POLICY IF EXISTS eu_tr_accredited_persons_read ON public.eu_transparency_register_accredited_persons;
CREATE POLICY eu_tr_accredited_persons_read ON public.eu_transparency_register_accredited_persons
    FOR SELECT TO anon, authenticated USING (true);

DROP POLICY IF EXISTS eu_tr_accredited_persons_service_all ON public.eu_transparency_register_accredited_persons;
CREATE POLICY eu_tr_accredited_persons_service_all ON public.eu_transparency_register_accredited_persons
    FOR ALL TO service_role USING (true) WITH CHECK (true);

GRANT SELECT ON public.eu_transparency_register_accredited_persons TO anon, authenticated;
GRANT ALL    ON public.eu_transparency_register_accredited_persons TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.eu_transparency_register_accredited_persons_id_seq TO service_role;
