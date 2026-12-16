-- 332: every committee taking part in an agenda (O277, 16 Dec 2026).
--
-- A joint meeting (a CJnn reference) and an agenda held with associated committees are listed in
-- the eMeeting agenda archive of EACH committee taking part: on 16 Dec 2026, 408 joint agendas
-- under two committees and 25 under three; 284 of the 1,358 stored agendas are listed by more than
-- one committee. ep_emeeting_agendas kept one committee per agenda, so asking
-- /parliament/committee-agendas or /parliament/emeeting for the other committee missed it:
-- 336 agendas missed in all (ENVI 40, LIBE 35, BUDG 32, AFET 25, ...).
--
-- committee_codes: every committee whose archive lists the agenda, the filing committee included.
-- Written by scripts/sync_ep_emeeting.py from the archive lists it already reads on every run.
-- Not a change of the agenda: added to the ignored columns of the change trigger, so filling it
-- does not re-date 1,358 agendas (updated_at keeps meaning "the agenda changed").
-- Existing rows start with their filing committee; the first sync run after this fills the rest.

ALTER TABLE public.ep_emeeting_agendas
    ADD COLUMN IF NOT EXISTS committee_codes text[] NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS ix_ep_emeeting_agendas_committee_codes
    ON public.ep_emeeting_agendas USING gin (committee_codes);

COMMENT ON COLUMN public.ep_emeeting_agendas.committee_codes IS
    'Every committee whose eMeeting agenda archive lists this agenda, the filing committee (committee_code) included (migration 332). A joint meeting lists all its committees. Not a change signal: ignored by the change trigger.';

-- The trigger first: the fill below must not re-date the agendas.
DROP TRIGGER IF EXISTS trg_ep_emeeting_agendas_touch ON public.ep_emeeting_agendas;
CREATE TRIGGER trg_ep_emeeting_agendas_touch BEFORE UPDATE ON public.ep_emeeting_agendas
    FOR EACH ROW EXECUTE FUNCTION brubru_touch_if_changed('updated_at', 'fetched_at,event_reference,committee_codes', 'first_seen');

UPDATE public.ep_emeeting_agendas
   SET committee_codes = ARRAY[committee_code::text]
 WHERE committee_codes = '{}' AND committee_code IS NOT NULL;
