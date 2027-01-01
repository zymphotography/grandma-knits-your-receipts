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
    assert "disasterSvg" in app.PAGE and "BUDGET: BROKEN" in app.PAGE  # round 3
    assert "YOU BROKE THE SWEATER" in app.PAGE
    assert "Reset ledger" in app.PAGE and "/api/reset" in app.PAGE  # round 4 clean demo
    assert "app.box.com/file/" in app.PAGE  # clickable Box receipt link
    assert "Restore from Box" in app.PAGE and "/api/restore" in app.PAGE  # round 5
    assert "Share sweater image" in app.PAGE and "/api/share.svg" in app.PAGE
    assert "Grandma notices" in app.PAGE and "Ugliest Sweater entry" in app.PAGE  # round 6
    assert "Pretend the Sprite died" in app.PAGE and "/api/drill" in app.PAGE


def test_add_and_state():
    r = app.add_entry("coffee 4.50")
    assert r["ok"] and r["category"] == "coffee"
    r = app.add_entry("coffee 100")  # busts the 60 budget
    assert "over your 60 budget" in r["grandma"]
    assert "bean water" in r["grandma"]  # roast names the actual spend
    assert "YOU DIDN'T BREAK THE BUDGET. YOU BROKE THE SWEATER." in r["grandma"]
    state = app.sweater_state()
    assert state["totals"]["coffee"] == 104.5
    assert state["patches"][0]["over"] is True
    assert any("OVER" in n for n in state["notices"])  # round 6 agent insight
    assert app.add_entry("free hug")["ok"] is False


def test_ledger_and_local_file():
    text = app.ledger_text()
    assert "GRAND TOTAL" in text and "coffee" in text
    r = app.file_to_box()  # no gateway configured -> local demo filing
    assert r["ok"] and r["filed"] == "local"
    os.unlink(os.path.join(os.path.dirname(app.__file__), r["name"]))
    os.unlink(os.path.join(os.path.dirname(app.__file__), r["receipt"]["card_name"]))
    # Receipt: name/time/verdict returned and persisted for refresh.
    rec = r["receipt"]
    assert rec["name"] == r["name"] and rec["filed_at"] and rec["bytes"] > 0
    assert "coffee" in rec["verdict"]  # over-budget scolding in the verdict
    assert app.sweater_state()["last_filing"]["name"] == r["name"]


def test_box_retry_once_on_500():
    import io
    import json as _json
    import urllib.error
    calls = []

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def flaky(req, timeout=30):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 500, "boom", None, None)
        return Resp(_json.dumps({"entries": [{"id": str(40 + len(calls))}]}).encode())

    old_url, old_open = app.BOX_GATEWAY_URL, app.urllib.request.urlopen
    app.BOX_GATEWAY_URL = "http://sprite.internal/v1/gateway/box/test"
    app.urllib.request.urlopen = flaky
    try:
        r = app.file_to_box()
    finally:
        app.BOX_GATEWAY_URL, app.urllib.request.urlopen = old_url, old_open
    # Round 6: ledger (500 then ok) + sweater card upload = 3 calls, 2 Box files.
    assert r["filed"] == "box" and r["box_file_id"] == "42" and len(calls) == 3
    assert r["receipt"]["box_url"] == "https://app.box.com/file/42"
    assert r["receipt"]["card_box_file_id"] == "43"
    assert app.last_filing()["card_box_url"] == "https://app.box.com/file/43"


def test_restore_from_box_and_share():
    import io
    import json as _json
    # Round 5: ledger carries machine-readable entries; Box read-back re-knits.
    app.reset_ledger()
    app.add_entry("coffee 4.50"); app.add_entry("rent 900")
    saved = app.ledger_text()
    assert "ENTRIES_JSON" in saved
    assert len(app.parse_ledger_entries(saved)) == 2

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_box(req, timeout=30):
        if req.full_url.endswith("/upload/files/content"):  # drill auto-files first
            return Resp(b'{"entries":[{"id":"42"}]}')
        if "/2.0/folders/0/items" in req.full_url:  # filings wiped: list Box root
            return Resp(b'{"entries":[{"id":"42","name":"grandmas-ledger-20990101-000000.txt"}]}')
        if req.full_url.endswith("/2.0/files/42/content"):
            return Resp(saved.encode())
        raise AssertionError(req.full_url)

    old_url, old_open = app.BOX_GATEWAY_URL, app.urllib.request.urlopen
    app.BOX_GATEWAY_URL = "http://sprite.internal/v1/gateway/box/test"
    app.urllib.request.urlopen = fake_box
    try:
        with app.db() as conn:  # pretend a filing exists, then wipe entries
            conn.execute("INSERT INTO filings (ts,name,filed,box_file_id,bytes,entries,grand_total,verdict)"
                         " VALUES ('t','n','box','42',1,2,904.5,'v')")
            conn.execute("DELETE FROM entries")
        r = app.restore_from_box()
        d = app.disaster_drill()  # round 6: wipe + Box restore + match check
    finally:
        app.BOX_GATEWAY_URL, app.urllib.request.urlopen = old_url, old_open
    assert r["ok"] and r["restored"] == 2
    assert d["ok"] and d["drill"]["match"] is True
    assert d["drill"]["before_total"] == d["drill"]["after_total"] == 904.5
    assert app.sweater_state()["grand_total"] == 904.5
    svg = app.share_svg()
    assert svg.startswith("<svg") and "COFFEE" in svg and "904.50" in svg
    assert "Grandma Knits" in svg


