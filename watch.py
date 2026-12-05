"""Job Watcher: collects new frontend jobs from several sources and sends them to Telegram.

Sources (all public, read in the way each site allows):
  - LinkedIn public (guest) job search — remote searches + Egypt on-site/hybrid
  - Remotive API, Remote OK API, We Work Remotely RSS, Himalayas API, Jobicy API
  - Public Telegram channels (t.me/s/<channel> web preview)
Jobs in Egypt (or open to Egypt) get a 🇪🇬 tag and are sent first. Jobs that clearly exclude candidates in Egypt
(US citizens only, security clearance, "must reside in the US", ...) are dropped.

Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID. Without them it runs as a dry run and prints matches.
Usage: python watch.py [--dry-run] [--only=<source>,<source>]
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
LINKEDIN_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0 Safari/537.36")
API_UA = "job-watcher (personal job alerts; github.com/Ahmed-Hossam1/job-watcher)"
NOW = datetime.now(timezone.utc)

EGYPT = re.compile(r"\begypt\b|\bcairo\b|\balexandria\b|\bgiza\b|new cairo|6th of october|\bmansoura\b|"
                   r"مصر|القاهرة|الإسكندرية|الجيزة", re.I)
# Text that means a candidate living in Egypt cannot be hired.
NOT_ELIGIBLE = re.compile(
    r"u\.?s\.? citizens?(hip)?\b|green card|security clearance|clearance (is )?required|\bts/sci\b|"
    r"secret clearance|\b(us|usa|u\.s\.|uk|canada) only\b|"
    r"must (be )?(located|based|reside|residing|live|living) in (the )?(us\b|u\.s\.|usa|united states|uk\b|"
    r"united kingdom|canada)|only (open|available) to (candidates|residents|applicants) (in|of|residing|based)|"
    r"authori[sz]ed to work in the (us|u\.s\.|united states)", re.I)
# A Telegram post must look like a job ad, not an article or tip.
JOB_POST = re.compile(r"hiring|we are looking|we're looking|looking for|vacanc|job opening|open position|"
                      r"\bposition\b|apply|\bcv\b|resume|join our team|internship|"
                      r"مطلوب|وظيف|توظيف|فرصة عمل|للتقديم", re.I)
# Remote location labels that people in Egypt can apply to.
OPEN_REGION = re.compile(r"worldwide|anywhere|global|international|emea|europe|africa|middle east|\bmena\b|"
                         r"egypt|no restriction", re.I)


# ----------------------------------------------------------------------------------------------- helpers
def load(name, default):
    path = os.path.join(ROOT, name)
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(name, data):
    with open(os.path.join(ROOT, name), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=0, sort_keys=True)


def get(url, ua=API_UA, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def strip_tags(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def text(pattern, block):
    m = re.search(pattern, block, re.S)
    return strip_tags(m.group(1)) if m else ""


def minutes_since(dt):
    if dt is None:
        return 10 ** 6
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0, int((NOW - dt).total_seconds() // 60))


def parse_iso(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


UNIT_MINUTES = {"second": 0, "minute": 1, "hour": 60, "day": 1440, "week": 10080, "month": 43200}


def age_minutes(ago):
    """'5 minutes ago' -> 5, '3 hours ago' -> 180; unknown -> very old (sorted last)."""
    if re.search(r"just now|moments? ago", ago, re.I):
        return 0
    m = re.search(r"(\d+)\s*(second|minute|hour|day|week|month)", ago, re.I)
    return int(m.group(1)) * UNIT_MINUTES[m.group(2).lower()] if m else 10 ** 6


def ago_text(minutes):
    if minutes >= 10 ** 6:
        return ""
    if minutes < 60:
        return f"{minutes} minutes ago"
    if minutes < 1440:
        return f"{minutes // 60} hours ago"
    return f"{minutes // 1440} days ago"


def job(source, jid, title, company, location, url, age, details=""):
    return {"source": source, "id": jid, "title": strip_tags(title), "company": strip_tags(company),
            "location": strip_tags(location), "url": url, "age": age, "details": details or ""}


# ----------------------------------------------------------------------------------------------- sources
class RateLimited(Exception):
    """The site answered 429 to every request this run: try again next run, not a real failure."""


def linkedin_search(cfg, loc, kw):
    """One LinkedIn guest search. Returns (jobs, blocked) — blocked=True when rate-limited (429) twice."""
    params = {"keywords": kw, "geoId": loc["geoId"], "f_TPR": f"r{cfg['posted_within_hours'] * 3600}",
              "f_E": ",".join(cfg["linkedin"]["experience_levels"]), "sortBy": "DD", "start": 0,
              "f_WT": loc.get("work_types", "2")}
    try:
        page = get(LINKEDIN_SEARCH + urllib.parse.urlencode(params), ua=UA)
    except urllib.error.HTTPError as e:
        print(f"! linkedin {loc['name']} / {kw}: {e}")
        return [], e.code == 429
    except Exception as e:  # network error: skip this search
        print(f"! linkedin {loc['name']} / {kw}: {e}")
        return [], False
    jobs = []
    for block in page.split("<li")[1:]:
        m = re.search(r"jobPosting:(\d+)", block)
        if not m:
            continue
        ago = re.sub(r"\s+", " ", text(r"<time[^>]*>(.*?)</time>", block))
        jobs.append(job("LinkedIn", m.group(1),  # bare id: keeps old seen.json entries valid
                        text(r'base-search-card__title">(.*?)</h3>', block),
                        text(r'base-search-card__subtitle">(.*?)</h4>', block),
                        text(r'job-search-card__location">(.*?)</span>', block),
                        f"https://www.linkedin.com/jobs/view/{m.group(1)}/", age_minutes(ago), loc["name"]))
    return jobs, False


def src_linkedin(cfg):
    """Every run (every 15 min): all Egypt searches first, then the rest, so new jobs arrive within ~15 minutes.
    A rate-limited (429) search is skipped and simply runs again 15 minutes later; after a few 429s in one run
    we stop early to be gentle. The cursor makes the next run start where this one stopped."""
    state = cfg["_state"]
    li = cfg["linkedin"]
    pairs = [(loc, kw) for loc in li["locations"] for kw in cfg["keywords"]]
    egypt = [p for p in pairs if "egypt" in p[0]["name"].lower()]
    other = [p for p in pairs if p not in egypt]
    max_blocks = li.get("max_blocks_per_group", 2)  # each group gets its own budget of 429s per run
    jobs, total_blocks, report = [], 0, []
    for name, group in (("egypt", egypt), ("other", other)):
        if not group:
            continue
        blocks = 0
        key = f"linkedin_cursor_{name}"
        start = state.get(key, 0) % len(group)
        done = tried = 0
        for i in range(len(group)):
            if blocks >= max_blocks:
                break  # LinkedIn is throttling this run; continue from here in 15 minutes
            loc, kw = group[(start + i) % len(group)]
            found, blocked = linkedin_search(cfg, loc, kw)
            tried += 1
            if blocked:
                blocks += 1
            else:
                jobs += found
                done += 1
            time.sleep(li.get("pause_seconds", 3))
        state[key] = (start + tried) % len(group)
        total_blocks += blocks
        report.append(f"{name} {done}/{len(group)}")
    print(f"linkedin: {', '.join(report)} searches done, blocked={total_blocks}")
    cfg["_linkedin_report"] = " · ".join(r.replace("egypt", "🇪🇬 Egypt").replace("other", "🌍 World") for r in report)
    if not jobs and total_blocks:
        raise RateLimited("LinkedIn rate-limited every search this run")
    return jobs


def src_remotive(cfg):
    data = json.loads(get("https://remotive.com/api/remote-jobs?category=software-dev"))
    return [job("Remotive", f"remotive:{j['id']}", j["title"], j["company_name"], j["candidate_required_location"],
                j["url"], minutes_since(parse_iso(j["publication_date"])), strip_tags(j.get("description", ""))[:3000])
            for j in data.get("jobs", [])]


def src_remoteok(cfg):
    jobs = []
    for tag in cfg.get("remoteok_tags", ["react", "javascript"]):
        data = json.loads(get("https://remoteok.com/api?" + urllib.parse.urlencode({"tag": tag})))
        jobs += [job("Remote OK", f"remoteok:{j['id']}", j.get("position", ""), j.get("company", ""),
                     j.get("location") or "Worldwide", j.get("url", ""), minutes_since(parse_iso(j.get("date"))),
                     strip_tags(j.get("description", ""))[:3000])
                 for j in data if isinstance(j, dict) and j.get("id")]
        time.sleep(2)
    return jobs


def src_wwr(cfg):
    feed = get("https://weworkremotely.com/categories/remote-front-end-programming-jobs.rss")
    jobs = []
    for item in feed.split("<item>")[1:]:
        tag = lambda t: html.unescape(re.search(rf"<{t}>(.*?)</{t}>", item, re.S).group(1)).strip() \
            if re.search(rf"<{t}>(.*?)</{t}>", item, re.S) else ""
        title = tag("title")
        company, _, role = title.partition(": ")
        link = (tag("link") or tag("guid")).split("?")[0]  # drop utm_* so the same job keeps one id
        pub = None
        try:
            pub = datetime.strptime(tag("pubDate"), "%a, %d %b %Y %H:%M:%S %z")
        except ValueError:
            pass
        jobs.append(job("We Work Remotely", f"wwr:{link}", role or title, company if role else "",
                        tag("region") or "Anywhere in the World", link, minutes_since(pub),
                        strip_tags(tag("description"))[:3000]))
    return jobs


def src_himalayas(cfg):
    jobs = []
    for q in cfg.get("api_queries", ["frontend", "react"]):
        # country=Egypt: only jobs that accept candidates in Egypt (worldwide or Egypt listed)
        data = json.loads(get("https://himalayas.app/jobs/api/search?" + urllib.parse.urlencode({"q": q, "country": "Egypt"})))
        for j in data.get("jobs", []):
            places = j.get("locationRestrictions") or []
            if places and not any(EGYPT.search(p) for p in places):
                continue  # restricted to countries that are not Egypt
            jobs.append(job("Himalayas", f"himalayas:{j['guid']}", j["title"], j.get("companyName", ""),
                            "Egypt" if places == ["Egypt"] else "Worldwide / open to Egypt", j.get("applicationLink") or j["guid"],
                            minutes_since(datetime.fromtimestamp(j["pubDate"], timezone.utc)) if j.get("pubDate") else 10 ** 6,
                            strip_tags(j.get("excerpt", ""))))
        time.sleep(1)
    return jobs


def src_jobicy(cfg):
    jobs = []
    for geo in ("anywhere", "emea"):
        data = json.loads(get(f"https://jobicy.com/api/jobs?count=50&industry=dev&geo={geo}"))
        jobs += [job("Jobicy", f"jobicy:{j['id']}", j.get("jobTitle", ""), j.get("companyName", ""), j.get("jobGeo", ""),
                     j.get("url", ""), minutes_since(parse_iso(j.get("pubDate"))),
                     strip_tags(j.get("jobExcerpt", "")) + " " + strip_tags(j.get("jobDescription", ""))[:3000])
                 for j in data.get("jobs", [])]
        time.sleep(1)
    return jobs


def src_telegram(cfg):
    jobs = []
    for ch in cfg.get("telegram_channels", []):
        page = get(f"https://t.me/s/{ch}", ua=UA)
        for block in page.split('class="tgme_widget_message_wrap')[1:]:
            post = re.search(r'data-post="([^"]+)"', block)
            body = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', block, re.S)
            when = re.search(r'<time datetime="([^"]+)"', block)
            if not (post and body):
                continue
            raw = re.sub(r"<br\s*/?>", "\n", body.group(1))
            lines = [l for l in (strip_tags(x) for x in raw.split("\n")) if l]
            if not lines:
                continue
            full = " ".join(lines)
            loc = "Egypt" if EGYPT.search(full) else ""
            jobs.append(job(f"Telegram @{ch}", f"tg:{post.group(1)}", lines[0][:120], "", loc,
                            f"https://t.me/{post.group(1)}", minutes_since(parse_iso(when.group(1)) if when else None),
                            full[:3000]))
        time.sleep(1)
    return jobs


SOURCES = {"linkedin": src_linkedin, "remotive": src_remotive, "remoteok": src_remoteok, "wwr": src_wwr,
           "himalayas": src_himalayas, "jobicy": src_jobicy, "telegram": src_telegram}


# ----------------------------------------------------------------------------------------------- filters
def is_egypt(j):
    return bool(EGYPT.search(j["location"]) or (j["source"] == "LinkedIn" and "Egypt" in j["details"]))


def keep(j, cfg, must, exclude, seen):
    if not j["id"] or j["id"] in seen or not j["title"]:
        return False
    max_age = cfg["sources"].get(source_key(j), {}).get("max_age_hours", cfg["posted_within_hours"]) * 60
    if j["age"] > max_age:
        return False
    if j["source"].startswith("Telegram"):
        # channel posts: the frontend words can be anywhere in the post; seniority check on the first line
        if not must.search(j["details"]) or not JOB_POST.search(j["details"]) or exclude.search(j["title"]):
            return False
    elif not must.search(j["title"]) or exclude.search(j["title"]):
        return False
    if NOT_ELIGIBLE.search(f"{j['location']} {j['details']}"):
        return False
    if j["source"] != "LinkedIn" and not j["source"].startswith("Telegram") and not is_egypt(j):
        if j["location"] and not OPEN_REGION.search(j["location"]):
            return False  # remote job limited to a region that does not include Egypt
    return True


def source_key(j):
    s = j["source"].lower()
    return {"we work remotely": "wwr", "remote ok": "remoteok"}.get(s, "telegram" if s.startswith("telegram") else s)


def job_message(j):
    flag = "🇪🇬 " if is_egypt(j) else ""
    where = j["location"] + (f" · {j['details']}" if j["source"] == "LinkedIn" else "")
    ago = ago_text(j["age"])
    lines = [f"{flag}🆕 <b>{html.escape(j['title'])}</b>"]
    if j["company"]:
        lines.append(f"🏢 {html.escape(j['company'])}")
    if where.strip():
        lines.append(f"📍 {html.escape(where)}")
    lines.append(f"🔎 via {html.escape(j['source'])}" + (f" · ⏱ {ago}" if ago else ""))
    lines.append(j["url"])
    return "\n".join(lines)


def send_telegram(token, chat_id, msg, silent=False):
    """Send one HTML message; returns True on success and logs Telegram's reason on failure.
    silent=True delivers it without a sound/vibration (used for the per-run status message)."""
    data = urllib.parse.urlencode({"chat_id": chat_id.strip(), "text": msg, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true",
                                   "disable_notification": "true" if silent else "false"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token.strip()}/sendMessage", data=data, timeout=30)
        return True
    except urllib.error.HTTPError as e:
        print(f"! telegram: {e} {e.read().decode('utf-8', 'replace')}")
    except Exception as e:
        print(f"! telegram: {e}")
    return False


def status_message(cfg, ran, failed, found, sent):
    try:
        from zoneinfo import ZoneInfo
        local = NOW.astimezone(ZoneInfo("Africa/Cairo"))
    except Exception:
        local = NOW + timedelta(hours=2)
    run_no = os.getenv("GITHUB_RUN_NUMBER", "")
    lines = [f"🤖 <b>Job Watcher ran</b>{f' #{run_no}' if run_no else ''} · {local:%H:%M} (Cairo)"]
    if cfg.get("_linkedin_report"):
        lines.append(f"🔎 LinkedIn: {cfg['_linkedin_report']}")
    others = [r for r in ran if not r.startswith("linkedin")]
    if others:
        lines.append("📡 " + ", ".join(others))
    if failed:
        lines.append("⚠️ Failed: " + ", ".join(failed))
    egypt = sum(1 for j in found if is_egypt(j))
    lines.append(f"✅ New jobs: {len(found)} (sent {sent}" + (f", 🇪🇬 {egypt}" if egypt else "") + ")"
                 if found else "😴 No new jobs this run")
    return "\n".join(lines)


# ----------------------------------------------------------------------------------------------- main
def main():
    cfg = load("config.json", {})
    seen = load("seen.json", {})
    state = load("state.json", {})
    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    dry = "--dry-run" in sys.argv or not (token and chat_id)
    only = next((a.split("=", 1)[1].split(",") for a in sys.argv if a.startswith("--only=")), None)
    must = re.compile(cfg["title_must_match"], re.I)
    exclude = re.compile(cfg["title_exclude"], re.I)

    cfg["_state"] = state
    collected, failed, ran = [], [], []
    for name, fn in SOURCES.items():
        scfg = cfg["sources"].get(name, {})
        if not scfg.get("enabled", False) or (only and name not in only):
            continue
        last = parse_iso(state.get(name, "")) if state.get(name) else None
        every = scfg.get("every_minutes", 0)
        if not only and last and minutes_since(last) < every:
            continue  # respect each site's polling limit (e.g. Remotive: max 4 times a day)
        try:
            got = fn(cfg)
            collected += got
            ran.append(f"{name}:{len(got)}")
            state[name] = NOW.isoformat()
        except RateLimited as e:
            # expected from time to time: no red run, and the source is retried on the next run
            print(f"::warning::{e} — will retry next run")
        except Exception as e:
            failed.append(name)
            print(f"! source {name} failed: {e}")

    found, ids = [], set()
    for j in collected:
        if j["id"] not in ids and keep(j, cfg, must, exclude, seen):
            ids.add(j["id"])
            found.append(j)

    # Egypt first, then newest; keep max_messages_per_run, then send oldest -> newest (newest = last message).
    found.sort(key=lambda j: (not is_egypt(j), j["age"]))
    batch = sorted(found[:cfg["max_messages_per_run"]], key=lambda j: -j["age"])
    sent, telegram_failed = 0, 0
    for j in batch:
        print(f"+ {'[EG] ' if is_egypt(j) else ''}[{ago_text(j['age'])}] [{j['source']}] {j['title']} | "
              f"{j['company']} | {j['location']} | {j['url']}")
        if not dry:
            if not send_telegram(token, chat_id, job_message(j)):
                telegram_failed += 1
                continue
            sent += 1
        seen[j["id"]] = NOW.date().isoformat()

    # Status after EVERY run (silent, no sound), so it is easy to see how often the bot runs and what it found.
    if not dry:
        if not send_telegram(token, chat_id, status_message(cfg, ran, failed, found, sent), silent=True):
            telegram_failed += 1

    cutoff = (NOW - timedelta(days=cfg["keep_seen_days"])).date().isoformat()
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    if not dry:
        save("seen.json", seen)
        save("state.json", state)
    print(f"sources={','.join(ran)} failed={','.join(failed) or '-'} matches={len(found)} sent={sent} dry_run={dry}")

    # In GitHub Actions, turn silent problems into a failed (red) run with a clear reason.
    if os.getenv("GITHUB_ACTIONS"):
        problems = []
        if dry:
            problems.append("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID secrets are missing or empty")
        if telegram_failed and sent == 0:
            problems.append("Telegram rejected every message (check the token, the chat id, and that you pressed Start)")
        if ran == [] and failed:
            problems.append(f"every source failed: {', '.join(failed)}")
        if problems:
            print("::error::" + " | ".join(problems))
            sys.exit(1)
        if failed:
            print(f"::warning::some sources failed this run: {', '.join(failed)}")


if __name__ == "__main__":
    main()
