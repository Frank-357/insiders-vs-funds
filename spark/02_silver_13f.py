# Databricks notebook source
# MAGIC %md
# MAGIC # Silver · 13F cleaned (CLO-53)
# MAGIC
# MAGIC Reads the Bronze tables CLO-52 wrote (`<catalog>.bronze.thirteenf_*`, every
# MAGIC column a string) and writes two cleaned tables:
# MAGIC
# MAGIC | table | one row is | partitioned by |
# MAGIC |---|---|---|
# MAGIC | `<catalog>.silver.thirteenf_filing` | one 13F submission, with the amendment rules resolved | `quarter` |
# MAGIC | `<catalog>.silver.thirteenf_holding` | one INFOTABLE row, cleaned | `quarter` |
# MAGIC
# MAGIC The four cleaning rules (VALUE unit, amendments, CUSIP, SH/PRN and put/call)
# MAGIC live in `spark/jobs/silver_13f.py`, are unit-tested in `spark/tests/`, and are
# MAGIC written up in `docs/silver_13f_rules.md`. This notebook is only the glue.
# MAGIC
# MAGIC **Nothing is filtered out**: options, PRN and superseded amendments all stay,
# MAGIC flagged. So Silver must have exactly as many rows as Bronze -- that is the
# MAGIC check in the last section. Gold (CLO-54) picks what it needs with
# MAGIC `is_effective` and `is_stock_holding`, and **re-resolves the amendments with
# MAGIC its event dates**: the resolution stored here uses every filing Bronze holds,
# MAGIC which is not what was public on the event day (spec 3.2).

# COMMAND ----------

dbutils.widgets.text("catalog", "workspace", "Catalog")
dbutils.widgets.text("bronze_schema", "bronze", "Bronze schema")
dbutils.widgets.text("silver_schema", "silver", "Silver schema")
dbutils.widgets.text(
    "periods", "", "Source periods just loaded, comma separated (blank = rebuild everything)"
)
dbutils.widgets.dropdown("dry_run", "false", ["false", "true"], "Dry run")

# COMMAND ----------

import os
import sys

# In a Databricks Git folder the notebook's own directory is on sys.path, so
# `jobs` resolves to spark/jobs/. Spelled out so a different runtime still works.
NOTEBOOK_DIR = os.path.dirname(
    dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
)
for candidate in ("/Workspace" + NOTEBOOK_DIR, os.getcwd()):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from jobs import silver_13f as silver  # noqa: E402

CATALOG = dbutils.widgets.get("catalog").strip()
BRONZE_SCHEMA = dbutils.widgets.get("bronze_schema").strip()
SILVER_SCHEMA = dbutils.widgets.get("silver_schema").strip()
DRY_RUN = dbutils.widgets.get("dry_run") == "true"
PERIODS = [part.strip() for part in dbutils.widgets.get("periods").split(",") if part.strip()] or None

FILING_TABLE = silver.qualified_name(CATALOG, SILVER_SCHEMA, silver.SILVER_FILING_TABLE)
HOLDING_TABLE = silver.qualified_name(CATALOG, SILVER_SCHEMA, silver.SILVER_HOLDING_TABLE)

print("bronze  :", silver.bronze_name(CATALOG, BRONZE_SCHEMA, "SUBMISSION"))
print("         ", silver.bronze_name(CATALOG, BRONZE_SCHEMA, "COVERPAGE"))
print("         ", silver.bronze_name(CATALOG, BRONZE_SCHEMA, "INFOTABLE"))
print("silver  :", FILING_TABLE)
print("         ", HOLDING_TABLE)
print("periods :", ", ".join(PERIODS) if PERIODS else "(all of Bronze)")

if PERIODS:
    print(
        "\nNOTE: `periods` names the data set files you just loaded. It does NOT\n"
        "narrow the input: every quarter those files touch is rebuilt from the whole\n"
        "of Bronze. It has to be -- one quarter's filings are spread over several\n"
        "data set files (52 quarters are, CLO-76), the amendment rules need all of\n"
        "them to pick the base, and a quarter is replaced whole on write. So this\n"
        "saves the write, not the read."
    )

# COMMAND ----------

# MAGIC %md ## 1. Filings: SUBMISSION + COVERPAGE, with the amendment rules resolved
# MAGIC
# MAGIC One row per filing (408k over all 54 data set files), so this is resolved on
# MAGIC the driver by the same tested Python the unit tests cover, then written back
# MAGIC as a DataFrame. `as_of=None`: every filing Bronze holds (see the note above).

# COMMAND ----------

