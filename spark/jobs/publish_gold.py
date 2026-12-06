"""Publish the Gold tables to Snowflake, via Parquet on GCS (CLO-56).

The route is forced, not chosen (CLO-51): Databricks Free Edition cannot reach
Snowflake at all -- the account domain does not resolve -- so the Spark
Snowflake connector is out. Gold goes out as Parquet under ``gold/`` on GCS
and Snowflake COPYs it from the external stage it already has.

Two constraints shape everything here.

**Serverless cannot write ``gs://`` either.** The same missing GCS connector
that made CLO-52 download into a Unity Catalog volume means Spark cannot write
straight to the bucket. So the notebook writes Parquet into the volume and
uploads the part files with the Python GCS client, the read path in reverse.

**``objectCreator`` cannot overwrite.** The service account gets create-only
access on ``gold/`` (an IAM condition limits it to that prefix), so a path that
already has an object in it cannot be rewritten. Every run therefore writes to
a path of its own, ``gold/<table>/run_id=<id>/``, and nothing is ever deleted
or replaced on the bucket.

Which makes the Snowflake side append-only too, and that is where
"re-runnable" has to be earned: COPY skips files it has already loaded, but a
second run produces *new* files at a new path, so COPY would happily load the
same rows again under a new ``run_id``. RAW keeps every run (it is the
lineage, and matches how ``01_raw_copy.sql`` treats re-uploaded files);
``snowflake/10_gold_publish.sql`` then builds the STAGING tables from the
newest ``run_id`` only. Running the whole thing twice leaves the STAGING row
counts unchanged, which is the done criterion.
"""

from __future__ import annotations

import csv
import io
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# The Gold tables that go to Snowflake, as (Databricks table, GCS/RAW name).
# gold.run_log stays in the lakehouse: it is about how long a Databricks run
# took, which the warehouse has no use for.
PUBLISHED_TABLES: Tuple[str, ...] = (
    "thirteenf_holders_by_cusip",
    "thirteenf_fund_buying",
)

GOLD_PREFIX = "gold"
MANIFEST_PREFIX = "gold/_manifests"
MANIFEST_NAME = "manifest.csv"

# UTC, compact, sortable. Not just the date: objectCreator cannot overwrite, so
# a second run on the same day must not land on the same path.
RUN_ID_FORMAT = "%Y%m%dT%H%M%SZ"
RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z$")

TABLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

PARQUET_SUFFIX = ".parquet"


