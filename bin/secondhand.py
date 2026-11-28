#!/usr/bin/env python3
"""secondhand.py — one entry point for every secondhand operation.

Nothing here needs a model: each subcommand shells out to the script that does the work, so a
listing can be registered, published, re-priced, given a description and verified without a
chat turn.

    python3 bin/secondhand.py register --name "..." --title "..." --price 150 --desc-file d.txt --photos a.jpg b.jpg
    python3 bin/secondhand.py publish  --db-number 0021 --category tv_mount --marketplaces dba --confirm
    python3 bin/secondhand.py desc     --db-number 0019
    python3 bin/secondhand.py price    --db-number 0001 --price 3400 --confirm
    python3 bin/secondhand.py verify   --db-number 0019
    python3 bin/secondhand.py tabs --close

Exit code is the child's exit code, so a cron job or a watchdog can trust it.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME_SCRIPTS = Path.home() / 'hermes' / 'home' / 'scripts'
TMPDIR = '/tmp'   # the browser runs as another user; its own home is not traversable

COMMANDS = {
    'register': [sys.executable, str(ROOT / 'tools' / 'register_item.py')],
    'publish': [sys.executable, str(ROOT / 'bin' / 'publish_item.py')],
    'price': [sys.executable, str(ROOT / 'bin' / 'pricectl.py')],
    'desc': [sys.executable, str(ROOT / 'tools' / 'fb_desc.py')],
    'verify': [sys.executable, str(ROOT / 'bin' / 'verify_listing.py')],
    'status': [sys.executable, str(ROOT / 'bin' / 'ssot_status.py')],
    'row': [sys.executable, str(ROOT / 'bin' / 'ssot_row.py')],
    'tabs': [sys.executable, str(HOME_SCRIPTS / 'cdp_tabs.py')],
}

HELP = """secondhand — deterministic secondhand ops

  register   put a new item in the Notion SSOT with photos      (tools/register_item.py)
  publish    create the DBA and/or Facebook listing             (bin/publish_item.py)
  desc       fix a Facebook description and prove it saved      (tools/fb_desc.py)
  price      change a live price on DBA + FB + Notion           (bin/pricectl.py)
  verify     check live pages against the SSOT row              (bin/verify_listing.py)
  status     report the whole sales database                    (bin/ssot_status.py)
  row        print one SSOT row as JSON                         (bin/ssot_row.py)
  tabs       close browser tabs left by automation              (scripts/cdp_tabs.py)

Run with no arguments for this list; any further arguments are passed to the script.
"""


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(HELP)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd not in COMMANDS:
        print(f'unknown command {cmd!r}\n')
        print(HELP)
        return 2

    import os
    env = dict(os.environ, TMPDIR=TMPDIR)
    proc = subprocess.run(COMMANDS[cmd] + rest, env=env)
    return proc.returncode


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
