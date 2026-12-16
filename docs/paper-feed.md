# Paper price feed (VPS)

GitHub's `*/15` cron on `paper-close.yml` fired about twice a day through
Nov-Dec 2026, so the timed shadow rules (decide 1h before start, max quote age
30 min) would almost never have had a price. The 15-minute collector therefore
runs on the VPS. PAPER ONLY: read-only public Kalshi GETs, no orders, no
credentials.

- Clone: `/opt/stack/paper-feed-repo` (deploy user), `git pull --ff-only` each run for the latest ledger.
- Output: `/opt/stack/sites/paper-feed/{closing.jsonl,quotes/<YYYY-MM>.jsonl}`, served by Caddy at
  `https://40-160-91-131.sslip.io/paper-feed/`.
- `scripts/paper_feed.py` (in `paper-close.yml` and `paper-settle.yml`) appends feed rows the repo lacks.

`/etc/systemd/system/paper-feed.service`:

```ini
[Unit]
Description=Paper ledger: Kalshi closing prices and pre-game quotes every 15 min (read-only, no credentials)
After=network-online.target

[Service]
Type=oneshot
User=deploy
WorkingDirectory=/opt/stack/paper-feed-repo
ExecStartPre=/usr/bin/git pull -q --ff-only
ExecStart=/usr/bin/python3 scripts/paper_close.py --out /opt/stack/sites/paper-feed/closing.jsonl --quotes-dir /opt/stack/sites/paper-feed/quotes
TimeoutStartSec=5min
```

`/etc/systemd/system/paper-feed.timer`:

```ini
[Unit]
Description=Run paper-feed every 15 minutes

[Timer]
OnCalendar=*:0/15

[Install]
WantedBy=timers.target
```

Caddyfile, inside the `{$DOMAIN}, www.{$DOMAIN}` block (Caddy mounts `/opt/stack/sites` at `/srv`):

```caddy
handle_path /paper-feed/* {
	root * /srv/paper-feed
	file_server
}
```
