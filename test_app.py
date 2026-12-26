import os
import tempfile

os.environ["LEDGER_DB"] = tempfile.mktemp(suffix=".db")
import app  # noqa: E402


def test_parse():
    assert app.parse_entry("coffee 4.50 with Sam") == (4.5, "coffee")
    assert app.parse_entry("rent 900") == (900.0, "rent")
    assert app.parse_entry("房租 900") == (900.0, "rent")
    assert app.parse_entry("mystery thing 13.37") == (13.37, "other")
    assert app.parse_entry("no amount here") is None
    # Review fixes: count is not the amount; $/decimal wins; commas ok.
    assert app.parse_entry("2 coffees 9") == (9.0, "coffee")
    assert app.parse_entry("coffee $4.50 for 2") == (4.5, "coffee")
    assert app.parse_entry("rent 1,200") == (1200.0, "rent")


def test_page_safety_and_demo():
    assert "esc(r.note)" in app.PAGE  # recent notes are HTML-escaped (XSS)
    assert "1 stitch" in app.PAGE  # singular grammar
    assert "One-click demo" in app.PAGE
    assert "sweaterSvg" in app.PAGE  # real sweater silhouette, not card wall
    assert "Filing receipt" in app.PAGE  # Box receipt card (Momo round 2)
    assert "skewX" in app.PAGE  # deliberately wonky patches


def test_add_and_state():
    r = app.add_entry("coffee 4.50")
    assert r["ok"] and r["category"] == "coffee"
    r = app.add_entry("coffee 100")  # busts the 60 budget
    assert "over your 60 budget" in r["grandma"]
    state = app.sweater_state()
    assert state["totals"]["coffee"] == 104.5
    assert state["patches"][0]["over"] is True
    assert app.add_entry("free hug")["ok"] is False


def test_ledger_and_local_file():
    text = app.ledger_text()
    assert "GRAND TOTAL" in text and "coffee" in text
    r = app.file_to_box()  # no gateway configured -> local demo filing
    assert r["ok"] and r["filed"] == "local"
    os.unlink(os.path.join(os.path.dirname(app.__file__), r["name"]))
    # Receipt: name/time/verdict returned and persisted for refresh.
    rec = r["receipt"]
    assert rec["name"] == r["name"] and rec["filed_at"] and rec["bytes"] > 0
    assert "coffee" in rec["verdict"]  # over-budget scolding in the verdict
    assert app.sweater_state()["last_filing"]["name"] == r["name"]


if __name__ == "__main__":
    test_parse(); test_page_safety_and_demo(); test_add_and_state(); test_ledger_and_local_file()
    print("ALL TESTS PASS")
