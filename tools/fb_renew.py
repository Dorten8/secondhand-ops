#!/usr/bin/env python3
"""fb_renew.py — renew every Facebook Marketplace listing that offers "Renew".

    python3 tools/fb_renew.py --dry-run
    python3 tools/fb_renew.py

Everything is driven through element.click() inside the page, not synthesized mouse events:
the selling list has a sticky header and a virtualized container, so measured coordinates land
on the wrong element as soon as anything scrolls. Each listing is handled by name — open its
menu, read the items, click "Renew", dismiss a confirmation if one appears — and the result is
re-checked by reopening the menu: if "Renew" is gone, it worked.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')

from cdp import Browser  # noqa: E402

JS_OPEN_BY_LABEL = r"""(() => {
  const label = %s;
  const el = [...document.querySelectorAll('[aria-label]')]
    .find(e => (e.getAttribute('aria-label') || '') === label);
  if (!el) return 'no-kebab';
  el.click();
  return 'clicked';
})()"""

JS_ITEMS = r"""(() => [...document.querySelectorAll('[role=menuitem]')]
  .map(e => (e.innerText || '').trim()).filter(t => t && t.length < 40))()"""

JS_CLICK_ITEM = r"""(() => {
  const want = %s;
  const el = [...document.querySelectorAll('[role=menuitem]')]
    .find(e => (e.innerText || '').trim() === want);
  if (!el) return 'no-item';
  el.click();
  return 'clicked';
})()"""

JS_RENEW_RECT = r"""(() => {
  const want = %s;
  const el = [...document.querySelectorAll('[role=menuitem]')]
    .find(e => (e.innerText || '').trim() === want);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
                         visible: r.width > 0 && r.height > 0});
})()"""


JS_DIALOG = r"""(() => {
  // match the dialog that actually talks about renewing — the chat popover is also role=dialog
  const dlgs = [...document.querySelectorAll('[role=dialog]')]
    .filter(d => /renew|forny/i.test(d.innerText || ''));
  const dlg = dlgs[dlgs.length - 1];
  if (!dlg) return null;
  const names = ['Renew', 'Confirm', 'OK', 'Forny', 'Done'];
  const btn = [...dlg.querySelectorAll('[role=button],div,span')]
    .filter(e => names.includes((e.innerText || '').trim())).pop();
  if (!btn) return JSON.stringify({dialog: true, buttons: [...dlg.querySelectorAll('[role=button]')]
      .map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 6)});
  const r = btn.getBoundingClientRect();
  btn.click();
  return JSON.stringify({clicked: (btn.innerText || '').trim(),
                         x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)});
})()"""

JS_TOAST = r"""(() => {
  const t = [...document.querySelectorAll('[role=alert], [role=status]')]
    .map(e => (e.innerText || '').trim()).filter(Boolean);
  return JSON.stringify(t.slice(-2));
})()"""


JS_DISMISS = r"""(() => {
  document.body.click();
  const x = document.querySelector('[aria-label="Close"], [aria-label="Luk"]');
  if (x) x.click();
  return 'dismissed';
})()"""


JS_LABELS = r"""(() => [...document.querySelectorAll('[aria-label^="More options for "]')]
  .map(e => e.getAttribute('aria-label'))
  .filter((v, i, a) => a.indexOf(v) === i))()"""


def as_list(v):
    if isinstance(v, list):
        return v
    if not v:
        return []
    try:
        return json.loads(v)
    except Exception:
        return []


async def menu_items(page) -> list[str]:
    return as_list(await page.eval(JS_ITEMS))


async def click(page, x, y):
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        await page._send('Input.dispatchMouseEvent',
                         {'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
        await asyncio.sleep(0.12)


async def escape(page):
    for kind in ('keyDown', 'keyUp'):
        await page._send('Input.dispatchKeyEvent',
                         {'type': kind, 'key': 'Escape', 'code': 'Escape',
                          'windowsVirtualKeyCode': 27})
    await asyncio.sleep(0.5)


async def load_all(page) -> list[str]:
    last = -1
    for _ in range(20):
        labels = as_list(await page.eval(JS_LABELS))
        if len(labels) == last:
            break
        last = len(labels)
        await page.eval('window.scrollBy(0, 1200)')
        await asyncio.sleep(2.2)
    await page.eval('window.scrollTo(0,0)')
    await asyncio.sleep(1)
    return as_list(await page.eval(JS_LABELS))


async def main(dry: bool) -> int:
    browser = Browser('http://127.0.0.1:9222')
    page = browser.new_page('about:blank')
    await page._open()
    renewed, skipped, failed = [], [], []
    try:
        await page.goto('https://www.facebook.com/marketplace/you/selling', wait=15)
        await asyncio.sleep(2)
        await escape(page)             # close the chat popover before touching the list
        await page.eval(JS_DISMISS)
        await asyncio.sleep(1)
        labels = await load_all(page)
        print(f'listings found: {len(labels)}')

        for label in labels:
            title = label.replace('More options for ', '')[:54]
            state = await page.eval(JS_OPEN_BY_LABEL % json.dumps(label))
            await asyncio.sleep(1.8)
            items = await menu_items(page)
            if state == 'no-kebab' or not items:
                print(f'  ?  {title:<54} menu would not open')
                failed.append(title)
                await escape(page)
                continue
            renew_item = next((i for i in items if i.lower().startswith(('renew', 'forny'))), None)
            if not renew_item:
                print(f'  –  {title:<54} no Renew option')
                skipped.append(title)
                await escape(page)
                continue
            print(f'  →  {title:<54} {renew_item}')
            if dry:
                skipped.append(title)
                await escape(page)
                continue

            # FB ignores element.click() on these menu items; a real mouse event is trusted
            rect = await page.eval(JS_RENEW_RECT % json.dumps(renew_item))
            if not rect:
                print('     could not locate the Renew entry')
                failed.append(title)
                await escape(page)
                continue
            rect = json.loads(rect)
            await click(page, rect['x'], rect['y'])
            await asyncio.sleep(4)

            dlg = await page.eval(JS_DIALOG)
            if dlg and dlg != 'null':
                print(f'     dialog: {dlg}')
                await asyncio.sleep(4)
            toast = as_list(await page.eval(JS_TOAST))
            if toast:
                print('     toast:', toast)
            await escape(page)
            await asyncio.sleep(1)

            # verify by reopening the menu: Renew gone == renewed
            await page.eval(JS_OPEN_BY_LABEL % json.dumps(label))
            await asyncio.sleep(1.8)
            after = await menu_items(page)
            await escape(page)
            if any(i.lower().startswith(('renew', 'forny')) for i in after):
                print('     Renew still offered — not renewed')
                failed.append(title)
            else:
                print('     renewed ✓')
                renewed.append(title)
            await asyncio.sleep(1.5)

        print(f'\nrenewed: {len(renewed)}  skipped: {len(skipped)}  failed: {len(failed)}')
        for t in renewed:
            print('  renewed:', t)
        return 0
    finally:
        await page.close()


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    raise SystemExit(asyncio.run(main(ap.parse_args().dry_run)))
