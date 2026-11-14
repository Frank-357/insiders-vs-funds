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


# --- download_to_temp: a body that breaks mid-stream ----------------------
# CLO-35: SEC reset the connection partway through 2016q1_notes.zip on two runs
# in a row. request_with_retry only covers getting the response, so the break
# surfaced while iterating the body and killed a 27 GB download at file 52/80.

import hashlib  # noqa: E402

import requests  # noqa: E402

from sec_download import RETRY_STATUS, RemoteFile, download_to_temp  # noqa: E402

BODY = b"x" * 2500


class FakeResponse:
    """Hands out `BODY` in chunks, optionally breaking partway through."""

    status_code = 200

    def __init__(self, break_at=None, content_length=len(BODY)):
        self.break_at = break_at
        self.headers = {} if content_length is None else {"Content-Length": str(content_length)}
        self.closed = False

    def iter_content(self, chunk_size):
        sent = 0
        for start in range(0, len(BODY), 1000):
            if self.break_at is not None and sent >= self.break_at:
                raise requests.exceptions.ChunkedEncodingError("Connection broken: reset by peer")
            chunk = BODY[start:start + 1000]
            sent += len(chunk)
            yield chunk

    def raise_for_status(self):
        return None

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.gets = 0

    def get(self, url, timeout=None, stream=False):
        self.gets += 1
        return self.responses.pop(0)


def _remote():
    return RemoteFile(source="fsn", url="https://www.sec.gov/files/x.zip", filename="x.zip", period="2016q1")


def test_download_retries_a_broken_stream(tmp_path, monkeypatch):
    monkeypatch.setattr("sec_download.time.sleep", lambda s: None)
    session = FakeSession([FakeResponse(break_at=1000), FakeResponse()])
    path, total, sha = download_to_temp(session, RateLimiter(rate=1000.0), _remote(), tmp_path)

    assert session.gets == 2                                  # the first attempt is thrown away
    assert path.read_bytes() == BODY and total == len(BODY)
    assert sha == hashlib.sha256(BODY).hexdigest()
    assert not list(tmp_path.glob("*.part"))                  # no half-written file left behind


def test_download_retries_a_body_that_stops_short(tmp_path, monkeypatch):
    """A truncated body used to raise straight away; it is the same failure as a reset."""
    monkeypatch.setattr("sec_download.time.sleep", lambda s: None)
    session = FakeSession([FakeResponse(content_length=len(BODY) + 999), FakeResponse()])
    path, total, _ = download_to_temp(session, RateLimiter(rate=1000.0), _remote(), tmp_path)
    assert session.gets == 2 and total == len(BODY) and path.exists()


def test_download_gives_up_after_the_last_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr("sec_download.time.sleep", lambda s: None)
    attempts = 5                                              # MAX_ATTEMPTS
    session = FakeSession([FakeResponse(break_at=1000) for _ in range(attempts)])
    with pytest.raises(RuntimeError, match="giving up on x.zip"):
        download_to_temp(session, RateLimiter(rate=1000.0), _remote(), tmp_path)
    assert session.gets == attempts
    assert not list(tmp_path.glob("*.part"))
    assert not (tmp_path / "x.zip").exists()                  # never looks like a finished file


# --- upload_with_retry: a connection that drops on the way to GCS ---------
# CLO-35: with the download fixed, the run then died in upload_from_filename with
# RetryError after a reset. Files finished earlier in the pass were already uploaded
# and in the manifest; what was lost was the one being uploaded, and (until CLO-109)
# every file after it, because the exception ended the whole run.

from google.api_core.exceptions import RetryError  # noqa: E402

from sec_download import upload_with_retry  # noqa: E402


class FakeBlob:
    def __init__(self, parent, fail_times):
        self.parent = parent
        self.fail_times = fail_times

    def upload_from_filename(self, path, timeout=None, retry=None):
        self.parent.calls.append((path, timeout, retry))
        if len(self.parent.calls) <= self.fail_times:
            raise RetryError("Timeout of 120.0s exceeded", cause=ConnectionResetError(54, "reset"))


