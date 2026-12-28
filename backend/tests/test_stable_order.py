"""A re-ordered list is not a change; a changed list is."""
import types

from services.sync import stable_order

SEP = {"Aliases": "; ", "Countries concerned": ", "}


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        conn = self

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, *a):
                pass

            def fetchall(self):
                return conn.rows
        return _Cur()

    def rollback(self):
        pass


def _item(body, title="T", summary="new"):
    return types.SimpleNamespace(public_url="u", title=title, summary=summary, body_txt=body, body_html="")


def _run(item, held_body, title="T"):
    stable_order.keep_stored_order([item], _Conn([("u", title, "old", held_body)]), "c", "t", SEP)
    return item


def test_a_reordered_list_keeps_the_stored_text_and_summary():
    item = _run(_item("Name: T\nAliases: a; b\nCountries concerned: China, India"),
                "Name: T\nAliases: b; a\nCountries concerned: India, China")
    assert item.body_txt == "Name: T\nAliases: b; a\nCountries concerned: India, China"
    assert item.summary == "old" and "<li>Aliases: b; a</li>" in item.body_html


def test_a_changed_list_is_written():
    item = _run(_item("Aliases: a; c"), "Aliases: b; a")
    assert item.body_txt == "Aliases: a; c" and item.summary == "new"


def test_a_new_title_keeps_the_new_summary():
    assert _run(_item("Aliases: a", title="N"), "Aliases: a").summary == "new"
