-- 380: a document in amendment_documents is (pe_reference, document_type), not the PE number alone.
--
-- A committee's draft opinion (PA) and the opinion it adopts (AD) carry the same PE number
-- (ITRE-PA-781230 and ITRE-AD-781230 are both PE781.230), so the old unique key could hold only one
-- of the two.
--
-- DEPLOY ORDER: the CODE FIRST, then this migration. The code before this branch writes
-- ON CONFLICT (pe_reference) in both amendment writers; once the constraint is gone, every one of
-- those writes fails. scripts/sync_ep_opinions.py --apply refuses to write until this is applied.

CREATE UNIQUE INDEX IF NOT EXISTS amendment_documents_pe_type_key
    ON amendment_documents (pe_reference, document_type);
ALTER TABLE amendment_documents DROP CONSTRAINT IF EXISTS amendment_documents_pe_reference_key;
CREATE INDEX IF NOT EXISTS ix_amendment_documents_pe_reference ON amendment_documents (pe_reference);
