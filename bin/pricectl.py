#!/usr/bin/env python3
"""
pricectl.py — change a live listing's price everywhere, deterministically.

One stage of the pipeline, one job: take an item that is already listed and move
DBA + Facebook + the Notion row to the same new price, proving each one by
reading it back. No model, no tokens, no hand-written clicks.

    python3 bin/pricectl.py --db-number 0001 --price 3400            # dry run
    python3 bin/pricectl.py --db-number 0001 --price 3400 --confirm

    # when the row is not in Notion yet / URLs are known another way
    python3 bin/pricectl.py --dba-item 26971955 --fb-listing 2070... --price 3400

Why it is shaped like this
--------------------------
The two sites disagree about everything, and each disagreement cost a debugging
session:

* The price field must be TYPED. Assigning `.value` through the native setter plus
  input/change events updates the box and is silently discarded on save — the
  wizard advances and the price is unchanged. So: click the field, Ctrl+A, insertText.
* DBA's edit form (`/recommerce/create/<id>`) does not save on `Gem`; it advances to
  a delivery step that commits whatever is selected there. Saving it blindly can turn
  shipping ON for a pickup-only listing, so the selected card is asserted first.
* Facebook's save button is `Update`, and the selling page carries no prices, so the
  proof is the public item page, where the new price is followed by the old one.

Exit code is the number of channels that failed, so a caller can act on it.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from cdp import Browser  # noqa: E402

try:
    from ssot_status import api as notion_api, load_env  # noqa: E402
except Exception:  # pragma: no cover - Notion is optional for --dba-item runs
    notion_api = load_env = None


# ----------------------------------------------------------------- helpers
def da(price: int) -> str:
    """3400 -> '3.400' (Danish thousands separator)."""
    return f"{price:,}".replace(",", ".")


SHADOW = r"""
  const all = [];
  (function walk(root, d) {
    if (!root || d > 14) return;
    root.querySelectorAll('*').forEach(el => { all.push(el); if (el.shadowRoot) walk(el.shadowRoot, d + 1); });
  })(document, 0);
