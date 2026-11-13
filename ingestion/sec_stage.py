#!/usr/bin/env python3
"""Stage SEC bulk zips on GCS as gzip TSV, so Snowflake can COPY them (CLO-37).

Snowflake's COPY cannot read a ``.zip``. This reads a raw zip back out of
``gs://<GCS_BUCKET>/raw/<source>/<period>/<name>.zip``, writes every table it
contains as a gzip TSV, and uploads them to::

    gs://<GCS_BUCKET>/staged/<source>/<period>/<TABLE>.tsv.gz

The layout and format are the Cycle 2 handover agreed on CLO-37: gzip TSV,
UTF-8, header on the first line, SEC's own column names, which Snowflake reads
with::

    FILE_FORMAT = (TYPE = CSV FIELD_DELIMITER = '\\t' SKIP_HEADER = 1
                   ESCAPE_UNENCLOSED_FIELD = NONE FIELD_OPTIONALLY_ENCLOSED_BY = NONE)

The last two matter: SEC's text contains backslashes and Snowflake treats ``\\``
as an escape character by default, so a field ending in one swallows the next
tab. ``snowflake/01_raw_copy.sql`` loads with exactly this format.

Usage::

    python -m ingestion.sec_stage --source form345 --period 2025q3 --dry-run
    python -m ingestion.sec_stage --source form345 --period 2025q3 --period 2025q4
    python -m ingestion.sec_stage --source form345 --period 2024q4 --only SUBMISSION
    python -m ingestion.sec_stage --source 13f --period 01jun2025-31aug2025

Which raw files exist comes from ``manifests/<source>.jsonl`` (written by
``ingestion/sec_download.py``), not from listing the bucket.

A manifest at ``manifests/staged_<source>.jsonl`` records every table that
landed, with its row count, so a second run stages nothing and the row counts
are there for CLO-59 to reconcile its COPY against.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import os
import sys
import tempfile
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Dict, Iterable, List, Optional, Sequence, Tuple

from ingestion.sec_http import load_env

LOG = logging.getLogger("sec_stage")

# --- Layout ---------------------------------------------------------------

SOURCES = ("form345", "13f", "fsn")

TABLE_SUFFIX = ".tsv"
STAGED_SUFFIX = ".tsv.gz"

# Zips also carry FORM_345_metadata.json / readme.htm; only .tsv is a table.
SKIP_PREFIXES = ("__MACOSX/", ".")

CHUNK_SIZE = 1024 * 1024  # 1 MiB, same as the downloader


def raw_manifest_path(source: str) -> str:
    return "manifests/{}.jsonl".format(source)


def staged_manifest_path(source: str) -> str:
    return "manifests/staged_{}.jsonl".format(source)


def staged_path(source: str, period: str, table: str) -> str:
    return "staged/{}/{}/{}{}".format(source, period, table, STAGED_SUFFIX)


def table_name(member: str) -> str:
    """``SUBMISSION.tsv`` -> ``SUBMISSION``. SEC already uppercases these."""
    return os.path.basename(member)[: -len(TABLE_SUFFIX)].upper()


def table_members(names: Iterable[str]) -> List[str]:
    """The ``.tsv`` members of a zip, in a stable order.

    Everything else in the zip is documentation: ``FORM_345_metadata.json``
    and ``readme.htm`` describe the columns but are not data.
    """
    tables = [
        name
        for name in names
        if name.lower().endswith(TABLE_SUFFIX)
        and not name.endswith("/")
        and not os.path.basename(name).startswith(".")
        and not name.startswith("__MACOSX/")
    ]
    return sorted(tables, key=lambda name: table_name(name))


def select_members(members: Sequence[str], only: Optional[Sequence[str]]) -> List[str]:
    """Keep the members named by ``--only``, or all of them when it is unset.

    A name that matches nothing is an error rather than a silent no-op: asking
    for SUBMISSION and quietly staging nothing would look like success and
    leave the downstream COPY with no file.
    """
    if not only:
        return list(members)
    wanted = {name.strip().upper() for name in only if name.strip()}
    by_table = {table_name(member): member for member in members}
    missing = sorted(wanted - set(by_table))
    if missing:
        raise KeyError(
            "zip has no table(s) {}; it has {}".format(
                ", ".join(missing), ", ".join(sorted(by_table))
            )
        )
    return [by_table[name] for name in sorted(wanted)]


# --- Conversion -----------------------------------------------------------


@dataclass
class TableStats:
    """What one converted table turned out to contain."""

    columns: int
    rows: int          # data rows, header excluded
    ragged_rows: int   # data rows whose field count differs from the header
    raw_bytes: int     # uncompressed bytes written, to check against the zip


def convert_member(reader: BinaryIO, writer: BinaryIO) -> TableStats:
    """Copy a TSV stream into ``writer``, counting what went through.

    Rows are counted by line, which is the same thing COPY counts: with
    ``FIELD_DELIMITER = '\\t'``, ``FIELD_OPTIONALLY_ENCLOSED_BY = NONE`` and
    ``ESCAPE_UNENCLOSED_FIELD = NONE``, Snowflake ends a record at every
    newline. So a row count here that matches the one CLO-59 sees after COPY
    means nothing was lost, and ``ragged_rows`` is the warning sign if a field
    ever did contain a stray newline or tab. Without
    ``ESCAPE_UNENCLOSED_FIELD = NONE`` the two counts can disagree: SEC's text
    has backslashes in it, and a field ending in one would escape the delimiter
    that follows.

    Bytes are passed through unchanged: no re-encoding, no quoting, no column
    renaming. The only transformation is the gzip wrapper around ``writer``.
    """
    header = reader.readline()
    if not header:
        raise ValueError("member is empty: it has no header line")
    writer.write(header)

    columns = header.rstrip(b"\r\n").count(b"\t") + 1
    raw_bytes = len(header)
    rows = 0
    ragged = 0
    for line in reader:
        writer.write(line)
        raw_bytes += len(line)
        rows += 1
        if line.rstrip(b"\r\n").count(b"\t") + 1 != columns:
            ragged += 1
    return TableStats(columns=columns, rows=rows, ragged_rows=ragged, raw_bytes=raw_bytes)


def convert_to_gzip(archive: zipfile.ZipFile, member: str, destination: Path) -> Tuple[TableStats, int, str]:
    """Write one zip member out as ``destination``.gz, returning stats and a digest.

    ``mtime=0`` and an empty ``filename`` keep the gzip header free of a
    timestamp and of the local temp path, so staging the same member twice
    produces byte-identical output and the sha256 is comparable between runs.
    """
    info = archive.getinfo(member)
    with archive.open(member) as reader:
        with open(destination, "wb") as raw_out:
            with gzip.GzipFile(filename="", fileobj=raw_out, mode="wb", mtime=0) as writer:
                stats = convert_member(reader, writer)

    if stats.raw_bytes != info.file_size:
        raise RuntimeError(
            "{}: wrote {} bytes, zip says the member is {}".format(
                member, stats.raw_bytes, info.file_size
            )
        )

    digest = hashlib.sha256()
    size = 0
    with open(destination, "rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return stats, size, digest.hexdigest()


# --- Manifests ------------------------------------------------------------


@dataclass
class StagedEntry:
    source: str
    period: str
    table: str
    rows: int
    columns: int
    ragged_rows: int
    raw_bytes: int
    gz_bytes: int
    sha256: str
    source_zip: str
    staged_at_utc: str
    gcs_uri: str
    # sha256 of the raw zip this table came out of, copied from the download manifest, so a
    # re-downloaded zip re-stages instead of being skipped (PR #27 review). Defaults to empty
    # so manifest lines written before this field still load; those fall back to the size check.
    source_sha256: str = ""

    @property
    def key(self) -> str:
        return "{}/{}".format(self.period, self.table)


class StagedManifest:
    """``manifests/staged_<source>.jsonl``, one JSON object per staged table.

    Same shape and the same re-upload-the-whole-file approach as the download
    manifest in ``sec_download.py``: GCS objects cannot be appended to, and the
    file stays small.
    """

    def __init__(self, bucket, source: str) -> None:
        self._bucket = bucket
        self._blob = bucket.blob(staged_manifest_path(source))
        self._entries: Dict[str, StagedEntry] = {}

    def load(self) -> None:
        if not self._blob.exists():
            LOG.info("no existing manifest at gs://%s/%s", self._bucket.name, self._blob.name)
            return
        for line in self._blob.download_as_text().splitlines():
            line = line.strip()
            if not line:
                continue
            entry = StagedEntry(**json.loads(line))
            self._entries[entry.key] = entry
        LOG.info("manifest lists %d staged table(s)", len(self._entries))

    def get(self, period: str, table: str) -> Optional[StagedEntry]:
        return self._entries.get("{}/{}".format(period, table))

    def add(self, entry: StagedEntry) -> None:
        self._entries[entry.key] = entry

    def save(self) -> None:
        body = "\n".join(
            json.dumps(asdict(entry), sort_keys=True) for entry in self._entries.values()
        )
        if body:
            body += "\n"
        self._blob.upload_from_string(body, content_type="application/x-ndjson")


def read_raw_manifest(bucket, source: str) -> List[dict]:
    blob = bucket.blob(raw_manifest_path(source))
    if not blob.exists():
        raise FileNotFoundError(
            "no gs://{}/{}; run ingestion/sec_download.py --source {} first".format(
                bucket.name, raw_manifest_path(source), source
            )
        )
    records = []
    for line in blob.download_as_text().splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def zips_for_period(records: Sequence[dict], period: str) -> List[dict]:
    """The raw zips the manifest has for one period.

    The manifest is the list of what actually landed (CLO-34), so a period that
    is missing here is a download that has not happened, not a staging bug.
    """
    hits = [
        record
        for record in records
        if record.get("period") == period
        and str(record.get("filename", "")).lower().endswith(".zip")
    ]
    if not hits:
        periods = sorted({str(record.get("period")) for record in records})
        raise KeyError(
            "manifest has no zip for period {!r}; it has {}".format(period, ", ".join(periods))
        )
    # The staged manifest is keyed by period/TABLE, not by which zip a table came from, so a
    # second zip for the same period would be staged into the same object names and silently
    # skipped as "already staged". The downloader only ever produces one zip per period, so
    # stop rather than guess what the right merge is (PR #27 review).
    if len(hits) > 1:
        names = ", ".join(sorted(str(record.get("filename")) for record in hits))
        raise ValueError(
            "manifest has {} zips for period {!r} ({}); staging keys tables by period, so it "
            "cannot tell them apart. Stage them under separate periods, or teach "
            "staged_path() about the zip name.".format(len(hits), period, names)
        )
    return hits


# --- Orchestration --------------------------------------------------------


def already_staged(
    bucket,
    manifest: StagedManifest,
    period: str,
    table: str,
    source_sha256: str = "",
) -> bool:
    """True when the manifest has this table, GCS agrees on its size, and the raw zip is the same one.

    ``source_sha256`` is the sha256 the download manifest has for the zip right now. When it
    differs from the one recorded at staging time, the raw file was re-downloaded and what is
    staged is out of date. Entries written before the field existed carry an empty string and
    keep the old size-only behaviour.
    """
    entry = manifest.get(period, table)
    if entry is None:
        return False
    if entry.source_sha256 and source_sha256 and entry.source_sha256 != source_sha256:
        LOG.warning(
            "%s/%s came from a different %s (raw zip sha256 changed); re-staging",
            period,
            table,
            entry.source_zip,
        )
        return False
    blob = bucket.get_blob(staged_path(entry.source, period, table))
    if blob is None:
        LOG.warning("%s/%s is in the manifest but missing from GCS; re-staging", period, table)
        return False
    if blob.size != entry.gz_bytes:
        LOG.warning(
            "%s/%s size mismatch (GCS %s, manifest %s); re-staging",
            period,
            table,
            blob.size,
            entry.gz_bytes,
        )
        return False
    return True


def download_zip(bucket, gcs_path: str, destination: Path) -> None:
    blob = bucket.get_blob(gcs_path)
    if blob is None:
        raise FileNotFoundError("gs://{}/{} is in the manifest but missing".format(bucket.name, gcs_path))
    LOG.info("downloading gs://%s/%s (%s bytes)", bucket.name, gcs_path, format(blob.size, ","))
    blob.download_to_filename(str(destination))


def stage_zip(
    bucket,
    manifest: StagedManifest,
    source: str,
    period: str,
    record: dict,
    only: Optional[Sequence[str]],
    force: bool,
    workdir: Path,
) -> List[StagedEntry]:
    gcs_path = "raw/{}/{}/{}".format(source, period, record["filename"])
    local_zip = workdir / record["filename"]
    download_zip(bucket, gcs_path, local_zip)

    staged: List[StagedEntry] = []
    try:
        with zipfile.ZipFile(local_zip) as archive:
            members = select_members(table_members(archive.namelist()), only)
            LOG.info("%s: %d table(s) to stage", record["filename"], len(members))
            for index, member in enumerate(members, start=1):
                table = table_name(member)
                if not force and already_staged(
                    bucket, manifest, period, table, source_sha256=record.get("sha256", "")
                ):
                    LOG.info("[%d/%d] skip %s (already staged)", index, len(members), table)
                    continue

                LOG.info("[%d/%d] converting %s", index, len(members), table)
                local_gz = workdir / (table + STAGED_SUFFIX)
                try:
                    stats, gz_bytes, sha256 = convert_to_gzip(archive, member, local_gz)
                    target = staged_path(source, period, table)
                    bucket.blob(target).upload_from_filename(
                        str(local_gz), content_type="application/gzip"
                    )
                finally:
                    local_gz.unlink(missing_ok=True)

                entry = StagedEntry(
                    source=source,
                    period=period,
                    table=table,
                    rows=stats.rows,
                    columns=stats.columns,
                    ragged_rows=stats.ragged_rows,
                    raw_bytes=stats.raw_bytes,
                    gz_bytes=gz_bytes,
                    sha256=sha256,
                    source_zip="gs://{}/{}".format(bucket.name, gcs_path),
                    staged_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    gcs_uri="gs://{}/{}".format(bucket.name, target),
                    source_sha256=record.get("sha256", ""),
                )
                manifest.add(entry)
                manifest.save()
                staged.append(entry)
                LOG.info(
                    "    uploaded %s (%s rows, %s bytes gzipped)",
                    target,
                    format(stats.rows, ","),
                    format(gz_bytes, ","),
                )
                if stats.ragged_rows:
                    LOG.warning(
                        "    %s: %s row(s) do not have %d fields",
                        table,
                        format(stats.ragged_rows, ","),
                        stats.columns,
                    )
    finally:
        local_zip.unlink(missing_ok=True)
    return staged


def print_summary(entries: Sequence[StagedEntry]) -> None:
    if not entries:
        print("0 table(s) staged")
        return
    width = max(len(entry.table) for entry in entries)
    print()
    print("{:<{w}}  {:>12}  {:>7}  {:>14}  {}".format("TABLE", "ROWS", "COLS", "GZ BYTES", "PERIOD", w=width))
    for entry in entries:
        print(
            "{:<{w}}  {:>12}  {:>7}  {:>14}  {}".format(
                entry.table,
                format(entry.rows, ","),
                entry.columns,
                format(entry.gz_bytes, ","),
                entry.period,
                w=width,
            )
        )
    total_rows = sum(entry.rows for entry in entries)
    total_bytes = sum(entry.gz_bytes for entry in entries)
    print()
    print(
        "{} table(s), {} rows, {} bytes gzipped".format(
            len(entries), format(total_rows, ","), format(total_bytes, ",")
        )
    )
    ragged = [entry for entry in entries if entry.ragged_rows]
    if ragged:
        print()
        for entry in ragged:
            print(
                "WARNING {}/{}: {} row(s) do not have {} fields".format(
                    entry.period, entry.table, format(entry.ragged_rows, ","), entry.columns
                )
            )


def run(
    source: str,
    periods: Sequence[str],
    only: Optional[Sequence[str]] = None,
    dry_run: bool = False,
    force: bool = False,
) -> int:
    load_env()
    bucket_name = os.environ.get("GCS_BUCKET", "").strip()
    if not bucket_name:
        LOG.error("GCS_BUCKET is not set. Copy .env.example to .env and fill it in.")
        return 2

    from google.cloud import storage  # imported late, like the downloader does

    project = os.environ.get("GCP_PROJECT_ID") or None
    if project:
        os.environ.setdefault("GOOGLE_CLOUD_PROJECT", project)
    client = storage.Client(project=project)
    bucket = client.bucket(bucket_name)

    records = read_raw_manifest(bucket, source)
    plan: List[Tuple[str, dict]] = []
    for period in periods:
        for record in zips_for_period(records, period):
            plan.append((period, record))

    if dry_run:
        for period, record in plan:
            print(
                "{}\t-> staged/{}/{}/<TABLE>.tsv.gz".format(record["gcs_uri"], source, period)
            )
        print("{} zip(s) would be staged for source '{}'".format(len(plan), source))
        return 0

    manifest = StagedManifest(bucket, source)
    manifest.load()

    staged: List[StagedEntry] = []
    with tempfile.TemporaryDirectory(prefix="sec_stage_") as tmp:
        workdir = Path(tmp)
        for period, record in plan:
            staged += stage_zip(
                bucket, manifest, source, period, record, only, force, workdir
            )

    print_summary(staged)
    return 0


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Stage SEC raw zips on GCS as gzip TSV for Snowflake COPY."
    )
    parser.add_argument("--source", required=True, choices=SOURCES)
    parser.add_argument(
        "--period",
        action="append",
        required=True,
        metavar="PERIOD",
        help="period directory under raw/<source>/, e.g. 2025q3 or "
        "01jun2025-31aug2025; repeat for more than one",
    )
    parser.add_argument(
        "--only",
        action="append",
        metavar="TABLE",
        help="only stage this table, e.g. SUBMISSION; repeat for more than one",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list the zips that would be staged and exit",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-stage tables that are already in the staged manifest",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
    )

    only: List[str] = []
    for value in args.only or []:
        only += [part for part in value.split(",") if part.strip()]

    try:
        return run(
            args.source,
            args.period,
            only=only or None,
            dry_run=args.dry_run,
            force=args.force,
        )
    except KeyboardInterrupt:
        LOG.warning("interrupted; tables already uploaded are recorded. Re-run to continue.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
