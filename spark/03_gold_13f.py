# Databricks notebook source
# MAGIC %md
# MAGIC # Gold · 13F three-way join and fund buying (CLO-54)
# MAGIC
# MAGIC Reads Silver (CLO-53), joins `id_map` (CLO-49) to turn CUSIPs into issuer CIKs
# MAGIC and tickers, and writes:
# MAGIC
# MAGIC | table | one row is | partitioned by |
# MAGIC |---|---|---|
# MAGIC | `<catalog>.gold.thirteenf_holders_by_cusip` | one (quarter, CUSIP): how many funds held it on the event day | `quarter` |
# MAGIC | `<catalog>.gold.thirteenf_fund_buying` | one (quarter, issuer CIK): primary CUSIP, holders, growth, 80th percentile | `quarter` |
# MAGIC | `<catalog>.gold.run_log` | one stage of one run: seconds and rows | – (append) |
# MAGIC
# MAGIC The rules are in `spark/jobs/gold_13f.py`, unit-tested in `spark/tests/`, and
# MAGIC written up in `docs/gold_13f_fund_buying.md`. This notebook is the glue and
# MAGIC the stopwatch.
# MAGIC
# MAGIC **Two things worth knowing before you use the output.**
# MAGIC
# MAGIC 1. **Amendments are re-resolved here.** Silver resolved them with `as_of=None`
# MAGIC    (everything SEC ever filed). Holder counts must only see what was public on
# MAGIC    the event day (quarter end + 45 days, rolled forward), so this notebook
# MAGIC    resolves them again against each quarter's event date. Using Silver's
# MAGIC    `is_effective` directly would be look-ahead.
# MAGIC 2. **`is_fund_buying_lakehouse` is not the signal.** Spec section 2 puts five
# MAGIC    conditions on the universe the 80th percentile is ranked in; Databricks can
# MAGIC    apply three. Form 4 filings live in Cloud SQL and prices in Snowflake, so
# MAGIC    the ranking here is over a superset. Snowflake re-ranks on the real
# MAGIC    universe; the inputs it needs (`holders`, `holders_prev`, `holder_growth`)
# MAGIC    do not change.

# COMMAND ----------

dbutils.widgets.text("catalog", "workspace", "Catalog")
dbutils.widgets.text("silver_schema", "silver", "Silver schema")
dbutils.widgets.text("gold_schema", "gold", "Gold schema")
dbutils.widgets.text("volume", "idmap", "Volume for the id_map CSVs")
dbutils.widgets.text("bucket", "", "GCS bucket (blank = team6/gcs-bucket secret)")
dbutils.widgets.text("quarters", "", "Quarters, comma separated (blank = all of Silver)")
dbutils.widgets.dropdown("dry_run", "false", ["false", "true"], "Dry run")

# COMMAND ----------

import json
import os
import sys
from datetime import datetime, timedelta, timezone

NOTEBOOK_DIR = os.path.dirname(
    dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
)
for candidate in ("/Workspace" + NOTEBOOK_DIR, os.getcwd()):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from jobs import gold_13f as gold  # noqa: E402
from jobs import silver_13f as silver  # noqa: E402

CATALOG = dbutils.widgets.get("catalog").strip()
SILVER_SCHEMA = dbutils.widgets.get("silver_schema").strip()
GOLD_SCHEMA = dbutils.widgets.get("gold_schema").strip()
VOLUME = dbutils.widgets.get("volume").strip()
DRY_RUN = dbutils.widgets.get("dry_run") == "true"
WANTED = [part.strip() for part in dbutils.widgets.get("quarters").split(",") if part.strip()] or None

VOLUME_ROOT = "/Volumes/{}/{}/{}".format(CATALOG, GOLD_SCHEMA, VOLUME)
HOLDERS_TABLE = gold.qualified_name(CATALOG, GOLD_SCHEMA, gold.GOLD_HOLDERS_TABLE)
BUYING_TABLE = gold.qualified_name(CATALOG, GOLD_SCHEMA, gold.GOLD_FUND_BUYING_TABLE)
RUN_LOG_TABLE = gold.qualified_name(CATALOG, GOLD_SCHEMA, gold.GOLD_RUN_LOG_TABLE)

