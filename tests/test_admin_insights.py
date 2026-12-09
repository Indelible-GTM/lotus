"""Staff insights from fake PostHog query results.
    .venv/bin/python -m unittest tests.test_admin_insights"""
import _env  # noqa: F401
import asyncio
import datetime
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from lotusid import insights
except ImportError: raise unittest.SkipTest("lotusid/ isn't in this tree")


READ_KEY = "posthog-read-secret"
ENV = {"LOTUS_POSTHOG_READ_KEY": READ_KEY, "LOTUS_POSTHOG_PROJECT": "42"}
NOW = datetime.datetime(2026, 12, 9, 3, tzinfo=datetime.timezone.utc)
DAYS = [f"2026-12-{day:02}" for day in range(2, 9)]
DAILY = (
    "day", "people", "answers", "turns", "missed", "unheard", "freezes", "held",
    "jobs_done", "jobs_failed", "jobs_stopped", "jobs_other", "p50", "p90",
)
PERSON = "day", "distinct_id", "answers", "turns", "missed", "unheard", "freezes", "p50"
CHARTS = (
    "band_0", "band_1", "band_2", "band_3", "band_4", "band_5",
    "room_phone", "room_browser", "room_board", "room_mac", "room_call", "room_other",
)


class FrozenDatetime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz)


def answer(columns, rows):
    return {
        "columns": list(columns),
        "results": [[row.get(name, None if name in ("p50", "p90") else 0) for name in columns] for row in rows],
    }


def person(id="known", created_at="2026-11-08", **setup):
    return {"id": id, "created_at": created_at, "voiceprint": False, "phone": False, "machine": None, **setup}