for table in ("SUBMISSION", "COVERPAGE", "INFOTABLE"):
    name = silver.bronze_name(CATALOG, BRONZE_SCHEMA, table)
    if not spark.catalog.tableExists(name):
        raise AssertionError("{} is missing; run spark/01_bronze_13f.py first".format(name))

# Always every period: the amendment rules are resolved over the whole of
# Bronze whatever `periods` says (see quarters_for_periods).
filings = silver.read_filings(spark, CATALOG, BRONZE_SCHEMA, None)
resolutions = silver.resolve_amendments(filings, as_of=None)

all_rows = silver.filing_rows(filings, resolutions)
all_quarters = sorted({row["quarter"] for row in all_rows if row["quarter"]})
print(
    "Bronze holds {} filing(s) over {} quarter(s): {}".format(
        len(all_rows), len(all_quarters), ", ".join(all_quarters)
    )
)

# None on a full run; on a partial one, the quarters the chosen files touch.
# Those quarters are rebuilt from all of the filings above, not from the
# chosen files only -- see silver.quarters_for_periods.
REBUILD_QUARTERS = silver.quarters_for_periods(all_rows, PERIODS)

filing_df = silver.cache_if_supported(
    silver.build_filing_df(spark, filings, resolutions), "filings"
)
rows = all_rows

if REBUILD_QUARTERS is not None:
    if not REBUILD_QUARTERS:
        raise AssertionError(
            "no filing in Bronze came from {}; check the period names against "
            "`_source_period`".format(", ".join(PERIODS))
        )
    rows = [row for row in all_rows if row["quarter"] in set(REBUILD_QUARTERS)]
    filing_df = filing_df.where(filing_df["quarter"].isin(REBUILD_QUARTERS))
    print(
        "writing {} of them, in {} quarter(s): {}".format(
            len(rows), len(REBUILD_QUARTERS), ", ".join(REBUILD_QUARTERS)
        )
    )

display(spark.createDataFrame(silver.summarize_filings(rows)))

# COMMAND ----------

if DRY_RUN:
    dbutils.notebook.exit(
        "dry run: {} filing(s) would be written to {} and the INFOTABLE rows to {}".format(
            len(rows), FILING_TABLE, HOLDING_TABLE
        )
    )

# COMMAND ----------

# MAGIC %md ## 2. Write the two Silver tables

# COMMAND ----------

spark.sql("CREATE SCHEMA IF NOT EXISTS {}.{}".format(CATALOG, SILVER_SCHEMA))

silver.write_silver(spark, filing_df, FILING_TABLE, REBUILD_QUARTERS)
print("wrote {:<40} {:>12} rows".format(FILING_TABLE, format(spark.table(FILING_TABLE).count(), ",")))

# COMMAND ----------

# All of Bronze here too: a quarter being rebuilt takes its INFOTABLE rows
# from whichever data set files happen to hold them.
infotable = silver.read_bronze(spark, CATALOG, BRONZE_SCHEMA, "INFOTABLE", None)
cusip_df = silver.build_cusip_df(spark, infotable)
print("{} distinct CUSIP value(s) cleaned".format(cusip_df.count()))

# build_holding_df joins to filing_df on the left, so that an INFOTABLE row
# whose ACCESSION_NUMBER matches no filing still comes through (with a NULL
# quarter). Narrowing filing_df therefore does not narrow this -- the quarter
# filter below is what does.
holding_df = silver.build_holding_df(spark, infotable, filing_df, cusip_df)
if REBUILD_QUARTERS is not None:
    holding_df = holding_df.where(holding_df["quarter"].isin(REBUILD_QUARTERS))
silver.write_silver(spark, holding_df, HOLDING_TABLE, REBUILD_QUARTERS)
print("wrote {:<40} {:>12} rows".format(HOLDING_TABLE, format(spark.table(HOLDING_TABLE).count(), ",")))

# COMMAND ----------

# MAGIC %md ## 3. Row counts against Bronze, and what the rules did
# MAGIC
# MAGIC Silver cleans and flags, it never drops: both counts must match Bronze exactly.

# COMMAND ----------

silver_filing = spark.table(FILING_TABLE)
silver_holding = spark.table(HOLDING_TABLE)

if REBUILD_QUARTERS is None:
    # A full rebuild keeps every Bronze row, including the INFOTABLE rows whose
    # ACCESSION_NUMBER matches no filing (quarter NULL), so the counts are the
    # plain Bronze counts.
    bronze_submission = silver.read_bronze(spark, CATALOG, BRONZE_SCHEMA, "SUBMISSION", None).count()
    bronze_infotable = silver.read_bronze(spark, CATALOG, BRONZE_SCHEMA, "INFOTABLE", None).count()