timer = gold.Timer()

print("silver   :", gold.qualified_name(CATALOG, SILVER_SCHEMA, gold.SILVER_FILING_TABLE))
print("          ", gold.qualified_name(CATALOG, SILVER_SCHEMA, gold.SILVER_HOLDING_TABLE))
print("gold     :", HOLDERS_TABLE)
print("          ", BUYING_TABLE)
print("id_map   :", VOLUME_ROOT)
print("quarters :", ", ".join(WANTED) if WANTED else "(all of Silver)")

# COMMAND ----------

# MAGIC %md ## 1. Which quarters, and their event days
# MAGIC
# MAGIC A quarter needs both sides: holdings in Silver and an `id_map` CSV on GCS.
# MAGIC `id_map` is built per quarter by hand (CLO-49), so it is usually the shorter
# MAGIC list. Quarters with no map are skipped loudly rather than written half-joined.

# COMMAND ----------

for table in (gold.SILVER_FILING_TABLE, gold.SILVER_HOLDING_TABLE):
    name = gold.qualified_name(CATALOG, SILVER_SCHEMA, table)
    if not spark.catalog.tableExists(name):
        raise AssertionError("{} is missing; run spark/02_silver_13f.py first".format(name))

holding_all = spark.table(gold.qualified_name(CATALOG, SILVER_SCHEMA, gold.SILVER_HOLDING_TABLE))
silver_quarters = sorted(
    row["quarter"] for row in holding_all.select("quarter").distinct().collect() if row["quarter"]
)
print("Silver has {} quarter(s): {} .. {}".format(
    len(silver_quarters), silver_quarters[0], silver_quarters[-1]
))

# COMMAND ----------

from google.cloud import storage  # noqa: E402

BUCKET_NAME = dbutils.widgets.get("bucket").strip() or dbutils.secrets.get("team6", "gcs-bucket")
_key_info = json.loads(dbutils.secrets.get("team6", "gcs-sa-key"))
gcs = storage.Client.from_service_account_info(_key_info)
del _key_info
bucket = gcs.bucket(BUCKET_NAME)

candidates = [q for q in silver_quarters if WANTED is None or q in WANTED]
missing_in_silver = sorted(set(WANTED or []) - set(silver_quarters))
if missing_in_silver:
    raise KeyError("Silver has no quarter {}".format(", ".join(missing_in_silver)))

# Growth, the ">= 10 holders last quarter" floor and in_universe_lakehouse all
# read last quarter's holder count, so the inputs have to cover one quarter
# more than we write -- including when `quarters` names a single quarter.
# BUILD_QUARTERS is what gets read and joined, QUARTERS is what gets written.
in_silver = set(silver_quarters)
needed = sorted(set(candidates) | {gold.previous_quarter(q) for q in candidates})
HAS_ID_MAP = {
    quarter: bucket.get_blob(gold.id_map_blob(quarter)) is not None
    for quarter in needed
    if quarter in in_silver
}

QUARTERS = [q for q in candidates if HAS_ID_MAP.get(q)]
NO_ID_MAP = [q for q in candidates if not HAS_ID_MAP.get(q)]

if NO_ID_MAP:
    print(
        "\nWARNING: skipping {} quarter(s) with no id_map on GCS: {}\n"
        "Build them with `python -m ingestion.id_map.fetch/build --quarter <Q>` and\n"
        "upload (ingestion/id_map/README.md), then re-run.".format(
            len(NO_ID_MAP), ", ".join(NO_ID_MAP)
        )
    )
if not QUARTERS:
    raise AssertionError("no quarter has both Silver holdings and an id_map CSV")

