-- 331: European Council, Euro Summit and Eurogroup meetings, from the Council's own meeting feeds (16 Dec 2026).
--
-- Why: /euco-meetings and /eurogroup-meetings read council_register_items, which a browser scrape filled once,
-- on 5 June 2026 (4 and 5 meetings). The European Council of 16 December 2026 was still stored on the 17th, and
-- the Special European Council of 26-27 November was missing. The Council publishes one meetings feed per body
-- (www.consilium.europa.eu/en/rss/meetings.ashx?cat=euco|euros|eurog): plain XML, reachable from Railway, each
-- listing every meeting to come and the latest past ones, 50 at most. Each meeting carries the Council's own
-- page id (guid), which stays when the Council moves the meeting to another day (the European Council of 17-18
-- December became 16 December under the same id), so a move updates the row instead of adding a second one.
--
-- Written by scripts/sync_council_meeting_feeds.py, the only writer.

SET LOCAL lock_timeout = '10s';

CREATE TABLE IF NOT EXISTS public.council_feed_meetings (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    body         text NOT NULL,
    guid         bigint NOT NULL,
    title        text NOT NULL,
    summary      text,
    start_date   date NOT NULL,
    end_date     date,
    public_url   text NOT NULL,
    feed_url     text NOT NULL,
    removed_at   timestamptz,
    old_ids      uuid[] NOT NULL DEFAULT '{}',
    first_seen   timestamptz NOT NULL DEFAULT now(),
    last_updated timestamptz NOT NULL DEFAULT now(),
    scraped_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ux_council_feed_meetings_body_guid UNIQUE (body, guid),
    CONSTRAINT ck_council_feed_meetings_body CHECK (body IN ('european_council', 'euro_summit', 'eurogroup')),
    CONSTRAINT ck_council_feed_meetings_span CHECK (end_date IS NULL OR end_date > start_date)
);

CREATE INDEX IF NOT EXISTS ix_council_feed_meetings_body_start ON public.council_feed_meetings (body, start_date DESC);
CREATE INDEX IF NOT EXISTS ix_council_feed_meetings_old_ids ON public.council_feed_meetings USING gin (old_ids);

DROP TRIGGER IF EXISTS trg_council_feed_meetings_touch ON public.council_feed_meetings;
CREATE TRIGGER trg_council_feed_meetings_touch
    BEFORE UPDATE ON public.council_feed_meetings
    FOR EACH ROW EXECUTE FUNCTION brubru_touch_if_changed('last_updated', 'scraped_at', 'first_seen');

ALTER TABLE public.council_feed_meetings ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS council_feed_meetings_read ON public.council_feed_meetings;
CREATE POLICY council_feed_meetings_read ON public.council_feed_meetings
    FOR SELECT TO anon, authenticated USING (true);

DROP POLICY IF EXISTS council_feed_meetings_service_all ON public.council_feed_meetings;
CREATE POLICY council_feed_meetings_service_all ON public.council_feed_meetings
    FOR ALL TO service_role USING (true) WITH CHECK (true);

GRANT SELECT ON public.council_feed_meetings TO anon, authenticated;
GRANT ALL    ON public.council_feed_meetings TO service_role;

COMMENT ON TABLE public.council_feed_meetings IS
    'European Council, Euro Summit and Eurogroup meetings as the Council lists them in its meeting feeds; one row per meeting page (body, guid).';
COMMENT ON COLUMN public.council_feed_meetings.guid IS
    'The Council''s id for the meeting page, from the feed. It stays when the meeting moves to another day.';
COMMENT ON COLUMN public.council_feed_meetings.summary IS
    'The feed''s description of the meeting (what the leaders or ministers will discuss, or discussed); null when the feed gives none.';
COMMENT ON COLUMN public.council_feed_meetings.start_date IS
    'First day, read from the meeting''s address on consilium.europa.eu (/meetings/<body>/YYYY/MM/DD[-DD]/).';
COMMENT ON COLUMN public.council_feed_meetings.end_date IS
    'Last day when the meeting runs over more than one day; null for a one-day meeting.';
COMMENT ON COLUMN public.council_feed_meetings.removed_at IS
    'Set when the feed stopped listing a meeting dated inside the span it still covers (a meeting cancelled, or replaced by another page). A meeting older than the feed''s oldest item is not removed: it only fell off the end of the list.';
COMMENT ON COLUMN public.council_feed_meetings.old_ids IS
    'Ids the same meeting had in council_register_items, which these routes read until 16 Dec 2026. The item routes accept them.';
