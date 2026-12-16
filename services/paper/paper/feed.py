"""Merge the VPS paper feed into the repo's closing and quote files. PAPER ONLY.

GitHub's `*/15` cron fires about twice a day, so the 15-minute collector
(`closing.py`) runs on the VPS under a systemd timer instead, writing to
/opt/stack/sites/paper-feed, which Caddy serves at <hub>/paper-feed/. This pulls
those files and appends the rows the repo does not already have. A dead feed is
a warning, not a failure: the CI collector still runs as the backstop.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .closing import DEFAULT_PATH, QUOTES_DIR

BASE = "https://40-160-91-131.sslip.io/paper-feed"


def merge(path: Path, body: str, key: tuple[str, ...]) -> int:
    """Append rows of `body` whose `key` fields are not already in `path`."""
    def keyed(text):
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue  # torn line (the feed is read while the timer writes)
            if isinstance(row, dict) and all(row.get(k) is not None for k in key):
                yield tuple(row[k] for k in key), row

    seen = {k for k, _ in keyed(path.read_text(encoding="utf-8"))} if path.exists() else set()
    new = []
    for k, row in keyed(body):
        if k not in seen:
            seen.add(k)
            new.append(row)
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for row in new:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
    return len(new)


def main(get, argv: list[str] | None = None, *, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE)
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    prev = now.replace(day=1) - timedelta(days=1)
    jobs = [("closing.jsonl", Path(DEFAULT_PATH), ("ticker", "observed_at"))]
    for month in (f"{prev:%Y-%m}", f"{now:%Y-%m}"):
        jobs.append((f"quotes/{month}.jsonl", Path(QUOTES_DIR) / f"{month}.jsonl", ("ticker", "snapshot_ts")))
    for name, path, key in jobs:
        status, body = get(f"{args.base}/{name}")
        if status == 404:
            continue  # month not started on the feed
        if status != 200:
            print(f"feed {name}: status {status}, skipped", file=sys.stderr)
            continue
        if body.strip() and not any(l.lstrip().startswith("{") for l in body.splitlines()):
            print(f"feed {name}: 200 but no rows (route missing?), skipped", file=sys.stderr)
            continue
        print(f"feed {name}: {merge(path, body, key)} new rows")
    return 0
