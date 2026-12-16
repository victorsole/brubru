-- 330: transparency_meetings is filled from the Commission's own meetings exports (O275, B030, B039; 16 Dec 2026).
--
-- Until now the table was built by scripts/ingest_transparency_meetings.py, which read 1,383 listing pages of the
-- Transparency Initiative site three times a day (about 25 minutes each). Measured 16 Dec against the Commission's
-- exports (EU Open Data portal, record european-commission-meetings-with-interest-representatives, CC BY 4.0):
-- the register id of the organisation met was empty in all 31,853 rows, the 2019-24 Commission's 15,707 cabinet
-- meetings were missing (8 held), and about 4,177 rows were the same meeting stored again from a second host's page
-- (a Commissioner's page and the cabinet's page list one meeting). The exports carry every organisation with its
-- register id and every Commission person present with their title, one record per meeting.
--
-- From now on scripts/sync_commission_meetings_exports.py loads the four files (cabinets 2014-19, 2019-24, 2024-29,
-- Directors-General), meetings from 2019 (the retention floor). One row per meeting. A row the page scraper made
-- keeps its id when it is that meeting; the ids of the other copies are kept in merged_ids, so an old link still
-- finds its meeting. Rows the files do not carry (yet) stay, with source 'page'. The scraped rows as they stood are
-- backed up as CSV (31,853 rows, 1,383 pages) outside the database.
--
-- New columns:
--   organisations   every organisation met, [{"name", "register_id"}], as the export gives them
--   register_ids    their Transparency Register ids, for the filter (GIN)
--   staff           every Commission person present, [{"name", "title"}]
--   source          'commission_export' (one of the four files) or 'page' (read from the site's pages)
--   source_file     the export it came from, e.g. meetingscommissionrepresentatives2429
--   export_key      the meeting's key in the exports (built: the files give no meeting id), unique
--   content_hash    a hash of the fields the export gives, so a daily run reads keys and hashes, not rows
--   merged_ids      ids of page rows folded into this meeting
-- host_uuid becomes nullable: 48 meetings of two discontinued services (the UK Task Force, the Structural Reform
-- Support Service) have no host page on the Commission's site.
--
-- The change signal (last_updated, migration 245's brubru_touch_if_changed) now also ignores merged_ids:
-- folding a copy into a meeting is bookkeeping, not a change of the meeting.
--
-- meeting_key (migration 283, GENERATED from host, day, organisation, subject, location, other staff) stays the page
-- scraper's identity: its unique index now covers page rows only. An export row's identity is export_key; two
-- export meetings that differ only in what meeting_key leaves out (a title, a register id) would otherwise collide.
-- scripts/ingest_transparency_meetings.py names the same predicate in its ON CONFLICT.

SET LOCAL lock_timeout = '10s';

ALTER TABLE public.transparency_meetings
    ADD COLUMN IF NOT EXISTS organisations jsonb NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS register_ids text[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS staff jsonb NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'page',
    ADD COLUMN IF NOT EXISTS source_file text,
    ADD COLUMN IF NOT EXISTS export_key text,
    ADD COLUMN IF NOT EXISTS content_hash text,
    ADD COLUMN IF NOT EXISTS merged_ids uuid[] NOT NULL DEFAULT '{}';

ALTER TABLE public.transparency_meetings ALTER COLUMN host_uuid DROP NOT NULL;

ALTER TABLE public.transparency_meetings DROP CONSTRAINT IF EXISTS ck_transparency_meetings_source;
ALTER TABLE public.transparency_meetings
    ADD CONSTRAINT ck_transparency_meetings_source CHECK (source IN ('page', 'commission_export'));

CREATE UNIQUE INDEX IF NOT EXISTS ux_transparency_meetings_export_key ON public.transparency_meetings (export_key);
DROP INDEX IF EXISTS public.ux_transparency_meetings_meeting_key;
CREATE UNIQUE INDEX ux_transparency_meetings_meeting_key ON public.transparency_meetings (meeting_key) WHERE source = 'page';
CREATE INDEX IF NOT EXISTS ix_tr_meet_register_ids ON public.transparency_meetings USING gin (register_ids);
CREATE INDEX IF NOT EXISTS ix_tr_meet_merged_ids ON public.transparency_meetings USING gin (merged_ids);

DROP TRIGGER IF EXISTS trg_transparency_meetings_touch ON public.transparency_meetings;
CREATE TRIGGER trg_transparency_meetings_touch
    BEFORE UPDATE ON public.transparency_meetings
    FOR EACH ROW EXECUTE FUNCTION brubru_touch_if_changed('last_updated', 'scraped_at,merged_ids', 'first_seen');

COMMENT ON COLUMN public.transparency_meetings.organisations IS
    'Every organisation met, [{"name", "register_id"}], from the Commission''s meetings exports; [] on rows read from pages.';
COMMENT ON COLUMN public.transparency_meetings.register_ids IS
    'Transparency Register ids of the organisations met (from the exports), for the transparency_register_id filter.';
COMMENT ON COLUMN public.transparency_meetings.staff IS
    'Every Commission person present, [{"name", "title"}], from the exports; [] on rows read from pages.';
COMMENT ON COLUMN public.transparency_meetings.source IS
    '''commission_export'': one of the Commission''s four meetings exports; ''page'': read from the Transparency Initiative pages and not (yet) in a file.';
COMMENT ON COLUMN public.transparency_meetings.export_key IS
    'The meeting''s key in the exports, built by sync_commission_meetings_exports.py (the files give no meeting id).';
COMMENT ON COLUMN public.transparency_meetings.merged_ids IS
    'Ids of page rows folded into this meeting: the same meeting read from a second host''s page. The item route accepts them.';
