#!/usr/bin/env python3
"""fb_ids.py — harvest every listing's id by opening its menu once and reading the Edit link.

    python3 tools/fb_ids.py --out /tmp/fb_ids.json

The selling page carries no ids in the markup, but each row's menu contains an
/marketplace/edit/?listing_id=N anchor. Opening the menus once is far more reliable than walking
back to the list for every edit, and it makes later price work a plain URL visit.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')

from cdp import Browser  # noqa: E402

LABELS = r"""(() => [...document.querySelectorAll('[aria-label^="More options for "]')]
  .map(e => e.getAttribute('aria-label')).filter((v, i, a) => a.indexOf(v) === i))()"""

OPEN = r"""(() => {
  const label = %s;
  const el = [...document.querySelectorAll('[aria-label]')]
    .find(e => (e.getAttribute('aria-label') || '') === label);
  if (!el) return 'missing';
  el.scrollIntoView({block: 'center'});
  el.click();
  return 'opened';
})()"""

EDIT_HREF = r"""(() => {
  const a = [...document.querySelectorAll('a[href*="listing_id="]')].pop();
  return a ? a.getAttribute('href') : null;
})()"""


async def escape(page):
    for kind in ('keyDown', 'keyUp'):
        await page._send('Input.dispatchKeyEvent',
                         {'type': kind, 'key': 'Escape', 'code': 'Escape',
                          'windowsVirtualKeyCode': 27})
    await asyncio.sleep(0.4)


async def main(out: str) -> int:
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    found: dict[str, str] = {}
    try:
        await page.goto('https://www.facebook.com/marketplace/you/selling', wait=15)
        await asyncio.sleep(2)
        last = -1
        stuck = 0
        for _ in range(30):
            labels = await page.eval(LABELS)
            labels = json.loads(labels) if isinstance(labels, str) else (labels or [])
            if len(labels) == last:
                stuck += 1
                if stuck >= 3:        # genuinely at the end, not just a slow render
                    break
            else:
                stuck = 0
            last = len(labels)
            await page.eval('window.scrollBy(0, 1400)')
            await asyncio.sleep(2.4)

        labels = await page.eval(LABELS)
        labels = json.loads(labels) if isinstance(labels, str) else (labels or [])
        print(f'rows: {len(labels)}')
        for label in labels:
            if label in found:
                continue
            state = await page.eval(OPEN % json.dumps(label))
            await asyncio.sleep(1.6)
            href = None
            if state == 'opened':
                href = await page.eval(EDIT_HREF)
            await escape(page)
            await asyncio.sleep(0.5)
            title = label.replace('More options for ', '')
            if href:
                lid = str(href).split('listing_id=')[-1].split('&')[0]
                found[label] = lid
                print(f'  {lid}  {title[:58]}')
            else:
                print(f'  ?         {title[:58]}')
        Path(out).write_text(json.dumps(found, ensure_ascii=False, indent=2))
        print(f'ids found: {len(found)}/{len(labels)} -> {out}')
        return 0
    finally:
        await page.close()


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='/tmp/fb_ids.json')
    raise SystemExit(asyncio.run(main(ap.parse_args().out)))
