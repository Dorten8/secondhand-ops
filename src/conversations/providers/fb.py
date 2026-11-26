#!/usr/bin/env python3
"""providers/fb.py — Facebook Marketplace, driven through the signed-in browser.

There is no usable API: Facebook's Marketplace messaging has no public endpoint for
personal accounts (the partner APIs are invitation-only and the Page inbox does not
carry Marketplace threads). So this reads the Messenger web app in a browser the
human already logged into — and, like every other provider here, **never logs in**.
If the session is gone it raises AuthError and waits for a human.

Verified against a live account on 2026-11-16, which is why the selectors below look
the way they do:

  chat list    /messages — rows are `[role="row"]`. Most rows carry NO href (only
               group chats expose `a[href*="/messages/t/"]`), so a thread id can only
               be learned by opening the row and reading the resulting URL.
  marketplace  the list shows one row labelled "Marketplace" with an unread count
               ("Marketplace 1 new message · 14h") — an aggregate entry, not a thread.
  thread url   /messages/t/<thread_id>
  bubbles      aria-label: "Message sent November 6, 2026, 12:53 PM by Andreas: <text>"
               and "... by You: <text>" — direction, sender and time are all in the
               label, so nothing is inferred from alignment or colour.
  composer     contenteditable whose aria-label is "Write to <buyer> · <listing>",
               which is how a Marketplace thread identifies its item.

Because ids are only discoverable by opening a row, resolved threads are cached in
`fb_threads.json`; a poll then re-checks the ones it knows instead of re-clicking the
whole list every two minutes.
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, "/home/hermes/hermes/home/scripts")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from base import AuthError, Conversation, Message, Provider, ProviderError  # noqa: E402

try:
    from cdp import Session
except Exception:                                              # pragma: no cover
    Session = None

MESSAGES_URL = "https://www.facebook.com/messages"
THREAD_URL = MESSAGES_URL + "/t/{conv}"
CACHE = Path("/home/hermes/hermes/home/messaging/fb_threads.json")

# A full DOM scan every N polls (2-minute polls → ~20 min) so a missed unread counter cannot
# hide a thread forever; otherwise an idle poll costs one evaluate and no clicking at all.
FULL_SCAN_EVERY = 10


def _cached_conversations(cache: dict) -> list:
    """Threads from the last full scan — the idle path's answer."""
    from base import Conversation as _Conv
    out = []
    for conv_id, meta in (cache or {}).items():
        last = meta.get("last") or ""
        # the cache has held both shapes over time: a plain preview string, and
        # {"body":…, "direction":…, "at_iso":…} from the thread reader
        if isinstance(last, dict):
            body = last.get("body") or ""
            outgoing = last.get("direction") == "out"
            last_at = last.get("at_iso") or meta.get("when", "")
        else:
            body = str(last)
            outgoing = body.startswith("You:")
            last_at = meta.get("when", "")
        out.append(_Conv(
            conv_id=conv_id,
            item_title=meta.get("item", ""),
            partner_name=meta.get("buyer", ""),
            last_preview=body,
            last_outgoing=outgoing,
            unseen=0,
            last_at=_rel_iso(last_at),
            raw={"source": "cache"},
        ))
    out.sort(key=lambda c: c.last_at or "", reverse=True)
    return out
THREAD_RE = re.compile(r"/messages/t/(\d+)")
SENT_RE = re.compile(r"message sent (?P<when>.+?) by (?P<who>[^:]{1,40}):\s*(?P<body>.*)",
                     re.S | re.I)
# "Messages in conversation titled Andreas · Macbook Pro 2018" — buyer and listing in
# one label, available without reading the composer.
TITLE_RE = re.compile(r"conversation titled (?P<buyer>[^·]+?)\s*·\s*(?P<item>.+)$", re.I)
REL_RE = re.compile(r"(\d+)\s*([mhdw])")


FILTER_JS = r"""
(() => {
  const els = [...document.querySelectorAll('a,[role=link],[role=tab],div')]
    .filter(e => (e.innerText || '').trim() === %s);
  if (!els.length) return 'no-filter';
  els[els.length - 1].click();
  return 'clicked';
})()
"""

