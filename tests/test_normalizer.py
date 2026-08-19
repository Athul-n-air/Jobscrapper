from app.findings import Report, Severity
from app.ingestion.remoteok import RemoteOKSource
from app.ingestion.wwr_rss import WWRRssSource


def make_report() -> Report:
    return Report(run_id="test")


class TestRemoteOKParse:
    def test_skips_legal_notice_blob(self):
        raw = [
            {"legal": "API Terms of Service..."},
            {"id": "1", "position": "Backend Engineer", "company": "Acme", "url": "https://x/1"},
        ]
        listings = RemoteOKSource().parse(raw, make_report())
        assert len(listings) == 1
        assert listings[0].title == "Backend Engineer"

    def test_missing_date_does_not_crash_and_logs_finding(self):
        raw = [{"id": "1", "position": "Engineer", "company": "Acme", "url": "https://x/1", "date": "not-a-date"}]
        report = make_report()
        listings = RemoteOKSource().parse(raw, report)
        assert len(listings) == 1
        assert listings[0].posted_at is None
        assert any(f.code == "date_parse_failed" for f in report.findings)

    def test_missing_optional_fields_degrade_to_none_not_crash(self):
        raw = [{"id": "1", "position": "Engineer", "company": "Acme", "url": "https://x/1"}]
        listings = RemoteOKSource().parse(raw, make_report())
        assert listings[0].location is None
        assert listings[0].tags == []
        assert listings[0].salary is None

    def test_unexpected_top_level_shape_reports_critical_and_returns_empty(self):
        report = make_report()
        listings = RemoteOKSource().parse({"not": "a list"}, report)
        assert listings == []
        assert any(f.severity == Severity.CRITICAL for f in report.findings)

    def test_one_bad_record_does_not_drop_the_batch(self):
        # salary_min as a non-numeric value breaks _format_salary's f-string
        # formatting for that one record; the rest of the batch must survive.
        raw = [
            {"id": "1", "position": "Good", "company": "Acme", "url": "https://x/1"},
            {"id": "2", "position": "Bad", "company": "Acme", "url": "https://x/2", "salary_min": "not-a-number"},
        ]
        report = make_report()
        listings = RemoteOKSource().parse(raw, report)
        titles = {l.title for l in listings}
        assert "Good" in titles
        assert any(f.code == "record_skipped" for f in report.findings)

    def test_repairs_mojibake_and_logs_finding(self):
        # Genuine double-encoded UTF-8 for "Ribeirão Preto" as served by
        # RemoteOK for some non-Latin listings.
        mangled = "RibeirÃ£o Preto"
        raw = [{"id": "1", "position": "Engineer", "company": "Acme", "url": "https://x/1", "location": mangled}]
        report = make_report()
        listings = RemoteOKSource().parse(raw, report)
        assert listings[0].location == "Ribeirão Preto"
        assert any(f.code == "encoding_repaired" for f in report.findings)


WWR_FEED_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>WWR</title><link>https://weworkremotely.com/remote-jobs.rss</link>
<description>d</description>
{items}
</channel></rss>"""

WELL_FORMED_ITEM = """<item>
  <title>Acme Inc: Backend Engineer</title>
  <region>Anywhere</region>
  <category>Programming</category>
  <type>Full-Time</type>
  <pubDate>Wed, 19 Aug 2026 07:30:41 +0000</pubDate>
  <guid>https://weworkremotely.com/remote-jobs/acme-backend</guid>
  <link>https://weworkremotely.com/remote-jobs/acme-backend</link>
</item>"""

NO_SEPARATOR_ITEM = """<item>
  <title>Just A Title With No Separator</title>
  <region>Anywhere</region>
  <category>Programming</category>
  <type>Full-Time</type>
  <pubDate>Wed, 19 Aug 2026 07:30:41 +0000</pubDate>
  <guid>https://weworkremotely.com/remote-jobs/no-sep</guid>
  <link>https://weworkremotely.com/remote-jobs/no-sep</link>
</item>"""


class TestWWRRssParse:
    def test_splits_company_and_title_on_colon(self):
        feed = WWR_FEED_TEMPLATE.format(items=WELL_FORMED_ITEM)
        listings = WWRRssSource().parse(feed, make_report())
        assert len(listings) == 1
        assert listings[0].company == "Acme Inc"
        assert listings[0].title == "Backend Engineer"

    def test_missing_separator_falls_back_instead_of_crashing(self):
        feed = WWR_FEED_TEMPLATE.format(items=NO_SEPARATOR_ITEM)
        report = make_report()
        listings = WWRRssSource().parse(feed, report)
        assert len(listings) == 1
        assert listings[0].company == "Unknown"
        assert listings[0].title == "Just A Title With No Separator"
        assert any(f.code == "title_format_unexpected" for f in report.findings)

    def test_empty_feed_returns_empty_list_not_crash(self):
        feed = WWR_FEED_TEMPLATE.format(items="")
        listings = WWRRssSource().parse(feed, make_report())
        assert listings == []

    def test_malformed_xml_reports_error_not_crash(self):
        report = make_report()
        listings = WWRRssSource().parse("<rss><channel><item><title>broken", report)
        assert listings == []
        assert any(f.code == "malformed_feed" for f in report.findings)
