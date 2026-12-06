# Databricks notebook source
# MAGIC %md
# MAGIC # Publish Gold to GCS for Snowflake (CLO-56)
# MAGIC
# MAGIC Writes the Gold tables as Parquet under `gold/<table>/run_id=<id>/` on GCS.
# MAGIC Snowflake loads them from there with `snowflake/10_gold_publish.sql`, which
# MAGIC this notebook prints at the end with this run's id filled in.
# MAGIC
# MAGIC Why this route and not the Snowflake connector: Databricks Free Edition cannot
# MAGIC resolve the Snowflake account domain at all (CLO-51). And serverless cannot
# MAGIC write `gs://` any more than it can read it, so Spark writes into the volume
# MAGIC and the Python GCS client uploads the part files -- CLO-52's read path in
# MAGIC reverse.
# MAGIC
# MAGIC **Before the first run**, on top of the `team6/gcs-sa-key` scope CLO-52 needs:
# MAGIC ask Frank for write access on `gold/` for the `databricks-gcs` service
# MAGIC account (`roles/storage.objectCreator` with an IAM condition limiting it to
# MAGIC the `gold/` prefix). `objectCreator` cannot overwrite, which is why every run
# MAGIC writes to a path of its own and nothing here ever deletes anything.
# MAGIC
# MAGIC **Re-runnable** means the Snowflake row counts do not move when you run the
# MAGIC whole thing twice. On the bucket a second run is a second directory; in
# MAGIC Snowflake, RAW keeps both and STAGING takes the newest `_run_id`.

# COMMAND ----------

dbutils.widgets.text("catalog", "workspace", "Catalog")
dbutils.widgets.text("gold_schema", "gold", "Gold schema")
dbutils.widgets.text("volume", "publish", "Volume for the Parquet")
dbutils.widgets.text("bucket", "", "GCS bucket (blank = team6/gcs-bucket secret)")
dbutils.widgets.text("stage", "INSIDERS.RAW.GCS_RAW", "Snowflake stage (for the printed SQL)")
dbutils.widgets.dropdown("dry_run", "false", ["false", "true"], "Dry run")

# COMMAND ----------

import json
import os
import sys
from datetime import datetime, timezone

NOTEBOOK_DIR = os.path.dirname(
    dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
)
for candidate in ("/Workspace" + NOTEBOOK_DIR, os.getcwd()):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from jobs import gold_13f as gold  # noqa: E402
from jobs import publish_gold as publish  # noqa: E402

CATALOG = dbutils.widgets.get("catalog").strip()
GOLD_SCHEMA = dbutils.widgets.get("gold_schema").strip()
VOLUME = dbutils.widgets.get("volume").strip()
STAGE = dbutils.widgets.get("stage").strip()
DRY_RUN = dbutils.widgets.get("dry_run") == "true"

VOLUME_ROOT = "/Volumes/{}/{}/{}".format(CATALOG, GOLD_SCHEMA, VOLUME)
PUBLISHED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")
RUN_ID = publish.make_run_id()

timer = gold.Timer()

print("run id   :", RUN_ID)
print("gold     :", ", ".join(publish.PUBLISHED_TABLES))
print("staging  :", VOLUME_ROOT)
for table in publish.PUBLISHED_TABLES:
    print("          gs://<bucket>/" + publish.gold_prefix(table, RUN_ID))
print("manifest : gs://<bucket>/" + publish.manifest_blob(RUN_ID))

# COMMAND ----------

# MAGIC %md ## 1. Check the Gold tables are there and get their row counts
# MAGIC
# MAGIC These counts are the "expected" side of the done criterion. Everything
# MAGIC downstream is compared against them: the Parquet, the upload, and finally
# MAGIC Snowflake's STAGING tables (section 5 of `snowflake/10_gold_publish.sql`).

# COMMAND ----------

GOLD_ROWS = {}
for table in publish.PUBLISHED_TABLES:
    name = gold.qualified_name(CATALOG, GOLD_SCHEMA, table)
    if not spark.catalog.tableExists(name):
        raise AssertionError("{} is missing; run spark/03_gold_13f.py first".format(name))
    GOLD_ROWS[table] = spark.table(name).count()
    print("{:<48} {:>14} rows".format(name, format(GOLD_ROWS[table], ",")))

if not any(GOLD_ROWS.values()):
    raise AssertionError("every Gold table is empty; nothing to publish")

if DRY_RUN:
    dbutils.notebook.exit(
        "dry run: would publish {} under run_id={}".format(
            ", ".join("{} ({} rows)".format(t, GOLD_ROWS[t]) for t in publish.PUBLISHED_TABLES),
            RUN_ID,
        )
    )

# COMMAND ----------

# MAGIC %md ## 2. Write Parquet into the volume

# COMMAND ----------

spark.sql("CREATE VOLUME IF NOT EXISTS {}.{}.{}".format(CATALOG, GOLD_SCHEMA, VOLUME))