# A quarter whose predecessor cannot be counted would get NULL growth, NULL
# universe flag and -- with `quarters` set -- replaceWhere would write that
# over a partition that was fine (Tianrun's review of PR #52, 11/22). Leave
# the quarter out of this run instead, and say so.
HISTORY_STARTS_AT = silver_quarters[0]
NO_PREVIOUS = gold.missing_previous_quarters(
    QUARTERS, [q for q in HAS_ID_MAP if HAS_ID_MAP[q]], HISTORY_STARTS_AT
)
if NO_PREVIOUS:
    print(
        "\nWARNING: not writing {} quarter(s) whose previous quarter has no\n"
        "Silver data or no id_map: {}\n"
        "Their growth and universe flag would be NULL, and a partial write would\n"
        "replace a good partition with that. Build the id_map for {} and re-run.".format(
            len(NO_PREVIOUS),
            ", ".join(NO_PREVIOUS),
            ", ".join(sorted({gold.previous_quarter(q) for q in NO_PREVIOUS})),
        )
    )
    QUARTERS = [q for q in QUARTERS if q not in set(NO_PREVIOUS)]
if not QUARTERS:
    raise AssertionError(
        "every candidate quarter is missing the quarter before it; build those "
        "id_maps first (CLO-49 follow-up)"
    )

BUILD_QUARTERS = sorted(
    {q for q in QUARTERS} | {gold.previous_quarter(q) for q in QUARTERS if HAS_ID_MAP.get(gold.previous_quarter(q))}
)
print("building {} quarter(s), writing {}".format(len(BUILD_QUARTERS), len(QUARTERS)))

# The rules come from config/signals.yaml, never from constants in the code
# (CLAUDE.md). A config this job does not implement stops the run here, before
# anything is written -- see parse_signal_rules.
RULES = gold.load_signal_rules()
print("signals.yaml v{}: holders={}, min_holders={}, growth_percentile={}, "
      "require_positive_shares={}".format(
          RULES.version, RULES.holders_rule, RULES.min_prior_holders,
          RULES.growth_percentile, RULES.require_positive_shares
      ))

EVENT_DATES = gold.event_dates(BUILD_QUARTERS)
display(
    spark.createDataFrame(
        [
            {
                "quarter": q,
                "quarter_end": str(gold.quarter_end(q)),
                "event_date": str(EVENT_DATES[q]),
                "rolled": str(EVENT_DATES[q] != gold.quarter_end(q) + timedelta(days=gold.DEADLINE_DAYS)),
                "id_map": gold.id_map_blob(q),
                "written": str(q in set(QUARTERS)),
            }
            for q in BUILD_QUARTERS
        ]
    )
)

if DRY_RUN:
    dbutils.notebook.exit(
        "dry run: {} quarter(s) would be built, {} written".format(
            len(BUILD_QUARTERS), len(QUARTERS)
        )
    )

# COMMAND ----------

# MAGIC %md ## 2. Re-resolve the amendments as of each event day

# COMMAND ----------

with timer("read silver filings", note="driver side, all quarters") as stage:
    filings = gold.read_silver_filings(spark, CATALOG, SILVER_SCHEMA)
    stage.rows = len(filings)
print("{} filing(s) read".format(format(len(filings), ",")))

# An event date for every quarter the filings cover, not just the ones being
# built: resolve_amendments refuses a mapping that leaves a quarter out, so
# that a caller cannot silently resolve one over every filing ever made
# (CLO-53, Tianrun's review of PR #51). Reading all the filings is deliberate
# -- a quarter's amendments can sit in any data set file.
ALL_EVENT_DATES = gold.event_dates(sorted({f.quarter for f in filings if f.quarter}))

with timer("resolve amendments as of event day", note="spec 3.2 + section 4") as stage:
    resolutions = silver.resolve_amendments(filings, as_of=ALL_EVENT_DATES)
    accessions = gold.effective_accessions(resolutions)
    stage.rows = len(accessions)