class InsightsRead(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clock = mock.patch.object(insights.datetime, "datetime", FrozenDatetime)
        clock.start()
        self.addCleanup(clock.stop)
        session = mock.patch.object(insights.aiohttp, "ClientSession")
        self.session = session.start()
        self.addCleanup(session.stop)
        self.post = mock.Mock()
        self.session.return_value.__aenter__.return_value.post = self.post

    def respond(self, daily=(), people=(), charts=None):
        responses = [
            self.response(answer(DAILY, daily)),
            self.response(answer(PERSON, people)),
            self.response(answer(CHARTS, [charts or {}])),
        ]
        self.post.side_effect = responses
        return responses[-1].__aenter__.return_value

    @staticmethod
    def response(body, status=200):
        request = mock.AsyncMock()
        response = request.__aenter__.return_value
        response.status = status
        response.json.return_value = body
        return request

    async def test_missing_key_or_project_makes_no_request(self):
        for env in ({}, {"LOTUS_POSTHOG_PROJECT": "42"}, {"LOTUS_POSTHOG_READ_KEY": READ_KEY}):
            with self.subTest(settings=tuple(env)):
                self.assertEqual(await insights.Insights(env).read([]), {"ok": False, "why": "no-key"})
        self.session.assert_not_called()

    async def test_non_200_logs_only_the_status(self):
        request = self.response({"error": f"bad key {READ_KEY}"}, status=403)
        self.post.return_value = request
        client = insights.Insights({**ENV, "LOTUS_POSTHOG_API": "https://example.test/custom/"})
        with self.assertLogs("lotusid", "WARNING") as logs:
            got = await client.read([])
        self.assertEqual(got, {"ok": False, "why": "posthog"})
        self.assertEqual(logs.output, ["WARNING:lotusid:insights: PostHog HTTP 403"])
        request.__aenter__.return_value.json.assert_not_called()
        args, kwargs = self.post.call_args
        self.assertEqual(args, ("https://example.test/custom/api/projects/42/query/",))
        self.assertEqual(kwargs["headers"], {"Authorization": f"Bearer {READ_KEY}"})
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["json"]["query"]["kind"], "HogQLQuery")

    async def test_bad_shapes_and_timeout(self):
        for body in (
            {"message": READ_KEY},
            {"columns": list(DAILY[:-1]), "results": []},
            {"columns": list(DAILY), "results": [["short row"]]},
            answer(DAILY, [{"day": DAYS[-1], "answers": 2, "p90": float("inf")}]),
        ):
            with self.subTest(body_type=type(body)):
                self.post.return_value = self.response(body)
                with self.assertLogs("lotusid", "WARNING") as logs:
                    got = await insights.Insights(ENV).read([])
                self.assertEqual(got, {"ok": False, "why": "posthog"})
                self.assertIn("200", logs.output[0])
                self.assertNotIn(READ_KEY, str(logs.output))

        async def slow_json():
            await asyncio.Event().wait()

        self.respond().json.side_effect = slow_json
        with mock.patch.object(insights, "READ_S", 0.05), self.assertLogs("lotusid", "WARNING") as logs:
            got = await insights.Insights(ENV).read([])
        self.assertEqual(got, {"ok": False, "why": "posthog"})
        self.assertIn("timed out", logs.output[0])

    async def test_empty_days_and_charts_are_zero_filled_in_pacific_time(self):
        self.respond(daily=[{"day": DAYS[-2], "turns": 1, "p50": 0, "p90": 0}])
        got = await insights.Insights(ENV).read([])
        self.assertTrue(got["ok"])
        self.assertEqual(got["days"], DAYS)
        self.assertEqual(got["daily"], [
            {
                "day": day, "answers": 0, "people": 0, "turns": int(day == DAYS[-2]), "held": 0, "missed": 0,
                "per100": None, "p50": None, "p90": None, "unheard": 0, "freezes": 0,
                "jobs": {"done": 0, "failed": 0, "stopped": 0, "other": 0},
            } for day in DAYS
        ])
        self.assertEqual([band["n"] for band in got["bands"]], [0] * 6)
        self.assertEqual(got["bands"][0]["label"], "Under 2 s")
        self.assertEqual(got["devices"], [])
        self.assertEqual(got["needs"], [])
        self.assertEqual(self.post.call_args.args[0], "https://us.posthog.com/api/projects/42/query/")
        json.dumps(got, allow_nan=False)

    async def test_queries_and_aggregates(self):
        self.respond(daily=[
            {"day": DAYS[-1], "answers": 8, "people": 3, "turns": 20, "held": 3, "missed": 2,
             "p50": 2350, "p90": 4890, "unheard": 2, "freezes": 1,
             "jobs_done": 4, "jobs_failed": 3, "jobs_stopped": 2, "jobs_other": 1},
        ], charts={"band_0": 1, "band_1": 2, "band_2": 3, "band_3": 1, "band_4": 0, "band_5": 1,
                   "room_phone": 2, "room_board": 4, "room_mac": 1})
        got = await insights.Insights(ENV).read([])
        daily, by_person, charts = [call.kwargs["json"]["query"]["query"] for call in self.post.call_args_list]
        for query in (daily, by_person, charts):
            self.assertIn("toDate(toTimeZone(timestamp, 'America/Los_Angeles'))", query)
            self.assertIn("timestamp > now() - INTERVAL 8 DAY", query)
            self.assertIn(f"BETWEEN toDate('{DAYS[0]}') AND toDate('{DAYS[-1]}')", query)
            self.assertIn("event = 'turn' AND properties.via IS NULL AND properties.outcome = 'said'", query)
            self.assertNotRegex(query.lower(), r"\bas\s+(over|last)\b")
        for query in (daily, by_person):
            self.assertIn(
                "countIf(event = 'missed_request' AND NOT coalesce((event = 'missed_request' "
                "AND properties.how = 'repeat' AND toString(properties.named) = 'false' "
                "AND toString(properties.woke) = 'false' AND properties.addressed IS NULL), false)) AS missed",
                query,
            )
        self.assertIn("uniqExactIf(distinct_id,", daily)
        self.assertIn("quantileIf(0.9)", daily)
        self.assertIn("quantileIf(0.5)", by_person)
        for low, high in ((2000, 3000), (3000, 4000), (4000, 5000), (5000, 8000)):
            self.assertIn(f"properties.audio)) >= {low} AND toFloatOrNull(toString(properties.audio)) < {high}", charts)
        self.assertIn("properties.audio)) < 2000", charts)
        self.assertIn("properties.audio)) >= 8000", charts)
        self.assertEqual(got["daily"][-1]["per100"], 15.4)
        self.assertEqual((got["daily"][-1]["p50"], got["daily"][-1]["p90"]), (2.4, 4.9))
        self.assertEqual(got["daily"][-1]["jobs"], {"done": 4, "failed": 3, "stopped": 2, "other": 1})
        self.assertEqual([band["n"] for band in got["bands"]], [1, 2, 3, 1, 0, 1])
        self.assertEqual(got["devices"], [{"room": "board", "n": 4}, {"room": "phone", "n": 2}, {"room": "mac", "n": 1}])

    async def test_grid_labels_sorting_anonymous_totals_and_funnel(self):
        self.respond(
            daily=[{"day": DAYS[-1], "answers": 30, "people": 2, "turns": 45, "missed": 4}],
            people=[
                {"day": DAYS[-1], "distinct_id": "unknown", "answers": 25, "turns": 30, "freezes": 4},
                {"day": DAYS[-1], "distinct_id": "active", "answers": 5, "turns": 5, "p50": 3900},
                {"day": DAYS[0], "distinct_id": "active", "answers": 7, "turns": 7, "p50": 1600},
                {"day": DAYS[-2], "distinct_id": "away", "answers": 2, "turns": 2},
                {"day": DAYS[-1], "distinct_id": "trouble", "turns": 10, "missed": 4, "freezes": 2},
            ],
        )
        got = await insights.Insights(ENV).read([
            person("away", "2026-11-10", machine="m2", phone=True),
            person("active", "2026-11-09", voiceprint=True, machine="m1"),
            person("off", "2026-11-07"),
            person("trouble", "2026-11-08"),
        ])
        self.assertEqual([(p["id"], p["label"], p["status"], p["note"]) for p in got["people"]], [
            ("trouble", "Person 2", "bad", "No answer in 10 turns"),
            ("active", "Person 3", "ok", ""),
            ("away", "Person 4", "ok", "Not used today"),
            ("off", "Person 1", "off", ""),
        ])
        self.assertEqual(got["people"][1]["answers"], [7, 0, 0, 0, 0, 0, 5])
        self.assertEqual(got["people"][1]["wait"], [1.6, 3.9])
        self.assertEqual(got["people"][1]["machine"], "m1")
        self.assertIsNone(got["people"][2]["wait"])
        self.assertEqual([(n["key"], n["person"], n["view"]) for n in got["needs"]], [
            ("silent", "trouble", "people"), ("freezes", "trouble", "people"), ("missed", None, "numbers"),
        ])
        self.assertEqual(got["needs"][0]["detail"], "10 turns over two days, none answered. 4 looked like real asks.")
        self.assertEqual(got["daily"][-1]["answers"], 30)
        self.assertEqual(got["daily"][-1]["people"], 2)
        self.assertNotIn("unknown", json.dumps(got))
        self.assertEqual([(x["step"], x["n"]) for x in got["funnel"]], [
            ("Signed up", 4), ("Got a machine", 2), ("Voiceprint", 1), ("Phone set up", 1),
            ("Had an answer", 2), ("Answered today", 1),
        ])

    async def test_person_rule_boundaries(self):
        cases = (
            ("silent", 0, 0, 9, 0, False),
            ("silent", 0, 0, 10, 0, True),
            ("silent", 0, 1, 10, 0, False),
            ("dropped", 9, 0, 0, 0, False),
            ("dropped", 10, 0, 0, 0, True),
            ("dropped", 10, 1, 1, 0, False),
            ("dropped", 27, 1, 1, 0, True),
            ("freezes", 0, 0, 0, 1, False),
            ("freezes", 0, 0, 0, 2, True),
        )
        for key, best, yesterday, turns, freezes, fires in cases:
            with self.subTest(key=key, best=best, yesterday=yesterday, turns=turns, freezes=freezes):
                self.respond(people=[
                    {"day": DAYS[-3], "distinct_id": "known", "answers": best, "turns": best, "freezes": 9},
                    {"day": DAYS[-2], "distinct_id": "known", "answers": yesterday, "turns": turns // 2,
                     "freezes": freezes // 2},
                    {"day": DAYS[-1], "distinct_id": "known", "turns": turns - turns // 2,
                     "freezes": freezes - freezes // 2},
                ])
                got = await insights.Insights(ENV).read([person()])
                keys = {need["key"] for need in got["needs"]}
                self.assertEqual(key in keys, fires)
                if key == "dropped" and best == 27:
                    self.assertEqual(got["needs"][0]["detail"], "27 answers on Sunday, 1 yesterday, none today.")

    async def test_global_rule_boundaries(self):
        for fires in (False, True):
            with self.subTest(fires=fires):
                self.respond(daily=[
                    {"day": DAYS[-3], "unheard": 10, "jobs_failed": 10},
                    {"day": DAYS[-2], "answers": 2, "p90": 3500, "unheard": int(fires)},
                    {"day": DAYS[-1], "answers": 18 if fires else 19, "missed": 1,
                     "p90": 5100 if fires else 5000, "jobs_failed": int(fires)},
                ])
                got = await insights.Insights(ENV).read([])
                self.assertEqual([need["key"] for need in got["needs"]],
                                 ["missed", "slow", "unheard", "jobs"] if fires else [])
                if fires:
                    self.assertIn("3.5 s yesterday", got["needs"][1]["detail"])
                    self.assertIn("the device left or played no sound", got["needs"][2]["detail"])

    async def test_a_wait_just_over_the_bar_still_counts_and_late_replies_are_taken_back(self):
        self.respond(daily=[{"day": DAYS[-1], "answers": 5, "p90": 5049}])
        got = await insights.Insights(ENV).read([])
        self.assertEqual([need["key"] for need in got["needs"]], ["slow"])   # 5.049 s is over 5, though it shows as 5.0
        self.assertEqual(got["daily"][-1]["p90"], 5.0)
        self.assertIn("properties.why = 'late'", insights._queries(DAYS)[0])

    async def test_cache_reuses_queries_for_concurrent_and_later_reads(self):
        self.respond()
        client = insights.Insights(ENV)
        reads = await asyncio.gather(*(client.read([]) for _ in range(4)))
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual(len({r["at"] for r in reads}), 1)
        next_read = await client.read([person(voiceprint=True)])
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual(next_read["funnel"][2], {"step": "Voiceprint", "n": 1})
        self.assertEqual(next_read["at"], reads[0]["at"])
        self.respond()
        with mock.patch.object(insights.time, "monotonic", return_value=client._expires):
            await client.read([])
        self.assertEqual(self.post.call_count, 6)


if __name__ == "__main__":
    unittest.main()
