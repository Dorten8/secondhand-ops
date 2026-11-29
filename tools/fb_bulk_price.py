#!/usr/bin/env python3
"""fb_bulk_price.py — reprice Facebook listings by finding each one through its own menu.

    python3 tools/fb_bulk_price.py --plan /tmp/reprice_plan.json   # dry-run style listing
    python3 tools/fb_bulk_price.py --plan /tmp/reprice_plan.json --apply

Plan format: [{"match": "Cargo Tire", "old": 200, "new": 160}, ...]

Why it goes through the menu: the selling page does not expose listing ids in markup, so the only
route to /marketplace/edit/?listing_id=… is the row's "Edit listing" entry. Price typing needs
focus + select-all + Input.insertText, and every save is verified by reloading the edit form.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')

from cdp import Browser  # noqa: E402

SELLING = 'https://www.facebook.com/marketplace/you/selling'

KEBAB_BY_MATCH = r"""(() => {
  const needle = %s.toLowerCase();
  const el = [...document.querySelectorAll('[aria-label^="More options for "]')]
    .find(e => (e.getAttribute('aria-label') || '').toLowerCase().includes(needle));
  if (!el) return null;
  const label = el.getAttribute('aria-label');
  el.scrollIntoView({block: 'center'});
  el.click();
  return JSON.stringify({label});
})()"""

MENU_EDIT_RECT = r"""(() => {
  const el = [...document.querySelectorAll('[role=menuitem]')]
    .find(e => /^(Edit listing|Rediger annonce)$/i.test((e.innerText || '').trim()));
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2),
                         tag: el.tagName});
})()"""

FIND_PRICE = r"""(() => {
  const el = [...document.querySelectorAll('input')]
    .filter(i => /DKK|kr/i.test(i.value || '') || /price|pris/i.test(i.getAttribute('aria-label') || ''))[0];
  if (!el) return null;
  el.scrollIntoView({block: 'center'});
  el.focus();
  const r = el.getBoundingClientRect();
  return JSON.stringify({value: el.value, y: Math.round(r.y)});
})()"""

READ_PRICE = r"""(() => {
  const el = [...document.querySelectorAll('input')]
    .filter(i => /DKK|kr/i.test(i.value || '') || /price|pris/i.test(i.getAttribute('aria-label') || ''))[0];
  return el ? el.value : null;
})()"""

UPDATE = """(() => { const el=[...document.querySelectorAll('[role=button],div,span')]
    .filter(e=>/^(Update|Opdater)$/i.test((e.innerText||'').trim())).pop();
    if(el){ el.click(); return 'clicked'; } return 'none'; })()"""


def digits(s: str) -> str:
    return ''.join(ch for ch in (s or '') if ch.isdigit())


async def click(page, x, y):
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        await page._send('Input.dispatchMouseEvent',
                         {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
        await asyncio.sleep(0.12)


async def open_edit_for(page, match: str) -> tuple[str | None, str]:
    await page.goto(SELLING, wait=13)
    await asyncio.sleep(2)
    for _ in range(6):
        got = await page.eval(KEBAB_BY_MATCH % json.dumps(match))
        if got:
            break
        await page.eval('window.scrollBy(0, 700)')
        await asyncio.sleep(1.5)
    if not got:
        return None, 'listing not found in the selling list'
    label = json.loads(got)['label']
    await asyncio.sleep(1.5)
    rect = await page.eval(MENU_EDIT_RECT)
    if not rect:
        return None, f'menu did not open for {label}'
    rect = json.loads(rect)
    await click(page, rect['x'], rect['y'])
    await asyncio.sleep(8)
    url = await page.eval('location.href') or ''
    if 'listing_id=' not in url:
        return None, f'edit form did not open (url={url[:60]})'
    return url, label


async def reprice(page, plan_item: dict, apply: bool) -> dict:
    match = plan_item['match']
    new = int(plan_item['new'])
    url, label = await open_edit_for(page, match)
    if not url:
        return {'match': match, 'ok': False, 'reason': label}

    found = await page.eval(FIND_PRICE)
    if not found:
        return {'match': match, 'ok': False, 'reason': 'no price input', 'url': url}
    found = json.loads(found)
    before = digits(found['value'])

    if not apply:
        return {'match': match, 'ok': True, 'dry': True, 'before': before, 'wanted': str(new),
                'url': url}

    await page.eval("(() => { const el=document.activeElement; if(el&&el.select) el.select(); })()")
    for kind in ('keyDown', 'keyUp'):
        await page._send('Input.dispatchKeyEvent',
                         {'type': kind, 'key': 'a', 'code': 'KeyA',
                          'windowsVirtualKeyCode': 65, 'modifiers': 2})
    await page._send('Input.insertText', {'text': str(new)})
    await asyncio.sleep(1.2)
    typed = digits(await page.eval(READ_PRICE) or '')
    if typed != str(new):
        return {'match': match, 'ok': False, 'reason': f'typed {typed}', 'url': url}

    await page.eval(UPDATE)
    await asyncio.sleep(9)
    await page.goto(url, wait=13)
    await asyncio.sleep(3)
    persisted = digits(await page.eval(READ_PRICE) or '')
    return {'match': match, 'ok': persisted == str(new), 'before': before,
            'persisted': persisted, 'wanted': str(new), 'url': url}


async def main(plan_path: str, apply: bool) -> int:
    plan = json.loads(Path(plan_path).read_text())
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    results = []
    try:
        for item in plan:
            try:
                res = await reprice(page, item, apply)
            except Exception as e:                       # keep going: one bad row must not stop the run
                res = {'match': item['match'], 'ok': False, 'reason': f'exception {str(e)[:60]}'}
            results.append(res)
            print(json.dumps(res, ensure_ascii=False), flush=True)
    finally:
        await page.close()
    Path('/tmp/reprice_results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    ok = sum(1 for r in results if r.get('ok'))
    print(f'\n{"planned" if not apply else "changed"}: {ok}/{len(results)} -> /tmp/reprice_results.json')
    return 0 if ok == len(results) else 1


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--plan', required=True)
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.plan, a.apply)))
