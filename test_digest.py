import json
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

import digest

TZ = ZoneInfo("America/New_York")


def raw(title, day, start="09:00", end="10:00", interest="Arts", etype="Lecture", **kw):
    ev = {
        "title": title,
        "localist_url": f"https://calendar.mit.edu/event/{title.lower().replace(' ', '-')}",
        "location_name": kw.get("place", "Building 10"),
        "free": kw.get("free", True),
        "experience": kw.get("experience", "inperson"),
        "ticket_url": kw.get("ticket_url"),
        "filters": {
            "event_events_by_interest": [{"name": interest}] if interest else [],
            "event_types": [{"name": etype}] if etype else [],
        },
        "event_instances": [
            {"event_instance": {"start": f"{day}T{start}:00-05:00", "end": f"{day}T{end}:00-05:00", "all_day": False}}
        ],
    }
    return {"event": ev}


class NormalizeTests(unittest.TestCase):
    def test_keeps_only_instances_in_range(self):
        r = raw("A", "2026-12-09")
        r["event"]["event_instances"].append(
            {"event_instance": {"start": "2026-12-20T09:00:00-05:00", "end": None, "all_day": False}}
        )
        out = digest.normalize([r], date(2026, 12, 9), date(2026, 12, 9), TZ)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["start"].date(), date(2026, 12, 9))

    def test_category_prefers_interest_then_type_then_other(self):
        a = digest.normalize([raw("A", "2026-12-09")], date(2026, 12, 9), date(2026, 12, 9), TZ)[0]
        b = digest.normalize([raw("B", "2026-12-09", interest=None)], date(2026, 12, 9), date(2026, 12, 9), TZ)[0]
        c = digest.normalize([raw("C", "2026-12-09", interest=None, etype=None)], date(2026, 12, 9), date(2026, 12, 9), TZ)[0]
        self.assertEqual((a["category"], b["category"], c["category"]), ("Arts", "Lecture", "Other"))

    def test_rejects_non_http_urls(self):
        r = raw("X", "2026-12-09", ticket_url="javascript:alert(1)")
        r["event"]["localist_url"] = "javascript:alert(1)"
        e = digest.normalize([r], date(2026, 12, 9), date(2026, 12, 9), TZ)[0]
        self.assertIsNone(e["ticket_url"])
        self.assertIsNone(e["url"])

    def test_malformed_event_is_skipped_not_fatal(self):
        out = digest.normalize([{"event": {"title": "bad"}}, {}], date(2026, 12, 9), date(2026, 12, 9), TZ)
        self.assertEqual(out, [])


class FilterTests(unittest.TestCase):
    def test_exclude_and_include_keywords(self):
        evs = digest.normalize(
            [raw("Space talk", "2026-12-09"), raw("Cooking class", "2026-12-09")],
            date(2026, 12, 9), date(2026, 12, 9), TZ,
        )
        self.assertEqual([e["title"] for e in digest.apply_filters(evs, {"include_keywords": ["space"]})], ["Space talk"])
        self.assertEqual([e["title"] for e in digest.apply_filters(evs, {"exclude_keywords": ["cooking"]})], ["Space talk"])
        self.assertEqual(len(digest.apply_filters(evs, {})), 2)


class FormatTests(unittest.TestCase):
    def evs(self):
        return digest.normalize(
            [raw("Late", "2026-12-09", "18:00", "19:00"), raw("Early", "2026-12-09", "08:30", "09:30", free=False)],
            date(2026, 12, 9), date(2026, 12, 9), TZ,
        )

    def test_daily_lists_sorted_by_time_with_count(self):
        txt = digest.format_daily(self.evs(), date(2026, 12, 9))
        self.assertIn("2 événements", txt)
        self.assertLess(txt.index("Early"), txt.index("Late"))
        self.assertIn("8:30", txt)

    def test_daily_empty(self):
        self.assertIn("Aucun événement", digest.format_daily([], date(2026, 12, 9)))

    def test_weekly_groups_by_day(self):
        evs = digest.normalize(
            [raw("Mon", "2026-12-14"), raw("Tue", "2026-12-15")], date(2026, 12, 14), date(2026, 12, 20), TZ
        )
        txt = digest.format_weekly(evs, date(2026, 12, 14))
        self.assertLess(txt.index("Mon"), txt.index("Tue"))
        self.assertIn("lundi 14", txt)

    def test_split_respects_telegram_limit_and_line_boundaries(self):
        lines = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
        parts = digest.split_message(lines, limit=4096)
        self.assertTrue(all(len(p) <= 4096 for p in parts))
        self.assertEqual("\n".join(parts), lines)


