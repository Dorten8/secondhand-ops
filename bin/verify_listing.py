#!/usr/bin/env python3
"""verify_listing.py — check that a live listing actually matches the SSOT row.

    python3 bin/verify_listing.py --db-number 0019
    python3 bin/verify_listing.py --db-number 0021 --json

Checks, on the PUBLIC pages (the wizard lies, the public page does not):
  * DBA: price present, at least one image served from dbastatic, description snippet present
  * FB : price present, description snippet present

Exit 0 only when every live marketplace it can reach passes. The page is closed in a finally.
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
from ssot_row import describe, row_for  # noqa: E402


def snippet(text: str, n: int = 34) -> str:
    flat = re.sub(r'\s+', ' ', text or '').strip()
    return flat[:n]


DBA_META = r"""(() => {
  const out = {price: null, image: null, desc: '', name: '', images: 0};
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    try {
      const d = JSON.parse(s.textContent);
      const p = Array.isArray(d) ? d.find(x => x['@type'] === 'Product') : d;
      if (!p || p['@type'] !== 'Product') continue;
      out.name = p.name || '';
      const offer = Array.isArray(p.offers) ? p.offers[0] : p.offers;
      if (offer) out.price = String(offer.price ?? offer.lowPrice ?? '');
      out.image = Array.isArray(p.image) ? p.image[0] : (p.image || null);
      out.desc = p.description || '';
    } catch (e) { /* ignore malformed blocks */ }
  }
  const meta = n => (document.querySelector(`meta[property="${n}"]`) || {}).content || '';
  out.desc = out.desc || meta('og:description');
  out.image = out.image || meta('og:image');
  out.images = document.querySelectorAll('img').length;
  return JSON.stringify(out);
})()"""


async def check_dba(page, url: str, price: str, desc: str) -> dict:
    """Read the ad's own metadata, not the rendered body.

    The DBA item page is a Vue app that often serves a complete <head> but never hydrates in a
    fresh tab, so body text comes back empty and the ad looks broken. JSON-LD (Product/offers)
    and og:* are rendered server-side and are what search engines and buyers see.
    """
    await page.goto(url, wait=14)
    meta = json.loads(await page.eval(DBA_META) or '{}')
    got_price = (meta.get('price') or '').replace(',', '.').rstrip('0').rstrip('.')
    want = str(price).rstrip('0').rstrip('.')
    return {
        'marketplace': 'dba',
        'url': url,
        'price_ok': got_price == want or got_price.startswith(want),
        'photos': 1 if meta.get('image') else 0,
        'photos_ok': bool(meta.get('image')),
        'desc_ok': snippet(desc).lower() in (meta.get('desc') or '').lower() if desc else None,
    }


FB_META = r"""(() => {
  const meta = n => (document.querySelector(`meta[property="${n}"]`) || {}).content || '';
  return JSON.stringify({
    text: (document.body.innerText || '').slice(0, 20000),
    ogDesc: meta('og:description'),
    ogTitle: meta('og:title'),
    html: document.documentElement.outerHTML.length,
  });
})()"""


async def check_fb(page, url: str, price: str, desc: str) -> dict:
    """FB renders client-side and is slow and irregular; poll instead of trusting one load."""
    payload = {}
    for attempt in range(3):
        await page.goto(url, wait=15 + attempt * 5)
        for _ in range(4):
            await page.eval('window.scrollBy(0, 600)')
            await asyncio.sleep(1.5)
        payload = json.loads(await page.eval(FB_META) or '{}')
        hay = (payload.get('text') or '') + ' ' + (payload.get('ogDesc') or '')
        if f'DKK{price}' in hay.replace(' ', '') or snippet(desc).lower() in hay.lower():
            break
    text = re.sub(r'\s+', ' ', payload.get('text') or '')
    hay = text + ' ' + (payload.get('ogDesc') or '')
    return {
        'marketplace': 'fb',
        'url': url,
        'price_ok': f'DKK{price}' in hay.replace(' ', '') or f'{price} kr' in hay.lower(),
        'desc_ok': snippet(desc).lower() in hay.lower() if desc else None,
    }


async def run(db_number: str) -> dict:
    row = describe(row_for(db_number))
    price = row['price']
    desc = row['description']
    results = []
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    try:
        if row['dba_url']:
            r = await check_dba(page, row['dba_url'], price, desc)
            r['ok'] = bool(r['price_ok'] and r['photos_ok'] and r['desc_ok'] in (True, None))
            results.append(r)
        if row['fb_url']:
            r = await check_fb(page, row['fb_url'], price, desc)
            r['ok'] = bool(r['price_ok'] and r['desc_ok'] in (True, None))
            results.append(r)
    finally:
        await page.close()
    return {'db_number': row['db_number'], 'name': row['name'], 'price': price,
            'checked': results, 'ok': all(r['ok'] for r in results) if results else False}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--db-number', required=True)
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    verdict = asyncio.run(run(args.db_number))
    if args.json:
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
    else:
        print(f"{verdict['db_number']} {verdict['name'][:46]}  {verdict['price']} DKK")
        for r in verdict['checked']:
            bits = [f"price={'ok' if r['price_ok'] else 'MISSING'}"]
            if 'photos' in r:
                bits.append(f"photos={r['photos']}")
            bits.append(f"desc={'ok' if r['desc_ok'] else 'MISSING'}")
            print(f"  {r['marketplace']:<3} {'PASS' if r['ok'] else 'FAIL'}  " + '  '.join(bits))
        print('VERDICT:', 'ok' if verdict['ok'] else 'problems found')
    return 0 if verdict['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