print("{} filing(s) were public and effective on their event day".format(format(len(accessions), ",")))

# How much the event-day cutoff actually removed, versus Silver's as_of=None.
# A zero here would mean the cutoff is not doing anything and is worth a look.
silver_effective = holding_all.select("accession_number").where("is_effective").distinct().count()
print("Silver counted {} effective filing(s) with no cutoff; the event day drops {}".format(
    format(silver_effective, ","), format(silver_effective - len(accessions), ",")
))

# COMMAND ----------

# MAGIC %md ## 3. id_map into the volume, then the three-way join

# COMMAND ----------

spark.sql("CREATE SCHEMA IF NOT EXISTS {}.{}".format(CATALOG, GOLD_SCHEMA))
spark.sql("CREATE VOLUME IF NOT EXISTS {}.{}.{}".format(CATALOG, GOLD_SCHEMA, VOLUME))

with timer("download id_map", note="{} quarter(s)".format(len(BUILD_QUARTERS))) as stage:
    for quarter in BUILD_QUARTERS:
        target = gold.id_map_volume_file(VOLUME_ROOT, quarter)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        blob = bucket.get_blob(gold.id_map_blob(quarter))
        if os.path.exists(target) and os.path.getsize(target) == blob.size:
            continue
        blob.download_to_filename(target)

id_map_df = None
for quarter in BUILD_QUARTERS:
    one = gold.read_id_map(spark, gold.id_map_volume_file(VOLUME_ROOT, quarter), quarter)
    id_map_df = one if id_map_df is None else id_map_df.unionByName(one)
# silver.cache_if_supported, not .cache(): Databricks serverless only has
# DataFrame caching from environment version 5 with a Public Preview turned on,
# and Free Edition is serverless only, so a bare .cache() can end the run on the
# very workspace this notebook is for. Nothing below needs the cache to be
# right; it only saves recomputing (Tianrun's review of PR #51, 11/27 -- Silver
# was changed in that PR and Gold was left behind).
id_map_df = silver.cache_if_supported(id_map_df, "id_map")
print("id_map rows:", format(id_map_df.count(), ","))

# COMMAND ----------

holding_df = holding_all.where(holding_all["quarter"].isin(BUILD_QUARTERS))

with timer("stock holdings", note="SH only, effective on the event day") as stage:
    stock_df = silver.cache_if_supported(
        gold.stock_holdings_df(
            spark,
            holding_df,
            accessions,
            require_positive_shares=RULES.require_positive_shares,
        ),
        "stock holdings",
    )
    stage.rows = stock_df.count()

with timer("holders by cusip", note="countDistinct(fund_cik), id_map broadcast") as stage:
    holders_df = silver.cache_if_supported(
        gold.build_holders_df(spark, stock_df, id_map_df), "holders by cusip"
    )
    stage.rows = holders_df.count()
print("{} (quarter, CUSIP) row(s)".format(format(holders_df.count(), ",")))

with timer("write holders", note="partitioned by quarter") as stage:
    gold.write_gold(spark, holders_df, HOLDERS_TABLE, BUILD_QUARTERS if WANTED else None)
    stage.rows = spark.table(HOLDERS_TABLE).count()

# COMMAND ----------

# MAGIC %md ## 4. Holders per company (D10 rule A), growth, 80th percentile
# MAGIC
# MAGIC The company's holders are the distinct funds over **all** of its eligible
# MAGIC common-stock CUSIPs, so a fund holding GOOG and GOOGL counts once
# MAGIC (`signals.yaml` `universe.multi_class.holders`, CLO-54). Gold does not pick
# MAGIC the security the backtest prices; that is rule B, in Snowflake (PR #56).

# COMMAND ----------

from pyspark.sql import functions as _F  # noqa: E402

with timer("holders by company", note="rule A: distinct funds over all classes") as stage:
    company_df = silver.cache_if_supported(
        gold.build_company_holders_df(spark, stock_df, holders_df), "holders by company"
    )
    stage.rows = company_df.count()
