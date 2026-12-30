-- 407: trigram index on the body_txt of the Commission's funding awards (B258, 30 Dec 2026).
-- The Tenderator's "Development cooperation" lens searches these awards with
-- (title ILIKE '%q%' OR body_txt ILIKE '%q%'). title already has idx_economy_items_title_trgm;
-- body_txt had none, so a word that matched no award read all 192,118 bodies: 73 s.
-- Partial: only body_code='commission' AND item_type='funding_recipient' (94 MB of text, ~512 bytes each).
-- The query must repeat both conditions for the planner to use it (api/tenderator.py _intl_coop_rows does).
-- CONCURRENTLY: no lock on writers; it cannot run inside a transaction block.
CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_economy_items_award_body_trgm ON public.economy_items
    USING gin (body_txt gin_trgm_ops)
    WHERE body_code = 'commission' AND item_type = 'funding_recipient';
