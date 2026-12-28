#!/usr/bin/env python3
"""Grandma Knits Your Receipts — a personal ledger agent that lives on a Fly Sprite.

Tell grandma what you spent ("coffee 4.50", "rent 900"). She knits every
category into a patch on the ugliest sweater on the internet, scolds you when
a category busts its budget, remembers everything in SQLite on the Sprite's
persistent disk, and files the monthly ledger into Box through a Sprites
connector — so the Box key never touches this machine.

Stdlib only. Runs anywhere Python 3.10+ does, including a fresh Sprite.
Env:
  PORT             listen port (default 8080)
  LEDGER_DB        sqlite path (default ./ledger.db, on the Sprite disk)
  BOX_GATEWAY_URL  Sprites connector gateway base for Box, e.g.
                   http://sprite.internal/v1/gateway/box/<connection_id>
                   Unset = filing saves locally and says so (demo mode).
"""
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DB_PATH = os.environ.get("LEDGER_DB", str(Path(__file__).with_name("ledger.db")))
BOX_GATEWAY_URL = os.environ.get("BOX_GATEWAY_URL", "").rstrip("/")

CATEGORIES = [
    ("coffee", ["coffee", "latte", "espresso", "咖啡"]),
    ("food", ["lunch", "dinner", "groceries", "ramen", "pizza", "burger", "food", "吃饭", "外卖", "菜"]),
    ("rent", ["rent", "房租", "房贷"]),
    ("transport", ["bus", "taxi", "uber", "train", "gas", "地铁", "打车", "油"]),
    ("fun", ["game", "movie", "concert", "steam", "游戏", "电影"]),
    ("gear", ["lens", "camera", "keyboard", "镜头", "相机"]),
    ("bills", ["electric", "water", "internet", "phone bill", "电费", "网费", "话费"]),
]
# Monthly budgets grandma enforces. Bust one and she knits you a scolding.
BUDGETS = {"coffee": 60, "food": 400, "rent": 1500, "transport": 150,
           "fun": 100, "gear": 200, "bills": 200, "other": 200}
# Deliberately clashing patch colours. Taste was not consulted.
PATCH_COLORS = {
    "coffee": ("#7b2d8b", "#ffd23f"), "food": ("#ff5d00", "#00b4d8"),
    "rent": ("#0a7d42", "#ff2e88"), "transport": ("#f4d35e", "#6a0572"),
    "fun": ("#ef476f", "#06d6a0"), "gear": ("#118ab2", "#ffd166"),
    "bills": ("#8338ec", "#ffbe0b"), "other": ("#3a0ca3", "#f72585"),
}
AMOUNT_RE = re.compile(r"(\$)?\s*(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)")


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS entries ("
        "id INTEGER PRIMARY KEY, ts TEXT, note TEXT, category TEXT, amount REAL)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS filings ("
        "id INTEGER PRIMARY KEY, ts TEXT, name TEXT, filed TEXT, "
        "box_file_id TEXT, bytes INTEGER, entries INTEGER, grand_total REAL, verdict TEXT)")
    # Round 6: the sweater card is filed to Box alongside the ledger.
    cols = [r[1] for r in conn.execute("PRAGMA table_info(filings)")]
    for col in ("card_name", "card_box_file_id"):
        if col not in cols:
            conn.execute(f"ALTER TABLE filings ADD COLUMN {col} TEXT")
    return conn


def parse_entry(text):
    """'coffee 4.50 with Sam' -> (4.5, 'coffee'). None if no amount found.

    Amount picking (review fix): '2 coffees 9' must read 9, not the count 2.
    Prefer a $-marked or decimal amount; else the first number after the
    category word; else the last number in the note.
    """
    matches = list(AMOUNT_RE.finditer(text))
    if not matches:
        return None
    low = text.lower()
    cat, cat_pos = "other", None
    for name, words in CATEGORIES:
        hits = [low.find(w) for w in words if w in low]
        if hits:
            cat, cat_pos = name, min(hits)
            break
    marked = [m for m in matches if m.group(1) or "." in m.group(2)]
    if marked:
        chosen = marked[-1]
    elif cat_pos is not None:
        after = [m for m in matches if m.start() > cat_pos]
        chosen = after[0] if after else matches[-1]
    else:
        chosen = matches[-1]
    return float(chosen.group(2).replace(",", "")), cat


ROASTS = {
    "coffee": "{amt} for bean water?! I raised you on tap water and spite, dear.",
    "food": "{amt} on {item} — your stove is right there, gathering dust and judgement.",
    "rent": "{amt} for {item}. The landlord knits nothing and still gets the biggest patch.",
    "transport": "{amt} to go somewhere? Your legs were free, dear. I checked.",
    "fun": "{amt} on {item}. Fun. In this economy. Bold stitch, dear.",
    "gear": "{amt} on {item} — another toy for the drawer of good intentions.",
    "bills": "{amt} for {item}. Keeping the lights on so you can see the sweater. Fair.",
    "other": "{amt} on {item}. Even I don't know what that is, and I've seen everything.",
}
DISASTER_LINE = "YOU DIDN'T BREAK THE BUDGET. YOU BROKE THE SWEATER."


def roast(note, cat, amount):
    item = re.sub(r"\$?\s*\d[\d,]*(?:\.\d{1,2})?", "", note).strip(" .,-") or cat
    return ROASTS[cat].format(amt=f"{amount:.2f}", item=item[:60])


