"""28 Dec 2026: the writer clears a withdrawn FTS person's search text, but the table's trigger
rebuilt it whenever any later job wrote the title, summary or text. Run on a real PostgreSQL:
the condition is in the trigger function (migration 370). Skipped where none is installed."""
from pathlib import Path

import pytest
from tests import pg_cluster

pytestmark = pg_cluster.needs_postgres

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "370_withdrawn_fts_person_keeps_no_search_text.sql"


@pytest.fixture(scope="module")
def cursor():
    psycopg2 = pytest.importorskip("psycopg2")
    with pg_cluster.server() as at:
        conn = psycopg2.connect(**at)
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE economy_items (id serial PRIMARY KEY, item_type text, title text, summary text,
                body_txt text, search_vector tsvector, removed_at timestamptz);
            CREATE TABLE fts_commitments (economy_item_id int, beneficiary_type text);""")
        cur.execute(MIGRATION.read_text())
        cur.execute("CREATE TRIGGER economy_items_tsv_trg BEFORE INSERT OR UPDATE OF title, summary, body_txt "
                    "ON economy_items FOR EACH ROW EXECUTE FUNCTION economy_items_tsv_update()")
        yield cur
        conn.close()


@pytest.mark.parametrize("item_type,removed,kind,searchable", [
    ("funding_recipient", True, "Private Persons", False),
    ("funding_recipient", True, None, False),                  # no file columns: may be a person
    ("funding_recipient", True, "Private Companies", True),
    ("funding_recipient", False, "Private Persons", True),     # still in the file
    ("tender", True, None, True),                              # another kind of removed item
])
def test_a_later_write_does_not_bring_the_name_back(cursor, item_type, removed, kind, searchable):
    cursor.execute("INSERT INTO economy_items (item_type, title) VALUES (%s, 'Jane Roe') RETURNING id", (item_type,))
    row = cursor.fetchone()[0]
    if kind:
        cursor.execute("INSERT INTO fts_commitments VALUES (%s, %s)", (row, kind))
    if removed:
        cursor.execute("UPDATE economy_items SET removed_at = now(), search_vector = NULL WHERE id = %s", (row,))
        if searchable:
            cursor.execute("UPDATE economy_items SET title = title WHERE id = %s", (row,))
    for column in ("title", "summary", "body_txt"):
        cursor.execute(f"UPDATE economy_items SET {column} = 'Jane Roe' WHERE id = %s", (row,))
        cursor.execute("SELECT coalesce(search_vector @@ plainto_tsquery('english', 'roe'), false) "
                       "FROM economy_items WHERE id = %s", (row,))
        assert cursor.fetchone()[0] is searchable, column