def test_reset_clears_everything():
    assert app.sweater_state()["grand_total"] > 0
    r = app.reset_ledger()
    assert r["ok"] and r["state"]["grand_total"] == 0
    assert r["state"]["patches"] == [] and r["state"]["last_filing"] is None


def test_page_js_parses():
    # Regression (round 8 live): \' inside the Python """ PAGE string lost
    # its backslash, so "Grandma's" broke the JS single-quoted string and
    # the whole script died — no render, no buttons, form refreshed.
    import re
    import shutil
    import subprocess
    import tempfile as _tf
    script = re.search(r"<script>(.*)</script>", app.PAGE, re.S).group(1)
    assert "Grandma's" not in script
    node = shutil.which("node")
    if node:
        with _tf.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(script)
            path = f.name
        r = subprocess.run([node, "--check", path], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


def test_round8_agent_decisions():
    app.reset_ledger()
    app.add_entry("coffee 4.50")
    r = app.add_entry("coffee 100")  # bust -> freeze + clawback + trace
    assert "frozen" in r["grandma"] and r["trace"]
    assert any(t["tool"].startswith("decide:") for t in r["trace"])
    st = app.sweater_state()
    assert "coffee" in st["frozen"] and st["decisions"]
    assert st["budgets"]["fun"] < app.BUDGETS["fun"]  # clawback
    assert st["ugly_score"] >= 7
    blocked = app.add_entry("coffee 5")
    assert blocked["ok"] is False and "frozen" in blocked["grandma"]
    # negotiation: counter-offer then deal
    r = app.add_entry("raise coffee budget to 160")
    assert "meet you at 110" in r["grandma"]
    r = app.add_entry("deal")
    assert app.effective_budgets()["coffee"] == 110
    # unfreeze needs apology, tightens budget
    assert "stays frozen" in app.add_entry("unfreeze coffee")["grandma"]
    r = app.add_entry("sorry grandma unfreeze coffee")
    assert "unfrozen" in r["grandma"] and "coffee" not in app.frozen_categories()
    assert app.effective_budgets()["coffee"] < 110
    assert "CERTIFIED UGLY" in app.share_svg()
    assert "tool calls" in app.PAGE and "30s story" in app.PAGE
    app.reset_ledger()
    assert app.sweater_state()["frozen"] == []


def test_round9_share_icons_and_brain_resurrection():
    import json as _json
    app.reset_ledger()
    app.add_entry("coffee 4.50"); app.add_entry("rent 900")
    svg = app.share_svg()
    # No emoji tofu on the share card: inline SVG icons instead.
    for emoji in ("🧶", "❄", "👵"):
        assert emoji not in svg
    assert 'class="icon-yarn"' in svg and 'class="icon-grandma"' in svg
    assert svg.count('class="icon-snowflake"') == 2

    # Mock Box: uploads stored by id, listing + content read back.
    store, uploads = {}, []

    def fake_upload(name, body, content_type):
        fid = str(100 + len(uploads))
        uploads.append(name)
        store[fid] = (name, body)
        return fid

    def fake_get(path):
        if "/2.0/folders/0/items" in path:
            return _json.dumps({"entries": [
                {"id": fid, "name": name} for fid, (name, _) in store.items()
            ]}).encode()
        fid = path.split("/files/")[1].split("/")[0]
        return store[fid][1]

    old = (app.BOX_GATEWAY_URL, app._box_upload, app._box_get)
    app.BOX_GATEWAY_URL = "http://sprite.internal/v1/gateway/box/test"
    app._box_upload, app._box_get = fake_upload, fake_get
    try:
        app.add_entry("coffee 100")  # bust: freeze+clawback+auto-file
        assert "coffee" in app.frozen_categories()
        n_after_bust = len(uploads)
        assert n_after_bust >= 2  # ledger + card auto-filed
        # Brain-only changes (entries/total unchanged) must re-file:
        # old count+total dedup silently skipped these (round 9 bug).
        app.add_entry("raise coffee budget to 160")
        app.add_entry("deal")
        app.add_entry("sorry grandma unfreeze coffee")
        r = app.file_to_box()
        assert len(uploads) > n_after_bust, "policy/decision change not re-filed"
        brain = app.parse_ledger_brain(store[r["box_file_id"]][1].decode())
        kinds = [d["kind"] for d in brain["decisions"]]
        assert "auto_file" in kinds and "deal_closed" in kinds
        assert "unfreeze_with_terms" in kinds and "freeze" in kinds
        assert brain["policy"]["budget:coffee"] == "94"
        assert "frozen:coffee" not in brain["policy"]
        # Unchanged brain still dedups (no duplicate upload).
        n = len(uploads)
        assert app.file_to_box()["box_file_id"] == r["box_file_id"]
        assert len(uploads) == n
        # Drill wipes every table and resurrects the whole brain from Box.
        before = app.brain_snapshot()
        d = app.disaster_drill()
        assert d["ok"] and d["drill"]["match"] is True
        assert d["drill"]["brain_match"] is True
        assert app.brain_snapshot() == before
        assert app.effective_budgets()["coffee"] == 94
        assert app.frozen_categories() == []
    finally:
        app.BOX_GATEWAY_URL, app._box_upload, app._box_get = old
    app.reset_ledger()


if __name__ == "__main__":
    test_parse(); test_page_safety_and_demo(); test_add_and_state(); test_ledger_and_local_file()
    test_box_retry_once_on_500(); test_restore_from_box_and_share(); test_reset_clears_everything()
    test_round8_agent_decisions(); test_page_js_parses()
    test_round9_share_icons_and_brain_resurrection()
    print("ALL TESTS PASS")


