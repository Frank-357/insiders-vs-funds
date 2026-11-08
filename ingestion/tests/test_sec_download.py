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
