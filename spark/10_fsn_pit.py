# Databricks notebook source
# CLO-55 · P6-5: FSN -> point-in-time fundamentals (Bronze -> Silver -> Gold), in your own Free Edition workspace.
#
# Before the first run (CLO-51): secret scope `team6` with key `gcs-sa-key` (service account `databricks-gcs`,
# read access to the bucket). Serverless compute. Fill the widgets: `bucket` (the raw bucket name, not in code),
# `quarters` (FSN folder names under raw/fsn/, comma separated).
#
# Start small (CLO-55 description): the default is the two quarters the done criterion needs, 2009q4 + 2010q4.
# The timing / size table at the end is what decides whether the full 80 folders (178 GB unzipped) are done
# here in batches or elsewhere. Rerunning a quarter replaces that quarter in Bronze; Silver and Gold are
# rebuilt from Bronze, so any rerun is safe.
#
# The SQL lives in fsn_pit_sql.py (same folder) and is tested on sqlite with the real files:
# ingestion/tests/test_fsn_pit_sql.py.

# COMMAND ----------

# MAGIC %pip install -q google-cloud-storage

# COMMAND ----------

dbutils.widgets.text("bucket", "")
dbutils.widgets.text("quarters", "2009q4,2010q4")
dbutils.widgets.dropdown("export_gold", "no", ["no", "yes"])   # yes needs write access on gold/ (CLO-56)

BUCKET = dbutils.widgets.get("bucket").strip() or dbutils.secrets.get("team6", "gcs-bucket")   # as 01_bronze_13f
QUARTERS = [q.strip() for q in dbutils.widgets.get("quarters").split(",") if q.strip()]
assert BUCKET, "fill the `bucket` widget or store team6/gcs-bucket"

CATALOG, SCHEMA, VOLUME = "workspace", "default", "fsn"
VOL = f"/Volumes/{CATALOG}/{SCHEMA}/{VOLUME}"
spark.sql(f"CREATE VOLUME IF NOT EXISTS {CATALOG}.{SCHEMA}.{VOLUME}")
spark.sql(f"USE {CATALOG}.{SCHEMA}")

# COMMAND ----------

import json
import os
import time
import zipfile

from google.cloud import storage
from google.oauth2 import service_account
from pyspark.sql import functions as F

import fsn_pit_sql as Q

creds = service_account.Credentials.from_service_account_info(json.loads(dbutils.secrets.get("team6", "gcs-sa-key")))
bucket = storage.Client(credentials=creds, project=creds.project_id).bucket(BUCKET)


def fetch(q: str) -> dict:
    """raw/fsn/<q>/*.zip -> VOL/<q>/{sub,num}.tsv. Returns sizes and seconds."""
    t0, d = time.time(), f"{VOL}/{q}"
    os.makedirs(d, exist_ok=True)
    blobs = [b for b in bucket.list_blobs(prefix=f"raw/fsn/{q}/") if b.name.endswith(".zip")]
    assert len(blobs) == 1, f"{q}: expected one zip, found {[b.name for b in blobs]}"
    zpath = f"{d}/{os.path.basename(blobs[0].name)}"
    if not os.path.exists(zpath) or os.path.getsize(zpath) != blobs[0].size:
        blobs[0].download_to_filename(zpath)
    with zipfile.ZipFile(zpath) as z:
        for name in ("sub.tsv", "num.tsv"):
            z.extract(name, d)
    return {"quarter": q, "zip_mb": blobs[0].size / 1e6, "num_tsv_mb": os.path.getsize(f"{d}/num.tsv") / 1e6,
            "fetch_s": time.time() - t0}


def read_tsv(path: str, cols: list[str]):
    # No quoting and no escaping, as in spark/jobs/bronze_13f.py (CLO-110): SEC text has backslashes and
    # double quotes, and with Spark's defaults a field can swallow the tab after it. Empty field -> null.
    df = spark.read.csv(path, sep="\t", header=True, quote="", escape="", inferSchema=False)
    return df.select(*cols)


