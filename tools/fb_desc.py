#!/usr/bin/env python3
"""fb_desc.py — put the SSOT description on a Facebook Marketplace listing, and prove it.

    python3 tools/fb_desc.py --db-number 0019
    python3 tools/fb_desc.py --db-number 0019 --listing-id 1515317680702122 --dry-run

Why this is not three lines: the description box is a plain TEXTAREA near the bottom of the
edit form, empty on load. Assigning `.value` (even through the React prototype setter) leaves
Facebook's model empty; clicking its centre does not focus it, because the form scrolls between
measuring and clicking, so the typing goes nowhere; and `Update` redirects to "Your listings"
either way, so a failed save looks exactly like a successful one.

What works is what this file does: scrollIntoView + .focus() on the real textarea, type with
Input.insertText, save, then REOPEN the edit form and compare character counts. Exit 0 only
when the text survives the reload. The page is always closed in a finally block.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'bin'))

from cdp import Browser  # noqa: E402
from ssot_row import describe, row_for  # noqa: E402

FIND_KEBAB = r"""(() => {
  const needle = %s;
  const els = [...document.querySelectorAll('[aria-label^="More options"]')];
  const el = els.find(e => (e.getAttribute('aria-label') || '').includes(needle));
  if (!el) return JSON.stringify({none: els.map(e => (e.getAttribute('aria-label') || '').slice(0, 55))});
  el.scrollIntoView({block: 'center'});
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)});
})()"""

FIND_EDIT = r"""(() => {
  const el = [...document.querySelectorAll('[role=menuitem],[role=button],div,span')]
    .filter(e => /^(Edit listing|Rediger annonce)$/i.test((e.innerText||'').trim())).pop();
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)});
})()"""

CENSUS = r"""(() => {
  return JSON.stringify([...document.querySelectorAll('textarea,[contenteditable="true"]')]
    .map((e, i) => {
      const r = e.getBoundingClientRect();
      const v = (e.value !== undefined && e.value !== null) ? e.value : (e.innerText || '');
      return {i, tag: e.tagName, len: v.length, h: Math.round(r.height),
              y: Math.round(r.y), vis: r.width > 10 && r.height > 8};
    }));
})()"""

UPDATE_JS = """(() => { const el=[...document.querySelectorAll('[role=button],div,span')]
    .filter(e=>/^(Update|Opdater)$/i.test((e.innerText||'').trim())).pop();
    if(el){ el.click(); return 'clicked'; } return 'none'; })()"""


async def click(page, x, y):
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        await page._send('Input.dispatchMouseEvent',
                         {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
        await asyncio.sleep(0.12)


async def open_edit(page, title_needle: str) -> bool:
    if '/marketplace/edit/' in (await page.eval('location.href') or ''):
        return True
    await page.goto('https://www.facebook.com/marketplace/you/selling', wait=14)
    await asyncio.sleep(2)
    found = None
    for _ in range(10):
        found = await page.eval(FIND_KEBAB % json.dumps(title_needle[:28]))
        if found:
            break
        await page.eval('window.scrollBy(0, 700)')
        await asyncio.sleep(2)
    if not found:
        return False
    data = json.loads(found)
    if data.get('none') is not None:
        print('  kebabs visible:', data['none'], file=sys.stderr)
        return False
    await click(page, data['x'], data['y'])
    await asyncio.sleep(3)
    item = await page.eval(FIND_EDIT)
    if not item:
        return False
    item = json.loads(item)
    await click(page, item['x'], item['y'])
    await asyncio.sleep(11)
    return '/marketplace/edit/' in (await page.eval('location.href') or '')


async def fill_description(page, text: str) -> bool:
    """Type into the real textarea; True only if the characters actually land."""
    census = json.loads(await page.eval(CENSUS) or '[]')
    cands = [c for c in census if c['vis'] and c['h'] >= 40 and c['tag'] == 'TEXTAREA']
    if not cands:
        print('  no textarea found', file=sys.stderr)
        return False
    cands.sort(key=lambda c: -c['h'])
    target = cands[0]

    bind = await page.eval(f"""(() => {{
      const el = [...document.querySelectorAll('textarea')]
        .find(t => Math.abs(t.getBoundingClientRect().top - {target['y']}) < 12);
      window.__fbDesc = el || null;
      if (!el) return 'none';
      el.scrollIntoView({{block: 'center'}});
      el.focus();
      return 'bound';
    }})()""")
    if bind != 'bound':
        print('  could not bind the textarea', file=sys.stderr)
        return False

    for kind in ('keyDown', 'keyUp'):
        await page._send('Input.dispatchKeyEvent',
                         {'type': kind, 'key': 'a', 'code': 'KeyA',
                          'windowsVirtualKeyCode': 65, 'modifiers': 2})
    await page._send('Input.insertText', {'text': text})
    await asyncio.sleep(2)

    got = await page.eval("(() => { const e = window.__fbDesc;"
                          " return e ? (e.value || e.innerText || '').length : -1; })()")
    return isinstance(got, int) and got >= len(text) - 5


async def run(db_number: str, listing_id: str | None, text: str | None, dry: bool) -> int:
    row = describe(row_for(db_number))
    if listing_id is None:
        if '/marketplace/item/' not in row['fb_url']:
            print(f'DB {db_number} has no Facebook listing URL in the SSOT')
            return 2
        listing_id = row['fb_url'].rstrip('/').split('/')[-1]
    desc = text if text else row['description']
    if not desc:
        print(f'DB {db_number} has no description')
        return 2
    print(f'listing {listing_id} | description {len(desc)} chars')

    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    try:
        if not await open_edit(page, row['name']):
            print('could not open the edit form')
            return 1
        if dry:
            print('dry run — form open, nothing typed')
            return 0
        if not await fill_description(page, desc):
            print('typing did not land — not saving')
            return 1
        before = await page.eval('location.href')
        await page.eval(UPDATE_JS)
        await asyncio.sleep(12)
        if (await page.eval('location.href')) == before:
            await page.eval(UPDATE_JS)
            await asyncio.sleep(12)

        if not await open_edit(page, row['name']):
            print('reopen failed — cannot prove the save')
            return 1
        census = json.loads(await page.eval(CENSUS) or '[]')
        persisted = max((c['len'] for c in census), default=0)
        ok = persisted >= len(desc) - 5
        print(json.dumps({'listing': listing_id, 'expected': len(desc),
                          'persisted': persisted, 'saved': ok}))
        return 0 if ok else 1
    finally:
        # an abandoned tab per run is how the browser ends up with 70 of them
        await page.close()


def main() -> int:
    ap = argparse.ArgumentParser(description='Set a Facebook listing description from the SSOT.')
    ap.add_argument('--db-number', required=True)
    ap.add_argument('--listing-id')
    ap.add_argument('--desc-file')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    text = Path(args.desc_file).read_text().strip() if args.desc_file else None
    return asyncio.run(run(args.db_number, args.listing_id, text, args.dry_run))


if __name__ == '__main__':
    raise SystemExit(main())
