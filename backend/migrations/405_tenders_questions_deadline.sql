-- 405: the last day to ask the buyer questions, in its own column (O329, Victor 30 Dec 2026).
--
-- TED states it as BT-13 (eForms "additional information deadline"; search fields BT-13(d)-Lot and
-- BT-13(t)-Lot, also given combined as DD). Until 29 Dec it was stored as the submission deadline
-- (B246), which closed notices one to three weeks early; B246 moved those rows to the real deadline
-- and the questions date was dropped. This column keeps it under its own name.
--
-- Adding a nullable column with no default rewrites nothing and locks the table only briefly.
-- The table already carries its RLS policies and Data API grants (they cover new columns).

ALTER TABLE public.tenders ADD COLUMN IF NOT EXISTS questions_deadline timestamptz;

COMMENT ON COLUMN public.tenders.questions_deadline IS
  'Last day to ask the buyer questions (TED BT-13, first lot). Not the submission deadline.';
