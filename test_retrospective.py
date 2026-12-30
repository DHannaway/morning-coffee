"""Check review date selection and cited discovery without API calls."""
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from article_research import (
    edition_context, review_search_batches, retrieve_review_headlines,
    shortlist_articles, _search_review_batch,
)
from generate import load_settings, build_script

UK = ZoneInfo("Europe/London")


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.settings = load_settings()

    def test_dates(self):
        self.assertEqual(edition_context(datetime(2026, 12, 30, 6, tzinfo=UK))["kind"], "daily")
        self.assertEqual(edition_context(datetime(2026, 12, 31, 6, tzinfo=UK)), {
            "kind": "year_in_review", "start": "2026-01-01", "end": "2026-12-31",
            "label": "year in review",
        })
        self.assertEqual(edition_context(datetime(2027, 1, 3, 6, tzinfo=UK)), {
            "kind": "week_in_review", "start": "2026-12-28", "end": "2027-01-03",
            "label": "week in review",
        })
        self.assertEqual(edition_context(datetime(2028, 12, 31, 6, tzinfo=UK))["kind"], "year_in_review")
        # In summer, the UK calendar can be a day ahead of UTC.
        self.assertEqual(edition_context(datetime(2027, 7, 3, 23, 30, tzinfo=timezone.utc))["kind"],
                         "week_in_review")

    def test_month_end_dates_and_precedence(self):
        # February in both common and leap years, 30- and 31-day months.
        # 31 January 2027 is Sunday: month review takes precedence.
        for year, month, last in ((2027, 1, 31), (2027, 2, 28), (2028, 2, 29),
                                  (2027, 4, 30), (2027, 11, 30)):
            now = datetime(year, month, last, 6, tzinfo=UK)
            self.assertEqual(edition_context(now), {
                "kind": "month_in_review", "start": f"{year}-{month:02d}-01",
                "end": f"{year}-{month:02d}-{last:02d}", "label": "month in review",
            })
            self.assertNotEqual(edition_context(now.replace(day=last - 1))["kind"],
                                "month_in_review")
        self.assertEqual(edition_context(datetime(2027, 1, 30, 23, 30, tzinfo=timezone.utc))["kind"],
                         "daily")
        self.assertEqual(edition_context(datetime(2027, 7, 30, 23, 30, tzinfo=timezone.utc))["kind"],
                         "month_in_review")
        self.assertEqual(edition_context(datetime(2027, 12, 31, 6, tzinfo=UK))["kind"],
                         "year_in_review")

    def test_month_search_batches(self):
        monthly = edition_context(datetime(2028, 2, 29, 6, tzinfo=UK))
        batches = review_search_batches(monthly, self.settings)
        self.assertEqual([(b[1], b[2]) for b in batches], [
            ("2028-02-01", "2028-02-15"), ("2028-02-16", "2028-02-29"),
        ])
        self.assertTrue(all("uk news" in b[3] and "cybersecurity" in b[3] for b in batches))

    def test_batches(self):
        annual = edition_context(datetime(2026, 12, 31, 6, tzinfo=UK))
        batches = review_search_batches(annual, self.settings)
        self.assertEqual([(b[1], b[2]) for b in batches], [
            ("2026-01-01", "2026-03-31"), ("2026-04-01", "2026-06-30"),
            ("2026-07-01", "2026-09-30"), ("2026-10-01", "2026-12-31"),
        ])
        weekly = edition_context(datetime(2027, 1, 3, 6, tzinfo=UK))
        self.assertTrue(all(b[1:3] == ("2026-12-28", "2027-01-03")
                            for b in review_search_batches(weekly, self.settings)))
        self.assertEqual(review_search_batches({"kind": "daily"}, self.settings), [])

    def test_search_uses_only_url_citations(self):
        good = Obj(type="url_citation", title="A reported event", url="https://www.bbc.co.uk/news/example")
        bad = Obj(type="url_citation", title="Not an approved source", url="https://bbc.co.uk.evil.example/news")
        client = Mock()
        client.responses.create.return_value = Obj(output=[
            Obj(type="web_search_call"),
            Obj(type="message", content=[Obj(type="output_text", annotations=[good, good, bad])]),
        ])
        leads = _search_review_batch(client, ("Q1", "2026-01-01", "2026-03-31", "uk news"), "2026-12-31")
        self.assertEqual([lead["url"] for lead in leads], [good.url])
        kwargs = client.responses.create.call_args.kwargs
        self.assertEqual(kwargs["tools"][0]["type"], "web_search")
        self.assertEqual(json.loads(kwargs["input"])["coverage_start"], "2026-01-01")

    def test_year_keeps_every_quarter_in_shortlist(self):
        annual = edition_context(datetime(2026, 12, 31, 6, tzinfo=UK))
        def fake_search(client, batch, as_of):
            return [{"group": batch[0], "title": f"{batch[0]} lead {i}",
                     "url": f"https://bbc.co.uk/news/{batch[1]}-{i}",
                     "published_utc": "Unspecified"} for i in range(10)]
        client = Mock()
        with patch("article_research._search_review_batch", side_effect=fake_search):
            leads = retrieve_review_headlines(client, datetime(2026, 12, 31, 6, tzinfo=UK),
                                              annual, self.settings)
        self.assertEqual(len(leads), 40)
        client.responses.create.return_value = Obj(output_text=json.dumps({"ids": list(range(40, 16, -1))}))
        selected = shortlist_articles(client, leads, self.settings, annual)
        self.assertEqual(len(selected), 24)
        self.assertEqual(len({h["group"] for h in selected}), 4)
        self.assertIn("2026-01-01", json.loads(client.responses.create.call_args.kwargs["input"])["date_scope"])

    def test_review_writer_prompt_and_daily_unchanged(self):
        # Use fake model output sufficient to satisfy existing length/citation checks.
        client = Mock()
        client.responses.create.return_value = Obj(output_text=json.dumps({
            "script": " ".join(["Verified fact."] * 400), "source_ids": [1, 2, 3],
        }))
        articles = [{"id": i, "article_text": "Example"} for i in range(1, 4)]
        for month, day, expected in ((12, 30, "daily"), (12, 31, "year_in_review"),
                                     (1, 31, "month_in_review"), (1, 3, "week_in_review")):
            year = 2026 if month == 12 else 2027
            build_script(client, datetime(year, month, day, 6, tzinfo=UK), None, articles, self.settings)
            kwargs = client.responses.create.call_args.kwargs
            self.assertEqual(json.loads(kwargs["input"])["edition"]["kind"], expected)
            self.assertEqual("SPECIAL EDITION" in kwargs["instructions"], expected != "daily")


if __name__ == "__main__":
    unittest.main()
