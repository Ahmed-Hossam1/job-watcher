# Job Watcher

Every ~15 minutes (GitHub Actions + cron-job.org) it collects new frontend jobs and sends them to Telegram.

Sources (each read the way the site allows — public APIs, RSS or public pages):
- LinkedIn public job search: Egypt on-site/hybrid, Egypt remote, EU remote, worldwide remote. LinkedIn rate-limits
  hard, so every run (every 15 min) does all 20 searches, Egypt first, skipping any search that gets a 429
  and stopping after a few 429s; skipped searches run again 15 minutes later.
- Remotive API (disabled: its jobs are always ≥24h old), Remote OK API, We Work Remotely RSS, Himalayas API
  (only jobs open to Egypt), Jobicy API (anywhere + EMEA) — every source is linked and credited in each message
- Public Telegram channels: see `telegram_channels` in `config.json`

🇪🇬 jobs in Egypt / open to Egypt are tagged and sent first. Jobs that exclude people in Egypt (US citizens only,
security clearance, "must reside in the US/UK/Canada") are dropped. Not included: Wuzzuf, Indeed, Bayt — they
block automated access; use their e-mail job alerts instead.

- `config.json` — keywords, locations, experience levels, title include/exclude rules.
- `watch.py` — the checker (Python standard library only). `python watch.py --dry-run` prints matches locally.
- `seen.json` — jobs already sent (auto-updated by the workflow, pruned after `keep_seen_days`).
- Secrets (repo → Settings → Secrets and variables → Actions): `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

Experience levels (`f_E`): 1 Internship, 2 Entry level, 3 Associate, 4 Mid-Senior, 5 Director.
LinkedIn geoIds: Egypt `106155005`, European Union `91000000`, Europe incl. UK `100506914`, Worldwide `92000000`.

## Reliable every-15-min runs (cron-job.org)
GitHub's own `schedule` is best-effort and can run only every few hours. To get real 15-min runs, an external
cron calls the GitHub API every 15 minutes:
- URL: `POST https://api.github.com/repos/Ahmed-Hossam1/job-watcher/dispatches`
- Headers: `Authorization: Bearer <fine-grained token>`, `Accept: application/vnd.github+json`
- Body: `{"event_type": "tick"}`
- Token: fine-grained, only this repo, permission **Contents: Read and write**.
`posted_within_seconds` is 24h, so jobs are not missed when runs are late; `seen.json` prevents duplicates.
