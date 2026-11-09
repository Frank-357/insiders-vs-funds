"""Tests for ingestion/sec_download.py (CLO-33)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sec_download import (  # noqa: E402
    RateLimiter,
    RemoteFile,
    parse_zip_links,
    period_for,
)

# A trimmed-down copy of the shape of an SEC dataset page: a table of quarterly
# links, an absolute link, a duplicate, and non-zip links that must be ignored.
SAMPLE_PAGE = """
<html><body>
  <h1>Insider Transactions Data Sets</h1>
  <table>
    <tr><td><a href="/files/structureddata/data/insider-transactions-data-sets/2025q3_form345.zip">2025 Q3</a></td></tr>
    <tr><td><a href="/files/structureddata/data/insider-transactions-data-sets/2025q2_form345.zip">2025 Q2</a></td></tr>
    <tr><td><a href="https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/2025q1_form345.zip">2025 Q1</a></td></tr>
  </table>
  <a href="/files/structureddata/data/insider-transactions-data-sets/2025q3_form345.zip">duplicate</a>
  <a href="/files/aqfs.pdf">Field descriptions (PDF)</a>
  <a href="/data-research/readme.txt">readme</a>
  <a href="https://www.sec.gov/">home</a>
</body></html>
"""

BASE_URL = "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets"


def test_parse_zip_links_finds_every_zip_once():
    links = parse_zip_links(SAMPLE_PAGE, BASE_URL)
    assert [filename for _, filename in links] == [
        "2025q3_form345.zip",
        "2025q2_form345.zip",
        "2025q1_form345.zip",
    ]


def test_parse_zip_links_makes_urls_absolute():
    links = dict((filename, url) for url, filename in parse_zip_links(SAMPLE_PAGE, BASE_URL))
    assert links["2025q3_form345.zip"] == (
        "https://www.sec.gov/files/structureddata/data/"
        "insider-transactions-data-sets/2025q3_form345.zip"
    )


def test_parse_zip_links_ignores_non_zip():
    urls = [url for url, _ in parse_zip_links(SAMPLE_PAGE, BASE_URL)]
    assert all(url.endswith(".zip") for url in urls)
    assert not any("aqfs.pdf" in url or "readme.txt" in url for url in urls)


def test_parse_zip_links_on_empty_page():
    assert parse_zip_links("<html><body>nothing here</body></html>", BASE_URL) == []


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("2025q3_form345.zip", "2025q3"),
        ("2013q1_form13f.zip", "2013q1"),
        ("2024Q4_notes.zip", "2024q4"),
    ],
)
def test_period_for_quarterly_files(filename, expected):
    assert period_for(filename, "https://www.sec.gov/files/" + filename) == expected


def test_period_for_snapshot_falls_back_to_date():
    period = period_for("companyfacts.zip", "https://www.sec.gov/x/companyfacts.zip", today="2026-11-07")
    assert period == "2026-11-07"


def test_gcs_path_follows_the_team_convention():
    remote = RemoteFile(
        source="form345",
        url="https://www.sec.gov/files/2025q3_form345.zip",
        filename="2025q3_form345.zip",
        period="2025q3",
    )
    assert remote.gcs_path == "raw/form345/2025q3/2025q3_form345.zip"


def test_rate_limiter_spaces_requests_out():
    limiter = RateLimiter(rate=20.0)  # 50 ms apart
    import time

    start = time.monotonic()
    for _ in range(3):
        limiter.wait()
    elapsed = time.monotonic() - start
    # First call is free; the next two wait ~50 ms each.
    assert elapsed >= 0.09


def test_rate_limiter_rejects_bad_rate():
    with pytest.raises(ValueError):
        RateLimiter(rate=0)


# --- expected_body_bytes --------------------------------------------------
# Regression: SEC gzips .json responses, so Content-Length (compressed) does
# not match the decoded bytes requests gives us. Only check when undecoded.

from sec_download import expected_body_bytes  # noqa: E402


def test_expected_body_bytes_plain_response():
    assert expected_body_bytes({"Content-Length": "1234"}) == 1234


def test_expected_body_bytes_skips_compressed_response():
    headers = {"Content-Length": "219517", "Content-Encoding": "gzip"}
    assert expected_body_bytes(headers) is None


def test_expected_body_bytes_without_header():
    assert expected_body_bytes({}) is None


def test_expected_body_bytes_ignores_garbage():
    assert expected_body_bytes({"Content-Length": "not-a-number"}) is None


# --- period_for across the three SEC naming schemes -----------------------
# Regression (CLO-33 review): only quarterly names were recognised, so the 13F
# date-range files and the monthly FSN files landed under the download date and
# came back as "new" on every later run.

from sec_download import Manifest, ManifestEntry, manifest_key  # noqa: E402


@pytest.mark.parametrize(
    "filename,expected",
    [
        # 13F, published as a date range since 2024 (11 files on the page).
        ("01dec2024-28feb2025_form13f.zip", "01dec2024-28feb2025"),
        ("01jan2024-31mar2024_form13f.zip", "01jan2024-31mar2024"),
        ("01SEP2025-30NOV2025_form13f.zip", "01sep2025-30nov2025"),
        # FSN, monthly since 2021 (13 files on the page).
        ("2025_10_notes.zip", "2025m10"),
        ("2021_01_notes.zip", "2021m01"),
        ("2024_12_notes.zip", "2024m12"),
    ],
)
def test_period_for_non_quarterly_files(filename, expected):
    url = "https://www.sec.gov/files/structureddata/data/" + filename
    assert period_for(filename, url, today="2026-11-08") == expected


@pytest.mark.parametrize(
    "filename",
    [
        "2025q3_form345.zip",
        "01dec2024-28feb2025_form13f.zip",
        "2025_10_notes.zip",
    ],
)
def test_period_for_is_stable_across_days(filename):
    """A file that names its period must not move when the date changes."""
    url = "https://www.sec.gov/files/structureddata/data/" + filename
    assert period_for(filename, url, today="2026-11-08") == period_for(
        filename, url, today="2027-03-01"
    )


@pytest.mark.parametrize(
    "filename,url",
    [
        ("companyfacts.zip", "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"),
        ("company_tickers.json", "https://www.sec.gov/files/company_tickers.json"),
        ("company_tickers_exchange.json", "https://www.sec.gov/files/company_tickers_exchange.json"),
    ],
)
def test_period_for_real_snapshots_still_use_the_date(filename, url):
    """The three `daily` files carry no period, so the date is correct for them."""
    assert period_for(filename, url, today="2026-11-08") == "2026-11-08"


# --- manifest keys --------------------------------------------------------
# Regression (CLO-33 review): entries were keyed on the file name alone, so a
# new `daily` snapshot overwrote the record of the previous one.


def _entry(period, filename="companyfacts.zip", size=1):
    return ManifestEntry(
        source="daily",
        period=period,
        url="https://www.sec.gov/Archives/edgar/daily-index/xbrl/" + filename,
        filename=filename,
        bytes=size,
        sha256="0" * 64,
        downloaded_at_utc=period + "T00:00:00+00:00",
        gcs_uri="gs://bucket/raw/daily/{}/{}".format(period, filename),
    )


class _FakeBlob:
    def __init__(self, name, text=None):
        self.name = name
        self.text = text

    def exists(self):
        return self.text is not None

    def download_as_text(self):
        return self.text

    def upload_from_string(self, body, content_type=None):
        self.text = body


class _FakeBucket:
    def __init__(self, text=None):
        self.name = "fake-bucket"
        self.stored = _FakeBlob("manifests/daily.jsonl", text)

    def blob(self, name):
        return self.stored


def test_manifest_key_separates_snapshots_of_the_same_file():
    assert manifest_key("2026-11-08", "companyfacts.zip") != manifest_key(
        "2026-11-09", "companyfacts.zip"
    )


def test_manifest_keeps_every_daily_snapshot():
    bucket = _FakeBucket()
    manifest = Manifest(bucket, "daily")
    manifest.add(_entry("2026-11-08", size=100))
    manifest.add(_entry("2026-11-09", size=200))
    manifest.save()

    assert len(bucket.stored.text.strip().splitlines()) == 2

    reloaded = Manifest(_FakeBucket(bucket.stored.text), "daily")
    reloaded.load()
    for period, size in (("2026-11-08", 100), ("2026-11-09", 200)):
        remote = RemoteFile(
            source="daily",
            url="https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip",
            filename="companyfacts.zip",
            period=period,
        )
        found = reloaded.get(remote)
        assert found is not None and found.bytes == size


def test_manifest_miss_when_the_period_is_new():
    """Today's snapshot is not 'already present' just because last week's is."""
    manifest = Manifest(_FakeBucket(), "daily")
    manifest.add(_entry("2026-11-08"))
    today = RemoteFile(
        source="daily",
        url="https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip",
        filename="companyfacts.zip",
        period="2026-11-09",
    )
    assert manifest.get(today) is None


# --- field documentation (CLO-34 step 4) ----------------------------------
# Both dataset pages link their own readme next to a site-wide footer PDF that
# has nothing to do with the data, so extension alone is not enough.

from sec_download import (  # noqa: E402
    DOC_PERIOD,
    parse_doc_links,
    period_from_name,
)

PAGE_WITH_DOCS = """
<html><body>
  <a href="/files/structureddata/data/insider-transactions-data-sets/2025q3_form345.zip">2025 Q3</a>
  <a href="/files/insider_transactions_readme.pdf">Insiders Transactions (PDF)</a>
  <a href="/files/ocoo01-excess-pers-prop-guidance.pdf">SEC Excess Personal Property Guidance</a>
  <a href="/data-research/standard-taxonomies">Taxonomies</a>