class FetchTests(unittest.TestCase):
    def test_pages_until_done_and_is_bounded(self):
        calls = []

        def get(url):
            calls.append(url)
            page = len(calls)
            return {"events": [raw(f"E{page}", "2026-12-09")], "page": {"current": page, "total": 99}}

        out = digest.fetch_events(date(2026, 12, 9), 1, get, max_pages=3)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(out), 3)

    def test_stops_at_last_page(self):
        def get(url):
            return {"events": [raw("E", "2026-12-09")], "page": {"current": 1, "total": 1}}

        self.assertEqual(len(digest.fetch_events(date(2026, 12, 9), 1, get)), 1)


class GuardTests(unittest.TestCase):
    def test_daily_runs_only_at_local_18(self):
        winter = datetime(2026, 12, 9, 23, 5, tzinfo=ZoneInfo("UTC"))  # 18:05 EST
        summer = datetime(2026, 7, 9, 22, 5, tzinfo=ZoneInfo("UTC"))  # 18:05 EDT
        wrong = datetime(2026, 12, 9, 22, 5, tzinfo=ZoneInfo("UTC"))  # 17:05 EST
        cfg = {"daily_hour": 18, "weekly_hour": 17}
        self.assertTrue(digest.guard_ok("daily", winter, TZ, cfg))
        self.assertTrue(digest.guard_ok("daily", summer, TZ, cfg))
        self.assertFalse(digest.guard_ok("daily", wrong, TZ, cfg))

    def test_weekly_only_friday_17(self):
        fri = datetime(2026, 12, 11, 22, 0, tzinfo=ZoneInfo("UTC"))  # Fri 17:00 EST
        thu = datetime(2026, 12, 10, 22, 0, tzinfo=ZoneInfo("UTC"))
        cfg = {"daily_hour": 7, "weekly_hour": 17}
        self.assertTrue(digest.guard_ok("weekly", fri, TZ, cfg))
        self.assertFalse(digest.guard_ok("weekly", thu, TZ, cfg))


class RunTests(unittest.TestCase):
    CFG = {"timezone": "America/New_York", "daily_hour": 18, "weekly_hour": 17, "filters": {}}

    def test_daily_sends_tomorrows_events_and_writes_site_json(self):
        sent, written = [], {}

        def get(url):
            return {"events": [raw("Today talk", "2026-12-09"), raw("Tomorrow talk", "2026-12-10")],
                    "page": {"current": 1, "total": 1}}

        now = datetime(2026, 12, 9, 23, 5, tzinfo=ZoneInfo("UTC"))  # Wed 18:05 Boston
        digest.run("daily", now, self.CFG, get, sent.append, lambda d: written.update(d), force=False)
        self.assertEqual(len(sent), 1)
        self.assertIn("Tomorrow talk", sent[0])
        self.assertNotIn("Today talk", sent[0])
        self.assertIn("jeudi 10 décembre", sent[0])
        self.assertIn("events", written)

    def test_guard_blocks_send_but_force_overrides(self):
        sent = []

        def get(url):
            return {"events": [], "page": {"current": 1, "total": 1}}

        now = datetime(2026, 12, 9, 3, 0, tzinfo=ZoneInfo("UTC"))
        digest.run("daily", now, self.CFG, get, sent.append, lambda d: None, force=False)
        self.assertEqual(sent, [])
        digest.run("daily", now, self.CFG, get, sent.append, lambda d: None, force=True)
        self.assertEqual(len(sent), 1)

    def test_fetch_failure_sends_nothing_and_raises(self):
        sent = []

        def get(url):
            raise OSError("down")

        now = datetime(2026, 12, 9, 23, 5, tzinfo=ZoneInfo("UTC"))
        with self.assertRaises(OSError):
            digest.run("daily", now, self.CFG, get, sent.append, lambda d: None, force=False)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