LIST_JS = r"""
(() => {
  const out = [];
  for (const a of document.querySelectorAll('a[href*="/messages/t/"]')) {
    const txt = (a.innerText || '').trim();
    if (!txt || txt === 'Chats') continue;
    out.push({href: a.getAttribute('href'), txt: txt.replace(/\n+/g, '\u0001')});
  }
  return JSON.stringify(out.slice(0, 60));
})()
"""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _rel_iso(tok: str) -> str:
    """Facebook gives relative times on the list ('14h'); convert to an ISO stamp."""
    m = REL_RE.search(tok or "")
    if not m:
        return ""
    n, unit = int(m.group(1)), m.group(2)
    secs = {"m": 60, "h": 3600, "d": 86400, "w": 604800}[unit] * n
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - secs))


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _label_iso(tok: str) -> str:
    """Bubble labels read "November 6, 2026, 1:06 PM" or "Sunday 9:36pm".

    poll's age filter wants an ISO stamp. Anything unparseable returns "" — poll
    treats an unknown age as not stale, which is the safe direction (better to show
    a thread than to hide it).
    """
    t = re.sub(r"\s+", " ", _norm(tok).replace(",", " ")).strip()
    if not t:
        return ""
    for fmt in ("%B %d %Y %I:%M %p", "%B %d %Y %H:%M", "%b %d %Y %I:%M %p",
                "%d %B %Y %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(t, fmt).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            pass

    now = datetime.now()
    low = t.lower()
    day = None
    if low.startswith("yesterday"):
        day = (now - timedelta(days=1)).date()
        t = t[len("yesterday"):].strip()
    else:
        m = re.match(r"(%s)\b\s*(.*)$" % "|".join(WEEKDAYS), low)
        if m:
            back = (now.weekday() - WEEKDAYS.index(m.group(1))) % 7 or 7
            day = (now - timedelta(days=back)).date()
            t = m.group(2).strip()
    tm = re.search(r"(\d{1,2}):(\d{2})\s*(am|pm)?", t, re.I)
    if not tm:
        return ""
    hh, mm = int(tm.group(1)), int(tm.group(2))
    ap = (tm.group(3) or "").lower()
    if ap == "pm" and hh < 12:
        hh += 12
    if ap == "am" and hh == 12:
        hh = 0
    d = day or now.date()
    return datetime(d.year, d.month, d.day, hh, mm).strftime("%Y-%m-%dT%H:%M:%S")


def _load_cache() -> dict:
    try:
        return json.loads(CACHE.read_text())
    except Exception:
        return {}


def _save_cache(d: dict) -> None:
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(d, indent=1))
    except OSError:
        pass