label_df = silver.cache_if_supported(gold.company_label_df(holders_df), "labels")

with timer("fund buying", note="matched on cik, exact percentile") as stage:
    buying_df = silver.cache_if_supported(
        gold.build_fund_buying_df(
            spark, company_df, label_df, QUARTERS, RULES, HISTORY_STARTS_AT
        ),
        "fund buying",
    )
    stage.rows = buying_df.count()

with timer("write fund buying", note="partitioned by quarter") as stage:
    gold.write_gold(spark, buying_df, BUYING_TABLE, QUARTERS if WANTED else None)
    stage.rows = spark.table(BUYING_TABLE).count()

# count() over a boolean column raises in Spark; cast first. (Tianrun's review
# of PR #52, 11/22: the old agg dict used "sum" on is_fund_buying_lakehouse and
# the run log could not be written because the notebook died here.)
display(
    buying_df.groupBy("quarter")
    .agg(
        _F.count("cik").alias("companies"),
        _F.sum(_F.col("n_cusips")).alias("eligible_cusips"),
        _F.max("holder_growth_p80_lakehouse").alias("growth_p80_lakehouse"),
        _F.sum(_F.col("in_universe_lakehouse").cast("int")).alias("in_universe_lakehouse"),
        _F.sum(_F.col("is_fund_buying_lakehouse").cast("int")).alias("is_fund_buying_lakehouse"),
    )
    .orderBy("quarter")
)

# COMMAND ----------

# MAGIC %md ## 5. Run log: how long it took and how the tables are laid out
# MAGIC
# MAGIC This is the issue's second done criterion. Appended, never overwritten, so a
# MAGIC later run on more quarters can be compared with this one.

# COMMAND ----------

print(timer.report())
print("\npartitioning: both Gold tables are partitioned by `quarter`.")
print("id_map is broadcast ({} rows); the effective-accession set is broadcast ({} rows).".format(
    format(id_map_df.count(), ","), format(len(accessions), ",")
))

run_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
log_rows = [
    {
        "run_at_utc": run_at,
        "stage": stage.name,
        "seconds": float(stage.seconds),
        "rows": int(stage.rows) if stage.rows is not None else None,
        "note": stage.note,
        "quarters": len(QUARTERS),
        "partitioned_by": gold.PARTITION_COLUMN,
    }
    for stage in timer.stages
]
spark.createDataFrame(log_rows).write.format("delta").mode("append").saveAsTable(RUN_LOG_TABLE)
print("\nappended {} stage(s) to {}".format(len(log_rows), RUN_LOG_TABLE))

# COMMAND ----------

# MAGIC %md ## 6. Sanity checks

# COMMAND ----------

from pyspark.sql import functions as F  # noqa: E402

problems = []

# One row per (quarter, CUSIP) and per (quarter, issuer).
for name, keys in ((HOLDERS_TABLE, ["quarter", "cusip"]), (BUYING_TABLE, ["quarter", "cik"])):
    total = spark.table(name).count()
    distinct = spark.table(name).select(*keys).distinct().count()
    print("{:<48} {:>12} rows, {:>12} distinct {}".format(name, format(total, ","), format(distinct, ","), "+".join(keys)))
    if total != distinct:
        problems.append("{} is not unique on {}".format(name, "+".join(keys)))

# Holders can never exceed the number of funds that filed for the quarter.
filers = (
    holding_df.join(F.broadcast(gold.effective_df(spark, accessions)), on="accession_number")
    .groupBy("quarter")
    .agg(F.countDistinct("fund_cik").alias("filers"))
)
over = (
    spark.table(HOLDERS_TABLE).join(filers, on="quarter")
    .where(F.col("holders") > F.col("filers"))
    .count()
)
print("rows where holders > filers that quarter:", over)
if over:
    problems.append("{} rows have more holders than there were filers".format(over))

if problems:
    raise AssertionError("; ".join(problems))
print("\nchecks passed")