def add_entry(text):
    parsed = parse_entry(text)
    if parsed is None:
        return {"ok": False, "grandma": "No number, no patch. Tell me what it cost, dear."}
    amount, cat = parsed
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db() as conn:
        conn.execute("INSERT INTO entries (ts, note, category, amount) VALUES (?,?,?,?)",
                     (ts, text.strip(), cat, amount))
    state = sweater_state()
    total = state["totals"].get(cat, 0)
    budget = BUDGETS[cat]
    if total > budget:
        say = (f"{roast(text, cat, amount)} That's {total:.2f} on {cat} this month, "
               f"over your {budget} budget. {DISASTER_LINE}")
    else:
        say = (f"Knit. {roast(text, cat, amount)} "
               f"{cat} {total:.2f} of {budget} this month. Lovely and hideous.")
    return {"ok": True, "category": cat, "amount": amount, "grandma": say, "state": state}


def reset_ledger():
    """Clean demo state (Momo round 4): wipe entries + filings so every
    demo run starts from a blank sweater instead of piling onto old data."""
    with db() as conn:
        conn.execute("DELETE FROM entries")
        conn.execute("DELETE FROM filings")
    return {"ok": True,
            "grandma": "Fresh sweater, dear. Not a stitch on it — yet.",
            "state": sweater_state()}


def grandma_notices(patches):
    """Agent, not CRUD (round 6): grandma proactively spots the pattern —
    closest budget, biggest patch share, stitch count — no model needed."""
    if not patches:
        return ["No stitches yet. Grandma is watching the yarn, dear."]
    total = sum(p["total"] for p in patches) or 1
    closest = max(patches, key=lambda p: p["total"] / p["budget"])
    biggest = max(patches, key=lambda p: p["total"])
    stitches = sum(p["count"] for p in patches)
    pct = round(100 * closest["total"] / closest["budget"])
    share = round(100 * biggest["total"] / total)
    notes = [f"{closest['category']} is at {pct}% of its {closest['budget']} budget"
             + (" — OVER. The reindeer has opinions." if closest["over"]
                else ". One more splurge and the reindeer arrives."),
             f"{biggest['category']} is {share}% of the whole sweater. "
             f"{stitches} stitch{'es' if stitches != 1 else ''} knitted so far."]
    return notes


def sweater_state():
    with db() as conn:
        rows = conn.execute(
            "SELECT category, SUM(amount), COUNT(*) FROM entries GROUP BY category").fetchall()
        recent = conn.execute(
            "SELECT ts, note, category, amount FROM entries ORDER BY id DESC LIMIT 12").fetchall()
    totals = {c: round(t, 2) for c, t, _ in rows}
    patches = [{"category": c, "total": round(t, 2), "count": n,
                "budget": BUDGETS[c], "over": t > BUDGETS[c],
                "colors": PATCH_COLORS[c]} for c, t, n in sorted(rows)]
    return {"totals": totals, "patches": patches,
            "notices": grandma_notices(patches),
            "grand_total": round(sum(totals.values()), 2),
            "recent": [{"ts": ts, "note": note, "category": c, "amount": a}
                       for ts, note, c, a in recent],
            "box_configured": bool(BOX_GATEWAY_URL),
            "last_filing": last_filing()}


def last_filing():
    """Most recent Box filing receipt, so the proof survives a page refresh."""
    with db() as conn:
        row = conn.execute(
            "SELECT ts, name, filed, box_file_id, bytes, entries, grand_total, verdict, "
            "card_name, card_box_file_id "
            "FROM filings ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    keys = ["filed_at", "name", "filed", "box_file_id", "bytes",
            "entries", "grand_total", "verdict", "card_name", "card_box_file_id"]
    receipt = dict(zip(keys, row))
    if receipt["box_file_id"]:
        receipt["box_url"] = f"https://app.box.com/file/{receipt['box_file_id']}"
    if receipt["card_box_file_id"]:
        receipt["card_box_url"] = f"https://app.box.com/file/{receipt['card_box_file_id']}"
    return receipt


def ledger_text():
    state = sweater_state()
    lines = ["GRANDMA'S LEDGER — knitted on a Fly Sprite", ""]
    for p in state["patches"]:
        lines.append(f"{p['category']:<10} {p['count']:>3} patches  {p['total']:>9.2f} / budget {p['budget']}")
    lines += ["", f"GRAND TOTAL {state['grand_total']:.2f}", "", "Grandma notices:"]
    lines += [f"  - {n}" for n in state["notices"]]
    lines += ["", "Recent stitches:"]
    lines += [f"  {r['ts']}  {r['category']:<10} {r['amount']:>8.2f}  {r['note']}"
              for r in state["recent"]]
    # Machine-readable block so Restore-from-Box can re-knit the exact sweater.
    with db() as conn:
        rows = conn.execute(
            "SELECT ts, note, category, amount FROM entries ORDER BY id").fetchall()
    lines += ["", "ENTRIES_JSON " + json.dumps(
        [{"ts": ts, "note": note, "category": c, "amount": a} for ts, note, c, a in rows])]
    return "\n".join(lines) + "\n"


