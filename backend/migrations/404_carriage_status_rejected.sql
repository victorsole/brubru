-- 404: a carriage Parliament rejected is REJECTED, not withdrawn or completed (B225, Victor, 29 Dec 2026).
--
-- Apply BEFORE the code that names the value is deployed: comparing the column with a label the
-- type lacks is an error. On its own file and statement: a new enum label cannot be used in the
-- transaction that adds it.
ALTER TYPE carriagestatusenum ADD VALUE IF NOT EXISTS 'REJECTED';
