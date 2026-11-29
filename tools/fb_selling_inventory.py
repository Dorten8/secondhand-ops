#!/usr/bin/env python3
"""fb_selling_inventory.py — list your Facebook Marketplace listings and what each kebab offers.

    python3 tools/fb_selling_inventory.py [--json /tmp/fb_selling.json]

Opens the selling page, scrolls until the list stops growing, then opens each row's
'More options' menu to read the available actions (Edit listing / Renew / Mark as sold / ...).
The menu is dismissed with Escape after reading. One tab, always closed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path('/home/hermes/build/marketplace-messaging/bin')))

from cdp import Browser  # noqa: E402

def as_list(value):
    """page.eval returns already-parsed values for arrays; tolerate both shapes."""
    if value is None or value == '':
        return []
    if isinstance(value, (list, dict)):
        return value if isinstance(value, list) else []
    return json.loads(value)


KEBABS = r"""(() => [...document.querySelectorAll('[aria-label^="More options"]')]
  .map((e, i) => {
    const r = e.getBoundingClientRect();
    return {i, label: e.getAttribute('aria-label') || '',
            x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
  }))()"""

MENU_ITEMS = r"""(() => [...document.querySelectorAll('[role=menuitem]')]
  .map(e => (e.innerText || '').trim()).filter(t => t && t.length < 40))()"""


async def click(page, x, y):
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        await page._send('Input.dispatchMouseEvent',
                         {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
        await asyncio.sleep(0.12)


async def main(out_path: str | None) -> int:
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    try:
        await page.goto('https://www.facebook.com/marketplace/you/selling', wait=15)
        await asyncio.sleep(2)
        # scroll until the kebab count stabilises, otherwise the list stays half-loaded
        last = 0
        for _ in range(12):
            kebabs = as_list(await page.eval(KEBABS))
            if len(kebabs) and len(kebabs) == last:
                break
            last = len(kebabs)
            await page.eval('window.scrollBy(0, 800)')
            await asyncio.sleep(2)

        kebabs = as_list(await page.eval(KEBABS))
        print(f'listings found: {len(kebabs)}')
        inventory = []
        for k in kebabs:
            await page.eval('window.scrollTo(0, 0)')
            await asyncio.sleep(0.3)
            pos = [x for x in as_list(await page.eval(KEBABS)) if x['i'] == k['i']]
            if not pos:
                continue
            p = pos[0]
            await page.eval(f"window.scrollBy(0, {max(0, p['y'] - 400)})")
            await asyncio.sleep(0.5)
            pos = [x for x in as_list(await page.eval(KEBABS)) if x['i'] == k['i']]
            if not pos:
                continue
            p = pos[0]
            await click(page, p['x'], p['y'])
            await asyncio.sleep(1.6)
            items = as_list(await page.eval(MENU_ITEMS))
            # dismiss the menu before touching the next row
            for kind in ('keyDown', 'keyUp'):
                await page._send('Input.dispatchKeyEvent',
                                 {'type': kind, 'key': 'Escape', 'code': 'Escape',
                                  'windowsVirtualKeyCode': 27})
            await asyncio.sleep(0.8)
            inventory.append({'label': k['label'], 'actions': items})
            print(f"  {k['label'][:60]:<60} -> {items}")

        if out_path:
            Path(out_path).write_text(json.dumps(inventory, ensure_ascii=False, indent=2))
            print('wrote', out_path)
        renew = [i for i in inventory if any('renew' in a.lower() for a in i['actions'])]
        print(f'renewable: {len(renew)}')
        for r in renew:
            print('  •', r['label'][:70])
        return 0
    finally:
        await page.close()


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--json')
    raise SystemExit(asyncio.run(main(ap.parse_args().json)))