else:
    # A partial rebuild wrote these quarters only, so both sides have to be the
    # same quarters -- comparing the chosen periods on both sides is what hid
    # the deletion bug this run no longer has (PR #51 review).
    predicate = silver.replace_where_quarters(REBUILD_QUARTERS)
    silver_filing = silver_filing.where(predicate)
    silver_holding = silver_holding.where(predicate)
    bronze_submission = len(rows)
    bronze_infotable = silver.count_infotable_rows_for(infotable, filing_df)

checks = silver.check_rows([
    (silver.SILVER_FILING_TABLE, bronze_submission, silver_filing.count()),
    (silver.SILVER_HOLDING_TABLE, bronze_infotable, silver_holding.count()),
])
print(silver.format_rows(checks))

bad = silver.mismatches(checks)
if bad:
    raise AssertionError(
        "Silver lost or duplicated rows in {}".format(", ".join(check.what for check in bad))
    )

# COMMAND ----------

# MAGIC %md ### What each rule changed
# MAGIC
# MAGIC Numbers to compare with `docs/eda/13f/thirteenf_eda.md` (which read the same
# MAGIC files straight from the zips): stock rows ~93.8% of all rows, options 5.4%,
# MAGIC PRN 0.83%, CUSIP check digit correct on 99.82% of stock rows, and 16
# MAGIC orphan-base fund-quarters in all history.

# COMMAND ----------

display(spark.sql("""
    SELECT quarter,
           COUNT(*)                                                   AS rows,
           SUM(CASE WHEN is_stock_holding THEN 1 ELSE 0 END)          AS stock_rows,
           SUM(CASE WHEN amount_type = 'PRN' THEN 1 ELSE 0 END)       AS prn_rows,
           SUM(CASE WHEN is_option THEN 1 ELSE 0 END)                 AS option_rows,
           SUM(CASE WHEN is_effective THEN 1 ELSE 0 END)              AS effective_rows,
           SUM(CASE WHEN value_unit_as_filed = 'THOUSANDS_USD' THEN 1 ELSE 0 END) AS rows_filed_in_thousands,
           SUM(CASE WHEN NOT cusip_format_ok THEN 1 ELSE 0 END)       AS bad_cusip_format,
           SUM(CASE WHEN NOT cusip_check_digit_ok THEN 1 ELSE 0 END)  AS bad_check_digit,
           SUM(CASE WHEN cusip_fixed_leading_zero THEN 1 ELSE 0 END)  AS cusip_zero_restored
    FROM {}
    GROUP BY quarter ORDER BY quarter
""".format(HOLDING_TABLE)))

# COMMAND ----------

# MAGIC %md ### The unit break, seen from the table
# MAGIC
# MAGIC Median implied price (`value_usd / shares`) by filing year. Before the fix the
# MAGIC two sides differ by 1000x; after it they should sit in the same range
# MAGIC (EDA section 2: $0.050 vs $56.23 as filed, both ~$50-56 once converted).

# COMMAND ----------

display(spark.sql("""
    SELECT YEAR(filing_date)                                          AS filing_year,
           COUNT(*)                                                   AS stock_rows,
           ROUND(MEDIAN(value_as_filed / shares), 4)                  AS median_price_as_filed,
           ROUND(MEDIAN(value_usd / shares), 2)                       AS median_price_usd
    FROM {}
    WHERE is_stock_holding AND shares > 0 AND value_as_filed > 0
    GROUP BY YEAR(filing_date) ORDER BY filing_year
""".format(HOLDING_TABLE)))

# COMMAND ----------

# MAGIC %md ### Amendments
# MAGIC
# MAGIC Every (fund, quarter) that has an effective filing must have exactly one BASE,
# MAGIC and no holding may be built from a filing that is not effective.

# COMMAND ----------

display(spark.sql("""
    SELECT resolved_role, COUNT(*) AS filings, COUNT(DISTINCT fund_cik) AS funds
    FROM {} GROUP BY resolved_role ORDER BY filings DESC
""".format(FILING_TABLE)))

bad_bases = spark.sql("""
    SELECT fund_cik, quarter, COUNT(*) AS bases
    FROM {} WHERE resolved_role = 'BASE'
    GROUP BY fund_cik, quarter HAVING COUNT(*) <> 1
""".format(FILING_TABLE)).count()
orphans = spark.sql(
    "SELECT COUNT(*) AS n FROM {} WHERE is_orphan_base".format(FILING_TABLE)
).collect()[0]["n"]
print("fund-quarters with more than one BASE:", bad_bases, "(must be 0)")
print("orphan bases (only NEW HOLDINGS filed):", orphans, "(16 in all history, CLO-76)")
if bad_bases:
    raise AssertionError("the amendment rules picked more than one base for a fund-quarter")
