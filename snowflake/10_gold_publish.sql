-- snowflake/10_gold_publish.sql
-- CLO-56 · P6-6 Load the Databricks Gold tables (13F) from GCS into RAW, then STAGING.
--
-- Databricks Free Edition cannot reach Snowflake at all (CLO-51: the account domain
-- does not resolve), so the Spark Snowflake connector is not an option. spark/04_publish_gold.py
-- writes Gold as Parquet to gs://<GCS_BUCKET>/gold/<table>/run_id=<RUN_ID>/ and this file
-- loads it from the stage that already exists.
--
-- Run (needs LOADER for section 2, TRANSFORMER for sections 3-6; TRANSFORMER inherits LOADER).
-- RUN_ID is printed by the notebook's last cell:
--   snow sql -c <connection_name> -f snowflake/10_gold_publish.sql -D "RUN_ID=20261120T215500Z"
--
-- No new storage integration and no new stage are needed, which the issue left open:
-- 00_setup.sql section 4 already allows the WHOLE bucket
--   (STORAGE_ALLOWED_LOCATIONS = ('gcs://<GCS_BUCKET>/'))
-- and section 6's stage is the bucket root (URL = 'gcs://<GCS_BUCKET>/'), so gold/ is
-- inside both. The GCP side is settled too (Tianrun's review of PR #53, 11/27): the
-- custom role snowflakeGcsReader is bound at the bucket, not on staged/, and carries no
-- IAM condition, so Snowflake can read gold/. An empty LIST in section 1 now means only
-- that the notebook has not published yet.
--
-- Re-runnable, in both senses:
--   * Same RUN_ID twice -> COPY keeps load metadata per table and skips files it has
--     already read, so the second run loads 0 files and adds 0 rows.
--   * A new RUN_ID (the notebook ran again) -> new files at a new path, so RAW gains a
--     second copy of every row. That is on purpose: RAW is the lineage, the same way
--     01_raw_copy.sql keeps re-uploaded files. Section 3 then rebuilds STAGING from the
--     newest _RUN_ID only, so the STAGING row counts do not move. Section 5 checks that.
--
-- RAW tables are CREATE IF NOT EXISTS, like 01_raw_copy.sql: replacing one would make
-- Snowflake forget which files it has loaded and reload everything.


-- =====================================================================
-- 1. What this run uploaded
--    The manifest spark/04_publish_gold.py wrote next to the data. Section 5 checks
--    STAGING against it, so Snowflake can answer "did every row arrive" by itself.
-- =====================================================================
USE ROLE LOADER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.RAW;

LIST @INSIDERS.RAW.GCS_RAW/gold/_manifests/run_id=<% RUN_ID %>/;

CREATE OR REPLACE TEMPORARY VIEW INSIDERS.RAW.GOLD_MANIFEST AS
SELECT $1::STRING  AS RUN_ID,
       $2::STRING  AS TABLE_NAME,
       $3::NUMBER  AS ROWS_EXPECTED,
       $4::NUMBER  AS FILES_EXPECTED,
       $5::NUMBER  AS BYTES_EXPECTED,
       $6::STRING  AS WRITTEN_AT_UTC
FROM @INSIDERS.RAW.GCS_RAW/gold/_manifests/run_id=<% RUN_ID %>/
     (FILE_FORMAT => 'INSIDERS.RAW.ID_MAP_CSV');   -- comma, quoted, SKIP_HEADER = 1

SELECT * FROM INSIDERS.RAW.GOLD_MANIFEST;   -- expect one row per published table

-- Always written out as INSIDERS.RAW.GOLD_MANIFEST below. A temporary view
-- lives in the schema that was current when it was created, and sections 3-6
-- switch to STAGING and OPS, so the bare name would not resolve there
-- (Tianrun's review of PR #53, 11/22).


-- =====================================================================
-- 2. RAW: the Parquet as it is, plus which run and which file it came from.
--    Column names and types follow spark/jobs/gold_13f.py; MATCH_BY_COLUMN_NAME
--    maps them by name, so the order here does not matter. It maps only the names
--    that exist on both sides: a column the Parquet has and the table does not is
--    dropped without an error, so adding a column in Databricks means adding it
--    here AND, for a table that already exists, to the ALTER list below.
-- =====================================================================
CREATE TABLE IF NOT EXISTS GOLD_13F_HOLDERS_BY_CUSIP (
  QUARTER                 STRING,
  CUSIP                   STRING,
  HOLDERS                 NUMBER,
  HOLDING_ROWS            NUMBER,
  VALUE_USD               NUMBER(38,0),
  CUSIP_CHECK_DIGIT_OK    BOOLEAN,
  TITLE_OF_CLASS          STRING,
  TITLE_LOOKS_NON_COMMON  BOOLEAN,
  CUSIP6                  STRING,
  CIK                     STRING,
  TICKER                  STRING,
  CATEGORY                STRING,
  NEEDS_REVIEW            STRING,
  IN_UNIVERSE_LAKEHOUSE   BOOLEAN,
  _RUN_ID                 STRING,
  _PUBLISHED_AT_UTC       STRING,
  _SOURCE_FILE            STRING,
  _FILE_LAST_MODIFIED     TIMESTAMP_NTZ,
  _LOADED_AT              TIMESTAMP_NTZ
);

CREATE TABLE IF NOT EXISTS GOLD_13F_FUND_BUYING (
  QUARTER                       STRING,
  CIK                           STRING,
  CUSIP                         STRING,
  TICKER                        STRING,
  CATEGORY                      STRING,
  TITLE_OF_CLASS                STRING,
  HOLDERS                       NUMBER,
  HOLDERS_RULE                  STRING,
  REQUIRE_POSITIVE_SHARES       BOOLEAN,
  N_CUSIPS                      NUMBER,
  PREV_QUARTER                  STRING,
  CUSIP_PREV                    STRING,
  HOLDERS_PREV                  NUMBER,
  HOLDER_GROWTH                 FLOAT,
  HOLDER_GROWTH_P80_LAKEHOUSE   FLOAT,
  IN_UNIVERSE_LAKEHOUSE         BOOLEAN,
  IS_FUND_BUYING_LAKEHOUSE      BOOLEAN,
  HOLDING_ROWS                  NUMBER,
  VALUE_USD                     NUMBER(38,0),
  NEEDS_REVIEW                  STRING,
  _RUN_ID                       STRING,
  _PUBLISHED_AT_UTC             STRING,
  _SOURCE_FILE                  STRING,
  _FILE_LAST_MODIFIED           TIMESTAMP_NTZ,
  _LOADED_AT                    TIMESTAMP_NTZ
);

-- D10 v4 (CLO-54) added HOLDERS_RULE and N_CUSIPS to Gold. CREATE IF NOT EXISTS
-- above leaves an already-loaded table alone, so an account that ran this file
-- before v4 would still have the old shape -- and a COPY into that old shape does
-- NOT fail. Tianrun loaded a Parquet carrying both new columns into a copy of the
-- pre-v4 table on 11/27 and got LOADED, 3 rows, 0 errors, with the extra columns
-- silently dropped (his review of PR #53; Frank said the same on CLO-54 step 5).
-- So these two statements are the whole migration, and nothing before the
-- backtest's -20104 would notice if they were left out.
-- The rows loaded before v4 keep NULL, which is honest: they were counted the
-- other way.
ALTER TABLE GOLD_13F_FUND_BUYING ADD COLUMN IF NOT EXISTS HOLDERS_RULE STRING;
ALTER TABLE GOLD_13F_FUND_BUYING ADD COLUMN IF NOT EXISTS N_CUSIPS NUMBER;
-- signals.yaml v5 (CLO-119) added REQUIRE_POSITIVE_SHARES the same way: a run
-- that counted 0-share placeholder rows and one that did not are different
-- numbers under the same thresholds, and the column is how a reader tells
-- them apart. NULL on rows loaded before v5, for the same reason as above.
ALTER TABLE GOLD_13F_FUND_BUYING ADD COLUMN IF NOT EXISTS REQUIRE_POSITIVE_SHARES BOOLEAN;

-- PATTERN pins the load to this run's directory. Without it a COPY from gold/
-- would also pick up every earlier run's files -- which COPY would skip as
-- already loaded today, and would not skip after a RAW table is ever recreated.
COPY INTO GOLD_13F_HOLDERS_BY_CUSIP
  FROM @INSIDERS.RAW.GCS_RAW/gold/thirteenf_holders_by_cusip/run_id=<% RUN_ID %>/
  FILE_FORMAT = (TYPE = PARQUET)
  MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE
  INCLUDE_METADATA = (
    _SOURCE_FILE = METADATA$FILENAME,
    _FILE_LAST_MODIFIED = METADATA$FILE_LAST_MODIFIED,
    _LOADED_AT = METADATA$START_SCAN_TIME
  )
  PATTERN = '.*gold/thirteenf_holders_by_cusip/run_id=<% RUN_ID %>/.*[.]parquet';

COPY INTO GOLD_13F_FUND_BUYING
  FROM @INSIDERS.RAW.GCS_RAW/gold/thirteenf_fund_buying/run_id=<% RUN_ID %>/
  FILE_FORMAT = (TYPE = PARQUET)
  MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE
  INCLUDE_METADATA = (
    _SOURCE_FILE = METADATA$FILENAME,
    _FILE_LAST_MODIFIED = METADATA$FILE_LAST_MODIFIED,
    _LOADED_AT = METADATA$START_SCAN_TIME
  )
  PATTERN = '.*gold/thirteenf_fund_buying/run_id=<% RUN_ID %>/.*[.]parquet';


-- =====================================================================
-- 3. STAGING: the newest run, and only the newest run.
--    This is where "re-runnable" is actually enforced. Publishing again gives RAW
--    a second copy of every row under a new _RUN_ID; taking MAX(_RUN_ID) per table
--    leaves STAGING with the same number of rows it had before.
--    _RUN_ID sorts chronologically on purpose (20261120T215500Z), so MAX is newest.
--    CREATE OR REPLACE, not MERGE: Gold is rebuilt whole in Databricks, so there is
--    no incremental key to merge on, and replacing is cheaper and leaves no stale
--    rows from a quarter that disappeared upstream.
-- =====================================================================
USE ROLE TRANSFORMER;
USE SCHEMA INSIDERS.STAGING;

CREATE OR REPLACE TABLE GOLD_13F_HOLDERS_BY_CUSIP AS
SELECT * EXCLUDE (_SOURCE_FILE, _FILE_LAST_MODIFIED, _LOADED_AT)
FROM INSIDERS.RAW.GOLD_13F_HOLDERS_BY_CUSIP
WHERE _RUN_ID = (SELECT MAX(_RUN_ID) FROM INSIDERS.RAW.GOLD_13F_HOLDERS_BY_CUSIP);

CREATE OR REPLACE TABLE GOLD_13F_FUND_BUYING AS
SELECT * EXCLUDE (_SOURCE_FILE, _FILE_LAST_MODIFIED, _LOADED_AT)
FROM INSIDERS.RAW.GOLD_13F_FUND_BUYING
WHERE _RUN_ID = (SELECT MAX(_RUN_ID) FROM INSIDERS.RAW.GOLD_13F_FUND_BUYING);


-- =====================================================================
-- 4. Grain checks: one row per (quarter, CUSIP) and per (quarter, issuer CIK).
--    Gold guarantees this on the Databricks side (spark/03_gold_13f.py section 6);
--    checking it again here is how a half-loaded COPY shows up as something other
--    than a wrong number much later.
-- =====================================================================
SELECT 'STAGING.GOLD_13F_HOLDERS_BY_CUSIP' AS TABLE_NAME,
       COUNT(*) AS ROWS_LOADED,
       COUNT(DISTINCT QUARTER || '|' || CUSIP) AS DISTINCT_KEYS,
       IFF(COUNT(*) = COUNT(DISTINCT QUARTER || '|' || CUSIP), 'MATCH', 'DIFF') AS STATUS
FROM INSIDERS.STAGING.GOLD_13F_HOLDERS_BY_CUSIP
UNION ALL
SELECT 'STAGING.GOLD_13F_FUND_BUYING',
       COUNT(*),
       COUNT(DISTINCT QUARTER || '|' || CIK),
       IFF(COUNT(*) = COUNT(DISTINCT QUARTER || '|' || CIK), 'MATCH', 'DIFF')
FROM INSIDERS.STAGING.GOLD_13F_FUND_BUYING;

-- Which rule counted these holders (D10 v4, CLO-54). Expect exactly one row,
-- combine_distinct_funds -- the value Gold copied out of
-- config/signals.yaml universe.multi_class.holders.
--   * Two rows: the Delta table itself is mixed. Gold writes a quarter at a
--     time with replaceWhere, so quarters rebuilt before the config changed
--     still carry the old rule. Rebuild the odd quarters in Databricks.
--   * NULL: the publish run predates the column.
-- Either way 11_backtest.sql stops on it (-20104 / -20105); this query is here
-- so the reason is visible at load time rather than three files later.
SELECT HOLDERS_RULE,
       COUNT(*) AS ROWS_LOADED,
       MIN(QUARTER) AS FIRST_QUARTER,
       MAX(QUARTER) AS LAST_QUARTER
FROM INSIDERS.STAGING.GOLD_13F_FUND_BUYING
GROUP BY HOLDERS_RULE
ORDER BY ROWS_LOADED DESC;


-- =====================================================================
-- 5. The done criterion: STAGING rows = what Databricks said it published.
--    Expected comes from the manifest, not from a number typed in here.
--    Every row must say MATCH. A DIFF means COPY dropped or doubled rows; look at
--    the COPY history first:
--      SELECT * FROM TABLE(INFORMATION_SCHEMA.COPY_HISTORY(
--        TABLE_NAME => 'INSIDERS.RAW.GOLD_13F_FUND_BUYING',
--        START_TIME => DATEADD(hour, -2, CURRENT_TIMESTAMP())));
-- =====================================================================
WITH LOADED AS (
  SELECT 'thirteenf_holders_by_cusip' AS TABLE_NAME, COUNT(*) AS ROWS_LOADED, MAX(_RUN_ID) AS RUN_ID
  FROM INSIDERS.STAGING.GOLD_13F_HOLDERS_BY_CUSIP
  UNION ALL
  SELECT 'thirteenf_fund_buying', COUNT(*), MAX(_RUN_ID)
  FROM INSIDERS.STAGING.GOLD_13F_FUND_BUYING
)
SELECT m.TABLE_NAME,
       m.RUN_ID            AS MANIFEST_RUN_ID,
       l.RUN_ID            AS LOADED_RUN_ID,
       m.ROWS_EXPECTED,
       l.ROWS_LOADED,
       l.ROWS_LOADED - m.ROWS_EXPECTED AS DIFF,
       IFF(l.ROWS_LOADED = m.ROWS_EXPECTED AND l.RUN_ID = m.RUN_ID, 'MATCH', 'DIFF') AS STATUS
FROM INSIDERS.RAW.GOLD_MANIFEST m
FULL OUTER JOIN LOADED l ON l.TABLE_NAME = m.TABLE_NAME
ORDER BY m.TABLE_NAME;


-- =====================================================================
-- 6. Keep the result, so CLO-67's reconciliation can see it without anyone
--    re-running this file.
--
--    Its own table, deliberately NOT OPS.RECON_CHECK. That table is one batch per
--    run of 07_recon_checks.sql, and its reporting queries (and the check-in slide)
--    read "the newest batch" as checked_at_utc = MAX(checked_at_utc). Appending a
--    batch from this file would make the newest batch two Gold rows and hide every
--    check 07 wrote. Same column shape though, so @liaotianrun can fold it into 07
--    as another layer whenever that is the right move (CLO-66 / CLO-67).
-- =====================================================================
USE SCHEMA INSIDERS.OPS;

CREATE TABLE IF NOT EXISTS GOLD_PUBLISH_LOG (
  run_id          VARCHAR       NOT NULL,   -- the Databricks run that produced the files
                                              -- ('unknown' only if neither side named one)
  table_name      VARCHAR       NOT NULL,   -- gold table, as spark/jobs/publish_gold.py names it
  rows_expected   NUMBER(38,0),             -- from the manifest on GCS
  rows_loaded     NUMBER(38,0),             -- in INSIDERS.STAGING after this run
  result          VARCHAR(5)    NOT NULL,   -- MATCH or DIFF
  checked_at_utc  TIMESTAMP_NTZ NOT NULL,
  PRIMARY KEY (run_id, table_name, checked_at_utc)
) COMMENT = 'CLO-56: Databricks Gold -> Snowflake row counts (snowflake/10_gold_publish.sql)';

-- Same comparison as section 5, deliberately: rows AND run. Counting rows
-- alone would log MATCH for a table whose COPY never arrived, because STAGING
-- still holds the previous run and the row count has not moved -- while
-- section 5, which does compare the run, printed DIFF for it. FULL OUTER so a
-- table that is in one side and not the other is a logged DIFF rather than a
-- missing line (Tianrun's review of PR #53, 11/21).
INSERT INTO GOLD_PUBLISH_LOG (run_id, table_name, rows_expected, rows_loaded, result, checked_at_utc)
WITH LOADED AS (
  SELECT 'thirteenf_holders_by_cusip' AS TABLE_NAME, COUNT(*) AS ROWS_LOADED,
         MAX(_RUN_ID) AS RUN_ID
  FROM INSIDERS.STAGING.GOLD_13F_HOLDERS_BY_CUSIP
  UNION ALL
  SELECT 'thirteenf_fund_buying', COUNT(*), MAX(_RUN_ID)
  FROM INSIDERS.STAGING.GOLD_13F_FUND_BUYING
)
SELECT COALESCE(m.RUN_ID, l.RUN_ID, 'unknown'),
       COALESCE(m.TABLE_NAME, l.TABLE_NAME),
       m.ROWS_EXPECTED,
       l.ROWS_LOADED,
       IFF(l.ROWS_LOADED = m.ROWS_EXPECTED AND l.RUN_ID = m.RUN_ID, 'MATCH', 'DIFF'),
       CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ
FROM INSIDERS.RAW.GOLD_MANIFEST m
FULL OUTER JOIN LOADED l ON l.TABLE_NAME = m.TABLE_NAME;

SELECT * FROM GOLD_PUBLISH_LOG ORDER BY checked_at_utc DESC, table_name LIMIT 10;
