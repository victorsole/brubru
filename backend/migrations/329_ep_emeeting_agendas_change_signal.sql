-- 329: ep_emeeting_agendas gets a change signal (O276, 15 Dec 2026).
--
-- /parliament/committee-agendas and /parliament/emeeting serve this table. It kept no date of
-- change: fetched_at is set on the first read only, and scripts/sync_ep_emeeting.py, which
-- re-reads every committee's newest agendas twice a day, overwrites a row when eMeeting adds a
-- document or a language version, without dating it. So updated_date was null on both routes and
-- updated_from counted the first read. Measured 15 Dec: 351 of 1,358 agendas gained documents
-- after their first read (median one day later, up to 57 days).
--
-- updated_at is kept by brubru_touch_if_changed (migration 245): it moves when a content column
-- changes and holds otherwise. Ignored: fetched_at (bookkeeping) and event_reference, which
-- eMeeting's agenda archive gives differently from one call to the next for the same agenda
-- (ECON(2026)1103_1: 23831086, then 23831085, minutes apart), so a re-read would read as a change.
-- Anchored: first_seen.
--
-- Existing rows start at the last content change Brubru recorded: the later of the first read
-- and the arrival of the agenda's newest document (ep_emeeting_documents.first_seen). A change
-- before today that added no document (an item retitled) is not dated. New rows start at their
-- insert.

SET LOCAL lock_timeout = '10s';

ALTER TABLE public.ep_emeeting_agendas ADD COLUMN IF NOT EXISTS updated_at timestamptz;

UPDATE public.ep_emeeting_agendas a
   SET updated_at = greatest(a.fetched_at, coalesce(d.last_doc, a.fetched_at))
  FROM (SELECT x.id, max(doc.first_seen) AS last_doc
          FROM public.ep_emeeting_agendas x
          LEFT JOIN public.ep_emeeting_documents doc ON doc.agenda_id = x.id
         GROUP BY x.id) d
 WHERE d.id = a.id AND a.updated_at IS NULL;

ALTER TABLE public.ep_emeeting_agendas ALTER COLUMN updated_at SET DEFAULT now();
ALTER TABLE public.ep_emeeting_agendas ALTER COLUMN updated_at SET NOT NULL;

COMMENT ON COLUMN public.ep_emeeting_agendas.updated_at IS
    'Last change of the agenda (migration 329): kept by brubru_touch_if_changed, which ignores fetched_at and event_reference. Rows older than 15 Dec 2026 start at their newest recorded document.';

CREATE INDEX IF NOT EXISTS idx_ep_emeeting_agendas_updated_at
    ON public.ep_emeeting_agendas (updated_at DESC);

DROP TRIGGER IF EXISTS trg_ep_emeeting_agendas_touch ON public.ep_emeeting_agendas;
CREATE TRIGGER trg_ep_emeeting_agendas_touch BEFORE UPDATE ON public.ep_emeeting_agendas
    FOR EACH ROW EXECUTE FUNCTION brubru_touch_if_changed('updated_at', 'fetched_at,event_reference', 'first_seen');
