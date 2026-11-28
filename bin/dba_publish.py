#!/usr/bin/env python3
"""
dba_publish.py — publish one item from the sales database to DBA.

Deliberate design choices:

* It does NOT use Playwright. The browser that already holds the DBA session is on
  this box (CDP on 127.0.0.1:9222), so the publisher attaches to it. No cookie jar
  is written to disk, nothing to expire, and the session is whatever the human
  already logged into.
* It clicks with real mouse events. DBA's UI is a web-component tree inside shadow
  roots; element `.click()` silently does nothing on the category cards, and the
  next step never happens.
* It is a wizard driver, not one script per item type: categories are passed in,
  because "Sport og friluftsliv > Cykling" and "Elektronik > Telefoner > Mobil-
  telefoner" are different paths through the same form.
* It stops before the final button unless --confirm is passed, and it always
  screenshots the step it stops at.

Usage:
    python3 bin/dba_publish.py --json item.json --dry-run
    python3 bin/dba_publish.py --json item.json --confirm

item.json:
    {
      "title": "...", "description": "...", "price": 3600, "postal": "2300",
      "photos": ["/tmp/a.jpg", "..."],
      "category": {"main": "93", "sub": "3217", "kind": "39"},
      "condition": "2",
      "attributes": {"brand": "Google", "storage": "256 GB"}
    }
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cdp import Browser  # noqa: E402

SHADOW_WALK = """
  const all=[];
  const walk=(r)=>{r.querySelectorAll('*').forEach(e=>{all.push(e); if(e.shadowRoot) walk(e.shadowRoot);});};
  walk(document);