"""

FIND_NUMBER_INPUTS = "(() => {" + SHADOW + r"""
  const out = [];
  all.forEach(el => {
    if (el.tagName === 'INPUT' && el.type === 'number') {
      const r = el.getBoundingClientRect();
      if (r.width > 2 && r.height > 2)
        out.push({val: el.value, x: r.left + r.width / 2, y: r.top + r.height / 2,
                  top: r.top, bottom: r.bottom, vh: innerHeight});
    }
  });
  return JSON.stringify(out);
})()"""

FIND_DKK_INPUT = r"""(() => {
  const out = [];
  document.querySelectorAll('input[type="text"]').forEach(el => {
    const r = el.getBoundingClientRect();
    if (r.width > 2 && r.height > 2 && /DKK|kr/i.test(el.value || ''))
      out.push({val: el.value, x: r.left + r.width / 2, y: r.top + r.height / 2,
                top: r.top, bottom: r.bottom, vh: innerHeight});
  });
  return JSON.stringify(out);
})()"""

SCROLL_TO_BUTTON = "(() => {" + SHADOW + r"""
  const want = %s;
  let n = 0;
  all.forEach(el => {
    const t = (el.innerText || '').trim();
    if (t === want && /^(BUTTON|W-BUTTON|W-LINK|A|DIV)$/.test(el.tagName)) {
      el.scrollIntoView({block: 'center'}); n++;
    }
  });
  return n;
})()"""

BUTTON_RECT = "(() => {" + SHADOW + r"""
  const want = %s;
  const hits = [];
  all.forEach(el => {
    const t = (el.innerText || '').trim();
    if (t === want && /^(BUTTON|W-BUTTON|W-LINK|A|DIV)$/.test(el.tagName)) {
      const r = el.getBoundingClientRect();
      hits.push({x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height,
                 top: r.top, bottom: r.bottom, vh: innerHeight});
    }
  });
  return JSON.stringify(hits);
})()"""

SELECTED_CARDS = "(() => {" + SHADOW + r"""
  const out = [];
  all.forEach(el => {
    if (el.hasAttribute && el.hasAttribute('selected')) {
      const t = (el.innerText || '').trim().replace(/\s+/g, ' ');
      if (t) out.push(t.slice(0, 60));
    }
  });
  return JSON.stringify(out.slice(0, 5));
})()"""


async def body_text(p):
    return (await p.eval("document.body.innerText") or "")


async def click_xy(p, x, y):
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        await p._send("Input.dispatchMouseEvent",
                      {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})
        await asyncio.sleep(0.1)


async def click_button(p, label, tries=3):
    """Scroll, re-measure, assert in-viewport, then click. A rect below the fold
    clicks whatever happens to be at those coordinates."""
    for _ in range(tries):
        await p.eval(SCROLL_TO_BUTTON % json.dumps(label))
        await asyncio.sleep(0.8)
        hits = [h for h in json.loads(await p.eval(BUTTON_RECT % json.dumps(label)))
                if h["w"] > 2 and h["h"] > 2 and h["top"] >= 0 and h["bottom"] <= h["vh"]]
        if hits:
            await click_xy(p, hits[0]["x"], hits[0]["y"])
            return True
        await p.eval("window.scrollBy(0, 400)")
        await asyncio.sleep(0.5)
    return False


async def type_into(p, x, y, text):
    """Focus by real click, select all, then insert text — the only path a
    framework-bound field keeps."""
    await click_xy(p, x, y)
    await asyncio.sleep(0.35)
    for kind in ("keyDown", "keyUp"):
        await p._send("Input.dispatchKeyEvent",
                      {"type": kind, "key": "a", "code": "KeyA",
                       "windowsVirtualKeyCode": 65, "modifiers": 2})
    await asyncio.sleep(0.2)
    await p._send("Input.insertText", {"text": text})
    await asyncio.sleep(0.7)


# ----------------------------------------------------------------- DBA
async def dba_set_price(p, item_id: str, price: int, old_price: int | None,
                        delivery_expect: str, confirm: bool) -> dict:
    url = f"https://www.dba.dk/recommerce/create/{item_id}"
    await p.goto(url, wait=9)
    if "/create/" not in (await p.eval("location.href")):
        return {"ok": False, "why": f"did not reach the edit form ({await p.eval('location.href')})"}

    fields = json.loads(await p.eval(FIND_NUMBER_INPUTS))
    if not fields:
        return {"ok": False, "why": "no number input on the edit form"}
    target = fields[0]
    if old_price is not None and target["val"] != str(old_price):
        print(f"  ! live field says {target['val']!r}, row says {old_price} — using the live field")
    print(f"  price field before: {target['val']!r}")

    await p.eval("(() => {" + SHADOW + r"""
      const el = all.find(e => e.tagName === 'INPUT' && e.type === 'number');
      if (el) el.scrollIntoView({block: 'center'});
      return !!el; })()""")
    await asyncio.sleep(0.6)
    fields = json.loads(await p.eval(FIND_NUMBER_INPUTS))
    live = [f for f in fields if f["top"] >= 0 and f["bottom"] <= f["vh"]] or fields
    await type_into(p, live[0]["x"], live[0]["y"], str(price))

    after = json.loads(await p.eval(FIND_NUMBER_INPUTS))
    if not after or after[0]["val"] != str(price):
        return {"ok": False, "why": f"field did not take the value (is {after[0]['val'] if after else '?'})"}
    print(f"  price field after:  {after[0]['val']!r}")

    if not confirm:
        return {"ok": True, "dry_run": True, "price": price,
                "note": "typed, not saved"}

    if not await click_button(p, "Gem"):
        return {"ok": False, "why": "no Gem button on the edit form"}
    await asyncio.sleep(7)
    here = await p.eval("location.href") or ""

    if "/delivery/" in here:
        selected = json.loads(await p.eval(SELECTED_CARDS))
        blob = " | ".join(selected)
        print(f"  delivery step selected: {blob[:70]!r}")
        if delivery_expect.lower() not in blob.lower():
            return {"ok": False,
                    "why": f"delivery selection is not {delivery_expect!r} — refusing to commit it",
                    "selected": selected}
        if not await click_button(p, "Gem"):
            return {"ok": False, "why": "no Gem button on the delivery step"}
        await asyncio.sleep(8)

    # proof: the detail page, server-rendered
    await p.goto(f"https://www.dba.dk/my-items/details/{item_id}", wait=8)
    text = await body_text(p)
    want = f"{da(price)} kr."
    if want not in text:
        line = next((l for l in text.split("\n") if " kr." in l), "")
        return {"ok": False, "why": f"detail page does not show {want!r}", "saw": line.strip()[:60]}
    return {"ok": True, "price": price, "verified_on": f"/my-items/details/{item_id}"}


# ----------------------------------------------------------------- Facebook
async def fb_set_price(p, listing_id: str, price: int, confirm: bool) -> dict:
    await p.goto(f"https://www.facebook.com/marketplace/edit/?listing_id={listing_id}", wait=9)
    # The URL is rewritten during hydration, so gate on the form itself: poll for
    # the DKK price box rather than trusting location.href at a fixed delay.
    fields = []
    for _ in range(6):
        fields = json.loads(await p.eval(FIND_DKK_INPUT))
        if fields:
            break
        await asyncio.sleep(3)
    if not fields:
        return {"ok": False, "why": "no price field (DKK…) on the edit form",
                "url": await p.eval("location.href")}
    f = fields[0]
    print(f"  price field before: {f['val']!r}")
    await type_into(p, f["x"], f["y"], str(price))
    after = json.loads(await p.eval(FIND_DKK_INPUT))
    got = after[0]["val"] if after else ""
    if str(price) not in got.replace(",", "").replace(".", ""):
        return {"ok": False, "why": f"field did not take the value ({got!r})"}
    print(f"  price field after:  {got!r}")

    if not confirm:
        return {"ok": True, "dry_run": True, "price": price, "note": "typed, not saved"}

    if not await click_button(p, "Update"):
        btns = [b for b in json.loads(await p.eval(BUTTON_RECT % json.dumps("Update")))]
        return {"ok": False, "why": f"no Update button (found {len(btns)})"}
    await asyncio.sleep(9)

    # The item page frequently lands during a Messenger overlay; poll instead of
    # believing the first read (a short read looks exactly like a failed save).
    want = f"DKK{price:,}"
    seen = ""
    for attempt in range(5):
        await p.goto(f"https://www.facebook.com/marketplace/item/{listing_id}/", wait=8)
        for _ in range(3):
            text = await body_text(p)
            seen = text
            if want in text:
                return {"ok": True, "price": price,
                        "verified_on": f"/marketplace/item/{listing_id}/", "attempt": attempt + 1}
            await asyncio.sleep(3)
    return {"ok": False, "why": f"item page does not show {want}", "saw": seen[:160]}


# ----------------------------------------------------------------- Notion
def notion_row(db_number: str) -> dict:
    env = load_env()
    key, ds = env["NOTION_API_KEY"], env["NOTION_DATABASE_DEFAULT"]
    rows, cursor = [], None
    while True:  # Notion API 2025-09-03: databases are queried through their data source
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        res = notion_api(f"/data_sources/{ds}/query", key, body)
        rows.extend(res["results"])
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    for r in rows:
        p = r["properties"]
        raw = p.get("DB_number", {}).get("rich_text", [])
        if "".join(x.get("plain_text", "") for x in raw) == db_number:
            return {"page_id": r["id"], "props": p, "key": key}
    raise SystemExit(f"no row with DB_number {db_number!r}")


def ids_from_row(props: dict) -> tuple[str, str]:
    dba = (props.get("DBA URL") or {}).get("url") or ""
    fb = (props.get("Facebook URL") or {}).get("url") or ""
    dba_id = dba.rstrip("/").split("/")[-1] if "dba.dk" in dba else ""
    fb_id = fb.rstrip("/").split("/")[-1] if "facebook.com" in fb else ""
    return dba_id, fb_id


def notion_set_price(row: dict, price: int) -> dict:
    notion_api(f"/pages/{row['page_id']}", row["key"],
               {"properties": {"Price (DKK)": {"number": price}}}, method="PATCH")
    fresh = notion_api(f"/pages/{row['page_id']}", row["key"])
    got = fresh["properties"]["Price (DKK)"]["number"]
    return {"ok": got == price, "price": got}


# ----------------------------------------------------------------- main
async def run(args) -> int:
    dba_id, fb_id, old_price, row = args.dba_item, args.fb_listing, args.old_price, None
    if args.db_number:
        row = notion_row(args.db_number)
        d, f = ids_from_row(row["props"])
        dba_id = dba_id or d
        fb_id = fb_id or f
        if old_price is None:
            old_price = (row["props"].get("Price (DKK)") or {}).get("number")
        print(f"row {args.db_number}: dba={dba_id or '-'} fb={fb_id or '-'} old={old_price}")

    markets = [m.strip() for m in args.marketplaces.split(",") if m.strip()]
    results: dict[str, dict] = {}

    b = Browser(args.endpoint)
    p = b.new_page("about:blank")
    await p._open()
    try:
        for m in markets:
            print(f"\n=== {m} ===")
            if m == "dba":
                if not dba_id:
                    results[m] = {"ok": False, "why": "no DBA item id"}
                else:
                    results[m] = await dba_set_price(p, dba_id, args.price, old_price,
                                                     args.delivery_expect, args.confirm)
            elif m == "fb":
                if not fb_id:
                    results[m] = {"ok": False, "why": "no Facebook listing id"}
                else:
                    results[m] = await fb_set_price(p, fb_id, args.price, args.confirm)
            else:
                results[m] = {"ok": False, "why": "unknown marketplace"}
            print("  ->", json.dumps(results[m], ensure_ascii=False)[:200])
    finally:
        try:
            await p.close()
        except Exception:
            pass

    if args.confirm and row and not args.no_notion:
        print("\n=== notion ===")
        try:
            results["notion"] = notion_set_price(row, args.price)
        except Exception as e:  # noqa: BLE001
            results["notion"] = {"ok": False, "why": str(e)[:120]}
        print("  ->", json.dumps(results["notion"], ensure_ascii=False))
    elif not args.confirm:
        print("\nDRY RUN — nothing saved anywhere.")

    failures = [k for k, v in results.items() if not v.get("ok")]
    print("\nsummary:", ", ".join(f"{k}={'ok' if v.get('ok') else 'FAIL'}"
                                  for k, v in results.items()) or "nothing to do")
    if failures:
        print("failed:", ", ".join(failures))
    return len(failures)


def main() -> None:
    ap = argparse.ArgumentParser(description="Change a live listing's price on DBA, Facebook and Notion.")
    ap.add_argument("--price", type=int, required=True)
    ap.add_argument("--db-number", help="Notion row DB_number, e.g. 0001 (resolves both listing ids)")
    ap.add_argument("--dba-item", help="DBA item id, e.g. 26971955")
    ap.add_argument("--fb-listing", help="Facebook Marketplace listing id")
    ap.add_argument("--marketplaces", default="dba,fb")
    ap.add_argument("--endpoint", default="http://127.0.0.1:9222")
    ap.add_argument("--old-price", type=int, help="override the expected current price")
    ap.add_argument("--delivery-expect", default="Jeg kan ikke sende varen",
                    help="the delivery card that must be selected before committing (DBA)")
    ap.add_argument("--no-notion", action="store_true")
    ap.add_argument("--confirm", action="store_true", help="actually save; default is dry run")
    args = ap.parse_args()
    if not (args.db_number or args.dba_item or args.fb_listing):
        ap.error("give --db-number or at least one listing id")
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
