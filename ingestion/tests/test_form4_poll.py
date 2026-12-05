"""CLO-43: ingestion.form4.poll without network or database (fake SEC session, fake connection)."""
from datetime import date

from ingestion.form4 import poll

FEED = """<?xml version="1.0" encoding="ISO-8859-1" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>4 - Cook Timothy D (0001214128) (Reporting)</title>
 <link href="https://www.sec.gov/Archives/edgar/data/1214128/000032019326000001/0000320193-26-000001-index.htm"/>
 <updated>2026-11-16T16:05:21-05:00</updated>
 <id>urn:tag:sec.gov,2008:accession-number=0000320193-26-000001</id></entry>
<entry><title>4 - Apple Inc. (0000320193) (Issuer)</title>
 <updated>2026-11-16T16:05:21-05:00</updated>
 <id>urn:tag:sec.gov,2008:accession-number=0000320193-26-000001</id></entry>
<entry><title>4/A - Foo Corp (0000000042) (Issuer)</title>
 <updated>2026-11-16T15:00:00-05:00</updated>
 <id>urn:tag:sec.gov,2008:accession-number=0000000042-26-000009</id></entry>
<entry><title>424B2 - Bank (0000000077) (Filer)</title>
 <updated>2026-11-16T15:00:00-05:00</updated>
 <id>urn:tag:sec.gov,2008:accession-number=0000000077-26-000001</id></entry>
</feed>"""

IDX = """Form Type   Company Name      CIK         Date Filed  File Name
---------------------------------------------------------------------
4           Apple Inc.        320193      20261116    edgar/data/320193/0000320193-26-000001.txt
4           Cook Timothy D    1214128     20261116    edgar/data/1214128/0000320193-26-000001.txt
4/A         Foo Corp          42          20261116    edgar/data/42/0000000042-26-000009.txt
10-K        Foo Corp          42          20261116    edgar/data/42/0000000042-26-000010.txt
"""


def test_parse_feed_filters_forms_and_dedupes_prefers_issuer():
    rows = {r["accession"]: r for r in poll.parse_feed(FEED)}
    assert set(rows) == {"0000320193-26-000001", "0000000042-26-000009"}
    assert rows["0000320193-26-000001"]["cik"] == "0000320193"           # issuer row, zero-padded
    assert rows["0000000042-26-000009"]["form"] == "4/A"


def test_parse_daily_index_and_url():
    rows = {r["accession"]: r for r in poll.parse_daily_index(IDX)}
    assert set(rows) == {"0000320193-26-000001", "0000000042-26-000009"}
    assert rows["0000320193-26-000001"]["filing_date"] == date(2026, 11, 16)
    assert poll.daily_index_url(date(2026, 11, 16)).endswith("/2026/QTR4/form.20261116.idx")


class _Resp:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class FakeSec:
    def get(self, url):
        return _Resp({"directory": {"item": [{"name": "xslF345X06", "type": "dir"},
                                             {"name": "0000320193-26-000001-index.htm"},
                                             {"name": "wk-form4_1.xml"}]}})


def test_raw_xml_url_skips_rendered_dir():
    url = poll.raw_xml_url(FakeSec(), "0000320193", "0000320193-26-000001")
    assert url == "https://www.sec.gov/Archives/edgar/data/320193/000032019326000001/wk-form4_1.xml"


class FakeConn:
    def __init__(self, have):
        self.have = set(have)

    def cursor(self):
        conn = self

        class C:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, args):
                self.rows = [(a,) for a in args if a in conn.have]

            def fetchall(self):
                return self.rows
        return C()

    def commit(self):
        pass


def test_run_skips_loaded_counts_failures_and_keeps_going(monkeypatch):
    items = poll.parse_feed(FEED)
    seen = []

    def fake_ingest(conn, sec, item):
        seen.append(item["accession"])
        if item["form"] == "4/A":
            raise ValueError("bad xml")
        return "inserted"

    monkeypatch.setattr(poll, "ingest", fake_ingest)
    s = poll.run(FakeConn(have=[]), None, items, pass_name="feed")
    assert (s["inserted"], s["failed"], s["already_loaded"], s["overflow"]) == (1, 1, 0, True)
    assert len(seen) == 2 and s["feed_newest_accepted"].startswith("2026-11-16T16:05:21")

    seen.clear()
    s = poll.run(FakeConn(have=["0000320193-26-000001"]), None, items, pass_name="feed")
    assert seen == ["0000000042-26-000009"] and s["already_loaded"] == 1


def test_overflow_flag_when_full_page_has_nothing_known(monkeypatch):
    monkeypatch.setattr(poll, "ingest", lambda *a: "inserted")
    items = [{"accession": f"0000000001-26-{i:06d}", "form": "4", "cik": "0000000001",
              "accepted": "2026-11-16T16:00:00-05:00"} for i in range(100)]
    assert poll.run(FakeConn(have=[]), None, items, pass_name="feed")["overflow"] is True
    assert poll.run(FakeConn(have=[items[0]["accession"]]), None, items, pass_name="feed")["overflow"] is False
