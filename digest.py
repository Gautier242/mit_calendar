#!/usr/bin/env python3
"""MIT events digest: weekly + daily recap sent to Telegram, plus data for a static page.

Stdlib only. All I/O (HTTP get, Telegram send, site write) is injected so tests never
touch the network. Event text comes from third parties: it is sent to Telegram as plain
text (no parse_mode) and the page renders it with textContent only.
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

API = "https://calendar.mit.edu/api/2/events"
DAYS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
             "septembre", "octobre", "novembre", "décembre"]
TELEGRAM_LIMIT = 4096


def _safe_url(u):
    return u if isinstance(u, str) and u.startswith(("http://", "https://")) else None


def _names(filters, key):
    return [x.get("name") for x in (filters or {}).get(key, []) if x.get("name")]


def normalize(raw_events, start, end, tz):
    """Flatten raw API events into one dict per instance inside [start, end] (local dates)."""
    out = []
    for item in raw_events:
        try:
            ev = item["event"]
            title = ev["title"].strip()
            filters = ev.get("filters") or {}
            interests = _names(filters, "event_events_by_interest")
            types = _names(filters, "event_types")
            category = (interests or types or ["Other"])[0]
            for inst in ev.get("event_instances", []):
                i = inst["event_instance"]
                s = datetime.fromisoformat(i["start"]).astimezone(tz)
                if not (start <= s.date() <= end):
                    continue
                e = datetime.fromisoformat(i["end"]).astimezone(tz) if i.get("end") else None
                out.append({
                    "title": title,
                    "start": s,
                    "end": e,
                    "all_day": bool(i.get("all_day")),
                    "place": ev.get("location_name") or "",
                    "free": ev.get("free"),
                    "experience": ev.get("experience") or "",
                    "category": category,
                    "types": types,
                    "url": _safe_url(ev.get("localist_url")),
                    "ticket_url": _safe_url(ev.get("ticket_url")),
                })
        except (KeyError, TypeError, ValueError, AttributeError):
            continue  # fail safe: skip a malformed event, never invent values
    out.sort(key=lambda x: (x["start"], x["title"]))
    return out


def apply_filters(events, flt):
    inc = [k.lower() for k in flt.get("include_keywords", [])]
    exc = [k.lower() for k in flt.get("exclude_keywords", [])]
    exc_cat = {c.lower() for c in flt.get("exclude_categories", [])}
    kept = []
    for e in events:
        hay = " ".join([e["title"], e["category"], *e["types"]]).lower()
        if inc and not any(k in hay for k in inc):
            continue
        if any(k in hay for k in exc):
            continue
        if e["category"].lower() in exc_cat:
            continue
        kept.append(e)
    return kept


def fetch_events(start, days, get, max_pages=20, per_page=100):
    events = []
    for page in range(1, max_pages + 1):
        q = urllib.parse.urlencode({"start": start.isoformat(), "days": days, "pp": per_page, "page": page})
        data = get(f"{API}?{q}")
        events.extend(data.get("events", []))
        p = data.get("page") or {}
        if page >= int(p.get("total", 1)):
            break
    return events


def _hhmm(dt):
    return f"{dt.hour % 12 or 12}:{dt.minute:02d}{'am' if dt.hour < 12 else 'pm'}"


def _line(e):
    when = "toute la journée" if e["all_day"] else _hhmm(e["start"])
    bits = [f"{when}  {e['title']}"]
    meta = [m for m in (e["place"], "gratuit" if e["free"] else None,
                        "en ligne" if e["experience"] == "virtual" else None) if m]
    if meta:
        bits.append("   " + " | ".join(meta))
    link = e["ticket_url"] or e["url"]
    if link:
        bits.append("   " + link)
    return "\n".join(bits)


def _day_label(d):
    return f"{DAYS_FR[d.weekday()]} {d.day} {MONTHS_FR[d.month - 1]}"


def _count(n):
    return f"{n} événement{'s' if n > 1 else ''}"


def format_daily(events, day):
    if not events:
        return f"MIT, {_day_label(day)} : Aucun événement."
    return "\n\n".join([f"MIT, {_day_label(day)} : {_count(len(events))}"] + [_line(e) for e in events])


def format_weekly(events, monday):
    head = f"MIT, semaine du {_day_label(monday)} : {_count(len(events))}"
    if not events:
        return head.replace(": 0 événement", ": Aucun événement")
    blocks = [head]
    for offset in range(7):
        d = monday + timedelta(days=offset)
        day_events = [e for e in events if e["start"].date() == d]
        if day_events:
            blocks.append(f"== {_day_label(d)} ({len(day_events)}) ==\n\n" + "\n\n".join(_line(e) for e in day_events))
    return "\n\n".join(blocks)


def split_message(text, limit=TELEGRAM_LIMIT):
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # a single absurdly long line: hard cut
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = line if not cur else cur + "\n" + line
        if len(candidate) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = candidate
    parts.append(cur)
    return parts


def guard_ok(mode, now, tz, cfg):
    """Cron fires at two UTC times to cover daylight saving; only the one matching local time sends."""
    local = now.astimezone(tz)
    if mode == "daily":
        return local.hour == cfg["daily_hour"]
    if mode == "weekly":
        return local.weekday() == 4 and local.hour == cfg["weekly_hour"]
    return False


def _site_payload(events, now):
    return {"generated": now.isoformat(), "events": [{
        "title": e["title"], "start": e["start"].isoformat(),
        "end": e["end"].isoformat() if e["end"] else None, "all_day": e["all_day"],
        "place": e["place"], "free": e["free"], "category": e["category"],
        "url": e["url"], "ticket_url": e["ticket_url"]} for e in events]}


def run(mode, now, cfg, get, send, write_site, force=False):
    tz = ZoneInfo(cfg["timezone"])
    if not force and not guard_ok(mode, now, tz, cfg):
        return
    today = now.astimezone(tz).date()
    flt = cfg.get("filters", {})
    # Fetch first: if it raises, nothing is sent and the previous good page survives.
    horizon = 14
    all_events = apply_filters(normalize(fetch_events(today, horizon + 8, get), today, today + timedelta(days=horizon + 7), tz), flt)
    if mode == "daily":
        tomorrow = today + timedelta(days=1)  # sent the evening before
        text = format_daily([e for e in all_events if e["start"].date() == tomorrow], tomorrow)
    else:
        monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
        week = [e for e in all_events if monday <= e["start"].date() <= monday + timedelta(days=6)]
        text = format_weekly(week, monday)
    write_site(_site_payload([e for e in all_events if e["start"].date() <= today + timedelta(days=horizon)], now))
    for part in split_message(text):
        send(part)


def _http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "mit-calendar-digest"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _telegram_sender(token, chat_id):
    def send(text):
        body = urllib.parse.urlencode({"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}).encode()
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=body, timeout=30) as r:
            if r.status != 200:
                raise RuntimeError(f"telegram status {r.status}")
    return send


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["daily", "weekly"])
    ap.add_argument("--force", action="store_true", help="ignore the local-time guard")
    ap.add_argument("--dry-run", action="store_true", help="print instead of sending to Telegram")
    ap.add_argument("--site-dir", default="docs")
    a = ap.parse_args(argv)
    here = os.path.dirname(os.path.abspath(__file__))
    cfg = json.load(open(os.path.join(here, "config.json")))
    if a.dry_run:
        send = lambda t: print(t + "\n" + "-" * 40)
    else:
        send = _telegram_sender(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"])

    def write_site(payload):
        os.makedirs(os.path.join(here, a.site_dir), exist_ok=True)
        path = os.path.join(here, a.site_dir, "events.json")
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)

    run(a.mode, datetime.now(ZoneInfo("UTC")), cfg, _http_get, send, write_site, a.force)


if __name__ == "__main__":
    sys.exit(main())