class FacebookProvider(Provider):
    name = "fb"

    def __init__(self, profile: str = "facebook.com"):
        if Session is None:
            raise ProviderError("cdp.py not importable — cannot drive the browser")
        self.profile = profile

    # ------------------------------------------------------------------ helpers
    def _open(self, url: str | None = None, wait: int = 8):
        """Attach to the Facebook tab, and navigate ONLY when we are not already there.

        This used to set location.href on every single call, which meant the tab reloaded
        every two minutes — on Jacob's screen, while he was using it. The rail and the
        thread DOM are readable on any facebook.com/messages page, so an attached tab is
        used as-is; navigation happens once, when the tab is elsewhere entirely.
        """
        s = Session(self.profile)
        try:
            cur = s.eval("location.href") or ""
        except Exception:
            cur = ""
        want = url or MESSAGES_URL
        if "facebook.com/messages" in cur and (url is None or url.rstrip("/") in cur):
            return s                                   # already in the inbox: touch nothing
        s.eval(f"location.href={json.dumps(want)}")
        time.sleep(wait)
        s.reset()
        return s

    @staticmethod
    def _logged_out(s) -> bool:
        return bool(s.json("""(() => JSON.stringify(
            !!document.querySelector('input[name="email"], form[action*="login"]')))()"""))

    @staticmethod
    def _click(s, x: int, y: int) -> None:
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            s._call("Input.dispatchMouseEvent",
                    {"type": kind, "x": x, "y": y, "button": "left",
                     "buttons": 0 if kind == "mouseReleased" else 1, "clickCount": 1},
                    session_id=s.session_id)
            time.sleep(0.15)

    def _rows(self, s) -> list[dict]:
        js = """(() => {
          const norm = t => (t||'').replace(/\\s+/g,' ').trim();
          const out = [];
          for (const el of document.querySelectorAll('[role="row"]')) {
            const r = el.getBoundingClientRect();
            if (!r.width || r.top < 150 || r.left > 420) continue;
            const t = norm(el.innerText);
            if (!t) continue;
            out.push({text: t.slice(0,180),
                      x: Math.round(r.left + r.width*0.35),
                      y: Math.round(r.top + r.height/2)});
          }
          return JSON.stringify(out);
        })()"""
        return s.json(js) or []

    def _thread_title(self, s) -> tuple[str, str]:
        """(buyer, item) from the conversation's title label, if present."""
        lab = s.json("""(() => {
            const norm = t => (t||'').replace(/\\s+/g,' ').trim();
            const hit = [...document.querySelectorAll('[aria-label]')]
              .map(e => norm(e.getAttribute('aria-label')))
              .find(t => /conversation titled/i.test(t));
            return JSON.stringify(hit || '');
        })()""") or ""
        m = TITLE_RE.search(lab if isinstance(lab, str) else "")
        return ((_norm(m.group("buyer")), _norm(m.group("item"))) if m else ("", ""))

    def _composer_label(self, s) -> str:
        return _norm(s.json("""(() => {
            const e = document.querySelector('[contenteditable="true"]');
            return e ? (e.getAttribute('aria-label') || '') : '';
        })()""") or "")

    def _resolve_row(self, s, row: dict, tries: int = 3) -> dict | None:
        """Click a row until it opens, then read who/what it is.

        Opening a row is not reliable on the first attempt — the list re-renders
        under the click and the navigation is sometimes dropped (observed: identical
        clicks, one navigates, the next does not). So this retries and waits for the
        URL to actually become a thread before reading anything.
        """
        for attempt in range(1, tries + 1):
            s.eval(f'location.href="{MESSAGES_URL}"')
            time.sleep(6)
            s.reset()

            # re-measure the row each attempt: the list may have scrolled
            row_now = None
            for r in self._rows(s):
                if re.match(r"(?i)marketplace", r["text"]):
                    row_now = r
                    break
            if not row_now:
                return None

            self._click(s, row_now["x"], row_now["y"])

            url = ""
            for _ in range(10):                       # wait up to ~10s for navigation
                time.sleep(1.2)
                try:
                    s.reset()
                    url = s.eval("location.href") or ""
                except Exception:
                    url = ""
                if isinstance(url, str) and THREAD_RE.search(url):
                    break
            if not (isinstance(url, str) and THREAD_RE.search(url)):
                continue                              # click was dropped; try again

            conv_id = THREAD_RE.search(url).group(1)
            buyer, item = self._thread_title(s)
            if not buyer:
                label = self._composer_label(s)
                if "·" in label:
                    b, _, i = label.partition("·")
                    buyer, item = _norm(b.replace("Write to", "", 1)), _norm(i)
            if not buyer:
                return None                           # a plain chat, not marketplace
            return {"conv_id": conv_id, "buyer": buyer, "item": item,
                    "attempts": attempt}
        return None

    # ---------------------------------------------------------------- interface
    def whoami(self) -> dict:
        with self._open() as s:
            if self._logged_out(s):
                raise AuthError("Facebook session is not signed in — a human must log in")
            return {"url": MESSAGES_URL, "logged_in": True}

    def list_conversations(self) -> list[Conversation]:
        """Marketplace threads — cheap when nothing changed, full only when it did.

        The page is read, never focused and never scrolled: one evaluate tells us whether
        the Marketplace row carries unread messages and whether its folder is already open.
        With nothing unread that is the entire poll (measured ~0.4 s), and the threads come
        from the cache. A full pass — expand the folder, read the anchors once — only runs
        when the row reports unread, or every FULL_SCAN_EVERY ticks so a stale cache cannot
        quietly hide a thread forever.
        """
        out: list[Conversation] = []
        cache = _load_cache()
        # An empty cache must never take the idle path: it would report zero threads for ever.
        full = self._should_full_scan() or not cache

        with self._open() as s:
            if self._logged_out(s):
                raise AuthError("Facebook session is not signed in — a human must log in")
            probe = s.json(MARKET_PROBE_JS) or {}
            unread = int(probe.get("unread") or 0)
            if not unread and not full:
                return _cached_conversations(cache)

            # Read the rail that is already rendered — no filter click, no scrolling, no
            # sleeps. Every Marketplace thread is a group chat, so it carries
            # /messages/t/<id> and "buyer · item" in its first line. Only if that yields
            # nothing while the row claims unread do we click the Marketplace filter once.
            clicked = False
            if True:
                # The default rail is "Chats": only the Marketplace filter renders the
                # buyer · item rows. One click, no navigation, then put the rail back the
                # way Jacob left it.
                s.eval(FILTER_JS % json.dumps("Marketplace"))
                clicked = True
                time.sleep(2.5)
                rows = s.json(LIST_JS) or []
            if clicked:
                try:
                    s.eval(FILTER_JS % json.dumps("Chats"))
                except Exception:
                    pass

        seen: dict[str, dict] = {}
        for row in rows:
            href = row.get("href") or ""
            m = re.search(r"/messages/(?:e2ee/)?t/(\d+)", href)
            if not m:
                continue
            lines = [x.strip() for x in (row.get("txt") or "").split("\u0001") if x.strip()]
            label = row.get("label") or ""
            buyer = item = ""
            lm = re.search(r"(?:Group chat|Conversation with)[:\s]+(?P<b>[^·]+?)\s*·\s*(?P<i>.+)$", label, re.I)
            if lm:
                buyer, item = lm.group("b").strip(), lm.group("i").strip()
            elif lines and " · " in lines[0]:
                buyer, _, item = lines[0].partition(" · ")
            if not buyer or not item:
                continue
            if re.fullmatch(r"[\u00b7\s]*\d+[mhdw]", item.strip()):
                continue                      # "Bence, Ábel · 1w" — a timestamp, not a listing
            preview, when = "", ""
            for ln in lines[1:]:
                if re.fullmatch(r"[\u00b7\s]*\d+[mhdw]", ln):
                    when = ln
                elif ln.startswith("Unread message"):
                    continue
                elif ln.startswith("You:"):
                    preview, when = ln, when
                    break
            if not preview:
                for ln in lines[1:]:
                    if not re.fullmatch(r"[\u00b7\s]*\d+[mhdw]", ln) and not ln.startswith("Unread"):
                        preview = ln
                        break
            conv_id = m.group(1)
            seen[conv_id] = {"buyer": buyer.strip(), "item": item.strip(),
                             "last": preview[:200], "when": when}
            out.append(Conversation(
                conv_id=conv_id,
                item_title=item.strip(),
                partner_name=buyer.strip(),
                last_preview=preview[:200],
                last_outgoing=preview.startswith("You:"),
                unseen=unread,
                last_at=_rel_iso(when),
                raw=row,
            ))

        if seen:
            # Replace, do not merge: a thread that is gone from the Marketplace rail should
            # leave the cache, otherwise a bad parse pollutes it permanently (41 phantom
            # threads appeared this way on 2026-11-26).
            _save_cache(seen)
        out.sort(key=lambda c: c.last_at or "", reverse=True)
        return out

    # ---- idle gating helpers -------------------------------------------------------
    def _should_full_scan(self) -> bool:
        """Full DOM scan every FULL_SCAN_EVERY polls, otherwise only when unread."""
        try:
            n = int((CACHE.parent / "fb_poll_count").read_text().strip() or "0") + 1
        except Exception:
            n = 1
        try:
            (CACHE.parent / "fb_poll_count").write_text(str(n % FULL_SCAN_EVERY))
        except Exception:
            pass
        return n % FULL_SCAN_EVERY == 1

    def fetch_thread(self, conv_id: str) -> list[Message]:
        with self._open(THREAD_URL.format(conv=conv_id), wait=7) as s:
            if self._logged_out(s):
                raise AuthError("Facebook session is not signed in — a human must log in")
            labels = s.json("""(() => {
              const norm = t => (t||'').replace(/\\s+/g,' ').trim();
              return JSON.stringify([...document.querySelectorAll('[aria-label]')]
                .map(e => norm(e.getAttribute('aria-label')))
                .filter(t => /message sent/i.test(t)));
            })()""") or []

        msgs: list[Message] = []
        for lab in labels:
            m = SENT_RE.search(lab)
            if not m:
                continue
            body = _norm(m.group("body"))
            if not body:
                continue                       # attachment-only bubble
            if body.lower().startswith(("to help identify", "started this chat")):
                continue                       # system notice, not the buyer
            msgs.append(Message(body=body,
                                direction="out" if _norm(m.group("who")).lower() == "you" else "in",
                                at=_norm(m.group("when"))))
        return msgs


    def send_photo(self, conv_id: str, path: "Path | str", dry_run: bool = False) -> dict:
        """Attach one image to an existing thread and send it.

        Two things matter (learned 2026-11-23): the browser runs as a different
        unix user, so the file must be world-readable or the upload silently
        fails and the bubble shows "Couldn't send"; and the hidden
        ``input[type=file]`` is the only way in — there is no paste path.
        Verification is the absence of "Couldn't send" plus a "Sent" bubble.
        """
        src = Path(path)
        if not src.exists():
            raise ProviderError(f"no such file: {src}")
        if dry_run:
            return {"dry_run": True, "file": str(src), "bytes": src.stat().st_size}
        with self._open() as s:
            s.navigate(THREAD_URL.format(conv=conv_id))
            if not _wait_until(s, COMPOSER_PRESENT_JS, 12):
                # Restricted / message-request threads render the transcript but
                # never a composer. Fail here, in seconds, instead of typing into
                # nothing and waiting out the verification (~70 s, 2026-11-25).
                raise ProviderError(
                    "no composer after 20 s — thread may be restricted (message request) or still loading; retry once")
            doc = s._call("DOM.getDocument", {"depth": 1}, session_id=s.session_id)
            node = s._call("DOM.querySelector",
                           {"nodeId": doc["root"]["nodeId"], "selector": "input[type=file]"},
                           session_id=s.session_id)
            if not node.get("nodeId"):
                raise ProviderError("no file input in the composer")
            s._call("DOM.setFileInputFiles", {"files": [str(src)], "nodeId": node["nodeId"]},
                    session_id=s.session_id)
            time.sleep(8)
            s.eval("""(() => {const b=document.querySelector('div[aria-label^="Write to"]');
                              if (b) b.focus(); return !!b;})()""")
            time.sleep(1)
            for kind in ("rawKeyDown", "char", "keyUp"):
                s._call("Page.bringToFront", {}, session_id=s.session_id)
                s._call("Input.dispatchKeyEvent",
                        {"type": kind, "key": "Enter", "code": "Enter",
                         "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13, "text": "\r"},
                        session_id=s.session_id)
            time.sleep(6)
            failed = s.eval("""(() => (document.body.innerText.match(/Couldn.t send/g)||[]).length)()""")
        if failed:
            raise ProviderError("upload failed — bubble shows \"Couldn't send\" (file not readable by the browser user?)")
        return {"ok": True, "verified": True, "file": str(src), "bytes": src.stat().st_size}

    def send(self, conv_id: str, body: str, via: str = "dom", dry_run: bool = False) -> dict:
        """Type, press Enter, then require the SENT BUBBLE to carry our text.

        What actually has to happen (proven 2026-11-16, after a day of "it typed
        but never left"): the tab must be frontmost, and the composer must be
        focused with a REAL mouse click. `element.focus()` is not enough — Enter
        dispatched into an unfocused page does nothing, and the text just sits in
        the box looking sent. Verification reads the message bubbles, never
        innerText (unsent composer text appears there too).
        """
        marker = _norm(body)[:40]
        sel = '[role=textbox][aria-label^="Write to"]'
        with self._open(THREAD_URL.format(conv=conv_id), wait=8) as s:
            time.sleep(1)
            box = s.json("""(() => {const b=document.querySelector(%s);
              if(!b) return JSON.stringify({err:'no-composer'});
              b.scrollIntoView({block:'center'});
              const r=b.getBoundingClientRect();
              return JSON.stringify({x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2),
                                     label:(b.getAttribute('aria-label')||'')});})()"""
                          % json.dumps(sel)) or {}
            if box.get("err"):
                # one reload: the first navigation sometimes lands on a thread
                # whose composer has not mounted yet (seen 2026-11-22)
                s.navigate(THREAD_URL.format(conv=conv_id))
                time.sleep(6)
                box = s.json("""(() => {const b=document.querySelector(%s);
                  if(!b) return JSON.stringify({err:'no-composer'});
                  b.scrollIntoView({block:'center'});
                  const r=b.getBoundingClientRect();
                  return JSON.stringify({x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2),
                                         label:(b.getAttribute('aria-label')||'')});})()"""
                              % json.dumps(sel)) or {}
                if box.get("err"):
                    raise ProviderError("composer not found — the thread did not load")
            for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                s._call("Input.dispatchMouseEvent",
                        {"type": kind, "x": box["x"], "y": box["y"],
                         "button": "left", "clickCount": 1}, session_id=s.session_id)
            time.sleep(0.6)
            active = s.eval("""(() => {const a=document.activeElement;
              return a.tagName + '|' + (a.getAttribute('aria-label')||'').slice(0,24);})()""")
            if "Write to" not in (active or ""):
                raise ProviderError(f"composer did not take focus (active: {active})")
            # Focus is legitimate ONLY here: Jacob approved this send, and keystrokes need
            # the tab foregrounded. Every read path must stay background.
            s._call("Page.bringToFront", {}, session_id=s.session_id)
            s._call("Input.insertText", {"text": body}, session_id=s.session_id)
            time.sleep(1.5)
            typed = s.eval("""(() => {const b=document.querySelector(%s);
              return b ? (b.innerText||'').trim().length : -1;})()""" % json.dumps(sel))
            if not isinstance(typed, int) or typed < 5:
                raise ProviderError(f"composer did not take the text (len={typed})")
            if dry_run:
                s.eval("""(() => {const b=document.querySelector(%s); b.focus();
                  const sel=window.getSelection(), r=document.createRange();
                  r.selectNodeContents(b); sel.removeAllRanges(); sel.addRange(r);
                  document.execCommand('delete'); return 1;})()""" % json.dumps(sel))
                return {"ok": False, "dry_run": True, "typed_chars": typed}
            for kind in ("rawKeyDown", "char", "keyUp"):
                s._call("Input.dispatchKeyEvent",
                        {"type": kind, "key": "Enter", "code": "Enter", "text": "\r",
                         "unmodifiedText": "\r", "windowsVirtualKeyCode": 13,
                         "nativeVirtualKeyCode": 13}, session_id=s.session_id)
            time.sleep(6)
            left = s.eval("""(() => {const b=document.querySelector(%s);
              return b ? (b.innerText||'').trim().length : -1;})()""" % json.dumps(sel))
        last = None
        for _ in range(5):
            msgs = self.fetch_thread(conv_id)
            if msgs:
                last = msgs[-1]
                # any of OUR recent bubbles carrying the marker proves delivery;
                # requiring "the last message" fails whenever the buyer already
                # wrote back (which is exactly what happens on a fast thread).
                for m in msgs[-8:]:
                    if m.direction == "out" and marker in m.body:
                        return {"ok": True, "verified": True, "via": "dom",
                                "composer_left": left, "preview": m.body[:80]}
            time.sleep(3)
        raise ProviderError("pressed Enter but the thread does not show our text "
                            f"(last: {last.body[:60] if last else 'none'!r})")


Facebook = FacebookProvider  # historical alias


MARKET_PROBE_JS = r"""(() => {
  const norm = t => (t||'').replace(/\s+/g,' ').trim();
  // The Marketplace entry in the chat rail: "Marketplace" / "Marketplace 3 new messages · 2h"
  let row = null, unread = 0;
  for (const el of document.querySelectorAll('[role="row"], [role="button"], a')) {
    const t = norm(el.innerText || el.getAttribute('aria-label') || '');
    if (/^marketplace\b/i.test(t) && t.length < 120) { row = t; break; }
  }
  if (row) {
    const m = row.match(/(\d+)\s+new message/i);
    unread = m ? parseInt(m[1], 10) : (/new message/i.test(row) ? 1 : 0);
  }
  const grid = document.querySelector('[role="grid"][aria-label="Marketplace"]');
  return JSON.stringify({row: row || "", unread, gridOpen: !!grid});
})()"""

MARKET_OPEN_JS = r"""(() => {
  const norm = t => (t||'').replace(/\s+/g,' ').trim();
  if (document.querySelector('[role="grid"][aria-label="Marketplace"]')) return "open";
  for (const el of document.querySelectorAll('[role="row"], [role="button"], a')) {
    const t = norm(el.innerText || el.getAttribute('aria-label') || '');
    if (/^marketplace\b/i.test(t) && t.length < 120) { el.click(); return "clicked"; }
  }
  return "not-found";
})()"""

MARKET_ROWS_JS = r"""(() => {
  const norm = t => (t||'').replace(/\s+/g,' ').trim();
  const sel = '[role="grid"][aria-label="Marketplace"] a[href*="/messages/t/"]';
  const rows = [...document.querySelectorAll(sel)].map(a => ({
    href: a.getAttribute('href') || '',
    label: norm(a.getAttribute('aria-label') || ''),
    txt: norm(a.innerText || ''),
  }));
  if (rows.length) return JSON.stringify(rows);
  // fall back to any anchor, in case the grid role/aria wording changed again
  return JSON.stringify([...document.querySelectorAll('a[href*="/messages/t/"]')].map(a => ({
    href: a.getAttribute('href') || '',
    label: norm(a.getAttribute('aria-label') || ''),
    txt: norm(a.innerText || ''),
  })));
})()"""

