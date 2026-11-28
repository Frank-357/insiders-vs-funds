"""Bronze for the 13F dataset: staged gzip TSV on GCS -> Delta (CLO-52).

Bronze keeps SEC's own tables as they are. Every column is read as a string,
no renaming, no type casting, no filtering; the only thing this layer adds is
where each row came from and when it was loaded (the ``_`` columns in
``LOAD_COLUMNS``). Cleaning is CLO-53 (Silver).

How the files get here, decided in CLO-51: Databricks serverless cannot be
given a ``gs://`` connector, so the notebook ``spark/01_bronze_13f.py``
downloads ``staged/13f/<period>/<TABLE>.tsv.gz`` with the Python GCS client
into a Unity Catalog volume, one directory per period, and Spark reads the
volume. The per-period directory matters: every quarter ships the same file
names, so a flat directory would have the quarters overwrite each other.

Done when the row counts match the source files. The counts to match are the
``rows`` field of ``manifests/staged_13f.jsonl``, which ``ingestion/sec_stage.py``
wrote while converting each zip, so a mismatch here means Bronze lost (or
duplicated) rows rather than that the download was short.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

SOURCE = "13f"

STAGED_SUFFIX = ".tsv.gz"

# The four tables CLO-52 asks for. The 13F zips carry three more; pass
# ``tables=ALL_TABLES`` to load those too.
BRONZE_TABLES: Tuple[str, ...] = ("COVERPAGE", "INFOTABLE", "SUBMISSION", "SUMMARYPAGE")
ALL_TABLES: Tuple[str, ...] = (
    "COVERPAGE",
    "INFOTABLE",
    "OTHERMANAGER",
    "OTHERMANAGER2",
    "SIGNATURE",
    "SUBMISSION",
    "SUMMARYPAGE",
)

# Added to every Bronze table. Underscore-prefixed so they cannot collide with
# a SEC column name, which is always bare uppercase.
LOAD_COLUMNS: Tuple[str, ...] = (
    "_source_file",
    "_source_period",
    "_source_sha256",
    "_loaded_at_utc",
)

# Period directory names come from the SEC bulk files: ``2025q3`` for Form
# 3/4/5, ``01sep2025-30nov2025`` for 13F. Anything outside this set would also
# be unsafe to paste into the replaceWhere predicate below.
PERIOD_RE = re.compile(r"^[A-Za-z0-9_-]+$")


# --- Where the files are --------------------------------------------------


def staged_manifest_blob() -> str:
    """``manifests/staged_13f.jsonl`` -- the row counts to check against."""
    return "manifests/staged_{}.jsonl".format(SOURCE)


def staged_blob(period: str, table: str) -> str:
    """The GCS object one staged table lives in.

    Must stay equal to ``ingestion.sec_stage.staged_path("13f", period, table)``;
    ``spark/tests/test_bronze_13f.py`` asserts that, because this module cannot
    import ``ingestion`` on Databricks (the notebook's sys.path is ``spark/``).
    """
    return "staged/{}/{}/{}{}".format(SOURCE, period, table.upper(), STAGED_SUFFIX)


def volume_file(volume_root: str, period: str, table: str) -> str:
    """Where that object is put inside the UC volume.

    One directory per period. Without it the quarters collide: every 13F zip
    names its tables ``INFOTABLE.tsv.gz``, ``SUBMISSION.tsv.gz`` and so on.
    """
    return "{}/{}/{}{}".format(volume_root.rstrip("/"), period, table.upper(), STAGED_SUFFIX)


def volume_dir(volume_root: str, period: str) -> str:
    return "{}/{}".format(volume_root.rstrip("/"), period)


# --- What the staged manifest says ----------------------------------------


@dataclass(frozen=True)
class StagedTable:
    """One line of ``manifests/staged_13f.jsonl``, trimmed to what Bronze uses."""

    period: str
    table: str
    rows: int
    gcs_uri: str
    sha256: str
    # Data rows whose field count differs from the header, counted by
    # ingestion/sec_stage.py when the file was staged. Defaults to 0 for
    # manifest lines written before the field existed.
    ragged_rows: int = 0

    @property
    def key(self) -> Tuple[str, str]:
        return (self.period, self.table)


def parse_staged_manifest(text: str) -> List[StagedTable]:
    """Read the staged manifest, keeping only this source's lines.

    Sorted by period then table so a run's order (and its log) is stable.
    """
    entries: List[StagedTable] = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(
                "{} line {} is not JSON: {}".format(staged_manifest_blob(), number, error)
            ) from error
        if record.get("source") != SOURCE:
            continue
        entries.append(
            StagedTable(
                period=str(record["period"]),
                table=str(record["table"]).upper(),
                rows=int(record["rows"]),
                # gcs_uri and sha256 are what goes into _source_file / _source_sha256.
                # Manifest lines written before those fields existed fall back to the
                # object path, which is enough to trace a row back to its file.
                gcs_uri=str(record.get("gcs_uri") or staged_blob(record["period"], record["table"])),
                sha256=str(record.get("sha256") or ""),
                ragged_rows=int(record.get("ragged_rows") or 0),
            )
        )
    return sorted(entries, key=lambda entry: entry.key)


CHUNK_BYTES = 1024 * 1024  # same as ingestion/sec_stage.py, which wrote the digest


def sha256_of(path: str) -> str:
    """The digest of a file on disk, read a chunk at a time."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def volume_copy_is_current(path: str, entry: StagedTable, blob_size: Optional[int]) -> bool:
    """Whether the file already in the volume is the file the manifest names.

    By digest where the manifest has one. Size alone says nothing useful: a
    table re-staged after a correction usually comes back the same length, and
    the run would then write last week's bytes to Delta while stamping
    ``_source_sha256`` with this week's value -- a row that cannot be traced
    back to the file it actually came from (Tianrun's review of PR #50, 11/21
    and 11/28). sec_stage.py digests the .tsv.gz it uploads, which is the same
    file this downloads, and it writes gzip with mtime=0 so staging the same
    member twice is byte-identical.

    Manifest lines written before the field existed fall back to the size, the
    old behaviour: there is nothing better to compare, and re-downloading every
    file every run is not the answer either.
    """
    if not os.path.exists(path):
        return False
    if entry.sha256:
        return sha256_of(path) == entry.sha256
    return blob_size is not None and os.path.getsize(path) == blob_size


def ragged_entries(entries: Iterable[StagedTable]) -> List[StagedTable]:
    """The staged tables whose field count did not match their header.

    The row-count check at the end of the notebook cannot see these: Spark
    reads a short row by filling the missing fields with NULL and a long one
    by dropping the extra fields, so the row count matches either way and the
    values are silently shifted into the wrong columns. Snowflake refuses the
    whole file instead (``01_raw_copy.sql`` leaves ON_ERROR at its default
    ABORT_STATEMENT), and Bronze is supposed to be the same bytes as RAW.

    ``READ_OPTIONS`` sets FAILFAST so the read itself raises, but by then the
    download has run and earlier periods are already written. This is the same
    answer in the plan, before anything is written (Tianrun's review of PR #50,
    11/21).
    """
    return [entry for entry in entries if entry.ragged_rows]


def periods_in(entries: Iterable[StagedTable]) -> List[str]:
    return sorted({entry.period for entry in entries})


def select_tables(
    entries: Sequence[StagedTable],
    periods: Optional[Sequence[str]] = None,
    tables: Sequence[str] = BRONZE_TABLES,
) -> List[StagedTable]:
    """The manifest entries to load, narrowed to the periods and tables asked for.

    ``periods=None`` means every period the manifest has, which is how a
    backfill picks up the quarters CLO-111 staged without the notebook being
    edited.

    A period or a (period, table) pair that the manifest does not have is an
    error, not a silent no-op -- the same choice ``ingestion.sec_stage`` makes
    for ``--only``. A Bronze table quietly built from three quarters out of
    four still reports success and then fails the row-count check downstream,
    far from the cause.
    """
    wanted_tables = sorted({table.upper() for table in tables})
    if not wanted_tables:
        raise ValueError("no tables asked for")

    available = periods_in(entries)
    if periods is None:
        wanted_periods = available
    else:
        wanted_periods = sorted({str(period) for period in periods})
        missing = [period for period in wanted_periods if period not in available]
        if missing:
            raise KeyError(
                "{} has no period {}; it has {}".format(
                    staged_manifest_blob(),
                    ", ".join(missing),
                    ", ".join(available) or "none",
                )
            )
    if not wanted_periods:
        raise KeyError("{} is empty; run ingestion/sec_stage.py first".format(staged_manifest_blob()))

    for period in wanted_periods:
        if not PERIOD_RE.match(period):
            raise ValueError("period {!r} is not [A-Za-z0-9_-]+".format(period))

    by_key = {entry.key: entry for entry in entries}
    gaps = [
        (period, table)
        for period in wanted_periods
        for table in wanted_tables
        if (period, table) not in by_key
    ]
    if gaps:
        raise KeyError(
            "{} has no entry for {}".format(
                staged_manifest_blob(),
                ", ".join("{}/{}".format(period, table) for period, table in gaps),
            )
        )
    return [by_key[(period, table)] for period in wanted_periods for table in wanted_tables]


# --- Delta table names ----------------------------------------------------


def bronze_table_name(table: str) -> str:
    """``INFOTABLE`` -> ``thirteenf_infotable``.

    A Unity Catalog name cannot start with a digit, so ``13f`` is spelled out,
    the same way ``ingestion/eda/thirteenf_eda.py`` spells it.
    """
    return "thirteenf_{}".format(table.lower())


def qualified_name(catalog: str, schema: str, table: str) -> str:
    return "{}.{}.{}".format(catalog, schema, bronze_table_name(table))


def replace_where(period: str) -> str:
    """The Delta predicate that makes a re-run of one period replace it in place.

    ``mode("overwrite")`` alone would drop the other 30 quarters.
    """
    if not PERIOD_RE.match(period):
        raise ValueError("period {!r} is not [A-Za-z0-9_-]+".format(period))
    return "_source_period = '{}'".format(period)


# --- Reading and writing (Spark) ------------------------------------------

# Spark's CSV reader must be told not to quote and not to escape, for the same
# reason snowflake/01_raw_copy.sql sets ESCAPE_UNENCLOSED_FIELD = NONE and
# FIELD_OPTIONALLY_ENCLOSED_BY = NONE (PR #27 review, CLO-110): SEC's text
# contains both backslashes and double quotes, and with the defaults a field
# ending in one swallows the delimiter or the newline after it. That is exactly
# the kind of drift the row-count check is there to catch, so avoid it here.
# An empty string is how Spark spells "no such character" (it reads it as NUL).
#
# FAILFAST, not PERMISSIVE, for the same parity: PERMISSIVE pads a short row
# with NULLs and drops a long row's extra fields, so a row whose field count is
# wrong keeps the row count right and shifts its values one column over -- the
# one kind of drift the manifest check at the end cannot see. Snowflake aborts
# the COPY instead (01_raw_copy.sql leaves ON_ERROR at ABORT_STATEMENT, and
# ERROR_ON_COLUMN_COUNT_MISMATCH is on by default), so FAILFAST is what makes
# Bronze the same bytes as RAW (Tianrun's review of PR #50, 11/21).
READ_OPTIONS: Mapping[str, str] = {
    "sep": "\t",
    "header": "true",
    "inferSchema": "false",  # Bronze is as-is: every column stays a string.
    "quote": "",
    "escape": "",
    "multiLine": "false",
    "mode": "FAILFAST",
    "encoding": "UTF-8",
}


def read_staged(spark, path: str):
    """Read one staged ``.tsv.gz`` off the volume. Spark decompresses by suffix."""
    return spark.read.options(**READ_OPTIONS).csv(path)


def add_load_columns(df, entry: StagedTable, loaded_at_utc: str):
    """Add the ``_source_*`` / ``_loaded_at_utc`` columns CLO-52 asks for."""
    from pyspark.sql import functions as F

    return (
        df.withColumn("_source_file", F.lit(entry.gcs_uri))
        .withColumn("_source_period", F.lit(entry.period))
        .withColumn("_source_sha256", F.lit(entry.sha256))
        .withColumn("_loaded_at_utc", F.lit(loaded_at_utc).cast("timestamp"))
    )


def write_bronze(spark, df, full_name: str, period: str) -> None:
    """Write one period into its Bronze table, replacing only that period.

    Partitioned by ``_source_period``: it is the column every backfill and
    every Silver read filters on, and it makes ``replaceWhere`` a metadata
    operation instead of a rewrite.

    The first period creates the table; later ones replace their own partition.
    No ``overwriteSchema`` on that second path, so the day SEC adds a column to
    a 13F table the write fails instead of silently rewriting Bronze with a
    different shape. Re-create the table (or drop the period) once the change
    has been looked at.
    """
    writer = df.write.format("delta").partitionBy("_source_period")
    if spark.catalog.tableExists(full_name):
        writer = writer.mode("overwrite").option("replaceWhere", replace_where(period))
    else:
        writer = writer.mode("overwrite").option("overwriteSchema", "true")
    writer.saveAsTable(full_name)


# --- The row-count check (the issue's done criterion) ---------------------


@dataclass(frozen=True)
class CountCheck:
    period: str
    table: str
    expected_rows: int
    actual_rows: int

    @property
    def diff(self) -> int:
        return self.actual_rows - self.expected_rows

    @property
    def status(self) -> str:
        return "MATCH" if self.diff == 0 else "DIFF"


def check_counts(
    entries: Sequence[StagedTable], actual: Mapping[Tuple[str, str], int]
) -> List[CountCheck]:
    """Compare what landed in Delta against the staged manifest's ``rows``.

    ``actual`` is keyed by (period, TABLE) and counted per period, not per
    table: the table holds every period at once, so a whole-table count would
    pass even when one period loaded twice and another not at all.
    """
    checks: List[CountCheck] = []
    for entry in entries:
        if entry.key not in actual:
            raise KeyError("no row count for {}/{}".format(entry.period, entry.table))
        checks.append(
            CountCheck(
                period=entry.period,
                table=entry.table,
                expected_rows=entry.rows,
                actual_rows=int(actual[entry.key]),
            )
        )
    return checks


def mismatches(checks: Iterable[CountCheck]) -> List[CountCheck]:
    return [check for check in checks if check.status == "DIFF"]


def format_counts(checks: Sequence[CountCheck]) -> str:
    """A fixed-width report for the notebook output and the Linear comment."""
    if not checks:
        return "0 table(s) loaded"
    period_width = max(len("PERIOD"), max(len(check.period) for check in checks))
    table_width = max(len("TABLE"), max(len(check.table) for check in checks))
    lines = [
        "{:<{p}}  {:<{t}}  {:>14}  {:>14}  {:>8}  {}".format(
            "PERIOD", "TABLE", "MANIFEST ROWS", "DELTA ROWS", "DIFF", "STATUS",
            p=period_width, t=table_width,
        )
    ]
    for check in checks:
        lines.append(
            "{:<{p}}  {:<{t}}  {:>14}  {:>14}  {:>8}  {}".format(
                check.period,
                check.table,
                format(check.expected_rows, ","),
                format(check.actual_rows, ","),
                format(check.diff, "+,") if check.diff else "0",
                check.status,
                p=period_width,
                t=table_width,
            )
        )
    bad = mismatches(checks)
    lines.append("")
    lines.append(
        "{} table(s), {} rows, {} MATCH, {} DIFF".format(
            len(checks),
            format(sum(check.actual_rows for check in checks), ","),
            len(checks) - len(bad),
            len(bad),
        )
    )
    return "\n".join(lines)


def load_plan(
    entries: Sequence[StagedTable], catalog: str, schema: str, volume_root: str
) -> List[Dict[str, str]]:
    """One row per (period, table) describing the whole run, for a dry run."""
    return [
        {
            "period": entry.period,
            "table": entry.table,
            "gcs_object": staged_blob(entry.period, entry.table),
            "volume_file": volume_file(volume_root, entry.period, entry.table),
            "delta_table": qualified_name(catalog, schema, entry.table),
            "manifest_rows": str(entry.rows),
        }
        for entry in entries
    ]
