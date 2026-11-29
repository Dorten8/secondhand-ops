#!/usr/bin/env python3
"""fb_price.py — change a Facebook Marketplace listing's price, and prove it stuck.

    python3 tools/fb_price.py --listing-id 123 --price 160
    python3 tools/fb_price.py --batch /tmp/fb_reprice.json    # [{id,title,price}]

The edit form's price box shows "DKK250" as its value; the field keeps its own model, so typing
must go through focus + select-all + Input.insertText. After Update the page returns to "Your
listings" whether or not anything saved, so the only proof is reopening the edit form and
reading the number back.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')

from cdp import Browser  # noqa: E402

FIND_PRICE = r"""(() => {
  const ins = [...document.querySelectorAll('input')]
    .filter(i => /DKK|kr/i.test(i.value || '') || /price|pris/i.test(i.getAttribute('aria-label') || ''));
  const el = ins[0];
  if (!el) return null;
  el.scrollIntoView({block: 'center'});
  el.focus();
  const r = el.getBoundingClientRect();
  return JSON.stringify({value: el.value, x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)});
})()"""

READ_PRICE = r"""(() => {
  const ins = [...document.querySelectorAll('input')]
    .filter(i => /DKK|kr/i.test(i.value || '') || /price|pris/i.test(i.getAttribute('aria-label') || ''));
  return ins[0] ? ins[0].value : null;
})()"""

UPDATE = """(() => { const el=[...document.querySelectorAll('[role=button],div,span')]
    .filter(e=>/^(Update|Opdater)$/i.test((e.innerText||'').trim())).pop();
    if(el){ el.click(); return 'clicked'; } return 'none'; })()"""


def digits(s: str) -> str:
    return ''.join(ch for ch in (s or '') if ch.isdigit())


async def set_price(page, listing_id: str, new_price: int) -> dict:
    await page.goto(f'https://www.facebook.com/marketplace/edit/?listing_id={listing_id}', wait=14)
    await asyncio.sleep(3)
    found = await page.eval(FIND_PRICE)
    if not found:
        return {'ok': False, 'reason': 'price input not found'}
    found = json.loads(found)
    before = digits(found['value'])

    await page.eval("(() => { const el=document.activeElement; if(el) el.select(); return 'sel'; })()")
    for kind in ('keyDown', 'keyUp'):
        await page._send('Input.dispatchKeyEvent',
                         {'type': kind, 'key': 'a', 'code': 'KeyA',
                          'windowsVirtualKeyCode': 65, 'modifiers': 2})
    await page._send('Input.insertText', {'text': str(new_price)})
    await asyncio.sleep(1.5)
    typed = digits(await page.eval(READ_PRICE) or '')
    if typed != str(new_price):
        return {'ok': False, 'reason': f'typing landed as {typed}'}

    await page.eval(UPDATE)
    await asyncio.sleep(9)

    # proof: reopen and read it back
    await page.goto(f'https://www.facebook.com/marketplace/edit/?listing_id={listing_id}', wait=14)
    await asyncio.sleep(3)
    persisted = digits(await page.eval(READ_PRICE) or '')
    return {'ok': persisted == str(new_price), 'before': before,
            'persisted': persisted, 'wanted': str(new_price)}


async def run_single(listing_id: str, price: int) -> int:
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    try:
        res = await set_price(page, listing_id, price)
        print(json.dumps({'listing': listing_id, **res}))
        return 0 if res.get('ok') else 1
    finally:
        await page.close()


async def run_batch(path: str) -> int:
    items = json.loads(Path(path).read_text())
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    results = []
    try:
        for it in items:
            title = (it.get('title') or '')[:44]
            res = await set_price(page, str(it['id']), int(it['price']))
            results.append({**it, **res})
            mark = 'OK ' if res.get('ok') else 'FAIL'
            print(f"  {mark} {str(it.get('old','')):>5} -> {it['price']:<5} "
                  f"{'read back ' + str(res.get('persisted')) if res.get('ok') else res.get('reason','')}"
                  f"  {title}", flush=True)
    finally:
        await page.close()
    out = Path('/tmp/fb_reprice_results.json')
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    ok = sum(1 for r in results if r.get('ok'))
    print(f'\nchanged: {ok}/{len(results)}  -> {out}')
    return 0 if ok == len(results) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--listing-id')
    ap.add_argument('--price', type=int)
    ap.add_argument('--batch')
    args = ap.parse_args()
    if args.batch:
        return asyncio.run(run_batch(args.batch))
    if not args.listing_id or args.price is None:
        ap.error('need --listing-id and --price, or --batch')
    return asyncio.run(run_single(args.listing_id, args.price))


if __name__ == '__main__':
    raise SystemExit(main())