def load_bronze(q: str) -> dict:
    t0 = time.time()
    out = {}
    for name, cols in (("sub", Q.SUB_COLS), ("num", Q.NUM_COLS)):
        df = read_tsv(f"{VOL}/{q}/{name}.tsv", cols).withColumn("src_quarter", F.lit(q))
        (df.write.format("delta").mode("overwrite").option("replaceWhere", f"src_quarter = '{q}'")
           .partitionBy("src_quarter").saveAsTable(f"bronze_fsn_{name}"))
        out[f"{name}_rows"] = spark.table(f"bronze_fsn_{name}").where(F.col("src_quarter") == q).count()
        with open(f"{VOL}/{q}/{name}.tsv", encoding="utf-8", errors="replace") as fh:
            out[f"{name}_file_rows"] = sum(1 for _ in fh) - 1        # minus the header line
        if out[f"{name}_rows"] != out[f"{name}_file_rows"]:
            raise ValueError(f"{q} {name}: {out[f'{name}_rows']} rows in Delta vs {out[f'{name}_file_rows']} in the file")
    out["bronze_s"] = time.time() - t0
    return out


# COMMAND ----------

# Bronze, one quarter at a time
stats = []
for q in QUARTERS:
    s = fetch(q)
    s.update(load_bronze(q))
    stats.append(s)
    print(s)

# COMMAND ----------

# Silver + Gold, rebuilt from all of Bronze
t0 = time.time()
spark.sql(f"CREATE OR REPLACE TABLE silver_fsn_value AS {Q.SILVER_SQL}")
spark.sql(f"""
CREATE OR REPLACE TABLE gold_fundamental_pit AS
SELECT *, to_date(filed, 'yyyyMMdd') AS filed_date, to_date(ddate, 'yyyyMMdd') AS period_end_date
FROM ({Q.gold_sql()})
""")
build_s = time.time() - t0
n_silver, n_gold = spark.table("silver_fsn_value").count(), spark.table("gold_fundamental_pit").count()
print(f"silver {n_silver:,} rows, gold {n_gold:,} rows, {build_s:.0f}s")

# COMMAND ----------

# Done criterion (CLO-55): Apple FY2009 total liabilities, original and restated
apple = spark.sql(Q.APPLE_CHECK_SQL).collect()
display(spark.sql(Q.APPLE_CHECK_SQL))
got = [(r.filed, float(r.value_usd)) for r in apple]
print("APPLE CHECK", "PASS" if got == Q.APPLE_EXPECTED else f"FAIL: {got}")

# COMMAND ----------

# Key check: (cik, tag, ddate, qtrs, adsh) is unique in Gold
dupes = spark.sql("""SELECT cik, tag, ddate, qtrs, adsh, COUNT(*) n FROM gold_fundamental_pit
                     GROUP BY ALL HAVING COUNT(*) > 1""").count()
print("duplicate keys in gold:", dupes)

# COMMAND ----------

# Size / timing table for the go / no-go on the full 80 folders: paste this into CLO-55
import pandas as pd

t = pd.DataFrame(stats)
t["build_s_all"] = build_s
print(t.round(1).to_markdown(index=False))

# COMMAND ----------

# Optional: Gold -> GCS gold/fundamental_pit/ (parquet) for Snowflake COPY (CLO-56). Needs write access on gold/.
if dbutils.widgets.get("export_gold") == "yes":
    import glob
    import shutil

    tmp = f"{VOL}/_export_gold"
    shutil.rmtree(tmp, ignore_errors=True)
    spark.table("gold_fundamental_pit").coalesce(8).write.mode("overwrite").parquet(tmp)
    for b in bucket.list_blobs(prefix="gold/fundamental_pit/"):
        b.delete()
    for f in glob.glob(f"{tmp}/*.parquet"):
        bucket.blob(f"gold/fundamental_pit/{os.path.basename(f)}").upload_from_filename(f)
    print("exported", len(glob.glob(f"{tmp}/*.parquet")), "files")