def make_run_id(now: Optional[datetime] = None) -> str:
    """``20261120T215500Z``. One run, one directory, forever."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ValueError("run id needs an aware UTC datetime, got a naive one")
    return moment.astimezone(timezone.utc).strftime(RUN_ID_FORMAT)


def _check_run_id(run_id: str) -> str:
    if not RUN_ID_RE.match(run_id or ""):
        raise ValueError("not a run id: {!r} (expected 20261120T215500Z)".format(run_id))
    return run_id


def _check_table(table: str) -> str:
    # These names reach a Snowflake PATTERN regex and a GCS object path, so
    # keep them to the shape the Gold tables actually use.
    if not TABLE_RE.match(table or ""):
        raise ValueError("not a gold table name: {!r}".format(table))
    return table


# --- Where a run writes ---------------------------------------------------


def gold_prefix(table: str, run_id: str) -> str:
    """``gold/<table>/run_id=<id>/`` -- the only place this run writes."""
    return "{}/{}/run_id={}/".format(GOLD_PREFIX, _check_table(table), _check_run_id(run_id))


def gold_volume_dir(volume_root: str, table: str, run_id: str) -> str:
    """Where Spark writes the Parquet before it is uploaded."""
    return "{}/{}/run_id={}".format(
        volume_root.rstrip("/"), _check_table(table), _check_run_id(run_id)
    )


def manifest_blob(run_id: str) -> str:
    """``gold/_manifests/run_id=<id>/manifest.csv``.

    Under its own prefix, not next to the Parquet: the COPY patterns match
    ``gold/<table>/...``, and a stray CSV inside a table's directory would be
    handed to COPY as if it were data.
    """
    return "{}/run_id={}/{}".format(MANIFEST_PREFIX, _check_run_id(run_id), MANIFEST_NAME)


def copy_pattern(table: str, run_id: str) -> str:
    """The Snowflake ``PATTERN`` for one table of one run.

    Matched against the whole path under the stage, which is the bucket root
    (``snowflake/00_setup.sql`` section 6), so it starts at ``gold/``.

    Anchored at the end on purpose. Snowflake matches PATTERN against the
    whole path already, so the ``$`` changes nothing there -- but without it
    the same string read as an ordinary prefix match also accepts
    ``....parquet.crc``, and this pattern is the only thing standing between
    COPY and whatever else ends up under the prefix.
    """
    return ".*{}/{}/run_id={}/.*[.]parquet$".format(
        GOLD_PREFIX, _check_table(table), _check_run_id(run_id)
    )


# --- What a run produced --------------------------------------------------


@dataclass(frozen=True)
class PublishedTable:
    """One Gold table as this run wrote it out."""

    run_id: str
    table: str
    rows: int
    files: int
    bytes: int

    @property
    def prefix(self) -> str:
        return gold_prefix(self.table, self.run_id)


MANIFEST_COLUMNS: Tuple[str, ...] = ("run_id", "table", "rows", "files", "bytes", "written_at_utc")


def manifest_csv(entries: Sequence[PublishedTable], written_at_utc: str) -> str:
    """The run's manifest, the row counts Snowflake checks itself against.

    Small and written once per run, so Snowflake can answer "did every row
    arrive" without asking Databricks, which it cannot reach.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(MANIFEST_COLUMNS)
    for entry in sorted(entries, key=lambda item: item.table):
        writer.writerow(
            [entry.run_id, entry.table, entry.rows, entry.files, entry.bytes, written_at_utc]
        )
    return buffer.getvalue()


def parse_manifest_csv(text: str) -> List[Dict[str, str]]:
    """Read a manifest back, for the recon check and the tests."""
    rows = list(csv.DictReader(io.StringIO(text)))
    for row in rows:
        missing = [column for column in MANIFEST_COLUMNS if column not in row]
        if missing:
            raise KeyError("manifest has no column(s) {}".format(", ".join(missing)))
    return rows


# --- Local Parquet, before the upload ------------------------------------


def parquet_files(directory: str) -> List[str]:
    """The part files Spark wrote, in a stable order.

    Spark also leaves ``_SUCCESS`` and ``.crc`` checksums in the directory.
    Uploading those would put non-Parquet objects under a prefix COPY reads,
    so only ``*.parquet`` goes up -- and ``_SUCCESS`` is checked separately,
    by ``spark_write_succeeded``.
    """
    found: List[str] = []
    for root, _dirs, names in os.walk(directory):
        for name in names:
            if name.startswith(".") or name.startswith("_"):
                continue
            if name.endswith(PARQUET_SUFFIX):
                found.append(os.path.join(root, name))
    return sorted(found)


def spark_write_succeeded(directory: str) -> bool:
    """True when Spark finished the write: ``_SUCCESS`` is in the directory.

    Checked before anything is uploaded. A partial write would otherwise be
    published as if it were the whole table, and the row-count check would be
    the first thing to notice -- after the rows were already in Snowflake.
    """
    return os.path.exists(os.path.join(directory, "_SUCCESS"))


def blob_for(prefix: str, local_path: str, local_root: str) -> str:
    """The object name one local part file gets, keeping any sub-directory."""
    relative = os.path.relpath(local_path, local_root).replace(os.sep, "/")
    return prefix + relative


def upload_plan(
    volume_root: str, table: str, run_id: str
) -> List[Tuple[str, str]]:
    """``[(local path, object name)]`` for one table, ready to upload."""
    local_root = gold_volume_dir(volume_root, table, run_id)
    prefix = gold_prefix(table, run_id)
    return [(path, blob_for(prefix, path, local_root)) for path in parquet_files(local_root)]


# --- The done criterion: row counts ---------------------------------------


@dataclass(frozen=True)
class RowCheck:
    table: str
    expected_rows: int
    actual_rows: int

    @property
    def diff(self) -> int:
        return self.actual_rows - self.expected_rows

    @property
    def status(self) -> str:
        return "MATCH" if self.diff == 0 else "DIFF"


