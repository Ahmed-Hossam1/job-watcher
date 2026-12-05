# Job Watcher

Every ~15 minutes (GitHub Actions + cron-job.org) it collects new frontend jobs and sends them to Telegram,
plus a silent status message after every run.

Sources (each read the way the site allows — public APIs, RSS or public pages):
- LinkedIn public job search, 7 keywords, internship → mid-senior levels:
  🇪🇬 Egypt on-site/hybrid + remote (all searches every run), 🌴 Gulf: UAE, Saudi Arabia, Qatar (7 per run, rotating),
  🌍 EU + worldwide remote (7 per run, rotating). Each group stops after 2 rate-limited searches.
- Careers pages of chosen companies (`companies` in `config.json`) via Workable / Greenhouse / Lever / Ashby APIs.
- Remote boards: Remote OK, We Work Remotely, Himalayas (open to Egypt only), Jobicy, Working Nomads, Arbeitnow
  (remote only). Remotive is disabled (its jobs are always ≥24h old). Each message credits and links the source.
- Public Telegram channels: see `telegram_channels`.

Order: 🇪🇬 Egypt first, then 🌴 Gulf / 🛂 visa sponsorship, then the rest. Dropped: jobs that exclude people in
Egypt (US citizens only, clearance, "must reside in …"), Senior/Lead titles (Mid-Senior is kept), backend-only titles
(Full Stack with React/frontend is kept). The same job on two sites is sent once. Not included: Wuzzuf, Indeed, Bayt —
they block automated access; use their e-mail job alerts instead.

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
