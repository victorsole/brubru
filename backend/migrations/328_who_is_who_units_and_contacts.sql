-- 328: Who is Who carries the EU's whole directory, not the part a name or a code could hold apart (15 Dec 2026).
--
-- Measured against the Publications Office's own data the same day: 10,107 organisational units, 16,558 posts held,
-- 9,516 people. The job served 4,781 departments and 15,718 posts. It built a department only where a named person
-- sat, and keyed it by its code or, without one, by its English name; neither is unique (632 codes are shared, and
-- 336 uncoded units with people share 120 names), so units were merged. A unit is now keyed by its own URI
-- (org_uri); an existing row keeps its id when its unit claims it.
--
-- New on a department: its URI, parent, type, names in every language the source gives, contacts (emails, phones,
-- address, homepages), when its content last changed and when it left the directory.
-- New on an official (a post held): the post's URI, its unit's URI and id, start date, what the post does, the
-- role it is held in, its status (assignment, acting...) and the post's work contacts, which the EU publishes
-- (Victor, 15 Dec 2026: served). Gender and nationality, also in the source, are never stored.
--
-- Columns only, on existing tables: their grants already cover them. Idempotent.

ALTER TABLE who_is_who_departments
    ADD COLUMN IF NOT EXISTS org_uri            text,
    ADD COLUMN IF NOT EXISTS parent_uri         text,
    ADD COLUMN IF NOT EXISTS parent_id          uuid,
    ADD COLUMN IF NOT EXISTS unit_type          text,
    ADD COLUMN IF NOT EXISTS unit_type_code     text,
    ADD COLUMN IF NOT EXISTS names              jsonb,
    ADD COLUMN IF NOT EXISTS contact            jsonb,
    ADD COLUMN IF NOT EXISTS content_updated_at timestamptz,
    ADD COLUMN IF NOT EXISTS removed_at         timestamptz;

CREATE UNIQUE INDEX IF NOT EXISTS who_is_who_departments_org_uri_unique
    ON who_is_who_departments (org_uri) WHERE org_uri IS NOT NULL;
CREATE INDEX IF NOT EXISTS who_is_who_departments_parent_id_idx ON who_is_who_departments (parent_id);

-- The same change-time rule as the officials table (migration 234): fetched_at alone never moves it.
UPDATE who_is_who_departments SET content_updated_at = fetched_at WHERE content_updated_at IS NULL;
DROP TRIGGER IF EXISTS trg_who_is_who_departments_changes ON who_is_who_departments;
CREATE TRIGGER trg_who_is_who_departments_changes
    BEFORE INSERT OR UPDATE ON who_is_who_departments
    FOR EACH ROW EXECUTE FUNCTION brubru_track_content_change('first_seen', 'fetched_at');

ALTER TABLE who_is_who_officials
    ADD COLUMN IF NOT EXISTS membership_uri  text,
    ADD COLUMN IF NOT EXISTS org_uri         text,
    ADD COLUMN IF NOT EXISTS department_id   uuid,
    ADD COLUMN IF NOT EXISTS start_date      date,
    ADD COLUMN IF NOT EXISTS description     text,
    ADD COLUMN IF NOT EXISTS role            text,
    ADD COLUMN IF NOT EXISTS position_status text,
    ADD COLUMN IF NOT EXISTS contact         jsonb;

CREATE INDEX IF NOT EXISTS who_is_who_officials_department_id_idx ON who_is_who_officials (department_id);
CREATE INDEX IF NOT EXISTS who_is_who_officials_membership_uri_idx ON who_is_who_officials (membership_uri);
