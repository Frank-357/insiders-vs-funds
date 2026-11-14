#!/usr/bin/env python3
"""Download SEC bulk datasets to Google Cloud Storage (CLO-33).

The script scrapes an SEC dataset page for its ``.zip`` links, downloads each
file with rate limiting and retries, verifies it, and only then uploads it to
``gs://<GCS_BUCKET>/raw/<source>/<period>/<filename>``.

A manifest at ``gs://<GCS_BUCKET>/manifests/<source>.jsonl`` records every file
that landed successfully, so a second run downloads nothing ("0 new files") and
an interrupted run picks up where it stopped.

Usage:
    python ingestion/sec_download.py --source form345 --with-docs
    python ingestion/sec_download.py --source 13f --dry-run

SEC fair access: every request carries SEC_USER_AGENT (name + email) and the
client stays under MAX_REQUESTS_PER_SECOND. SEC allows 10/s; we use 5/s.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

LOG = logging.getLogger("sec_download")

# --- Tunables -------------------------------------------------------------

MAX_REQUESTS_PER_SECOND = 5.0  # SEC allows 10/s; stay well under it.
MAX_ATTEMPTS = 5               # 1 try + 4 retries
BACKOFF_BASE_SECONDS = 1.0     # 1s, 2s, 4s, 8s
REQUEST_TIMEOUT = (10, 120)    # (connect, read) seconds
CHUNK_SIZE = 1024 * 1024       # 1 MiB
RETRY_STATUS = {429, 500, 502, 503, 504}
# Raised while the body is being streamed, after the response itself came back fine.
STREAM_ERRORS = (
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
)
# Two different clocks, which is easy to mix up (PR #30 review):
#   timeout -> how long one HTTP request to GCS may take. Default 60s.
#   retry   -> how long google-cloud-storage keeps retrying inside a single upload call before it
#              raises RetryError. Default 120s, which is what "Timeout of 120.0s exceeded" means.
# Raising only the first one leaves the library giving up after two minutes, so raise both.
UPLOAD_TIMEOUT_SECONDS = 600         # one request; a 500 MB body on a slow link takes minutes
UPLOAD_RETRY_DEADLINE_SECONDS = 600  # the library's own retry window

# --- Sources --------------------------------------------------------------

DATASET_PAGES: Dict[str, str] = {
    "form345": "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets",
    "13f": "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets",
    "fsn": "https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets",
}

# "daily" is a fixed list of snapshot URLs rather than a scraped page.
# Smallest first on purpose: today's ticker files are gone tomorrow, so a failure on the 1.4 GB
# companyfacts.zip should not be what stops them from being fetched (PR #30 review).
DAILY_URLS: List[str] = [
    "https://www.sec.gov/files/company_tickers.json",
    "https://www.sec.gov/files/company_tickers_exchange.json",
    "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip",
]

SOURCES = sorted(list(DATASET_PAGES) + ["daily"])

# Field documentation (CLO-34 step 4). Each dataset page links one readme,
# next to site-wide footer PDFs, so a link only counts when its file name says
# it is documentation. The files are filed under this period instead of a
# quarter, because they describe every period.
DOC_PERIOD = "_docs"
DOC_EXTENSIONS = (".pdf", ".txt", ".xlsx", ".csv")
DOC_KEYWORDS = ("readme", "metadata")

QUARTER_RE = re.compile(r"(19|20)\d{2}[qQ][1-4]")

# 13F has been published as a date range since 2024:
#   01dec2024-28feb2025_form13f.zip
_MONTH_WORD = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
RANGE_RE = re.compile(
    r"\d{{2}}(?:{m})(?:19|20)\d{{2}}-\d{{2}}(?:{m})(?:19|20)\d{{2}}".format(m=_MONTH_WORD),
    re.IGNORECASE,
)

# Financial Statement Notes switched from quarterly to monthly files in 2021:
#   2025_10_notes.zip
MONTH_RE = re.compile(r"((?:19|20)\d{2})[_-](0[1-9]|1[0-2])(?!\d)")

# Tried in order, against the file name first and then the URL.
PERIOD_PATTERNS = (
    (QUARTER_RE, lambda m: m.group(0).lower()),
    (RANGE_RE, lambda m: m.group(0).lower()),
    (MONTH_RE, lambda m: "{}m{}".format(m.group(1), m.group(2))),
)


# --- Data types -----------------------------------------------------------


def manifest_key(period: str, filename: str) -> str:
    """Identify one file inside a source's manifest.

    The file name alone is not unique: ``daily`` re-downloads the same three
    names (``companyfacts.zip`` and friends) under a new date every run, so
    keying on the name let each snapshot overwrite the record of the one
    before it and the manifest only ever described the latest (CLO-33 review).
    Period plus name is unique, because the period is what separates the
    snapshots on GCS too.
    """
    return "{}/{}".format(period, filename)


@dataclass(frozen=True)
class RemoteFile:
    """One file we intend to download."""

    source: str
    url: str
    filename: str
    period: str

    @property
    def gcs_path(self) -> str:
        return "raw/{}/{}/{}".format(self.source, self.period, self.filename)

    @property
    def key(self) -> str:
        return manifest_key(self.period, self.filename)


@dataclass
class ManifestEntry:
    source: str
    period: str
    url: str
    filename: str
    bytes: int
    sha256: str
    downloaded_at_utc: str
    gcs_uri: str

    @property
    def key(self) -> str:
        return manifest_key(self.period, self.filename)


# --- Rate limiting --------------------------------------------------------


class RateLimiter:
    """Allow at most ``rate`` requests per second, measured between starts."""

    def __init__(self, rate: float) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self._min_interval = 1.0 / rate
        self._last_start = 0.0

    def wait(self) -> None:
        elapsed = time.monotonic() - self._last_start
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_start = time.monotonic()


# --- HTTP -----------------------------------------------------------------


def build_session(user_agent: str) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept-Encoding": "gzip, deflate",
        }
    )
    return session


def request_with_retry(
    session: requests.Session,
    limiter: RateLimiter,
    url: str,
    stream: bool = False,
) -> requests.Response:
    """GET ``url``, retrying 429/5xx/timeouts with exponential backoff."""
    last_error: Optional[str] = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        limiter.wait()
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT, stream=stream)
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = "{}: {}".format(type(exc).__name__, exc)
        else:
            if response.status_code not in RETRY_STATUS:
                response.raise_for_status()
                return response
            last_error = "HTTP {}".format(response.status_code)
            response.close()

        if attempt == MAX_ATTEMPTS:
            break
        delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
        LOG.warning(
            "attempt %d/%d failed for %s (%s); retrying in %.0fs",
            attempt,
            MAX_ATTEMPTS,
            url,
            last_error,
            delay,
        )
        time.sleep(delay)

    raise RuntimeError(
        "giving up on {} after {} attempts ({})".format(url, MAX_ATTEMPTS, last_error)
    )


# --- Parsing --------------------------------------------------------------


def parse_zip_links(html: str, base_url: str) -> List[Tuple[str, str]]:
    """Return ``(absolute_url, filename)`` for every ``.zip`` link in ``html``.

    Scraping the page is more reliable than guessing URLs: SEC changes naming
    between years. Duplicate links keep their first occurrence so the order on
    the page is preserved.
    """
    soup = BeautifulSoup(html, "html.parser")
    seen = set()
    results: List[Tuple[str, str]] = []
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        absolute = urljoin(base_url, href)
        path = urlparse(absolute).path
        if not path.lower().endswith(".zip"):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        results.append((absolute, os.path.basename(path)))
    return results


def parse_doc_links(html: str, base_url: str) -> List[Tuple[str, str]]:
    """Return ``(absolute_url, filename)`` for the field documentation on a page.

    Both dataset pages carry their own readme plus a site-wide footer PDF that
    has nothing to do with the data, so matching on extension alone picks up
    noise; the file name has to look like documentation too.
    """
    soup = BeautifulSoup(html, "html.parser")
    seen = set()
    results: List[Tuple[str, str]] = []
    for anchor in soup.find_all("a", href=True):
        absolute = urljoin(base_url, anchor["href"].strip())
        filename = os.path.basename(urlparse(absolute).path)
        lowered = filename.lower()
        if not lowered.endswith(DOC_EXTENSIONS):
            continue
        if not any(word in lowered for word in DOC_KEYWORDS):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        results.append((absolute, filename))
    return results


def period_from_name(filename: str, url: str) -> Optional[str]:
    """The period a file names, or None when it names none.

    Separate from :func:`period_for` so a caller can tell "this is the 2025q3
    file" from "this file says nothing and we had to guess".
    """
    for candidate in (filename, url):
        for pattern, as_period in PERIOD_PATTERNS:
            match = pattern.search(candidate)
            if match:
                return as_period(match)
    return None


def period_for(filename: str, url: str, today: Optional[str] = None) -> str:
    """Derive the ``<period>`` path segment for a file.

    SEC names every dataset file after the period it covers, but not in one
    format:

    * quarterly (Form 3/4/5, 13F and FSN up to 2020): ``2025q3_form345.zip``
      -> ``2025q3``
    * date range (13F since 2024): ``01dec2024-28feb2025_form13f.zip``
      -> ``01dec2024-28feb2025``
    * monthly (FSN since 2021): ``2025_10_notes.zip`` -> ``2025m10``

    Only a genuine snapshot with no period in its name (``companyfacts.zip``,
    ``company_tickers.json``) falls back to the UTC date it was downloaded on,
    so re-running later lands a new snapshot instead of overwriting the old
    one. Anything that does carry a period has to resolve to the same string on
    every run; when it does not, the file lands in a new directory each day and
    a second run downloads it again (CLO-33 review).
    """
    period = period_from_name(filename, url)
    if period is not None:
        return period
    return today or datetime.now(timezone.utc).strftime("%Y-%m-%d")


def load_dotenv(path: Optional[Path] = None) -> None:
    """Load ``KEY=value`` pairs from the repo's .env into ``os.environ``.

    Values already present in the environment win, so CI and one-off overrides
    keep working. The file itself is never printed or logged.
    """
    env_path = path or Path(__file__).resolve().parents[1] / ".env"
    if not env_path.is_file():
        return
    for raw in env_path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def list_remote_files(
    source: str,
    session: requests.Session,
    limiter: RateLimiter,
    with_docs: bool = False,
) -> List[RemoteFile]:
    if source == "daily":
        if with_docs:
            LOG.warning("--with-docs does nothing for 'daily': it has no dataset page")
        return [
            RemoteFile(
                source=source,
                url=url,
                filename=os.path.basename(urlparse(url).path),
                period=period_for(os.path.basename(urlparse(url).path), url),
            )
            for url in DAILY_URLS
        ]

    page_url = DATASET_PAGES[source]
    LOG.info("fetching dataset page %s", page_url)
    html = request_with_retry(session, limiter, page_url).text

    links = parse_zip_links(html, page_url)
    LOG.info("found %d .zip links on the page", len(links))
    remotes = [
        RemoteFile(
            source=source,
            url=url,
            filename=filename,
            period=period_for(filename, url),
        )
        for url, filename in links
    ]

    if with_docs:
        docs = parse_doc_links(html, page_url)
        LOG.info("found %d documentation link(s) on the page", len(docs))
        remotes += [
            RemoteFile(source=source, url=url, filename=filename, period=DOC_PERIOD)
            for url, filename in docs
        ]
    return remotes


# --- Download -------------------------------------------------------------


def expected_body_bytes(headers) -> Optional[int]:
    """Content-Length, but only when it describes the bytes we actually write.

    When the server compresses the response (SEC gzips .json, though not .zip),
    Content-Length counts the compressed bytes while requests hands us the
    decoded stream, so the two legitimately disagree. In that case there is
    nothing to check against.
    """
    if (headers.get("Content-Encoding") or "").strip():
        return None
    raw = headers.get("Content-Length")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


class UploadBlocked(RuntimeError):
    """Nothing can be uploaded until a human fixes something: wrong bucket, no write access, dead ADC.

    Separate from an ordinary upload failure because it says something about every file, not this one.
    run() stops the whole pass on it; otherwise `--source fsn` would download 27.8 GB from SEC and
    throw every byte away (PR #36 review).
    """


def _is_hopeless(exc: BaseException) -> bool:
    """True for an upload error that retrying cannot fix: a 4xx, or credentials that won't refresh.

    408 (request timeout) and 429 (too many requests) are 4xx but are worth another attempt, and so is
    anything google-auth itself marked retryable.
    """
    from google.auth.exceptions import RefreshError

    if getattr(exc, "retryable", False):
        return False
    if isinstance(exc, RefreshError):
        return True
    code = getattr(exc, "code", None)
    return isinstance(code, int) and 400 <= code < 500 and code not in (408, 429)


def upload_with_retry(bucket, gcs_path: str, local: Path) -> None:
    """Upload one file to GCS, starting the upload over if the connection drops.

    google-cloud-storage retries inside a single call, but only until its own retry deadline, and then
    raises RetryError. A resumable upload of a 500 MB file on a link that resets hits that (CLO-35), and
    because the whole run died there, the file being uploaded was lost (the ones already finished were
    uploaded and in the manifest).

    Only errors that another attempt could plausibly fix are retried. A wrong bucket name (403/404) or
    expired credentials (RefreshError) fail the same way five times in a row and just bury the real
    reason under "giving up on uploading" (PR #30 review).
    """
    # Imported late for the same reason `storage` is, in run() below.
    from google.api_core.exceptions import GoogleAPIError
    from google.auth.exceptions import GoogleAuthError
    from google.cloud.storage.retry import DEFAULT_RETRY

    # A dropped connection on the way to GCS surfaces as one of these, depending on how far it got:
    # RetryError (a GoogleAPIError) when the upload itself was reset, TransportError (a GoogleAuthError)
    # when the credential refresh was.
    upload_errors = (GoogleAPIError, GoogleAuthError, requests.exceptions.RequestException)
    retry = DEFAULT_RETRY.with_timeout(UPLOAD_RETRY_DEADLINE_SECONDS)

    last_error: Optional[str] = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            bucket.blob(gcs_path).upload_from_filename(
                str(local), timeout=UPLOAD_TIMEOUT_SECONDS, retry=retry
            )
            return
        except upload_errors as exc:
            if _is_hopeless(exc):
                raise UploadBlocked(
                    "cannot upload {}: {}: {}".format(gcs_path, type(exc).__name__, exc)
                ) from exc
            last_error = "{}: {}".format(type(exc).__name__, exc)

        if attempt == MAX_ATTEMPTS:
            break
        delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
        LOG.warning(
            "attempt %d/%d failed to upload %s (%s); retrying in %.0fs",
            attempt,
            MAX_ATTEMPTS,
            gcs_path,
            last_error,
            delay,
        )
        time.sleep(delay)

    raise RuntimeError(
        "giving up on uploading {} after {} attempts ({})".format(
            gcs_path, MAX_ATTEMPTS, last_error
        )
    )


def download_to_temp(
    session: requests.Session, limiter: RateLimiter, remote: RemoteFile, workdir: Path
) -> Tuple[Path, int, str]:
    """Stream ``remote`` to a temp file, returning ``(path, bytes, sha256)``.

    The file is written under ``workdir`` with a ``.part`` suffix and renamed
    only once the body is fully read, so an interrupted run never leaves a file
    that looks complete.
    """
    partial = workdir / (remote.filename + ".part")
    last_error: Optional[str] = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        digest = hashlib.sha256()
        total = 0
        response = request_with_retry(session, limiter, remote.url, stream=True)
        try:
            with open(partial, "wb") as handle:
                for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    digest.update(chunk)
                    total += len(chunk)
        except STREAM_ERRORS as exc:
            # request_with_retry only covers getting the response; SEC also drops the
            # connection mid-body on the larger files (CLO-35: it reset 2016q1_notes.zip
            # at the same point on two runs), and that lands here instead.
            last_error = "{}: {}".format(type(exc).__name__, exc)
        else:
            expected = expected_body_bytes(response.headers)
            if expected is None or expected == total:
                final = workdir / remote.filename
                partial.rename(final)
                return final, total, digest.hexdigest()
            # A body that stops short is the same failure wearing a different hat.
            last_error = "expected {} bytes, got {}".format(expected, total)
        finally:
            response.close()

        partial.unlink(missing_ok=True)
        if attempt == MAX_ATTEMPTS:
            break
        delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
        LOG.warning(
            "attempt %d/%d broke while reading %s (%s); starting it over in %.0fs",
            attempt,
            MAX_ATTEMPTS,
            remote.filename,
            last_error,
            delay,
        )
        time.sleep(delay)

    raise RuntimeError(
        "giving up on {} after {} attempts ({})".format(
            remote.filename, MAX_ATTEMPTS, last_error
        )
    )


# --- Manifest -------------------------------------------------------------


class Manifest:
    """``manifests/<source>.jsonl`` on GCS, one JSON object per line.

    GCS objects cannot be appended to, so the whole file is re-uploaded after
    every successful download. It stays small (one short line per file).
    """

    def __init__(self, bucket, source: str) -> None:
        self._bucket = bucket
        self._blob = bucket.blob("manifests/{}.jsonl".format(source))
        self._entries: Dict[str, ManifestEntry] = {}

    def load(self) -> None:
        if not self._blob.exists():
            LOG.info("no existing manifest at gs://%s/%s", self._bucket.name, self._blob.name)
            return
        text = self._blob.download_as_text()
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            entry = ManifestEntry(**record)
            # Keyed on period + name, so re-reading a manifest written before
            # the CLO-33 review fix keeps every snapshot it recorded.
            self._entries[entry.key] = entry
        LOG.info("manifest lists %d file(s)", len(self._entries))

    def get(self, remote: RemoteFile) -> Optional[ManifestEntry]:
        return self._entries.get(remote.key)

    def add(self, entry: ManifestEntry) -> None:
        self._entries[entry.key] = entry

    def save(self) -> None:
        body = "\n".join(
            json.dumps(asdict(entry), sort_keys=True) for entry in self._entries.values()
        )
        if body:
            body += "\n"
        self._blob.upload_from_string(body, content_type="application/x-ndjson")


# --- Orchestration --------------------------------------------------------


def already_present(bucket, manifest: Manifest, remote: RemoteFile) -> bool:
    """True when the manifest has the file and GCS agrees on its size."""
    entry = manifest.get(remote)
    if entry is None:
        return False
    blob = bucket.get_blob(remote.gcs_path)
    if blob is None:
        LOG.warning("%s is in the manifest but missing from GCS; re-downloading", remote.filename)
        return False
    if blob.size != entry.bytes:
        LOG.warning(
            "%s size mismatch (GCS %s, manifest %s); re-downloading",
            remote.filename,
            blob.size,
            entry.bytes,
        )
        return False
    return True


def run(
    source: str,
    dry_run: bool,
    limit: Optional[int],
    only: Optional[str] = None,
    with_docs: bool = False,
    allow_undated: bool = False,
) -> int:
    load_dotenv()
    user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if not user_agent:
        LOG.error("SEC_USER_AGENT is not set. Copy .env.example to .env and fill it in.")
        return 2

    limiter = RateLimiter(MAX_REQUESTS_PER_SECOND)
    session = build_session(user_agent)
    remotes = list_remote_files(source, session, limiter, with_docs=with_docs)
    if only:
        remotes = [r for r in remotes if only in r.filename]
        LOG.info("--only %r matched %d file(s)", only, len(remotes))
    if limit is not None:
        remotes = remotes[:limit]

    # A dataset file that names no period gets filed under today's date, so it
    # lands somewhere new every day and a re-run downloads it again. Only the
    # `daily` snapshots legitimately have no period (CLO-33 review).
    if source != "daily" and not allow_undated:
        undated = [
            remote
            for remote in remotes
            if remote.period != DOC_PERIOD
            and period_from_name(remote.filename, remote.url) is None
        ]
        if undated:
            LOG.error(
                "%d file(s) on the '%s' page name no period: %s",
                len(undated),
                source,
                ", ".join(remote.filename for remote in undated[:10]),
            )
            LOG.error(
                "They would be filed under today's date and downloaded again tomorrow. "
                "Teach period_for() the new naming, or pass --allow-undated to accept it."
            )
            return 2

    if dry_run:
        for remote in remotes:
            print("{}\t-> raw/{}/{}/{}".format(remote.url, remote.source, remote.period, remote.filename))
        print("{} file(s) would be downloaded for source '{}'".format(len(remotes), source))
        return 0

    bucket_name = os.environ.get("GCS_BUCKET", "").strip()
    if not bucket_name:
        LOG.error("GCS_BUCKET is not set. Copy .env.example to .env and fill it in.")
        return 2

    from google.cloud import storage  # imported late so --dry-run needs no credentials

    project = os.environ.get("GCP_PROJECT_ID") or None
    if project:
        # Keeps google.auth from warning that it cannot infer a project.
        os.environ.setdefault("GOOGLE_CLOUD_PROJECT", project)
    client = storage.Client(project=project)
    bucket = client.bucket(bucket_name)

    manifest = Manifest(bucket, source)
    manifest.load()

    downloaded = 0
    skipped = 0
    failed: List[str] = []
    with tempfile.TemporaryDirectory(prefix="sec_download_") as tmp:
        workdir = Path(tmp)
        for index, remote in enumerate(remotes, start=1):
            if already_present(bucket, manifest, remote):
                skipped += 1
                LOG.info("[%d/%d] skip %s (already in GCS)", index, len(remotes), remote.filename)
                continue

            LOG.info("[%d/%d] downloading %s", index, len(remotes), remote.filename)
            try:
                local, size, sha256 = download_to_temp(session, limiter, remote, workdir)
                try:
                    upload_with_retry(bucket, remote.gcs_path, local)
                finally:
                    local.unlink(missing_ok=True)
            # Nothing will upload until someone fixes the bucket or the credentials, so stop now
            # instead of downloading the rest of the source for nothing (PR #36 review).
            except UploadBlocked:
                raise
            # One file must not cost the rest of the run: on `--source daily` the big
            # companyfacts.zip used to take the two ticker files down with it, and those only exist
            # for the day they are fetched (PR #30 review). The run still exits non-zero below.
            except Exception as exc:  # noqa: BLE001 - reported per file, then re-reported at the end
                failed.append(remote.filename)
                LOG.error("[%d/%d] failed on %s: %s", index, len(remotes), remote.filename, exc)
                continue

            manifest.add(
                ManifestEntry(
                    source=remote.source,
                    period=remote.period,
                    url=remote.url,
                    filename=remote.filename,
                    bytes=size,
                    sha256=sha256,
                    downloaded_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    gcs_uri="gs://{}/{}".format(bucket_name, remote.gcs_path),
                )
            )
            manifest.save()
            downloaded += 1
            LOG.info("    uploaded %s (%s bytes)", remote.gcs_path, format(size, ","))

    print(
        "{} new file(s), {} skipped, {} failed, {} listed".format(
            downloaded, skipped, len(failed), len(remotes)
        )
    )
    if failed:
        LOG.error("%d file(s) failed: %s", len(failed), ", ".join(failed))
        return 1
    return 0


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Download SEC bulk datasets into GCS.")
    parser.add_argument("--source", required=True, choices=SOURCES)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list the files that would be downloaded and exit (no credentials needed)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="only handle the first N files; useful for a smoke test",
    )
    parser.add_argument(
        "--only",
        default=None,
        help="only handle files whose name contains this substring",
    )
    parser.add_argument(
        "--with-docs",
        action="store_true",
        help="also fetch the page's field documentation into raw/<source>/_docs/",
    )
    parser.add_argument(
        "--allow-undated",
        action="store_true",
        help="file files whose name names no period under today's date instead of stopping",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
    )

    try:
        return run(
            args.source,
            args.dry_run,
            args.limit,
            args.only,
            with_docs=args.with_docs,
            allow_undated=args.allow_undated,
        )
    except KeyboardInterrupt:
        LOG.warning("interrupted; nothing partial was uploaded. Re-run to continue.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
