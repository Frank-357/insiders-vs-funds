# Databricks notebook source
# MAGIC %md
# MAGIC # Bronze · 13F raw tables as Delta (CLO-52)
# MAGIC
# MAGIC Loads `staged/13f/<period>/<TABLE>.tsv.gz` from GCS into Delta tables, as-is,
# MAGIC plus the load columns `_source_file`, `_source_period`, `_source_sha256`,
# MAGIC `_loaded_at_utc`. Done when every row count matches `manifests/staged_13f.jsonl`.
# MAGIC
# MAGIC The logic lives in `spark/jobs/bronze_13f.py` and is unit-tested in
# MAGIC `spark/tests/`; this notebook is only the Databricks-specific glue.
# MAGIC
# MAGIC **Before the first run** (per CLO-51 -- Free Edition gives everyone their own
# MAGIC workspace, so this is per person):
# MAGIC
# MAGIC 1. Ask Frank for a key for the `databricks-gcs` service account.
# MAGIC 2. `databricks secrets create-scope team6`
# MAGIC 3. `databricks secrets put-secret team6 gcs-sa-key` (paste the JSON), then delete the local file.
# MAGIC
# MAGIC Serverless cannot be given a `gs://` connector, so the files are downloaded with
# MAGIC the Python GCS client into a Unity Catalog volume and Spark reads the volume.
# MAGIC Re-running is safe: files already in the volume at the right size are not
# MAGIC downloaded again, and each period is written with `replaceWhere`.

# COMMAND ----------

dbutils.widgets.text("catalog", "workspace", "Catalog")
dbutils.widgets.text("schema", "bronze", "Schema")
dbutils.widgets.text("volume", "staged13f", "Volume")
dbutils.widgets.text("bucket", "", "GCS bucket (blank = GCS_BUCKET secret)")
dbutils.widgets.text("periods", "", "Periods, comma separated (blank = all in manifest)")
dbutils.widgets.dropdown("tables", "bronze", ["bronze", "all"], "Tables")
dbutils.widgets.dropdown("dry_run", "false", ["false", "true"], "Dry run")

# COMMAND ----------

import json
import os
import sys
from datetime import datetime, timezone

# In a Databricks Git folder the notebook's own directory is on sys.path, so
# `jobs` resolves to spark/jobs/. Spelled out so a different runtime still works.
NOTEBOOK_DIR = os.path.dirname(
    dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
)
for candidate in ("/Workspace" + NOTEBOOK_DIR, os.getcwd()):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from jobs import bronze_13f as bronze  # noqa: E402

CATALOG = dbutils.widgets.get("catalog").strip()
SCHEMA = dbutils.widgets.get("schema").strip()
VOLUME = dbutils.widgets.get("volume").strip()
DRY_RUN = dbutils.widgets.get("dry_run") == "true"
TABLES = bronze.ALL_TABLES if dbutils.widgets.get("tables") == "all" else bronze.BRONZE_TABLES
PERIODS = [part.strip() for part in dbutils.widgets.get("periods").split(",") if part.strip()] or None

VOLUME_ROOT = "/Volumes/{}/{}/{}".format(CATALOG, SCHEMA, VOLUME)
LOADED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")

print("catalog.schema :", CATALOG + "." + SCHEMA)
print("volume         :", VOLUME_ROOT)
print("tables         :", ", ".join(TABLES))
print("periods        :", ", ".join(PERIODS) if PERIODS else "(all in manifest)")
print("loaded_at_utc  :", LOADED_AT)

# COMMAND ----------

# MAGIC %md ## 1. GCS client from the secret scope

# COMMAND ----------

# %pip install google-cloud-storage  # uncomment on a cluster that does not have it

from google.cloud import storage  # noqa: E402

# The bucket name is not a secret but is not written into the repo either
# (CLAUDE.md "密钥"); it is in Linear CLO-27. Put it in the widget, or in the
# same scope as `gcs-bucket`.
BUCKET_NAME = dbutils.widgets.get("bucket").strip() or dbutils.secrets.get("team6", "gcs-bucket")

_key_info = json.loads(dbutils.secrets.get("team6", "gcs-sa-key"))
gcs = storage.Client.from_service_account_info(_key_info)
del _key_info  # not printed, not kept in the notebook state

bucket = gcs.bucket(BUCKET_NAME)
# No bucket.exists() here. It sends GET bucket, which needs storage.buckets.get,
# and databricks-gcs has roles/storage.objectViewer, which does not include it;
# the client raises on the 403 rather than returning False, so the very first
# real run would stop in this cell -- dry run included (Tianrun's review of PR
# #50, 11/21). Section 2's manifest_blob.exists() is an object GET, which
# objectViewer does cover, and it is the connectivity check.

