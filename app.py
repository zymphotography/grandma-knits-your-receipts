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
AMOUNT_RE = re.compile(r"(\d+(?:\.\d{1,2})?)")


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS entries ("
        "id INTEGER PRIMARY KEY, ts TEXT, note TEXT, category TEXT, amount REAL)")
    return conn


def parse_entry(text):
    """'coffee 4.50 with Sam' -> (4.5, 'coffee'). None if no amount found."""
    m = AMOUNT_RE.search(text)
    if not m:
        return None
    amount = float(m.group(1))
    low = text.lower()
    for cat, words in CATEGORIES:
        if any(w in low for w in words):
            return amount, cat
    return amount, "other"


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
        say = (f"Another {cat} patch?! That's {total:.2f} this month, "
               f"over your {budget} budget. This sweater is getting uglier and so is your bank account.")
    else:
        say = f"Knit. {cat} +{amount:.2f} — {total:.2f} of {budget} this month. Lovely and hideous."
    return {"ok": True, "category": cat, "amount": amount, "grandma": say, "state": state}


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
            "grand_total": round(sum(totals.values()), 2),
            "recent": [{"ts": ts, "note": note, "category": c, "amount": a}
                       for ts, note, c, a in recent],
            "box_configured": bool(BOX_GATEWAY_URL)}


def ledger_text():
    state = sweater_state()
    lines = ["GRANDMA'S LEDGER — knitted on a Fly Sprite", ""]
    for p in state["patches"]:
        lines.append(f"{p['category']:<10} {p['count']:>3} patches  {p['total']:>9.2f} / budget {p['budget']}")
    lines += ["", f"GRAND TOTAL {state['grand_total']:.2f}", "", "Recent stitches:"]
    lines += [f"  {r['ts']}  {r['category']:<10} {r['amount']:>8.2f}  {r['note']}"
              for r in state["recent"]]
    return "\n".join(lines) + "\n"


def file_to_box():
    """Upload the ledger through the Sprites Box connector gateway.

    The gateway attaches the Box credential outside the Sprite; this process
    never sees a token. Box upload path via the gateway is
    upload/files/content with attributes sent before the file part.
    """
    name = f"grandmas-ledger-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.txt"
    body = ledger_text().encode()
    if not BOX_GATEWAY_URL:
        Path(__file__).with_name(name).write_bytes(body)
        return {"ok": True, "filed": "local", "name": name,
                "grandma": "No Box connector wired yet, so I pinned it to the fridge (local disk). "
                           "Connect Box and I'll file it properly."}
    boundary = uuid.uuid4().hex
    attrs = json.dumps({"name": name, "parent": {"id": "0"}})
    payload = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"attributes\"\r\n\r\n{attrs}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
        f"Content-Type: text/plain\r\n\r\n").encode() + body + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{BOX_GATEWAY_URL}/upload/files/content", data=payload, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read())
    file_id = result["entries"][0]["id"]
    return {"ok": True, "filed": "box", "name": name, "box_file_id": file_id,
            "grandma": f"Filed in Box as {name}. The key never touched this Sprite, dear."}


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Grandma Knits Your Receipts</title>
<style>
 body{margin:0;font-family:Georgia,serif;background:repeating-linear-gradient(45deg,#5b2333 0 28px,#6d2a3f 28px 56px);color:#fff8e7}
 main{max-width:860px;margin:0 auto;padding:24px 16px 48px}
 h1{font-size:clamp(28px,6vw,52px);text-shadow:3px 3px 0 #ff2e88,-2px -2px 0 #00b4d8;margin:8px 0}
 .sub{font-style:italic;opacity:.92}
 #sweater{background:#8c1d40;border:6px dashed #ffd23f;border-radius:28px;padding:18px;min-height:220px;
   display:flex;flex-wrap:wrap;gap:12px;align-content:flex-start;box-shadow:0 10px 0 #3d0c1e}
 .patch{border:4px dotted #fff;border-radius:14px;padding:12px 14px;min-width:128px;transform:rotate(-2deg)}
 .patch:nth-child(even){transform:rotate(2.5deg)}
 .patch b{font-size:20px;text-transform:uppercase;letter-spacing:1px}
 .patch .amt{font-size:26px;font-weight:bold}
 .over{outline:5px solid #ff0000}
 form{display:flex;gap:10px;margin:20px 0;flex-wrap:wrap}
 input{flex:1;min-width:220px;font-size:20px;padding:14px;border-radius:12px;border:4px solid #ffd23f}
 button{font-size:19px;padding:14px 20px;border-radius:12px;border:0;background:#ffd23f;color:#5b2333;
   font-weight:bold;cursor:pointer;box-shadow:0 5px 0 #b8860b}
 button:active{transform:translateY(4px);box-shadow:none}
 #grandma{background:#fff8e7;color:#5b2333;border-radius:16px;padding:16px 18px;font-size:20px;min-height:30px}
 #recent{font-size:15px;opacity:.95;line-height:1.7}
 .total{font-size:24px;margin:14px 0}
</style></head><body><main>
<h1>🧶 Grandma Knits Your Receipts</h1>
<p class="sub">A personal ledger agent living on a Fly Sprite. Tell grandma what you spent —
she knits it into the ugliest sweater on the internet and files the ledger in Box
through a Sprites connector. The Box key never touches this machine.</p>
<div id="sweater"></div>
<div class="total" id="total"></div>
<form id="f"><input id="note" placeholder="coffee 4.50 · rent 900 · ramen 12" autocomplete="off">
<button>Knit it</button></form>
<div id="grandma">Come in, dear. What did you buy?</div>
<p><button id="file">📦 File the ledger in Box</button></p>
<div id="recent"></div>
<script>
async function refresh(){const s=await(await fetch('/api/state')).json();render(s)}
function render(s){
 document.getElementById('sweater').innerHTML=s.patches.length?s.patches.map(p=>
  `<div class="patch ${p.over?'over':''}" style="background:${p.colors[0]};color:${p.colors[1]}">
   <b>${p.category}</b><div class="amt">${p.total.toFixed(2)}</div>
   <div>${p.count} stitches · budget ${p.budget}${p.over?' · OVER!':''}</div></div>`).join('')
  :'<p>No patches yet. Spend something, dear.</p>';
 document.getElementById('total').textContent='Sweater total: '+s.grand_total.toFixed(2)+
  (s.box_configured?' · Box connector: wired':' · Box connector: not wired yet (demo mode)');
 document.getElementById('recent').innerHTML=s.recent.map(r=>
  `🧵 ${r.note} — <b>${r.amount.toFixed(2)}</b> (${r.category})`).join('<br>');
}
document.getElementById('f').onsubmit=async e=>{e.preventDefault();
 const note=document.getElementById('note').value;if(!note)return;
 const r=await(await fetch('/api/add',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({note})})).json();
 document.getElementById('grandma').textContent='👵 '+r.grandma;
 document.getElementById('note').value='';if(r.state)render(r.state);};
document.getElementById('file').onclick=async()=>{
 const r=await(await fetch('/api/file',{method:'POST'})).json();
 document.getElementById('grandma').textContent='👵 '+r.grandma;};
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