def _box_get(path):
    """GET through the Box gateway, retrying once on 5xx (same as upload)."""
    for attempt in (1, 2):
        req = urllib.request.Request(f"{BOX_GATEWAY_URL}{path}", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise
            time.sleep(1)


def parse_ledger_entries(text):
    """Entries from a filed ledger: ENTRIES_JSON block, else stitch lines."""
    for line in text.splitlines():
        if line.startswith("ENTRIES_JSON "):
            return json.loads(line[len("ENTRIES_JSON "):])
    entries = []
    for line in text.splitlines():
        m = re.match(r"\s*(\S+)\s+(\w+)\s+([\d.]+)\s+(.*)", line)
        if m and m.group(2) in BUDGETS:
            entries.append({"ts": m.group(1), "category": m.group(2),
                            "amount": float(m.group(3)), "note": m.group(4)})
    return entries


def restore_from_box():
    """Box as memory, not just archive (6.3 round 5): download the most
    recent filed ledger through the connector and re-knit the sweater."""
    if not BOX_GATEWAY_URL:
        return {"ok": False, "grandma": "No Box connector wired, dear. Nothing to restore from."}
    filing = last_filing()
    file_id = filing["box_file_id"] if filing else None
    if not file_id:  # fresh Sprite: find newest grandmas-ledger in Box root
        listing = json.loads(_box_get("/2.0/folders/0/items?limit=100"))
        ledgers = [e for e in listing.get("entries", [])
                   if e.get("name", "").startswith("grandmas-ledger-")]
        if not ledgers:
            return {"ok": False, "grandma": "Box is empty, dear. File a ledger first."}
        file_id = max(ledgers, key=lambda e: e["name"])["id"]
    text = None
    for path in (f"/2.0/files/{file_id}/content", f"/files/{file_id}/content"):
        try:
            text = _box_get(path).decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    if text is None:
        return {"ok": False, "grandma": "Box wouldn't hand the ledger back, dear."}
    entries = parse_ledger_entries(text)
    with db() as conn:
        conn.execute("DELETE FROM entries")
        conn.executemany(
            "INSERT INTO entries (ts, note, category, amount) VALUES (?,?,?,?)",
            [(e["ts"], e["note"], e["category"], e["amount"]) for e in entries])
    state = sweater_state()
    return {"ok": True, "restored": len(entries), "state": state,
            "grandma": (f"Fetched it back from Box and re-knitted {len(entries)} stitches, "
                        f"total {state['grand_total']:.2f}. Box remembers, dear.")}


def disaster_drill():
    """'Pretend the Sprite died' (round 6, GLM race): wipe local memory,
    restore from Box, verify the sweater matches. Box is the ledger's home,
    not an attachment — this proves it in one click."""
    before = sweater_state()
    if not BOX_GATEWAY_URL:
        return {"ok": False, "grandma": "No Box connector wired, dear. "
                "Dying now would be permanent. Connect Box first."}
    if not before["patches"]:
        return {"ok": False, "grandma": "Nothing knitted yet, dear. "
                "File a ledger in Box before we fake my death."}
    with db() as conn:
        conn.execute("DELETE FROM entries")
    r = restore_from_box()
    if not r["ok"]:
        return r
    after = r["state"]
    match = (after["grand_total"] == before["grand_total"]
             and sum(p["count"] for p in after["patches"])
             == sum(p["count"] for p in before["patches"]))
    r["drill"] = {"before_total": before["grand_total"],
                  "after_total": after["grand_total"], "match": match}
    r["grandma"] = (f"The Sprite died. Grandma didn't. Re-knitted {r['restored']} "
                    f"stitches from Box, total {after['grand_total']:.2f} — "
                    + ("ledger matches, dear. Box remembers everything."
                       if match else "hmm, totals differ. Box and I will talk."))
    return r


def share_svg():
    """Standalone shareable sweater card (SVG) with grandma's verdict."""
    import html as _html
    state = sweater_state()
    over = [p for p in state["patches"] if p["over"]]
    verdict = (DISASTER_LINE if over else
               "Hideous sweater, respectable books." if state["patches"]
               else "A blank sweater, dear. Spend something.")
    slots = [(400, 255), (292, 392), (508, 392), (400, 498),
             (205, 318), (595, 318), (292, 545), (508, 545)]
    patches = ""
    for i, p in enumerate(state["patches"]):
        cx, cy = slots[i % len(slots)]
        w = min(176, 112 + p["total"] ** 0.5 * 3.4)
        h = min(104, 68 + p["total"] ** 0.5 * 2)
        rot = [-7, 5.5, -4, 8, -6, 4.5, -8, 6][i % 8] + (3 if p["over"] else 0)
        bg, fg = p["colors"]
        patches += (
            f'<g transform="rotate({rot} {cx} {cy})">'
            f'<rect x="{cx-w/2:.0f}" y="{cy-h/2:.0f}" width="{w:.0f}" height="{h:.0f}" rx="16" '
            f'fill="{bg}" stroke="{"#ff0000" if p["over"] else "#fff8e7"}" stroke-width="5" stroke-dasharray="9 4"/>'
            f'<text x="{cx}" y="{cy-8}" text-anchor="middle" font-size="19" font-weight="bold" '
            f'fill="{fg}">{_html.escape(p["category"].upper())}</text>'
            f'<text x="{cx}" y="{cy+26}" text-anchor="middle" font-size="32" font-weight="bold" '
            f'fill="{fg}">{p["total"]:.2f}</text></g>')
    disaster = ('<text x="400" y="222" text-anchor="middle" font-size="24" font-weight="bold" '
                'letter-spacing="3" fill="#ffd23f">BUDGET: BROKEN</text>') if over else ""
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 800" font-family="Georgia,serif">
<rect width="800" height="800" fill="#5b2333"/>
<text x="400" y="52" text-anchor="middle" font-size="34" font-weight="bold" fill="#fff8e7">🧶 Grandma Knits Your Receipts</text>
<g transform="translate(0,60)">
<path d="M268,150 L104,308 L178,388 L262,300 Z" fill="#0a7d42"/>
<path d="M532,150 L696,308 L622,388 L538,300 Z" fill="#0a7d42"/>
<path d="M262,138 L538,138 L556,592 L244,592 Z" fill="#8c1d40"/>
<rect x="246" y="540" width="308" height="52" fill="#0a7d42"/>
<ellipse cx="400" cy="126" rx="92" ry="40" fill="none" stroke="#ffd23f" stroke-width="10" stroke-dasharray="9 6"/>
<ellipse cx="400" cy="126" rx="64" ry="26" fill="#3d0c1e"/>
{patches}{disaster}</g>
<text x="400" y="716" text-anchor="middle" font-size="25" font-style="italic" fill="#ffd23f">👵 “{_html.escape(verdict)}”</text>
<text x="400" y="756" text-anchor="middle" font-size="21" fill="#fff8e7">Sweater total {state["grand_total"]:.2f} · knitted on a Fly Sprite · filed in Box</text>
</svg>'''



def _box_upload(name, body, content_type):
    """One upload through the Sprites Box connector; retry once on 5xx
    (gateway occasionally 500s on first hit, seen live 2026-12-26)."""
    boundary = uuid.uuid4().hex
    attrs = json.dumps({"name": name, "parent": {"id": "0"}})
    payload = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"attributes\"\r\n\r\n{attrs}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
        f"Content-Type: {content_type}\r\n\r\n").encode() + body + f"\r\n--{boundary}--\r\n".encode()
    for attempt in (1, 2):
        req = urllib.request.Request(
            f"{BOX_GATEWAY_URL}/upload/files/content", data=payload, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())["entries"][0]["id"]
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise
            time.sleep(1)


def file_to_box():
    """Upload the ledger through the Sprites Box connector gateway.

    The gateway attaches the Box credential outside the Sprite; this process
    never sees a token. Box upload path via the gateway is
    upload/files/content with attributes sent before the file part.
    """
    name = f"grandmas-ledger-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.txt"
    body = ledger_text().encode()
    state = sweater_state()
    over = [p for p in state["patches"] if p["over"]]
    if over:
        worst = max(over, key=lambda p: p["total"] / p["budget"])
        verdict = (f"Filed, but don't think I didn't notice the {worst['category']} patch: "
                   f"{worst['total']:.2f} against a {worst['budget']} budget. "
                   "Box has the evidence now, dear.")
    elif state["patches"]:
        verdict = ("Filed and tidy. Every patch inside its budget — "
                   "hideous sweater, respectable books.")
    else:
        verdict = "Filed an empty ledger. A blank sweater, dear. Spend something."
    receipt = {"filed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "name": name, "bytes": len(body),
               "entries": sum(p["count"] for p in state["patches"]),
               "grand_total": state["grand_total"], "verdict": verdict}
    # Round 6: Box gets the evidence AND the artwork — ledger + sweater card.
    card_name = name.replace("grandmas-ledger-", "grandmas-sweater-").replace(".txt", ".svg")
    receipt.update(card_name=card_name, card_box_file_id=None)
    if not BOX_GATEWAY_URL:
        Path(__file__).with_name(name).write_bytes(body)
        Path(__file__).with_name(card_name).write_text(share_svg())
        receipt.update(filed="local", box_file_id=None)
        grandma = ("No Box connector wired yet, so I pinned it to the fridge (local disk). "
                   "Connect Box and I'll file it properly.")
    else:
        receipt.update(filed="box", box_file_id=_box_upload(name, body, "text/plain"))
        receipt["box_url"] = f"https://app.box.com/file/{receipt['box_file_id']}"
        try:
            receipt["card_box_file_id"] = _box_upload(
                card_name, share_svg().encode(), "image/svg+xml")
            receipt["card_box_url"] = (
                f"https://app.box.com/file/{receipt['card_box_file_id']}")
            grandma = (f"Filed in Box as {name}, sweater card and all. "
                       "The key never touched this Sprite, dear.")
        except Exception:  # ledger is filed; card is bonus, never fail the filing
            grandma = f"Filed in Box as {name}. The key never touched this Sprite, dear."
    with db() as conn:
        conn.execute(
            "INSERT INTO filings (ts, name, filed, box_file_id, bytes, entries, "
            "grand_total, verdict, card_name, card_box_file_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (receipt["filed_at"], name, receipt["filed"], receipt["box_file_id"],
             receipt["bytes"], receipt["entries"], receipt["grand_total"], verdict,
             receipt["card_name"], receipt["card_box_file_id"]))
    return {"ok": True, "filed": receipt["filed"], "name": name,
            "box_file_id": receipt["box_file_id"], "receipt": receipt,
            "grandma": grandma}


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Grandma Knits Your Receipts</title>
<style>
 body{margin:0;font-family:Georgia,serif;background:repeating-linear-gradient(45deg,#5b2333 0 28px,#6d2a3f 28px 56px);color:#fff8e7}
 main{max-width:820px;margin:0 auto;padding:12px 16px 40px}
 h1{font-size:clamp(24px,4.6vw,40px);text-shadow:3px 3px 0 #ff2e88,-2px -2px 0 #00b4d8;margin:4px 0}
 .sub{font-style:italic;opacity:.92;margin:6px 0 10px;font-size:15px;line-height:1.45}
 #sweater{filter:drop-shadow(0 14px 0 rgba(61,12,30,.55));max-width:680px;margin:0 auto}
 #sweater svg{width:100%;height:auto;display:block}
 #sweater.disaster svg{animation:shake .5s ease-in-out 3}
 @keyframes shake{0%,100%{transform:rotate(0)}25%{transform:rotate(-1.2deg)}75%{transform:rotate(1.2deg)}}
 form{display:flex;gap:10px;margin:14px 0;flex-wrap:wrap}
 input{flex:1;min-width:220px;font-size:20px;padding:14px;border-radius:12px;border:4px solid #ffd23f}
 button{font-size:19px;padding:14px 20px;border-radius:12px;border:0;background:#ffd23f;color:#5b2333;
   font-weight:bold;cursor:pointer;box-shadow:0 5px 0 #b8860b}
 button:active{transform:translateY(4px);box-shadow:none}
 button:disabled{opacity:.55;cursor:wait}
 #demo{background:#06d6a0;box-shadow:0 5px 0 #048a66}
 #reset{background:#fff8e7;box-shadow:0 5px 0 #b8a888;font-size:16px;padding:12px 16px}
 #receipt a{color:#0a7d42;font-weight:bold}
 #grandma{background:#fff8e7;color:#5b2333;border-radius:16px;padding:16px 18px;font-size:20px;min-height:30px}
 #grandma.scolding{background:#ffe3e3;outline:4px solid #ff0000}
 .badge{display:inline-block;background:#ffd23f;color:#5b2333;font-weight:bold;
   padding:4px 12px;border-radius:999px;transform:rotate(-2deg);font-size:14px;
   box-shadow:0 3px 0 #b8860b;margin:2px 0 6px}
 .lights{font-size:20px;letter-spacing:10px;text-align:center;margin:2px 0;
   animation:blink 1.1s steps(2) infinite}
 @keyframes blink{50%{opacity:.35}}
 #notices{background:rgba(61,12,30,.55);border:3px dashed #ffd23f;border-radius:14px;
   padding:10px 16px;font-size:16px;line-height:1.6;margin:10px 0}
 #receipt{display:none;background:#fff8e7;color:#5b2333;border:4px dashed #0a7d42;
   border-radius:14px;padding:14px 18px;margin:16px 0;font-size:16px;line-height:1.65;
   transform:rotate(-.6deg);box-shadow:0 8px 0 rgba(61,12,30,.45)}
 #receipt b{font-size:19px}
 #receipt .verdict{font-style:italic}
 #recent{font-size:15px;opacity:.95;line-height:1.7}
 .total{font-size:22px;margin:10px 0;text-align:center}
 .row{display:flex;gap:10px;flex-wrap:wrap}
 @media (max-width:560px){
  main{padding:10px 12px 32px}
  .sub{font-size:14px}
  form{flex-direction:column}
  input{min-width:0;width:100%;box-sizing:border-box;font-size:18px}
  form button,.row button{width:100%}
  #grandma{font-size:18px}
  .total{font-size:19px}
  #receipt{font-size:15px}
 }
</style></head><body><main>
<h1>🧶 Grandma Knits Your Receipts</h1>
<span class="badge">🏆 Ugliest Sweater entry · Box partner prize contender</span>
<p class="sub">A ledger agent living on a Fly Sprite. Tell grandma what you spent — she knits it
into the ugliest sweater on the internet and files the ledger in Box via a Sprites connector.
The Box key never touches this machine.</p>
<div class="lights">🔴🟡🟢🔵🟣🔴🟡🟢🔵🟣🔴🟡🟢</div>
<div id="sweater"></div>
<div id="notices"></div>
<div class="total" id="total"></div>
<form id="f"><input id="note" placeholder="coffee 4.50 · rent 900 · ramen 12" autocomplete="off">
<button>Knit it</button></form>
<div id="grandma">Come in, dear. What did you buy?</div>
<p class="row"><button id="demo">▶ One-click demo (fresh sweater)</button>
<button id="file">📦 File the ledger in Box</button>
<button id="restore">↩ Restore from Box</button>
<button id="drill">💥 Pretend the Sprite died</button>
<button id="share">🖼 Share sweater image</button>
<button id="reset">🧹 Reset ledger</button></p>
<div id="receipt" role="status"></div>
<div id="recent"></div>
<script>
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// Patch slots on the sweater: chest, belly, sleeves, hem. Bigger spend = bigger patch.
const SLOTS=[[400,255],[292,392],[508,392],[400,498],[205,318],[595,318],[292,545],[508,545]];
function patchSvg(p,i){
 const [cx,cy]=SLOTS[i%SLOTS.length];
 const w=Math.min(176,112+Math.sqrt(p.total)*3.4), h=Math.min(104,68+Math.sqrt(p.total)*2);
 // Deliberately wonky (review round 2): big tilt, skew, mismatched stitching,
 // uneven type. Ugly on purpose — taste was not consulted.
 const rot=[-7,5.5,-4,8,-6,4.5,-8,6][i%8]+(p.over?3:0);
 const skew=[-4,3,5,-3,4,-5,3,-4][i%8];
 const stitches=p.count===1?'1 stitch':p.count+' stitches';
 const fs=Math.min(1,h/100);
 const catFs=(17+[5,-2,3,6,-3,4][i%6])*fs, amtFs=(30+[4,-5,6,-3,5][i%5])*fs;
 const dash=['9 4','4 7','12 5 3 5','6 3'][i%4];
 const x0=cx-w/2,y0=cy-h/2;
 return `<g class="patch" transform="rotate(${rot} ${cx} ${cy}) skewX(${skew})">
  <rect x="${x0+5}" y="${y0+6}" width="${w}" height="${h}" rx="6"
   fill="${esc(p.colors[1])}" opacity=".85" transform="rotate(2.5 ${cx} ${cy})"/>
  <rect x="${x0}" y="${y0}" width="${w}" height="${h}" rx="16"
   fill="${esc(p.colors[0])}" stroke="${p.over?'#ff0000':'#fff8e7'}" stroke-width="${p.over?7:4}" stroke-dasharray="${dash}"/>
  <path d="M${x0+8},${y0+h-4} q14,16 30,10 q-12,10 -26,4" fill="none"
   stroke="${esc(p.colors[1])}" stroke-width="3.5" stroke-linecap="round"/>
  <text x="${cx+(i%2?5:-5)}" y="${cy-h/2+25*fs+4}" text-anchor="middle" font-size="${catFs}" font-weight="bold"
   letter-spacing="${1+(i%3)}" transform="rotate(${i%2?-2:2} ${cx} ${cy})"
   fill="${esc(p.colors[1])}">${esc(p.category.toUpperCase())}</text>
  <text x="${cx+(i%2?-4:4)}" y="${cy+12*fs}" text-anchor="middle" font-size="${amtFs}" font-weight="bold"
   transform="rotate(${i%2?1.5:-1.5} ${cx} ${cy})"
   fill="${esc(p.colors[1])}">${p.total.toFixed(2)}</text>
  <text x="${cx}" y="${cy+h/2-8}" text-anchor="middle" font-size="${12*fs}"
   fill="${esc(p.colors[1])}">${stitches} · budget ${p.budget}${p.over?' · OVER!':''}</text></g>`;
}
// Disaster transformation (6.3 round 3): bust a budget and a giant crooked
// reindeer gets knitted across the whole sweater, cuffs unraveling.
function disasterSvg(){
 return `<g transform="rotate(-6 400 400)">
  <path d="M150,470 q60,26 34,58 q-20,26 22,30" fill="none" stroke="#ffd23f" stroke-width="5" stroke-linecap="round"/>
  <path d="M650,470 q-60,26 -34,58 q20,26 -22,30" fill="none" stroke="#ff2e88" stroke-width="5" stroke-linecap="round"/>
  <circle cx="212" cy="566" r="17" fill="#ffd23f"/><circle cx="588" cy="566" r="17" fill="#ff2e88"/>
  <path d="M212,566 q40,-30 90,-8 M588,566 q-40,-30 -90,-8" fill="none" stroke="#fff8e7" stroke-width="3"/>
  <ellipse cx="400" cy="430" rx="168" ry="96" fill="#a9744f" stroke="#fff8e7" stroke-width="6" stroke-dasharray="11 6"/>
  <path d="M300,500 L282,586 M356,518 L350,590 M452,518 L466,588 M508,496 L532,580"
   stroke="#a9744f" stroke-width="26" stroke-linecap="round"/>
  <path d="M282,586 h34 M350,590 h34 M466,588 h34 M532,580 h34" stroke="#3d0c1e" stroke-width="13" stroke-linecap="round"/>
  <ellipse cx="548" cy="318" rx="74" ry="58" fill="#c08a5e" stroke="#fff8e7" stroke-width="6" stroke-dasharray="11 6" transform="rotate(14 548 318)"/>
  <path d="M512,272 q-44,-72 -96,-78 M470,232 q-34,-6 -52,-34 M492,252 q-8,-38 -34,-54"
   fill="none" stroke="#ffd23f" stroke-width="11" stroke-linecap="round"/>
  <path d="M574,262 q6,-84 52,-112 M606,206 q30,-16 34,-48 M592,232 q34,-20 62,-14"
   fill="none" stroke="#06d6a0" stroke-width="11" stroke-linecap="round"/>
  <circle cx="612" cy="348" r="24" fill="#ff0000" stroke="#fff8e7" stroke-width="5"/>
  <path d="M522,302 l22,22 M544,302 l-22,22" stroke="#3d0c1e" stroke-width="8" stroke-linecap="round"/>
  <path d="M560,386 q30,16 58,2" fill="none" stroke="#3d0c1e" stroke-width="7" stroke-linecap="round"/>
  <circle cx="330" cy="408" r="15" fill="#ff2e88"/><circle cx="404" cy="452" r="15" fill="#00b4d8"/>
  <circle cx="468" cy="398" r="15" fill="#ffd23f"/><circle cx="366" cy="478" r="13" fill="#06d6a0"/>
  <text x="400" y="222" text-anchor="middle" font-size="19" font-weight="bold" letter-spacing="3" fill="#ffd23f"
   stroke="#3d0c1e" stroke-width="1">BUDGET: BROKEN</text></g>`;
}
function sweaterSvg(patches){
 const body='M262,138 L538,138 L556,592 L244,592 Z';
 const sleeveL='M268,150 L104,308 L178,388 L262,300 Z';
 const sleeveR='M532,150 L696,308 L622,388 L538,300 Z';
 const snow=[150,250,350,450,550,650].map(x=>
  `<text x="${x}" y="196" font-size="26" text-anchor="middle" fill="#fff8e7">❄</text>`).join('');
 const poms=[270,330,390,450,510].map((x,i)=>
  `<circle cx="${x}" cy="606" r="13" fill="${['#ff2e88','#ffd23f','#06d6a0','#00b4d8','#ff5d00'][i]}"/>`).join('');
 return `<svg viewBox="0 0 800 640" role="img" aria-label="Ugly Christmas sweater with spending patches">
 <defs><pattern id="knit" width="26" height="18" patternUnits="userSpaceOnUse">
  <path d="M2,3 L13,15 L24,3" fill="none" stroke="rgba(255,248,231,.28)" stroke-width="3"/></pattern></defs>
 <path d="${sleeveL}" fill="#0a7d42"/><path d="${sleeveR}" fill="#0a7d42"/>
 <path d="${body}" fill="#8c1d40"/>
 <path d="${sleeveL}" fill="url(#knit)"/><path d="${sleeveR}" fill="url(#knit)"/>
 <path d="${body}" fill="url(#knit)"/>
 <rect x="118" y="322" width="86" height="34" rx="8" transform="rotate(44 161 339)" fill="#ffd23f"/>
 <rect x="596" y="322" width="86" height="34" rx="8" transform="rotate(-44 639 339)" fill="#ffd23f"/>
 <rect x="246" y="540" width="308" height="52" fill="#0a7d42"/>
 <rect x="246" y="540" width="308" height="52" fill="url(#knit)"/>
 <path d="M246,566 L286,540 L326,566 L366,540 L406,566 L446,540 L486,566 L526,540 L554,558"
  fill="none" stroke="#ffd23f" stroke-width="6"/>
 ${snow}
 <polygon points="400,158 376,196 424,196" fill="#06d6a0"/>
 <polygon points="400,178 368,222 432,222" fill="#0a7d42"/>
 <circle cx="400" cy="152" r="8" fill="#ffd23f"/>
 <ellipse cx="400" cy="132" rx="92" ry="40" fill="#5b2333"/>
 <ellipse cx="400" cy="126" rx="92" ry="40" fill="none" stroke="#ffd23f" stroke-width="10" stroke-dasharray="9 6"/>
 <ellipse cx="400" cy="126" rx="64" ry="26" fill="#3d0c1e"/>
 ${patches.length?patches.map(patchSvg).join('')
  :'<text x="400" y="400" text-anchor="middle" font-size="24" fill="#fff8e7">No patches yet. Spend something, dear.</text>'}
 ${patches.some(p=>p.over)?disasterSvg():''}
 ${poms}</svg>`;
}
async function refresh(){const s=await(await fetch('/api/state')).json();render(s)}
function renderReceipt(r){
 const el=document.getElementById('receipt');
 if(!r){el.style.display='none';return;}
 const where=r.filed==='box'
  ?`📦 Filed in <b>Box</b> via Sprites connector`+
   (r.box_file_id?` · <a href="https://app.box.com/file/${encodeURIComponent(r.box_file_id)}" target="_blank" rel="noopener">open in Box ↗</a>`:'')
  :'🧲 Pinned to the fridge (local disk — Box not wired yet)';
 const card=r.card_box_file_id
  ?`<br>🖼 Sweater card: <b>${esc(r.card_name)}</b> · <a href="https://app.box.com/file/${encodeURIComponent(r.card_box_file_id)}" target="_blank" rel="noopener">open card in Box ↗</a>`
  :(r.card_name?`<br>🖼 Sweater card: <b>${esc(r.card_name)}</b>`:'');
 el.innerHTML=`🧾 <b>Filing receipt</b><br>${where}<br>`+
  `File: <b>${esc(r.name)}</b> · ${r.bytes} bytes${card}<br>`+
  `Filed at: ${esc(r.filed_at)} · ${r.entries} entries · total ${Number(r.grand_total).toFixed(2)}<br>`+
  `<span class="verdict">👵 “${esc(r.verdict)}”</span>`;
 el.style.display='block';
}
function render(s){
 renderReceipt(s.last_filing);
 const sw=document.getElementById('sweater');
 sw.innerHTML=sweaterSvg(s.patches);
 sw.classList.toggle('disaster',s.patches.some(p=>p.over));
 document.getElementById('notices').innerHTML='👵 <b>Grandma notices:</b><br>'+
  (s.notices||[]).map(n=>'🧵 '+esc(n)).join('<br>');
 document.getElementById('total').textContent='Sweater total: '+s.grand_total.toFixed(2)+
  (s.box_configured?' · Box connector: wired':' · Box connector: not wired yet (demo mode)');
 document.getElementById('recent').innerHTML=s.recent.map(r=>
  `🧵 ${esc(r.note)} — <b>${r.amount.toFixed(2)}</b> (${esc(r.category)})`).join('<br>');
 // Grandma scolds in sync: if any patch is over budget, she says so on load too.
 const over=s.patches.filter(p=>p.over).sort((a,b)=>b.total/b.budget-a.total/a.budget)[0];
 const g=document.getElementById('grandma');
 if(over&&!g.dataset.fresh){
  g.textContent=`👵 ${over.total.toFixed(2)} on ${over.category}, over your ${over.budget} budget. YOU DIDN'T BREAK THE BUDGET. YOU BROKE THE SWEATER.`;
  g.classList.add('scolding');
 }else if(!over){g.classList.remove('scolding');}
}
function say(msg,scolding){
 const g=document.getElementById('grandma');
 g.textContent='👵 '+msg;g.dataset.fresh='1';
 g.classList.toggle('scolding',!!scolding);
 setTimeout(()=>delete g.dataset.fresh,4000);
}
async function addNote(note){
 const r=await(await fetch('/api/add',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({note})})).json();
 if(r.state)render(r.state);
 say(r.grandma,r.state&&r.state.patches.some(p=>p.over));
 return r;
}
document.getElementById('f').onsubmit=async e=>{e.preventDefault();
 const note=document.getElementById('note').value;if(!note)return;
 await addNote(note);document.getElementById('note').value='';};
async function fileLedger(){
 const r=await(await fetch('/api/file',{method:'POST'})).json();
 if(r.receipt)renderReceipt(r.receipt);
 say(r.grandma,false);return r;
}
document.getElementById('file').onclick=fileLedger;
document.getElementById('restore').onclick=async()=>{
 const btn=document.getElementById('restore');btn.disabled=true;
 try{
  const r=await(await fetch('/api/restore',{method:'POST'})).json();
  if(r.state)render(r.state);
  say(r.grandma,r.state&&r.state.patches.some(p=>p.over));
 }finally{btn.disabled=false;}
};
document.getElementById('drill').onclick=async()=>{
 if(!confirm('Fake the Sprite dying? Local memory is wiped, then grandma re-knits from Box.'))return;
 const btn=document.getElementById('drill');btn.disabled=true;
 try{
  say('The Sprite is dead, dear. Fetching my memory from Box…',true);
  const r=await(await fetch('/api/drill',{method:'POST'})).json();
  if(r.state)render(r.state);
  say(r.grandma,false);
 }finally{btn.disabled=false;}
};
document.getElementById('share').onclick=async()=>{
 // Download the sweater card as PNG (SVG rendered via canvas), grandma included.
 const svg=await(await fetch('/api/share.svg')).text();
 const url=URL.createObjectURL(new Blob([svg],{type:'image/svg+xml'}));
 const img=new Image();
 img.onload=()=>{
  const c=document.createElement('canvas');c.width=1200;c.height=1200;
  c.getContext('2d').drawImage(img,0,0,1200,1200);
  const a=document.createElement('a');
  a.href=c.toDataURL('image/png');a.download='grandmas-ugly-sweater.png';a.click();
  URL.revokeObjectURL(url);
  say('There. Frame it, post it, warn your friends.',false);
 };
 img.src=url;
};
async function resetLedger(){
 const r=await(await fetch('/api/reset',{method:'POST'})).json();
 if(r.state)render(r.state);
 say(r.grandma,false);return r;
}
document.getElementById('reset').onclick=async()=>{
 if(confirm('Unravel the whole sweater? This clears every entry and filing receipt.'))
  await resetLedger();
};
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
document.getElementById('demo').onclick=async()=>{
 const btn=document.getElementById('demo');btn.disabled=true;
 try{
  await resetLedger();  // clean demo state: never pile onto old entries
  say('Fresh sweater, dear. Coffee, ramen, rent — then you bust the coffee budget and I file it all in Box.',false);
  await sleep(900);
  for(const note of ['coffee 4.50','ramen 12','rent 900','coffee 100']){
   await addNote(note);await sleep(1100);
  }
  await fileLedger();
 }finally{btn.disabled=false;}
};
refresh();
</script></main></body></html>"""



class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/state":
            self._json(sweater_state())
        elif self.path == "/api/share.svg":
            body = share_svg().encode()
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Disposition",
                             'attachment; filename="grandmas-ugly-sweater.svg"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/health":
            self._json({"ok": True, "agent": "grandma", "box_configured": bool(BOX_GATEWAY_URL)})
        else:
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):
        try:
            if self.path == "/api/add":
                length = int(self.headers.get("Content-Length", 0))
                note = json.loads(self.rfile.read(length) or b"{}").get("note", "")
                self._json(add_entry(str(note)[:200]))
            elif self.path == "/api/file":
                self._json(file_to_box())
            elif self.path == "/api/reset":
                self._json(reset_ledger())
            elif self.path == "/api/restore":
                self._json(restore_from_box())
            elif self.path == "/api/drill":
                self._json(disaster_drill())
            else:
                self._json({"ok": False}, 404)
        except Exception as exc:  # grandma reports, never crashes the sweater
            self._json({"ok": False, "grandma": f"Oh dear, a dropped stitch: {exc}"}, 500)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"Grandma is knitting on :{port} (db={DB_PATH}, box={'wired' if BOX_GATEWAY_URL else 'demo'})")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