# COMMAND ----------

# MAGIC %md ## 2. Read the staged manifest and work out the plan

# COMMAND ----------

manifest_blob = bucket.blob(bronze.staged_manifest_blob())
if not manifest_blob.exists():
    raise FileNotFoundError(
        "no gs://{}/{}; run ingestion/sec_stage.py --source 13f first".format(
            BUCKET_NAME, bronze.staged_manifest_blob()
        )
    )

entries_all = bronze.parse_staged_manifest(manifest_blob.download_as_text())
print("manifest has {} staged table(s) over {} period(s): {}".format(
    len(entries_all), len(bronze.periods_in(entries_all)), ", ".join(bronze.periods_in(entries_all))
))

entries = bronze.select_tables(entries_all, periods=PERIODS, tables=TABLES)

# A ragged row would be read into the wrong columns and still be counted, so
# section 5 would report MATCH. Stop here, where nothing has been written yet.
ragged = bronze.ragged_entries(entries)
if ragged:
    raise AssertionError(
        "{} staged table(s) have rows whose field count differs from the "
        "header: {}. Spark would shift those values into the wrong columns and "
        "still count the right number of rows, and Snowflake's COPY refuses the "
        "same files. Re-stage them (ingestion/sec_stage.py prints the same "
        "warning) before loading Bronze.".format(
            len(ragged),
            ", ".join(
                "{}/{} ({} row(s))".format(e.period, e.table, format(e.ragged_rows, ","))
                for e in ragged
            ),
        )
    )

plan = bronze.load_plan(entries, CATALOG, SCHEMA, VOLUME_ROOT)
display(spark.createDataFrame(plan))

if DRY_RUN:
    dbutils.notebook.exit("dry run: {} table(s) would be loaded".format(len(plan)))

# COMMAND ----------

# MAGIC %md ## 3. Download the staged files into the volume
# MAGIC
# MAGIC One directory per period -- every quarter ships the same file names.

# COMMAND ----------

spark.sql("CREATE SCHEMA IF NOT EXISTS {}.{}".format(CATALOG, SCHEMA))
spark.sql("CREATE VOLUME IF NOT EXISTS {}.{}.{}".format(CATALOG, SCHEMA, VOLUME))

for period in sorted({entry.period for entry in entries}):
    os.makedirs(bronze.volume_dir(VOLUME_ROOT, period), exist_ok=True)

for entry in entries:
    target = bronze.volume_file(VOLUME_ROOT, entry.period, entry.table)
    blob = bucket.get_blob(bronze.staged_blob(entry.period, entry.table))
    if blob is None:
        raise FileNotFoundError(
            "gs://{}/{} is in the manifest but missing".format(
                BUCKET_NAME, bronze.staged_blob(entry.period, entry.table)
            )
        )
    if bronze.volume_copy_is_current(target, entry, blob.size):
        print("skip     {}/{} (already in the volume)".format(entry.period, entry.table))
        continue
    print("download {}/{} ({} bytes)".format(entry.period, entry.table, format(blob.size, ",")))
    blob.download_to_filename(target)

# COMMAND ----------

# MAGIC %md ## 4. Write Delta, one period at a time

# COMMAND ----------

actual_rows = {}
for entry in entries:
    full_name = bronze.qualified_name(CATALOG, SCHEMA, entry.table)
    source = bronze.volume_file(VOLUME_ROOT, entry.period, entry.table)

    df = bronze.read_staged(spark, source)
    df = bronze.add_load_columns(df, entry, LOADED_AT)
    bronze.write_bronze(spark, df, full_name, entry.period)

    actual_rows[entry.key] = (
        spark.table(full_name).where("_source_period = '{}'".format(entry.period)).count()
    )
    print("wrote {:<34} {:>12} rows  ({})".format(full_name, format(actual_rows[entry.key], ","), entry.period))

# COMMAND ----------

# MAGIC %md ## 5. Row counts vs the staged manifest (the done criterion)

# COMMAND ----------

checks = bronze.check_counts(entries, actual_rows)
print(bronze.format_counts(checks))

bad = bronze.mismatches(checks)
if bad:
    raise AssertionError(
        "{} table(s) do not match manifests/staged_13f.jsonl: {}".format(
            len(bad), ", ".join("{}/{}".format(check.period, check.table) for check in bad)
        )
    )
print("\nall row counts match the staged manifest")
