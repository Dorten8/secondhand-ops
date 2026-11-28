#!/usr/bin/env python3
"""Find and fill the Facebook description editor, whatever element it really is.

Coordinate clicks land on nothing useful on this form, so the editor is located by the
'Description' label, focused with .focus(), typed into with Input.insertText, and then read
back. Falls back to the React value setter. Saves only when the text is actually present, and
proves it with a reload.
"""
import asyncio
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')
from cdp import Browser  # noqa: E402

BIN = pathlib.Path('/home/hermes/build/marketplace-messaging/bin')
LISTING = '1515317680702122'
DB = '0019'

FIND_KEBAB = r"""(() => {
  const els = [...document.querySelectorAll('[aria-label^="More options"]')];
  const el = els.find(e => /xiaomi|speaker/i.test(e.getAttribute('aria-label') || ''));
  if (!el) return JSON.stringify({none: els.map(e => (e.getAttribute('aria-label') || '').slice(0, 60))});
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
  const cands = [...document.querySelectorAll(
    'textarea,[contenteditable="true"],[role=textbox],[role=combobox]')];
  const out = cands.map((e, i) => {
    const r = e.getBoundingClientRect();
    const v = (e.value !== undefined && e.value !== null) ? e.value : (e.innerText || '');
    return {i, tag: e.tagName, ce: e.getAttribute('contenteditable'),
            role: e.getAttribute('role'),
            aria: (e.getAttribute('aria-label') || '').slice(0, 45),
            len: v.length, head: v.slice(0, 40),
            h: Math.round(r.height), y: Math.round(r.y),
            vis: r.width > 10 && r.height > 8};
  });
  const labels = [...document.querySelectorAll('*')]
    .filter(e => /^(Description|Beskrivelse)$/i.test((e.innerText||'').trim()))
    .map(e => { const r = e.getBoundingClientRect();
                return {t: (e.innerText||'').trim(), y: Math.round(r.y)}; });
  return JSON.stringify({cands: out, labels});
})()"""

UPDATE_JS = """(() => { const el=[...document.querySelectorAll('[role=button],div,span')]
    .filter(e=>/^(Update|Opdater)$/i.test((e.innerText||'').trim())).pop();
    if(el){ el.click(); return 'clicked'; } return 'none'; })()"""

READ_DESC = r"""(() => {
  const el = window.__fbDesc;
  if (!el) return -1;
  const v = (el.value !== undefined && el.value !== null) ? el.value : (el.innerText || '');
  return v.length;
})()"""


async def click(page, x, y):
    for k in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        await page._send('Input.dispatchMouseEvent',
                         {'type': k, 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
        await asyncio.sleep(0.12)


async def open_edit(page):
    here = await page.eval('location.href') or ''
    if '/marketplace/edit/' in here:
        return True
    await page.goto('https://www.facebook.com/marketplace/you/selling', wait=14)
    await asyncio.sleep(2)
    k = None
    for _ in range(10):
        k = await page.eval(FIND_KEBAB)
        if k:
            break
        await page.eval('window.scrollBy(0, 700)')
        await asyncio.sleep(2)
    if not k:
        return False
    k = json.loads(k)
    if k.get('none') is not None:
        print('  kebabs seen:', k['none'])
        return False
    await click(page, k['x'], k['y'])
    await asyncio.sleep(3)
    e = await page.eval(FIND_EDIT)
    if not e:
        return False
    e = json.loads(e)
    await click(page, e['x'], e['y'])
    await asyncio.sleep(11)
    return '/marketplace/edit/' in (await page.eval('location.href') or '')


def description() -> str:
    item = pathlib.Path('/tmp/speaker_desc_item.json')
    res = subprocess.run([sys.executable, str(BIN / 'item_payload.py'), '--db-number', DB,
                          '--category', 'speaker', '--out', str(item),
                          '--photos-dir', '/tmp/speaker_photos_check'],
                         capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit('payload failed: ' + (res.stderr or res.stdout)[-300:])
    return json.loads(item.read_text())['description']


async def main():
    desc = description()
    print('description chars:', len(desc))
    b = Browser('http://127.0.0.1:9222')
    p = b.new_page('about:blank')
    await p._open()
    if not await open_edit(p):
        print('could not open the edit form')
        return 1

    census = json.loads(await p.eval(CENSUS) or '{}')
    print('labels:', census.get('labels'))
    for c in census.get('cands', []):
        print(' cand', c)

    # the description editor: tallest visible non-input below the price
    cands = [c for c in census.get('cands', []) if c['vis'] and c['h'] >= 40
             and c['tag'] in ('TEXTAREA', 'DIV')]
    if not cands:
        print('no editor candidate')
        return 1
    cands.sort(key=lambda c: -c['h'])
    pick = cands[0]
    print('picking', pick)

    # bind it and focus programmatically — coordinate clicks do not reach it
    bind = await p.eval(f"""(() => {{
      const el = [...document.querySelectorAll('textarea')]
        .find(t => Math.abs(t.getBoundingClientRect().top - {pick['y']}) < 12);
      window.__fbDesc = el || null;
      if (!el) return 'none';
      el.scrollIntoView({{block: 'center'}});
      el.focus();
      return 'bound';
    }})()""")
    print('bind:', bind)
    await asyncio.sleep(1)
    await p._send('Input.insertText', {'text': desc})
    await asyncio.sleep(2)
    got = await p.eval(READ_DESC)
    print('after insertText:', got)

    if isinstance(got, int) and got < len(desc) - 5:
        print('falling back to React value setter')
        await p.eval(f"""(() => {{ const el = window.__fbDesc; if (!el) return 'none';
          const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLDivElement.prototype;
          const st = Object.getOwnPropertyDescriptor(proto, 'value');
          if (st && st.set) {{ st.set.call(el, {json.dumps(desc)}); }}
          el.dispatchEvent(new Event('input', {{bubbles: true}}));
          el.dispatchEvent(new Event('change', {{bubbles: true}}));
          return 'set'; }})()""")
        await asyncio.sleep(2)
        got = await p.eval(READ_DESC)
        print('after setter:', got)

    if isinstance(got, int) and got >= len(desc) - 5:
        before = await p.eval('location.href')
        print('update:', await p.eval(UPDATE_JS))
        await asyncio.sleep(12)
        if (await p.eval('location.href')) == before:
            await p.eval(UPDATE_JS)
            await asyncio.sleep(12)
        print('after update url:', await p.eval('location.href'))
    else:
        print('text never landed — not saving')
        return 1

    if not await open_edit(p):
        print('reopen failed — cannot prove the save')
        return 1
    c2 = json.loads(await p.eval(CENSUS) or '{}')
    best = max((c['len'] for c in c2.get('cands', [])), default=0)
    print('persisted chars after reload:', best)
    print('VERDICT:', 'saved' if best >= len(desc) - 5 else 'STILL EMPTY')
    await p.shot('/tmp/fb_desc_after.png')
    return 0 if best >= len(desc) - 5 else 1


sys.exit(asyncio.run(main()))