class FakeBucket:
    def __init__(self, fail_times=0):
        self.fail_times = fail_times
        self.calls = []

    def blob(self, path):
        return FakeBlob(self, self.fail_times)


def test_upload_retries_a_reset_connection(tmp_path, monkeypatch):
    monkeypatch.setattr("sec_download.time.sleep", lambda s: None)
    local = tmp_path / "x.zip"
    local.write_bytes(BODY)
    bucket = FakeBucket(fail_times=2)

    upload_with_retry(bucket, "raw/fsn/2016q1/x.zip", local)

    assert len(bucket.calls) == 3                              # two resets, then it lands
    # Both clocks are raised: the per-request timeout (default 60s) and the library's own
    # retry deadline (default 120s, the one "Timeout of 120.0s exceeded" comes from).
    assert all(timeout == 600 for _, timeout, _ in bucket.calls)
    assert all(retry.timeout == 600 for _, _, retry in bucket.calls)


def test_upload_gives_up_after_the_last_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr("sec_download.time.sleep", lambda s: None)
    local = tmp_path / "x.zip"
    local.write_bytes(BODY)
    bucket = FakeBucket(fail_times=99)

    with pytest.raises(RuntimeError, match="giving up on uploading raw/fsn/2016q1/x.zip"):
        upload_with_retry(bucket, "raw/fsn/2016q1/x.zip", local)
    assert len(bucket.calls) == 5                             # MAX_ATTEMPTS


# --- Not every upload error is worth retrying (CLO-109) ---------------------
#
# A wrong bucket name or expired credentials fail identically five times in a
# row; retrying only buries the real reason under "giving up on uploading".

from google.api_core.exceptions import Forbidden  # noqa: E402
from google.auth.exceptions import RefreshError  # noqa: E402


class PickyBlob:
    """Fails with whatever error the bucket was built with."""

    def __init__(self, parent):
        self.parent = parent

    def upload_from_filename(self, path, timeout=None, retry=None):
        self.parent.calls.append((path, timeout, retry))
        raise self.parent.error


class PickyBucket:
    def __init__(self, error):
        self.error = error
        self.calls = []

    def blob(self, path):
        return PickyBlob(self)


@pytest.mark.parametrize(
    "error",
    [
        Forbidden("does not have storage.objects.create access"),
        RefreshError("Reauthentication is needed"),
    ],
    ids=["403", "expired-credentials"],
)
def test_upload_does_not_retry_what_retrying_cannot_fix(tmp_path, monkeypatch, error):
    monkeypatch.setattr("sec_download.time.sleep", lambda s: None)
    local = tmp_path / "x.zip"
    local.write_bytes(BODY)
    bucket = PickyBucket(error)

    with pytest.raises(sd.UploadBlocked, match="cannot upload raw/fsn/2016q1/x.zip") as caught:
        upload_with_retry(bucket, "raw/fsn/2016q1/x.zip", local)

    assert len(bucket.calls) == 1                 # not MAX_ATTEMPTS
    assert caught.value.__cause__ is error        # the original is still in the traceback


def test_upload_still_retries_a_429(tmp_path, monkeypatch):
    from google.api_core.exceptions import TooManyRequests

    monkeypatch.setattr("sec_download.time.sleep", lambda s: None)
    local = tmp_path / "x.zip"
    local.write_bytes(BODY)
    bucket = PickyBucket(TooManyRequests("slow down"))

    with pytest.raises(RuntimeError, match="giving up on uploading"):
        upload_with_retry(bucket, "raw/fsn/2016q1/x.zip", local)
    assert len(bucket.calls) == 5                 # 429 is a 4xx that another attempt can fix


# --- One bad file must not cost the rest of the run (CLO-109) ---------------
#
# `--source daily` is the case that hurt: companyfacts.zip failing used to mean
# the two ticker files were never fetched, and those only exist for that day.

import sec_download as sd  # noqa: E402


class _RunManifest:
    """Stands in for Manifest: records what the run decided to keep."""

    def __init__(self, bucket, source):
        self.added = []

    def load(self):
        pass

    def get(self, remote):
        return None

    def add(self, entry):
        self.added.append(entry.filename)

    def save(self):
        pass


