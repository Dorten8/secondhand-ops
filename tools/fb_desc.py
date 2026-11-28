#!/usr/bin/env python3
"""Set the Facebook Marketplace description and prove it survived a reload.

Facebook drops description edits silently on a listing under review: the box accepts the
text, Update redirects to 'Your listings', and the form reloads empty while photos from the
same save persist. So the only meaningful result is the post-reload read — printed here as
one line, for a script-only cron job to deliver verbatim.

Exit 0 = description is stored. Exit 1 = still empty (re-run later; the review has to clear).
"""
import asyncio
import json
import pathlib
import sys
import urllib.request

sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')
from cdp import Browser  # noqa: E402

LISTING = '1515317680702122'
TITLE = 'Xiaomi Mi Smart Speaker (L09G) – Google Assistant – som ny'


def description() -> str:
    """Prefer the row in Notion; fall back to the payload written at publish time."""
    p = pathlib.Path('/tmp/spk.json')
    if p.is_file():
        return json.loads(p.read_text())['description']
    sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')
    from ssot_status import api, load_env
    env = load_env()
    key, ds = env['NOTION_API_KEY'], env['NOTION_DATABASE_DEFAULT']
    rows = api(f'/data_sources/{ds}/query', key, {'page_size': 100})
    for r in rows['results']:
        props = r['properties']
        num = ''.join(x['plain_text'] for x in props.get('DB_number', {}).get('rich_text', []))
        if num == '0019':
            return ''.join(x['plain_text'] for x in props['Description']['rich_text'])
    raise SystemExit('no description found')


LENS = r"""(() => JSON.stringify([...document.querySelectorAll('textarea')].map(t => (t.value||'').length)))()"""

SET = r"""(() => {
  const want = %s;
  const ta = [...document.querySelectorAll('textarea')][%d];
  if (!ta) return 'no textarea';
  const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
  ta.focus();
  set.call(ta, want);
  ta.dispatchEvent(new Event('input', {bubbles: true}));
  ta.dispatchEvent(new Event('change', {bubbles: true}));
  ta.blur();
  return (ta.value || '').length;
})()"""

BTN = r"""(() => {
  const el = [...document.querySelectorAll('div[role="button"],button,[role="button"]')]
    .filter(e => (e.innerText || '').trim() === 'Update').pop();
  if (!el) return null;
  el.scrollIntoView({block: 'center'});
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2),
    inView: r.top >= 0 && r.bottom <= innerHeight});
})()"""


def new_tab(url):
    req = urllib.request.Request('http://127.0.0.1:9222/json/new?' + url, method='PUT')
    return json.load(urllib.request.urlopen(req, timeout=15))['id']


def close_tab(tid):
    try:
        urllib.request.urlopen(f'http://127.0.0.1:9222/json/close/{tid}', timeout=10).read()
    except Exception:
        pass


async def main():
    desc = description()
    url = f'https://www.facebook.com/marketplace/edit/?listing_id={LISTING}'
    tid = new_tab(url)
    await asyncio.sleep(14)
    b = Browser('http://127.0.0.1:9222')
    p = b.new_page('about:blank')
    await p._open()
    try:
        await p.goto(url, wait=16)
        lens = json.loads(await p.eval(LENS))
        if max(lens or [0]) > 900:
            print(f'Facebook: description already present on "{TITLE}" ({max(lens)} chars). '
                  f'https://www.facebook.com/marketplace/item/{LISTING}/')
            return 0

        idx = 1 if len(lens) > 1 else 0
        got = await p.eval(SET % (json.dumps(desc), idx))
        await asyncio.sleep(1.5)
        lens = json.loads(await p.eval(LENS))
        if max(lens or [0]) < 900:
            print(f'Facebook: could not put the text in the description box (field read {got}). '
                  'Needs a human look.')
            return 1

        btn = await p.eval(BTN)
        if not btn:
            print('Facebook: no Update button on the edit form — needs a human look.')
            return 1
        c = json.loads(btn)
        for k in ('mouseMoved', 'mousePressed', 'mouseReleased'):
            await p._send('Input.dispatchMouseEvent',
                          {'type': k, 'x': c['x'], 'y': c['y'], 'button': 'left', 'clickCount': 1})
            await asyncio.sleep(0.15)
        await asyncio.sleep(12)

        await p.goto(url, wait=16)
        after = json.loads(await p.eval(LENS))
        if max(after or [0]) > 900:
            print(f'Facebook: description saved on "{TITLE}" — {max(after)} characters, '
                  f'verified by reloading the edit form. '
                  f'https://www.facebook.com/marketplace/item/{LISTING}/')
            return 0
        print(f'Facebook: still dropping the description on "{TITLE}" — the listing is likely '
              'still under review. Nothing else to try automatically; paste it in the app or '
              'ask me to retry later.')
        return 1
    finally:
        try:
            await p.close()
        except Exception:
            pass
        close_tab(tid)


sys.exit(asyncio.run(main()))
