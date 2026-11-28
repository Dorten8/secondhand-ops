#!/usr/bin/env python3
"""ssot_row.py — read one row of the secondhand SSOT, by DB number.

Every script in the pipeline needs the same three things: the listing URLs, the price and the
description text. Doing that lookup inline in each tool meant each one drifted. This is the
single reader.

    python3 bin/ssot_row.py --db-number 0019           # JSON on stdout
    python3 bin/ssot_row.py --db-number 0019 --field fb_url
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ssot_status import api, load_env, number, rich, select, title  # noqa: E402


def token_and_db() -> tuple[str, str]:
    env = load_env()
    token = env.get("NOTION_API_KEY") or env.get("NOTION_TOKEN") or ""
    ds = env.get("NOTION_DATABASE_DEFAULT") or ""
    if not token or not ds:
        raise SystemExit("NOTION_API_KEY / NOTION_DATABASE_DEFAULT missing")
    return token, ds


def all_rows() -> list[dict]:
    token, ds = token_and_db()
    rows: list[dict] = []
    cursor = None
    while True:
        payload: dict = {"page_size": 100}
        if cursor:
            payload["start_cursor"] = cursor
        page = api(f"/data_sources/{ds}/query", token, payload)
        rows.extend(page.get("results", []))
        if not page.get("has_more"):
            break
        cursor = page.get("next_cursor")
    return rows


def row_for(db_number: str) -> dict:
    """Match on the DB_number rich-text property, tolerating '19' vs '0019'."""
    want = db_number.lstrip("0") or "0"
    for row in all_rows():
        p = row["properties"]
        got = rich(p.get("DB_number", {})).lstrip("0") or "0"
        if got == want:
            return row
    raise SystemExit(f"DB {db_number} not found in the SSOT")


def describe(row: dict) -> dict:
    p = row["properties"]
    photos = []
    for f in p.get("Photo", {}).get("files", []) or []:
        url = (f.get("file") or {}).get("url") or (f.get("external") or {}).get("url") or ""
        if url:
            photos.append(url)
    return {
        "page_id": row["id"],
        "db_number": rich(p.get("DB_number", {})),
        "name": title(p.get("Name", {})),
        "price": number(p.get("Price (DKK)", {})),
        "stock": select(p.get("STOCK", {})),
        "condition": select(p.get("Condition", {})),
        "dba_url": (p.get("DBA URL", {}) or {}).get("url") or "",
        "fb_url": (p.get("Facebook URL", {}) or {}).get("url") or "",
        "description": rich(p.get("Description", {})),
        "photos": photos,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Read one SSOT row.")
    ap.add_argument("--db-number", required=True)
    ap.add_argument("--field", help="print a single field instead of JSON")
    args = ap.parse_args()

    data = describe(row_for(args.db_number))
    if args.field:
        value = data.get(args.field)
        print(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        return 0
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
