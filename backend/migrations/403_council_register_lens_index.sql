-- Council Watch's interest lens (B212): a short register document is matched on its whole text, a long one on
-- its head. Without this index the database ran a pattern over 1.2 GB of text on every load: about 50 s.
-- Apply BEFORE the code that queries it (backend/api/council_watch.py, _LENS_TSV: the two expressions must
-- stay identical). CONCURRENTLY: run outside a transaction.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_inst_pub_council_lens
    ON institutional_publications
 USING gin (to_tsvector('simple'::regconfig,
            CASE WHEN octet_length(html_content) < 15000 THEN html_content ELSE left(html_content, 3000) END))
 WHERE source_slug = 'consilium_register' AND category = 'document';
