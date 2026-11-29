#!/usr/bin/env python3
"""fb_listings.py — collect (listing_id, title, price) for every listing on the selling page.

    python3 tools/fb_listings.py [--out /tmp/fb_listings.json]

The row anchors point at /marketplace/edit/?listing_id=..., which is both the identifier and the
edit entry point, so one pass gives everything a reprice run needs without opening menus.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')

from cdp import Browser  # noqa: E402

HARVEST = r"""(() => {
  const out = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="listing_id="]')) {
    const id = (a.getAttribute('href') || '').match(/listing_id=(\d+)/);
    if (!id) continue;
    let row = a;
    for (let i = 0; i < 8 && row.parentElement; i++) {
      row = row.parentElement;
      if (/DKK|kr/i.test(row.innerText || '') && (row.innerText || '').length < 600) break;
    }
    const text = (row.innerText || '').replace(/\s+/g, ' ');
    const price = (text.match(/DKK\s?([\d.,]+)/) || [])[1] || '';
    const title = (a.getAttribute('aria-label') || '')
      || text.split(/DKK|kr/)[0].trim().slice(0, 70);
    if (!title || seen.has(id[1])) continue;
    seen.add(id[1]);
    out.push({id: id[1], title: title.slice(0, 70), price});
  }
  return JSON.stringify(out);
})()"""


async def main(out_path: str) -> int:
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    try:
        await page.goto('https://www.facebook.com/marketplace/you/selling', wait=15)
        last = -1
        for _ in range(12):
            rows = await page.eval(HARVEST)
            rows = json.loads(rows) if isinstance(rows, str) else (rows or [])
            if len(rows) == last:
                break
            last = len(rows)
            await page.eval('window.scrollBy(0, 1000)')
            await asyncio.sleep(2)
        rows = await page.eval(HARVEST)
        rows = json.loads(rows) if isinstance(rows, str) else (rows or [])
        # titles sometimes come back as the row text; normalise
        for r in rows:
            r['title'] = re.sub(r'\s+', ' ', r['title']).strip()
        print(f'listings: {len(rows)}')
        for r in rows:
            print(f"  {r['id']}  {r['price']:>8}  {r['title'][:58]}")
        Path(out_path).write_text(json.dumps(rows, ensure_ascii=False, indent=2))
        print('wrote', out_path)
        return 0
    finally:
        await page.close()


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='/tmp/fb_listings.json')
    raise SystemExit(asyncio.run(main(ap.parse_args().out)))