def test_run_finishes_the_other_files_when_one_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "Team 6 someone@example.edu")
    monkeypatch.setenv("GCS_BUCKET", "example-bucket")
    monkeypatch.setattr(sd, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(sd, "build_session", lambda user_agent: object())
    monkeypatch.setattr(sd, "Manifest", _RunManifest)
    monkeypatch.setattr(sd, "already_present", lambda bucket, manifest, remote: False)
    monkeypatch.setattr("google.cloud.storage.Client", lambda project=None: _StorageClient())

    remotes = [
        sd.RemoteFile(source="daily", url="https://x/big.zip", filename="big.zip", period="2026-11-13"),
        sd.RemoteFile(source="daily", url="https://x/a.json", filename="a.json", period="2026-11-13"),
        sd.RemoteFile(source="daily", url="https://x/b.json", filename="b.json", period="2026-11-13"),
    ]
    monkeypatch.setattr(sd, "list_remote_files", lambda *a, **k: remotes)

    def fake_download(session, limiter, remote, workdir):
        if remote.filename == "big.zip":
            raise RuntimeError("giving up on https://x/big.zip after 5 attempts (reset)")
        path = workdir / remote.filename
        path.write_bytes(b"{}")
        return path, 2, "sha-" + remote.filename

    monkeypatch.setattr(sd, "download_to_temp", fake_download)
    uploaded = []
    monkeypatch.setattr(sd, "upload_with_retry", lambda bucket, path, local: uploaded.append(path))

    code = sd.run(source="daily", dry_run=False, limit=None)

    assert uploaded == ["raw/daily/2026-11-13/a.json", "raw/daily/2026-11-13/b.json"]
    assert code == 1                                    # the failure is still reported
    assert "1 failed" in capsys.readouterr().out


class _StorageClient:
    def bucket(self, name):
        return object()


def test_upload_keeps_retrying_an_error_google_auth_marked_retryable():
    """google-auth sets retryable on transient refresh failures; those are not hopeless."""
    transient = RefreshError("could not reach the metadata server", retryable=True)
    assert sd._is_hopeless(transient) is False
    assert sd._is_hopeless(RefreshError("Reauthentication is needed")) is True


def test_run_stops_when_nothing_can_be_uploaded(tmp_path, monkeypatch, capsys):
    """A 403 or a dead credential is true of every file, so the rest must not be downloaded.

    Without this, `--source fsn` would pull 27.8 GB from SEC and throw all of it away.
    """
    monkeypatch.setenv("SEC_USER_AGENT", "Team 6 someone@example.edu")
    monkeypatch.setenv("GCS_BUCKET", "example-bucket")
    monkeypatch.setattr(sd, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(sd, "build_session", lambda user_agent: object())
    monkeypatch.setattr(sd, "Manifest", _RunManifest)
    monkeypatch.setattr(sd, "already_present", lambda bucket, manifest, remote: False)
    monkeypatch.setattr("google.cloud.storage.Client", lambda project=None: _StorageClient())

    remotes = [
        sd.RemoteFile(source="fsn", url="https://x/2016q1_notes.zip",
                      filename="2016q1_notes.zip", period="2016q1"),
        sd.RemoteFile(source="fsn", url="https://x/2016q2_notes.zip",
                      filename="2016q2_notes.zip", period="2016q2"),
    ]
    monkeypatch.setattr(sd, "list_remote_files", lambda *a, **k: remotes)

    downloaded = []

    def fake_download(session, limiter, remote, workdir):
        downloaded.append(remote.filename)
        path = workdir / remote.filename
        path.write_bytes(b"zip")
        return path, 3, "sha-" + remote.filename

    def blocked_upload(bucket, path, local):
        raise sd.UploadBlocked("cannot upload {}: Forbidden: no access".format(path))

    monkeypatch.setattr(sd, "download_to_temp", fake_download)
    monkeypatch.setattr(sd, "upload_with_retry", blocked_upload)

    with pytest.raises(sd.UploadBlocked):
        sd.run(source="fsn", dry_run=False, limit=None)

    assert downloaded == ["2016q1_notes.zip"]      # the second file is never fetched