</body></html>
"""


def test_parse_doc_links_finds_the_readme():
    links = parse_doc_links(PAGE_WITH_DOCS, BASE_URL)
    assert [filename for _, filename in links] == ["insider_transactions_readme.pdf"]


def test_parse_doc_links_ignores_the_site_footer_pdf():
    urls = [url for url, _ in parse_doc_links(PAGE_WITH_DOCS, BASE_URL)]
    assert not any("excess-pers-prop" in url for url in urls)


def test_parse_doc_links_ignores_the_data_files():
    urls = [url for url, _ in parse_doc_links(PAGE_WITH_DOCS, BASE_URL)]
    assert not any(url.endswith(".zip") for url in urls)


def test_docs_land_in_their_own_directory():
    remote = RemoteFile(
        source="form345",
        url="https://www.sec.gov/files/insider_transactions_readme.pdf",
        filename="insider_transactions_readme.pdf",
        period=DOC_PERIOD,
    )
    assert remote.gcs_path == "raw/form345/_docs/insider_transactions_readme.pdf"


# --- period_from_name -----------------------------------------------------
# Lets the caller tell "this is the 2025q3 file" from "this file says nothing",
# which is what stops undated dataset files from being filed under today.


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("2025q3_form345.zip", "2025q3"),
        ("01dec2024-28feb2025_form13f.zip", "01dec2024-28feb2025"),
        ("2025_10_notes.zip", "2025m10"),
    ],
)
def test_period_from_name_reads_the_period(filename, expected):
    assert period_from_name(filename, "https://www.sec.gov/files/" + filename) == expected


@pytest.mark.parametrize(
    "filename,url",
    [
        ("companyfacts.zip", "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"),
        ("company_tickers.json", "https://www.sec.gov/files/company_tickers.json"),
        ("something_new_form345.zip", "https://www.sec.gov/files/something_new_form345.zip"),
    ],
)
def test_period_from_name_is_none_when_the_name_says_nothing(filename, url):
    assert period_from_name(filename, url) is None
