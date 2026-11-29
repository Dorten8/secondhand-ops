#!/usr/bin/env python3
"""scrape_fb_listing.py — pull title, price, description, condition and photos from an FB listing.

    python3 tools/scrape_fb_listing.py --id 1630455288210701 [--out /tmp/fb_item.json]

FB renders client-side and slowly, so this polls until the price and description are present
rather than trusting one load, and it always closes the tab it opened.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'bin'))

from cdp import Browser  # noqa: E402

EXTRACT = r"""(() => {
  const meta = n => (document.querySelector(`meta[property="${n}"]`) || {}).content || '';
  const text = document.body.innerText || '';
  // price: the first standalone DKK amount on the page
  const priceMatch = text.match(/DKK\s*([\d.,]+)/) || text.match(/([\d.,]+)\s*DKK/);
  // description: the longest text block that is not the header/nav
  const blocks = [...document.querySelectorAll('div,span')]
    .map(e => (e.innerText || '').trim())
    .filter(t => t.length > 120 && t.length < 4000 && !/Marketplace|Notifications|Log in/i.test(t.slice(0, 40)))
    .sort((a, b) => b.length - a.length);
  const imgs = [...document.querySelectorAll('img')]
    .map(i => i.src)
    .filter(s => /scontent/i.test(s) && !/\/t39\.30808-1\//.test(s));
  return JSON.stringify({
    ogTitle: meta('og:title'),
    ogDesc: meta('og:description'),
    ogImage: meta('og:image'),
    text: text.slice(0, 6000),
    price: priceMatch ? priceMatch[1].replace(/[.,](?=\d{3}\b)/g, '') : null,
    longBlock: blocks[0] || '',
    images: [...new Set(imgs)].slice(0, 12),
  });
})()"""


async def run(listing_id: str) -> dict:
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    data = {}
    try:
        for attempt in range(3):
            await page.goto(f'https://www.facebook.com/marketplace/item/{listing_id}',
                            wait=15 + attempt * 5)
            for _ in range(5):
                await page.eval('window.scrollBy(0, 700)')
                await asyncio.sleep(1.5)
            data = json.loads(await page.eval(EXTRACT) or '{}')
            if data.get('price') and (data.get('longBlock') or data.get('ogDesc')):
                break
        data['url'] = f'https://www.facebook.com/marketplace/item/{listing_id}'
        data['listing_id'] = listing_id
    finally:
        await page.close()
    return data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--id', required=True)
    ap.add_argument('--out')
    args = ap.parse_args()
    data = asyncio.run(run(args.id))
    if args.out:
        Path(args.out).write_text(json.dumps(data, ensure_ascii=False, indent=2))
        print('wrote', args.out)
    print(json.dumps({k: (v[:120] + '…' if isinstance(v, str) and len(v) > 120 else v)
                      for k, v in data.items() if k != 'images'}, ensure_ascii=False, indent=2))
    print('images:', len(data.get('images') or []))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
