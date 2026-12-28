# 🧶 Grandma Knits Your Receipts

A personal ledger agent that lives on a [Fly.io Sprite](https://fly.io/sprites)
and knits every expense into the ugliest sweater on the internet.

Built for **Fly.io Hack-mas 2026** (Dec 26 – Jan 1), aiming squarely at the
Ugliest Sweater Award, with the Box partner prize in the other hand.

## What she does

- You tell her what you spent: `coffee 4.50`, `rent 900`, `ramen 12`.
- She parses the amount, categorises it, and knits a clashing patch onto the
  sweater. The more you spend, the uglier it gets. This is a feature.
- She remembers everything in SQLite on the Sprite's persistent disk — the
  Sprite sleeps when nobody's home and wakes up remembering every stitch.
- Bust a category budget and she scolds you. Grandmas notice.
- **One-click demo** runs the whole loop hands-free: coffee, ramen, rent,
  a busted coffee budget (scolding included), then filing to Box.
- One click files the ledger into **Box** through a **Sprites
  connector**: the gateway attaches the Box credential outside the Sprite, so
  no token ever lives on the machine. Prompt-inject grandma all you like —
  there is no key on the box to leak.
- **Grandma notices**: she proactively spots the pattern — which budget is
  closest to breaking, which category owns the sweater — and the filing
  puts both the ledger *and* the sweater card into Box, with a receipt
  linking to each. Box is her memory, not just her archive: one click
  restores the ledger from Box and re-knits the sweater.

## Run it

Stdlib-only Python, no dependencies to knit:

```bash
python3 app.py            # http://localhost:8080
python3 test_app.py       # tests
```

On a Sprite, wire the Box connector and point her at the gateway:

```bash
BOX_GATEWAY_URL=http://sprite.internal/v1/gateway/box/<connection_id> python3 app.py
```

Without `BOX_GATEWAY_URL` she files the ledger to local disk and says so —
demo mode, no fake Box claims.

## Why a Sprite

A personal agent with your spending memory shouldn't live on your laptop, and
its credentials shouldn't live anywhere near it. A Sprite is a persistent
Linux computer that sleeps for free, wakes on HTTP, and talks to Box through
a connector whose key it never sees. Grandma approves of both the thrift and
the locks.