"""


class Publisher:
    def __init__(self, page, verbose: bool = True):
        self.page = page
        self.verbose = verbose

    def log(self, msg: str):
        if self.verbose:
            print(msg, flush=True)

    # ---- primitives ---------------------------------------------------
    async def clicks_by_text(self, text: str, exact: bool = True) -> dict:
        """Real mouse click on an element containing `text`. Returns its rect.

        Two details that matter on DBA's form:
          * the target must be scrolled into view FIRST — a rect below the fold
            produces a click that lands on whatever is actually at those
            coordinates, which silently does nothing;
          * the click must be a real Input.dispatchMouseEvent, because these are
            web components behind shadow roots and `.click()` is ignored.
        """
        find = f"""(() => {{{SHADOW_WALK}
          const want={json.dumps(text)};
          const hits=all.filter(e=>{{const t=(e.innerText||'').trim(); return {str(exact).lower()} ? t===want : t.includes(want);}});
          if(!hits.length) return null;
          const el=hits[hits.length-1];
          window.__dbaTarget = el;
          el.scrollIntoView({{block:'center', inline:'center'}});
          return {{tag:el.tagName}};
        }})()"""
        found = await self.page.eval(find)
        if not found:
            return {"clicked": False, "reason": f"no element with text {text!r}"}
        await asyncio.sleep(0.5)
        rect = await self.page.eval(
            """(() => { const el=window.__dbaTarget; if(!el) return null;
                 const r=el.getBoundingClientRect();
                 return {x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2),
                         w:Math.round(r.width), h:Math.round(r.height),
                         inView: r.top>=0 && r.bottom<=innerHeight}; })()"""
        )
        if not rect:
            return {"clicked": False, "reason": "target vanished after scroll"}
        for t in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.page._send(
                "Input.dispatchMouseEvent",
                {"type": t, "x": rect["x"], "y": rect["y"], "button": "left", "clickCount": 1},
            )
            await asyncio.sleep(0.12)
        return {"clicked": True, "rect": rect, "tag": found.get("tag")}

    async def click_first(self, text: str, min_width: int = 50) -> dict:
        """Click the FIRST visible match, not the last.

        clicks_by_text takes hits[-1], which on the start page resolves to the header
        nav link 'Markedspladsen' — that navigates to /messages and the wizard never
        starts. The card is the earlier match in DOM order.
        """
        find = "(() => {" + SHADOW_WALK + """
          const want = %s;
          const hits = all.filter(e => {
            const t = (e.innerText || '').trim();
            if (t !== want) return false;
            const r = e.getBoundingClientRect();
            return r.width > %d && r.height > 2;
          });
          if (!hits.length) return null;
          const el = hits[0];
          window.__dbaTarget = el;
          el.scrollIntoView({block: 'center'});
          return {tag: el.tagName};
        })()""" % (json.dumps(text), min_width)
        found = await self.page.eval(find)
        if not found:
            return {"clicked": False, "reason": f"no visible element exactly {text!r}"}
        await asyncio.sleep(0.5)
        rect = await self.page.eval(
            """(() => { const el = window.__dbaTarget; if (!el) return null;
                 const r = el.getBoundingClientRect();
                 return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
                         w: Math.round(r.width), h: Math.round(r.height),
                         inView: r.top >= 0 && r.bottom <= innerHeight}; })()""")
        if not rect:
            return {"clicked": False, "reason": "target vanished after scroll"}
        for t in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.page._send("Input.dispatchMouseEvent",
                                  {"type": t, "x": rect["x"], "y": rect["y"],
                                   "button": "left", "clickCount": 1})
            await asyncio.sleep(0.12)
        return {"clicked": True, "rect": rect, "tag": found.get("tag")}

    async def wait_for_text(self, text: str, tries: int = 15) -> bool:
        """Poll until `text` is on screen and visible.

        The wizard's steps render a beat after the previous click. Fixed sleeps either
        fire early (nothing to click, silently) or waste 20 s per step; polling is the
        only version that works on a slow render.
        """
        js = ("(() => {" + SHADOW_WALK + """
          const want = %s.toLowerCase();
          return all.filter(e => {
            const t = (e.innerText || '').toLowerCase();
            if (!t.includes(want)) return false;
            const r = e.getBoundingClientRect();
            return r.width > 2 && r.height > 2;
          }).length;
        })()""" % json.dumps(text))
        for _ in range(tries):
            try:
                if await self.page.eval(js):
                    return True
            except Exception:
                pass
            await asyncio.sleep(2)
        return False

    async def select_by_index(self, index: int, value: str) -> dict:
        js = f"""(() => {{{SHADOW_WALK}
          const s=all.filter(e=>e.tagName==='SELECT')[{index}];
          if(!s) return {{ok:false, reason:'no select at index'}};
          s.value={json.dumps(value)};
          s.dispatchEvent(new Event('input',{{bubbles:true}}));
          s.dispatchEvent(new Event('change',{{bubbles:true}}));
          return {{ok:true, value:s.value, label:(s.options[s.selectedIndex]||{{}}).text||''}};
        }})()"""
        return await self.page.eval(js)

    async def select_by_option_text(self, text: str) -> dict:
        # built without an f-string: JS braces and f-string fields do not mix safely
        js = (
            "(() => {" + SHADOW_WALK +
            "  const want=" + json.dumps(text.lower()) + ";"
            "  const sels=all.filter(e=>e.tagName==='SELECT');"
            "  for(const s of sels){"
            "    const o=[...s.options].find(o=>o.text.trim().toLowerCase()===want);"
            "    if(o){ s.value=o.value;"
            "      s.dispatchEvent(new Event('input',{bubbles:true}));"
            "      s.dispatchEvent(new Event('change',{bubbles:true}));"
            "      return {ok:true, value:s.value, label:o.text.trim()}; }"
            "  }"
            "  return {ok:false, reason:'option not found'};"
            "})()"
        )
        return await self.page.eval(js)

    async def click_js(self, text: str) -> dict:
        """Click by calling element.click() inside the shadow tree.

        On the delivery/edit screens the real button ignores synthesized mouse events —
        'Gem' and 'Opret annoncen' both looked clickable and did nothing, leaving the ad
        saved with the old values. The DOM click is what DBA's own handler listens for.
        """
        return await self.page.eval(
            "(() => {" + SHADOW_WALK +
            "  const want = " + json.dumps(text) + ";"
            "  const el = all.filter(e => /^(W-BUTTON|BUTTON)$/.test(e.tagName)"
            "      && (e.innerText||'').trim() === want).pop();"
            "  if (!el) return {clicked:false, reason:'button not found'};"
            "  el.click();"
            "  return {clicked:true, tag:el.tagName, text:want};"
            "})()"
        )

    async def fill(self, args: dict) -> dict:
        """Fill title, description, price, postal — and prove the numbers landed.

        The numeric inputs are per-category: the TV category has an extra
        'Skærmstørrelse' box BEFORE the price, so nums[0]=price wrote 150 into the screen
        size and left the price empty (live ad: '150 in screen, no price'). Fields are
        therefore identified by their nearest label text, and the readback is compared to
        what was asked for so the caller can refuse to publish a half-filled form.
        """
        return await self.page.eval(
            f"""(() => {{ {SHADOW_WALK}
              const args={json.dumps(args)};
              const set=(el,v)=>{{ const st=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value').set;
                st.call(el,v); el.dispatchEvent(new Event('input',{{bubbles:true}})); el.dispatchEvent(new Event('change',{{bubbles:true}})); }};
              const labelOf=(el)=>{{ let n=el;
                for(let k=0;k<6&&n;k++){{ n=n.parentElement; if(!n) break;
                  const t=(n.innerText||'').toLowerCase();
                  if(t.length<120 && /skærmstørrelse|pris|postnummer/.test(t)) return t; }}
                return ''; }};
              const ins=all.filter(e=>e.tagName==='INPUT');
              const title=ins.find(i=>i.name==='title');
              if(title) set(title, args.title);
              const nums=ins.filter(i=>i.type==='number');
              const screen=nums.find(i=>labelOf(i).includes('skærmstørrelse'));
              const postal=nums.find(i=>labelOf(i).includes('postnummer'));
              const price=nums.find(i=>i!==screen && i!==postal);
              if(price) set(price, String(args.price));
              if(postal && args.postal) set(postal, String(args.postal));
              if(screen && args.screen_size) set(screen, String(args.screen_size));
              const tas=all.filter(e=>e.tagName==='TEXTAREA');
              const desc=tas.find(t=>(t.placeholder||'').trim()!=='Billedtekst') || tas[tas.length-1];
              if(desc) set(desc, args.description);
              tas.filter(t=>(t.placeholder||'').trim()==='Billedtekst').forEach(t=>{{ if(t.value) set(t,''); }});
              const num=v=> (v===undefined||v===null) ? null : String(v);
              return {{title:(title||{{}}).value||null, descLen:((desc||{{}}).value||'').length,
                       price:(price||{{}}).value||null, postal:(postal||{{}}).value||null,
                       screen:(screen||{{}}).value||null,
                       expect:{{price:num(args.price), postal:num(args.postal),
                                screen:num(args.screen_size)}},
                       ok: (!price || (price.value===String(args.price)))
                           && (!postal || !args.postal || postal.value===String(args.postal))
                           && (!screen || !args.screen_size || screen.value===String(args.screen_size))}};
            }})()"""
        )

    async def type_description(self, text: str) -> dict:
        """Put the description in the way a human does, because the setter is not enough.

        React (Vend's wizard) keeps its own model for the description: assigning .value
        shows the text but leaves the model empty, so 'Fortsæt' answers
        'Du skal rette Beskrivelse før du kan fortsætte' with the box visibly filled.
        Focus the textarea, select all, then Input.insertText.
        """
        found = await self.page.eval(
            "(() => {" + SHADOW_WALK + """
              const tas = all.filter(e => e.tagName === 'TEXTAREA')
                             .filter(t => (t.placeholder || '').trim() !== 'Billedtekst');
              const ta = tas[0];
              if (!ta) return null;
              window.__dbaDesc = ta;
              ta.scrollIntoView({block: 'center'});
              const r = ta.getBoundingClientRect();
              return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
                      w: Math.round(r.width), h: Math.round(r.height)};
            })()""")
        if not found:
            return {"ok": False, "reason": "no description textarea"}
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.page._send("Input.dispatchMouseEvent",
                                  {"type": kind, "x": found["x"], "y": found["y"],
                                   "button": "left", "clickCount": 1})
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.4)
        for kind in ("keyDown", "keyUp"):
            await self.page._send("Input.dispatchKeyEvent",
                                  {"type": kind, "key": "a", "code": "KeyA",
                                   "windowsVirtualKeyCode": 65, "modifiers": 2})
        await asyncio.sleep(0.2)
        await self.page._send("Input.insertText", {"text": text})
        await asyncio.sleep(1.0)
        length = await self.page.eval(
            "(() => { const t = window.__dbaDesc; return t ? (t.value || '').length : -1; })()")
        return {"ok": length == len(text), "chars": length}

    async def click_card(self, text: str) -> dict:
        """Select a wizard option card and verify the selection landed.

        The delivery options are <w-card> elements whose inner text includes an
        explanatory paragraph. Clicking the paragraph (the first text match) does NOT
        select the radio; the form then answers 'Vælg en af mulighederne for at
        fortsætte' with nothing visibly wrong. Click the card, then assert [selected].
        """
        find = "(() => {" + SHADOW_WALK + """
          const want = %s.toLowerCase();
          const card = all.filter(e => e.tagName === 'W-CARD'
              && (e.innerText || '').toLowerCase().includes(want)
              && e.getBoundingClientRect().width > 100)[0];
          if (!card) return null;
          card.scrollIntoView({block: 'center'});
          const r = card.getBoundingClientRect();
          return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
        })()""" % json.dumps(text)
        rect = await self.page.eval(find)
        if not rect:
            return {"clicked": False, "reason": f"no visible card containing {text!r}"}
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.page._send("Input.dispatchMouseEvent",
                                  {"type": kind, "x": rect["x"], "y": rect["y"],
                                   "button": "left", "clickCount": 1})
            await asyncio.sleep(0.12)
        await asyncio.sleep(1.5)
        chosen = await self.page.eval(
            "(() => {" + SHADOW_WALK + """
              return all.filter(e => e.hasAttribute && e.hasAttribute('selected') && e.tagName === 'W-CARD')
                        .map(e => (e.innerText || '').trim().slice(0, 30));
            })()""")
        ok = bool(chosen) and any(text.lower()[:8] in (c or '').lower() for c in chosen)
        return {"clicked": True, "selected": chosen, "ok": ok}

    async def type_price(self, price: int) -> dict:
        """Set the price the way a human does.

        The same React model that ignores a description assigned through the native
        setter also ignores the price: the box shows a number, no validation complains,
        and the published ad ends up with an EMPTY price field. Type it.
        """
        found = await self.page.eval(
            "(() => {" + SHADOW_WALK + """
              const el = all.filter(e => e.tagName === 'INPUT' && e.type === 'number')[0];
              if (!el) return null;
              el.scrollIntoView({block: 'center'});
              const r = el.getBoundingClientRect();
              return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
                      before: el.value};
            })()""")
        if not found:
            return {"ok": False, "reason": "no price input"}
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            await self.page._send("Input.dispatchMouseEvent",
                                  {"type": kind, "x": found["x"], "y": found["y"],
                                   "button": "left", "clickCount": 1})
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.3)
        for kind in ("keyDown", "keyUp"):
            await self.page._send("Input.dispatchKeyEvent",
                                  {"type": kind, "key": "a", "code": "KeyA",
                                   "windowsVirtualKeyCode": 65, "modifiers": 2})
        await asyncio.sleep(0.2)
        await self.page._send("Input.insertText", {"text": str(price)})
        await asyncio.sleep(0.8)
        after = await self.page.eval(
            "(() => {" + SHADOW_WALK + """
              return all.filter(e => e.tagName === 'INPUT' && e.type === 'number').map(e => e.value);
            })()""")
        return {"ok": bool(after) and after[0] == str(price), "before": found["before"], "after": after}

    async def upload(self, files: list[str]) -> dict:
        js = f"""(() => {{{SHADOW_WALK}
          return all.find(e=>e.tagName==='INPUT' && e.type==='file') || null;
        }})()"""
        obj = await self.page._send("Runtime.evaluate", {"expression": js, "returnByValue": False})
        oid = obj["result"].get("objectId")
        if not oid:
            return {"ok": False, "reason": "no file input"}
        node = await self.page._send("DOM.describeNode", {"objectId": oid})
        await self.page._send(
            "DOM.setFileInputFiles", {"files": files, "backendNodeId": node["node"]["backendNodeId"]}
        )
        return {"ok": True, "count": len(files)}

    async def state(self) -> dict:
        js = f"""(() => {{{SHADOW_WALK}
          const sels=all.filter(e=>e.tagName==='SELECT').map(s=>(s.options[s.selectedIndex]||{{}}).text||'');
          const btns=[...new Set(all.filter(e=>['BUTTON','W-BUTTON'].includes(e.tagName)).map(e=>(e.innerText||'').trim()).filter(Boolean))];
          return {{url:location.href, selects:sels, buttons:btns,
                   photos:all.filter(e=>e.tagName==='IMG').length}};
        }})()"""
        return await self.page.eval(js)


async def run(args) -> int:
    item = json.loads(Path(args.json).read_text())
    browser = Browser(args.endpoint)
    page = browser.new_page("https://www.dba.dk/create-item/start")
    await page._open()
    pub = Publisher(page, verbose=True)
    try:
        await page.goto("https://www.dba.dk/create-item/start", wait=6)

        pub.log("step 0: choose Markedspladsen")
        ready = await pub.wait_for_text("Gives væk", tries=10)
        print("  start page ready:", ready)
        print(" ", await pub.click_first("Markedspladsen"))
        await asyncio.sleep(6)
        url = await page.eval("location.href")
        ad_id = url.rstrip("/").split("/")[-1] if "/recommerce/create/" in url else None
        pub.log(f"  url: {url}  ad_id: {ad_id}")
        if not ad_id:
            print("STOP: did not reach the create form")
            print("shot:", await page.shot("/tmp/dba_stop_0.png"))
            return 1

        pub.log("step 1: categories")
        cat = item["category"]
        print(" ", await pub.select_by_index(0, cat["main"]))
        await asyncio.sleep(2)
        print(" ", await pub.select_by_index(1, cat["sub"]))
        await asyncio.sleep(2)
        print(" ", await pub.select_by_index(2, cat["kind"]))
        await asyncio.sleep(2)
        print(" ", await pub.select_by_index(3, item["condition"]))
        await asyncio.sleep(2)
        for label, text in (item.get("attributes") or {}).items():
            print(f"  {label}:", await pub.select_by_option_text(text))
            await asyncio.sleep(1.5)

        pub.log("step 1: photos")
        print(" ", await pub.upload(item["photos"]))
        await asyncio.sleep(6)

        pub.log("step 1: text fields")
        filled = await pub.fill(item)
        print(" ", filled)
        if isinstance(filled, dict) and filled.get("ok") is False:
            pub.log(f"REFUSING to continue: numbers did not land {filled.get('expect')}")
            print("STOP: price/postal/screen size did not match what was asked for")
            print("shot:", await page.shot("/tmp/dba_number_mismatch.png"))
            return 2
        await asyncio.sleep(2)
        # the setter alone leaves React's model empty; type both for real
        print("  description typed:", await pub.type_description(item["description"]))
        print("  price typed:", await pub.type_price(item["price"]))

        st = await pub.state()
        pub.log(f"  state: {json.dumps(st, ensure_ascii=False)[:400]}")
        print("shot:", await page.shot("/tmp/dba_step1.png"))

        if args.dry_run:
            print("DRY RUN — stopping before Fortsæt. Form left open for inspection.")
            return 0

        pub.log("step 1 -> 2: Fortsæt")
        print(" ", await pub.clicks_by_text("Fortsæt"))
        print("  delivery step ready:", await pub.wait_for_text("Jeg kan ikke sende varen"))
        print("shot:", await page.shot("/tmp/dba_step2.png"))
        st = await pub.state()
        pub.log(f"  after Fortsæt: {json.dumps(st, ensure_ascii=False)[:300]}")

        if args.stop_after_first:
            print("STOP after first Fortsæt (per flag).")
            return 0

        pub.log("step 2: no shipping")
        print(" ", await pub.click_card("kan ikke sende varen"))
        print(" ", await pub.clicks_by_text("Fortsæt"))
        if not await pub.wait_for_text("Basis", tries=6):
            print("  Fortsæt ignored the mouse click — using DOM click")
            print(" ", await pub.click_js("Fortsæt"))
        print("  package step ready:", await pub.wait_for_text("Basis"))
        print("shot:", await page.shot("/tmp/dba_step3.png"))

        pub.log("step 3: free Basis package")
        print(" ", await pub.click_card("Basis"))
        print("  publish button ready:", await pub.wait_for_text("Opret annoncen"))

        if not args.confirm:
            st = await pub.state()
            pub.log(f"READY (not confirmed): {json.dumps(st, ensure_ascii=False)[:300]}")
            print("shot:", await page.shot("/tmp/dba_ready.png"))
            print("Not clicked 'Opret annoncen' — rerun with --confirm to publish.")
            return 0

        pub.log("PUBLISH: Opret annoncen")
        await pub.wait_for_text("Opret annoncen")
        print(" ", await pub.clicks_by_text("Opret annoncen", exact=False))
        for _ in range(12):
            await asyncio.sleep(2.5)
            u = await page.eval("location.href") or ""
            if "forsale/item/" in u or "ad-receipt" in u:
                break
        u = await page.eval("location.href") or ""
        if not ("forsale/item/" in u or "ad-receipt" in u):
            # the mouse click is ignored on this screen; the DOM click is what lands
            print("  no navigation — retrying with DOM click")
            print(" ", await pub.click_js("Opret annoncen"))
            for _ in range(12):
                await asyncio.sleep(2.5)
                u = await page.eval("location.href") or ""
                if "forsale/item/" in u or "ad-receipt" in u:
                    break
        final = await page.eval("location.href")
        print("final url:", final)
        print("shot:", await page.shot("/tmp/dba_published.png"))
        print(json.dumps({"ad_id": ad_id, "url": final}, ensure_ascii=False))
        return 0
    finally:
        await page.close()


def main():
    ap = argparse.ArgumentParser(description="Publish one item to DBA through the live browser.")
    ap.add_argument("--json", required=True, help="item payload json")
    ap.add_argument("--endpoint", default="http://127.0.0.1:9222")
    ap.add_argument("--dry-run", action="store_true", help="fill everything, stop before Fortsæt")
    ap.add_argument("--stop-after-first", action="store_true", help="stop after the first Fortsæt")
    ap.add_argument("--confirm", action="store_true", help="actually click 'Opret annoncen'")
    raise SystemExit(asyncio.run(run(ap.parse_args())))


if __name__ == "__main__":
    main()
