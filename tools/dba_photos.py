#!/usr/bin/env python3
"""Upload photos and save WITHOUT reloading in between.

Reloading after upload discards the client-side photo state, so the subsequent save
commits an ad with zero images — that is the last bug in this chain. Photos are fed from
a world-readable /tmp copy because Brave (user dorten) cannot read /home/hermes files and
silently uploads zero bytes.
"""
import json
import os
import pathlib
import shutil
import sys
import time
import urllib.request

sys.path.insert(0, '/home/hermes/hermes/home/scripts')
import cdp as scripts_cdp  # noqa: E402

AD = '27190145'
SRC = sorted(pathlib.Path('/tmp/spk-photos').glob('*.jpg'))
STAGE = pathlib.Path('/tmp/spk-photos-pub')

SLOTS = r"""(() => { const all=[]; (function w(r,d){ if(!r||d>14) return;
  r.querySelectorAll('*').forEach(e=>{all.push(e); if(e.shadowRoot) w(e.shadowRoot,d+1);}); })(document,0);
  return all.filter(e => (e.innerText||'').trim()==='Slet').length; })()"""

SCROLL_TO = r"""(() => { const all=[]; (function w(r,d){ if(!r||d>14) return;
  r.querySelectorAll('*').forEach(e=>{all.push(e); if(e.shadowRoot) w(e.shadowRoot,d+1);}); })(document,0);
  const el = all.filter(e => (e.innerText||'').trim() === %s && /^(W-BUTTON|BUTTON)$/.test(e.tagName))[0];
  if (!el) return 'nf'; el.scrollIntoView({block:'center'});
  let a = el.parentElement;
  while (a) { if (a.scrollHeight > a.clientHeight + 20) { const er = el.getBoundingClientRect(),
      ar = a.getBoundingClientRect(); a.scrollTop += (er.top-ar.top) - ar.height/2 + er.height/2; break; }
    a = a.parentElement; }
  return 'ok'; })()"""

MEASURE = r"""(() => { const all=[]; (function w(r,d){ if(!r||d>14) return;
  r.querySelectorAll('*').forEach(e=>{all.push(e); if(e.shadowRoot) w(e.shadowRoot,d+1);}); })(document,0);
  const hits = all.filter(e => (e.innerText||'').trim() === %s && /^(W-BUTTON|BUTTON)$/.test(e.tagName));
  const el = hits[hits.length-1]; if (!el) return null;
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.left+r.width/2), y: Math.round(r.top+r.height/2),
    inView: r.top >= 0 && r.bottom <= innerHeight}); })()"""


def new_tab(url):
    req = urllib.request.Request('http://127.0.0.1:9222/json/new?' + url, method='PUT')
    return json.load(urllib.request.urlopen(req, timeout=15))['id']


def close_tab(tid):
    try:
        urllib.request.urlopen(f'http://127.0.0.1:9222/json/close/{tid}', timeout=10).read()
    except Exception:
        pass


def click(s, pos):
    for k in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        s._call('Input.dispatchMouseEvent',
                {'type': k, 'x': pos['x'], 'y': pos['y'], 'button': 'left', 'clickCount': 1},
                session_id=s.session_id)
        time.sleep(0.15)


def press(s, label):
    for _ in range(4):
        s.eval(SCROLL_TO % json.dumps(label)); time.sleep(1.2)
        m = s.eval(MEASURE % json.dumps(label))
        if not m:
            return False
        pos = json.loads(m)
        if not pos['inView']:
            continue
        before = s.eval('location.href')
        print(f'  click {label} at {pos["x"]},{pos["y"]}')
        click(s, pos); time.sleep(9)
        after = s.eval('location.href')
        print('   ->', after)
        if after != before:
            return True
    return False


def main():
    STAGE.mkdir(parents=True, exist_ok=True)
    os.chmod(STAGE, 0o755)
    files = []
    for i, src in enumerate(SRC[:3], 1):
        dst = STAGE / f'{i:02d}.jpg'
        shutil.copy2(src, dst)
        os.chmod(dst, 0o644)
        files.append(str(dst))
    print('files:', [(pathlib.Path(f).name, os.path.getsize(f)) for f in files])

    tid = new_tab(f'https://www.dba.dk/recommerce/create/{AD}')
    time.sleep(11)
    s = scripts_cdp.Session(f'recommerce/create/{AD}')
    s._call('Network.enable', session_id=s.session_id)
    s._call('DOM.enable', session_id=s.session_id)
    try:
        print('slots before:', s.eval(SLOTS))
        doc = s._call('DOM.getDocument', {'depth': 0}, session_id=s.session_id)
        q = s._call('DOM.querySelector', {'nodeId': doc['root']['nodeId'],
                                          'selector': 'input[type=file]'}, session_id=s.session_id)
        s._call('DOM.setFileInputFiles', {'files': files, 'nodeId': q['nodeId']},
                session_id=s.session_id)

        sizes = []
        for i in range(12):
            time.sleep(3)
            s.pump(1.0)
            for ev in s.take_events('Network.requestWillBeSent'):
                u = (ev['params'].get('request') or {}).get('url', '')
                if '/api/image/' in u:
                    sizes.append(u.split('size=')[-1])
            n = s.eval(SLOTS)
            print(f'  t+{(i+1)*3}s slots={n} last sizes={sizes[-3:]}')
            if isinstance(n, int) and n >= 3:
                break

        # NO reload: save while the client still holds the uploaded images
        press(s, 'Gem')
        if '/delivery/' in (s.eval('location.href') or ''):
            press(s, 'Fortsæt') or press(s, 'Gem')
        print('final:', s.eval('location.href'))
        return 0
    finally:
        close_tab(tid)


sys.exit(main())
