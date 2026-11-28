#!/usr/bin/env python3
"""Register a secondhand item as a new row in the SSOT database, photos attached.

One item in, one UNLISTED row out — the stage before `publish_item.py`. DB_number is
auto-incremented from the rows already present, because his sequence must not be reused.

    python3 tools/register_item.py --name "Owlet Cam 2" --price 400 \
        --desc-file /tmp/desc.txt --photos /tmp/pics/*.jpg --notes "his words"
"""
import argparse
import json
import mimetypes
import pathlib
import sys
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, '/home/hermes/build/marketplace-messaging/bin')
import ssot_status  # noqa: E402


def raw(path, key, payload=None, method=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        'https://api.notion.com/v1' + path, data=data,
        headers={'Authorization': 'Bearer ' + key, 'Notion-Version': '2025-09-03',
                 'Content-Type': 'application/json'},
        method=method or ('POST' if payload is not None else 'GET'))
    try:
        with urllib.request.urlopen(req) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        print(f'HTTP {e.code} on {path}: {e.read().decode()[:400]}')
        raise


def upload(path, key):
    p = pathlib.Path(path)
    ctype = mimetypes.guess_type(p.name)[0] or 'image/jpeg'
    created = raw('/file_uploads', key, {'filename': p.name, 'content_type': ctype})
    b = uuid.uuid4().hex
    body = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{p.name}"\r\n'
            f'Content-Type: {ctype}\r\n\r\n').encode() + p.read_bytes() + f'\r\n--{b}--\r\n'.encode()
    req = urllib.request.Request(
        created['upload_url'], data=body, method='POST',
        headers={'Authorization': 'Bearer ' + key, 'Notion-Version': '2025-09-03',
                 'Content-Type': f'multipart/form-data; boundary={b}'})
    with urllib.request.urlopen(req) as r:
        return json.load(r)['id']


def rich(t, limit=1900):
    """Notion rejects a single text object over 2000 chars — split rather than truncate."""
    if not t:
        return []
    return [{'type': 'text', 'text': {'content': t[i:i + limit]}} for i in range(0, len(t), limit)]


def next_db_number(key, ds):
    rows, cur = [], None
    while True:
        body = {'page_size': 100}
        if cur:
            body['start_cursor'] = cur
        res = raw(f'/data_sources/{ds}/query', key, body)
        rows += res['results']
        if not res.get('has_more'):
            break
        cur = res.get('next_cursor')
    nums = []
    for r in rows:
        n = ''.join(x['plain_text'] for x in r['properties'].get('DB_number', {}).get('rich_text', []))
        if n.isdigit():
            nums.append(int(n))
    return f'{max(nums) + 1:04d}' if nums else '0001'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--name', required=True)
    ap.add_argument('--title', help='ad title; defaults to --name')
    ap.add_argument('--price', type=int, required=True)
    ap.add_argument('--desc-file', required=True)
    ap.add_argument('--photos', nargs='+', required=True)
    ap.add_argument('--notes', default='')
    args = ap.parse_args()

    env = ssot_status.load_env()
    key, ds = env['NOTION_API_KEY'], env['NOTION_DATABASE_DEFAULT']
    dbn = next_db_number(key, ds)
    desc = pathlib.Path(args.desc_file).read_text().strip()

    files = []
    for path in args.photos:
        pid = upload(path, key)
        files.append({'type': 'file_upload', 'file_upload': {'id': pid},
                      'name': pathlib.Path(path).name})
        print('  photo:', pathlib.Path(path).name)

    row = raw('/pages', key, {
        'parent': {'type': 'data_source_id', 'data_source_id': ds},
        'properties': {
            'Name': {'title': rich(args.name)},
            'Listing title': {'rich_text': rich(args.title or args.name)},
            'Description': {'rich_text': rich(desc)},
            'Notes_seller': {'rich_text': rich(args.notes)},
            'Price (DKK)': {'number': args.price},
            'STOCK': {'select': {'name': 'UNLISTED'}},
            'DB_number': {'rich_text': rich(dbn)},
            'Photo': {'files': files},
        }})
    print(f'row {dbn}: {row["id"]} | {len(files)} photos | {len(desc)} chars | {args.price} kr')
    print('next: python3 bin/publish_item.py --db-number', dbn, '--category <key>')


main()
