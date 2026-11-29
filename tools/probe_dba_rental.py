#!/usr/bin/env python3
"""probe_dba_rental.py — walk DBA's category tree towards Bolig → Til leje → Værelse.

The housing flow has different required fields than goods, so this prints the option values at
each level instead of guessing ids. One tab, closed afterwards.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path('/home/hermes/build/marketplace-messaging')
sys.path.insert(0, str(ROOT / 'bin'))

from cdp import Browser  # noqa: E402

OPTS = r"""(() => {
  const all = [];
  (function w(r, d) { if (!r || d > 14) return;
    r.querySelectorAll('*').forEach(e => { all.push(e); if (e.shadowRoot) w(e.shadowRoot, d + 1); }); })(document, 0);
  const sels = all.filter(e => e.tagName === 'SELECT');
  return JSON.stringify(sels.map((s, i) => ({i, value: s.value, n: s.options.length,
    opts: [...s.options].map(o => o.value + '=' + o.text.trim())})));
})()"""

SET = r"""(() => {
  const all = [];
  (function w(r, d) { if (!r || d > 14) return;
    r.querySelectorAll('*').forEach(e => { all.push(e); if (e.shadowRoot) w(e.shadowRoot, d + 1); }); })(document, 0);
  const s = all.filter(e => e.tagName === 'SELECT')[%d];
  if (!s) return 'no select %d';
  const want = %s;
  const o = [...s.options].find(o => o.value === want)
         || [...s.options].find(o => o.text.trim().toLowerCase().includes(want.toLowerCase()));
  if (!o) return 'option not found: ' + want;
  s.value = o.value;
  s.dispatchEvent(new Event('input', {bubbles: true}));
  s.dispatchEvent(new Event('change', {bubbles: true}));
  return o.value + '=' + o.text.trim();
})()"""


async def run() -> int:
    b = Browser('http://127.0.0.1:9222')
    page = b.new_page('about:blank')
    await page._open()
    try:
        await page.goto('https://www.dba.dk/create-item/start', wait=14)
        print('url:', await page.eval('location.href'))
        sels = json.loads(await page.eval(OPTS) or '[]')
        for s in sels[:2]:
            print(f"select {s['i']} value={s['value']} options={s['n']}")
            for o in s['opts'][:20]:
                print('   ', o)

        # step through the housing branch
        print('main ->', await page.eval(SET % (0, 0, json.dumps('%s' % 'Bolig'))))
        await asyncio.sleep(3)
        sels = json.loads(await page.eval(OPTS) or '[]')
        if len(sels) > 1:
            print('sub options:')
            for o in sels[1]['opts'][:20]:
                print('   ', o)
        print('sub ->', await page.eval(SET % (1, 1, json.dumps('leje'))))
        await asyncio.sleep(3)
        sels = json.loads(await page.eval(OPTS) or '[]')
        if len(sels) > 2:
            print('kind options:')
            for o in sels[2]['opts'][:25]:
                print('   ', o)
        return 0
    finally:
        await page.close()


raise SystemExit(asyncio.run(run()))