written = {}
for table in publish.PUBLISHED_TABLES:
    directory = publish.gold_volume_dir(VOLUME_ROOT, table, RUN_ID)
    with timer("write parquet " + table) as stage:
        df = publish.add_publish_columns(
            spark.table(gold.qualified_name(CATALOG, GOLD_SCHEMA, table)), RUN_ID, PUBLISHED_AT
        )
        publish.write_parquet(df, directory)
        stage.rows = GOLD_ROWS[table]

    if not publish.spark_write_succeeded(directory):
        raise AssertionError("{}: Spark left no _SUCCESS; the write did not finish".format(directory))
    written[table] = publish.parquet_files(directory)
    print("{:<34} {:>4} part file(s)".format(table, len(written[table])))

# COMMAND ----------

# MAGIC %md ## 3. Upload to `gold/`
# MAGIC
# MAGIC Create-only access, so nothing here overwrites and nothing is deleted. An
# MAGIC object that already exists at this run's path means this run id was already
# MAGIC used, which should be impossible -- stop rather than guess.

# COMMAND ----------

from google.cloud import storage  # noqa: E402

BUCKET_NAME = dbutils.widgets.get("bucket").strip() or dbutils.secrets.get("team6", "gcs-bucket")
_key_info = json.loads(dbutils.secrets.get("team6", "gcs-sa-key"))
gcs = storage.Client.from_service_account_info(_key_info)
del _key_info
bucket = gcs.bucket(BUCKET_NAME)

uploaded = {}
for table in publish.PUBLISHED_TABLES:
    plan = publish.upload_plan(VOLUME_ROOT, table, RUN_ID)
    with timer("upload " + table, note="{} file(s)".format(len(plan))) as stage:
        total_bytes = 0
        for local_path, object_name in plan:
            blob = bucket.blob(object_name)
            if blob.exists():
                raise AssertionError(
                    "gs://{}/{} already exists; run id {} has been used before".format(
                        BUCKET_NAME, object_name, RUN_ID
                    )
                )
            blob.upload_from_filename(local_path, content_type="application/octet-stream")
            total_bytes += os.path.getsize(local_path)
        stage.rows = len(plan)
    uploaded[table] = publish.PublishedTable(
        run_id=RUN_ID, table=table, rows=GOLD_ROWS[table], files=len(plan), bytes=total_bytes
    )
    print("{:<34} {:>4} file(s), {:>14} bytes".format(table, len(plan), format(total_bytes, ",")))

# COMMAND ----------

# MAGIC %md ## 4. Read the Parquet back off GCS and count it
# MAGIC
# MAGIC Not a formality. Up to here "rows" is what Gold said it had; this is what is
# MAGIC actually in the objects Snowflake will read. Spark cannot read `gs://`, so the
# MAGIC check is done against the volume copy of the same files plus the uploaded
# MAGIC sizes -- the bytes are compared object by object.

# COMMAND ----------

actual = {}
for table in publish.PUBLISHED_TABLES:
    directory = publish.gold_volume_dir(VOLUME_ROOT, table, RUN_ID)
    actual[table] = spark.read.parquet(directory).count()

    for local_path, object_name in publish.upload_plan(VOLUME_ROOT, table, RUN_ID):
        blob = bucket.get_blob(object_name)
        if blob is None:
            raise AssertionError("gs://{}/{} is missing after upload".format(BUCKET_NAME, object_name))
        if blob.size != os.path.getsize(local_path):
            raise AssertionError(
                "gs://{}/{}: {} bytes on GCS, {} locally".format(
                    BUCKET_NAME, object_name, blob.size, os.path.getsize(local_path)
                )
            )

checks = publish.check_rows(GOLD_ROWS, actual)
print(publish.format_rows(checks))
bad = publish.mismatches(checks)
if bad:
    raise AssertionError(
        "{} table(s) do not match Gold: {}".format(len(bad), ", ".join(c.table for c in bad))
    )

# COMMAND ----------

# MAGIC %md ## 5. Manifest, so Snowflake can check itself

# COMMAND ----------

manifest = publish.manifest_csv(list(uploaded.values()), PUBLISHED_AT)
print(manifest)

blob = bucket.blob(publish.manifest_blob(RUN_ID))
if blob.exists():
    raise AssertionError("manifest for run {} already exists".format(RUN_ID))
blob.upload_from_string(manifest, content_type="text/csv")
print("wrote gs://{}/{}".format(BUCKET_NAME, publish.manifest_blob(RUN_ID)))

print()
print(timer.report())

# COMMAND ----------

# MAGIC %md ## 6. What to run in Snowflake
# MAGIC
# MAGIC Copy the command below. The SQL file does the rest: RAW tables, COPY, the
# MAGIC newest-run STAGING tables, and the row-count check against the manifest.

# COMMAND ----------

print("snow sql -c <connection_name> -f snowflake/10_gold_publish.sql \\")
print('  -D "RUN_ID={}"'.format(RUN_ID))
print()
print("-- what section 2 of that file will run, for reference:")
for table in publish.PUBLISHED_TABLES:
    raw_table = "INSIDERS.RAW.GOLD_13F_" + table.replace("thirteenf_", "").upper()
    print()
    print(publish.snowflake_copy_sql(STAGE, raw_table, table, RUN_ID))
