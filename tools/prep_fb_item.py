#!/usr/bin/env python3
"""Prepare a scraped FB listing for registration: split the description, download the photos.

    python3 tools/prep_fb_item.py --json /tmp/fb_new_item.json --out-dir /tmp/room

FB's page text has the description between a 'Description' heading and the seller/contact block,
so it is extracted from there rather than from og:description (which is truncated).
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import re
import urllib.request
from pathlib import Path

UA = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/158 Safari/537.36'}


def extract_description(text: str) -> str:
    body = text.split('Description', 1)[-1]
    for stop in ('Seller information', 'Seller details', 'About this seller',
                 'Location is approximate', 'Related listings', 'Meet the seller',
                 'Message', 'Report listing', 'Sponsored'):
        body = body.split(stop, 1)[0]
    lines = [l.rstrip() for l in body.strip().splitlines()]
    # drop the repeated chrome that follows the ad copy
    return '\n'.join(lines).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--json', required=True)
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--max-photos', type=int, default=6)
    args = ap.parse_args()

    data = json.loads(Path(args.json).read_text())
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    desc = extract_description(data.get('text') or '')
    desc_path = out / 'description.txt'
    desc_path.write_text(desc)
    print(f'description: {len(desc)} chars -> {desc_path}')
    print(desc[:200].replace('\n', ' ') + '…')

    saved = []
    for url in (data.get('images') or [])[:args.max_photos]:
        try:
            blob = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30).read()
        except Exception as e:
            print('  photo failed:', str(e)[:50])
            continue
        if len(blob) < 15000 or blob[:2] not in (b'\xff\xd8', b'\x89P'):
            print('  skipped non-image response', len(blob))
            continue
        ext = '.png' if blob[:2] == b'\x89P' else '.jpg'
        p = out / f'photo{len(saved) + 1:02d}{ext}'
        p.write_bytes(blob)
        p.chmod(0o644)
        saved.append(str(p))
    print(f'photos: {len(saved)}')
    for s in saved:
        print('  ', s)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