def check_rows(
    expected: Mapping[str, int], actual: Mapping[str, int]
) -> List[RowCheck]:
    """Compare per table, and insist on the same set of tables on both sides.

    A table missing from one side is a DIFF to report, not a row to skip:
    publishing one of two tables and calling the run a success is exactly the
    failure this check exists for.
    """
    checks = []
    for table in sorted(set(expected) | set(actual)):
        checks.append(
            RowCheck(
                table=table,
                expected_rows=int(expected.get(table, 0)),
                actual_rows=int(actual.get(table, 0)),
            )
        )
    return checks


def mismatches(checks: Iterable[RowCheck]) -> List[RowCheck]:
    return [check for check in checks if check.status == "DIFF"]


def format_rows(checks: Sequence[RowCheck]) -> str:
    if not checks:
        return "0 table(s) published"
    width = max(len("TABLE"), max(len(check.table) for check in checks))
    lines = [
        "{:<{w}}  {:>14}  {:>14}  {:>8}  {}".format(
            "TABLE", "GOLD ROWS", "UPLOADED", "DIFF", "STATUS", w=width
        )
    ]
    for check in checks:
        lines.append(
            "{:<{w}}  {:>14}  {:>14}  {:>8}  {}".format(
                check.table,
                format(check.expected_rows, ","),
                format(check.actual_rows, ","),
                format(check.diff, "+,") if check.diff else "0",
                check.status,
                w=width,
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


# --- Spark ----------------------------------------------------------------


# Added to the Parquet, so a row in RAW knows which run put it there without
# anyone parsing it back out of the file path. MATCH_BY_COLUMN_NAME picks them
# up like any other column.
PUBLISH_COLUMNS: Tuple[str, ...] = ("_run_id", "_published_at_utc")


def add_publish_columns(df, run_id: str, published_at_utc: str):
    """Stamp the run onto every row before it is written out.

    This is what makes "newest run wins" a plain ``WHERE _RUN_ID = (SELECT
    MAX(_RUN_ID) ...)`` in ``10_gold_publish.sql`` rather than a regex over
    ``METADATA$FILENAME``. ``_run_id`` is a UTC timestamp, so MAX is newest.
    """
    from pyspark.sql import functions as F

    _check_run_id(run_id)
    return df.withColumn("_run_id", F.lit(run_id)).withColumn(
        "_published_at_utc", F.lit(published_at_utc)
    )


def write_parquet(df, directory: str) -> None:
    """Write one Gold table out for publishing.

    ``overwrite`` is safe here and nowhere else in this module: the directory
    is inside the volume, named after this run, and is never the bucket.
    Snappy is Parquet's default and is what Snowflake's COPY expects.
    """
    df.write.mode("overwrite").option("compression", "snappy").parquet(directory)


def snowflake_copy_sql(
    stage: str, raw_table: str, table: str, run_id: str
) -> str:
    """The COPY the notebook prints for whoever runs ``10_gold_publish.sql``.

    Generated rather than hand-written so the run id in the SQL is the run id
    that was actually uploaded. ``MATCH_BY_COLUMN_NAME`` keeps the column list
    out of it: Gold's columns are set in ``spark/jobs/gold_13f.py``, and a
    second copy here would be one more thing to keep in step.
    """
    _check_run_id(run_id)
    return (
        "COPY INTO {raw}\n"
        "  FROM @{stage}/{prefix}\n"
        "  FILE_FORMAT = (TYPE = PARQUET)\n"
        "  MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE\n"
        "  INCLUDE_METADATA = (\n"
        "    _SOURCE_FILE = METADATA$FILENAME,\n"
        "    _FILE_LAST_MODIFIED = METADATA$FILE_LAST_MODIFIED,\n"
        "    _LOADED_AT = METADATA$START_SCAN_TIME\n"
        "  )\n"
        "  PATTERN = '{pattern}';".format(
            raw=raw_table,
            stage=stage.lstrip("@"),
            prefix=gold_prefix(table, run_id),
            pattern=copy_pattern(table, run_id),
        )
    )
