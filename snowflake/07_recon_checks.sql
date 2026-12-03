-- snowflake/07_recon_checks.sql
-- CLO-66 · P8-1 The check table: every reconciliation check is one row (check name, source number,
-- warehouse number, MATCH / DIFF, time). One run of this file runs every check and writes the rows.
--
-- Run after 01-06 (TRANSFORMER), with the same periods as 01_raw_copy.sql:
--   snow sql -c <connection_name> -f snowflake/07_recon_checks.sql \
--     -D "FORM345_PERIODS=2024q4|2025q1|2025q2|2025q3|2025q4" \
--     -D "FORM13F_PERIODS=01jun2025-31aug2025|01sep2025-30nov2025"
-- All history: the -D values of 01's header (e.g. FORM13F_PERIODS=[^/]+). Without the -D values the
-- CLI stops with "SQL rendering error" before running anything.
--
-- Same shape as the Week 4 dw-reconcile check: one row per check, MATCH when the two numbers are
-- equal, otherwise DIFF. No tolerance. The checks below compare counts, but the two value columns
-- are NUMBER(38,6) so that totals with decimals (Form 4 shares are NUMBER(28,6), CLO-67/68) are
-- stored as they are instead of being rounded. A side that has no number (a file missing from
-- RAW, say) is NULL, and the check is DIFF.
--
-- Each run appends one batch to OPS.RECON_CHECK. All rows of a batch share one checked_at_utc, so
-- earlier runs stay for comparison. The queries at the end print the newest batch.
--
-- The checks, by layer (the part of check_name before " | "):
--   1 SEC file -> RAW (rows)    Per staged file: the rows CLO-37's converter counted while reading the
--                               SEC zip (field "rows" in manifests/staged_<source>.jsonl) against the
--                               newest version of that file in RAW.FORM345_* / RAW.FORM13F_* (what 01
--                               COPYs). Only tables that have a RAW table (01 skips the others, e.g. 13F
--                               SUMMARYPAGE) and only the periods passed in. The id_map has no staged
--                               manifest, so it is only in layer 2.
--   2 RAW -> STAGING (rows)     OPS.RECON_STAGING_ROWS (02_staging.sql): one row per staged file, or with
--                               FORM345_SOURCE=cloudsql one row per Cloud SQL data set and table for
--                               Form 3/4/5 (check names "cloudsql/<period>/<table>"). SEC file -> Cloud SQL
--                               -> RAW.CLOUDSQL_* is CLO-68's (ingestion/recon/form4_three_way.py).
--   3 STAGING -> MART (rows)    OPS.RECON_MART_ROWS (05_mart.sql).
--   4 NYSE calendar vs SPY (days)  Days SPY has a price against NYSE trading days in MART.DIM_DATE, over
--                               SPY's whole range in the Marketplace table. Expected DIFF by 1 day:
--                               2025-04-14 is a trading day with no price data at all (Linear CLO-60).
--                               This compares counts only; OPS.RECON_TRADING_CALENDAR lists the days.
-- CLO-67 (13F totals) and CLO-68 (Form 4 via Cloud SQL) add their checks as more UNION ALL branches.

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;


-- =====================================================================
-- 1. The check table.
--    IF NOT EXISTS: an existing table is left as it is, so a change to a column here does not
--    take effect on its own. To change a column, DROP TABLE INSIDERS.OPS.RECON_CHECK first, then
--    re-run this file (earlier batches are lost).
-- =====================================================================
CREATE TABLE IF NOT EXISTS INSIDERS.OPS.RECON_CHECK (
  check_name      VARCHAR       NOT NULL,   -- '<layer> | <what is compared>'
  source_value    NUMBER(38,6),             -- the upstream number; NULL when there is none
  warehouse_value NUMBER(38,6),             -- the warehouse's number; NULL when there is none
  result          VARCHAR(5)    NOT NULL,   -- MATCH or DIFF
  checked_at_utc  TIMESTAMP_NTZ NOT NULL,   -- one value per run
  PRIMARY KEY (check_name, checked_at_utc)
) COMMENT = 'CLO-66: reconciliation checks, one row per check per run (snowflake/07_recon_checks.sql)';


-- =====================================================================
-- 2. Run every check and append the batch.
-- =====================================================================
INSERT INTO INSIDERS.OPS.RECON_CHECK (check_name, source_value, warehouse_value, result, checked_at_utc)
WITH manifest AS (
  SELECT PARSE_JSON($1) AS m
  FROM @INSIDERS.RAW.GCS_RAW/manifests/
       (FILE_FORMAT => 'INSIDERS.RAW.SEC_LINE', PATTERN => '.*manifests/staged_(form345|13f)[.]jsonl')
  WHERE NULLIF(TRIM($1), '') IS NOT NULL
),
manifest_files AS (   -- staged tables that 01 loads into RAW
  SELECT m['source']::VARCHAR AS source, m['period']::VARCHAR AS period, m['table']::VARCHAR AS sec_table,
         m['rows']::NUMBER(38,0) AS file_rows
  FROM manifest
  WHERE (DECODE(m['source']::VARCHAR, 'form345', 'FORM345_', '13f', 'FORM13F_') || m['table']::VARCHAR)
        IN (SELECT table_name FROM INSIDERS.INFORMATION_SCHEMA.TABLES WHERE table_schema = 'RAW')
),
raw_loaded AS (   -- rows per staged file and file version in RAW
  SELECT _SOURCE_FILE AS f, _FILE_LAST_MODIFIED AS v, COUNT(*) AS n FROM INSIDERS.RAW.FORM345_SUBMISSION GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM345_REPORTINGOWNER GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM345_NONDERIV_TRANS GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM345_NONDERIV_HOLDING GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM345_DERIV_TRANS GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM345_DERIV_HOLDING GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM345_FOOTNOTES GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM13F_SUBMISSION GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM13F_COVERPAGE GROUP BY 1, 2
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM13F_INFOTABLE GROUP BY 1, 2
),
raw_files AS (    -- newest version of each file; source / period / table from its path
  SELECT REGEXP_SUBSTR(f, '(form345|13f)/', 1, 1, 'e') AS source,
         REGEXP_SUBSTR(f, '(form345|13f)/([^/]+)/', 1, 1, 'e', 2) AS period,
         REGEXP_SUBSTR(f, '([A-Z0-9_]+)[.]tsv[.]gz$', 1, 1, 'e') AS sec_table,
         n AS raw_rows
  FROM raw_loaded
  QUALIFY ROW_NUMBER() OVER (PARTITION BY f ORDER BY v DESC) = 1
),
file_to_raw AS (
  SELECT COALESCE(f.source, r.source) AS source, COALESCE(f.period, r.period) AS period,
         COALESCE(f.sec_table, r.sec_table) AS sec_table, f.file_rows, r.raw_rows
  FROM manifest_files f
  FULL OUTER JOIN raw_files r ON r.source = f.source AND r.period = f.period AND r.sec_table = f.sec_table
),
spy AS (
  SELECT DISTINCT DATE AS date FROM SNOWFLAKE_CURATED_DATA_FREE.PUBLIC_DATA_FREE.STOCK_PRICE_TIMESERIES
  WHERE TICKER = 'SPY' AND VARIABLE = 'post-market_close_adjusted' AND VALUE IS NOT NULL
),
checks AS (
  SELECT '1 SEC file -> RAW (rows) | ' || source || '/' || period || '/' || sec_table AS check_name,
         file_rows AS source_value, raw_rows AS warehouse_value
  FROM file_to_raw
  WHERE (source = 'form345' AND REGEXP_LIKE(period, '(<% FORM345_PERIODS %>)'))
     OR (source = '13f' AND REGEXP_LIKE(period, '(<% FORM13F_PERIODS %>)'))
  UNION ALL
  SELECT '2 RAW -> STAGING (rows) | ' || source || '/' || period || '/' || sec_table || ' -> ' || COALESCE(staging_table, '(none)'),
         raw_rows, staging_rows
  FROM INSIDERS.OPS.RECON_STAGING_ROWS
  UNION ALL
  SELECT '3 STAGING -> MART (rows) | ' || mart_table || ' vs ' || source, source_rows, mart_rows
  FROM INSIDERS.OPS.RECON_MART_ROWS
  UNION ALL
  SELECT '4 NYSE calendar vs SPY (days) | days SPY has a price vs NYSE trading days in MART.DIM_DATE, '
         || 'over the SPY date range; known gap: 2025-04-14 has no price data',
         (SELECT COUNT(*) FROM spy),
         (SELECT COUNT_IF(is_trading_day) FROM INSIDERS.MART.DIM_DATE
          WHERE date BETWEEN (SELECT MIN(date) FROM spy) AND (SELECT MAX(date) FROM spy))
)
SELECT check_name, source_value, warehouse_value,
       IFF(source_value = warehouse_value, 'MATCH', 'DIFF'),   -- a NULL side gives DIFF
       CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ
FROM checks;


-- =====================================================================
-- 3. The newest batch: one line per layer (for the slide), then every check.
--    duplicate_names should be 0 (check names are the key within a run).
--    Last: checks whose numbers differ from the batch before. After re-running 01-06 on the same
--    inputs (CLO-61: a re-run gives the same rows), and running this file twice, it returns no rows.
--    A check only in one of the two batches is listed too (one side NULL).
-- =====================================================================
SELECT SPLIT_PART(check_name, ' | ', 1) AS layer, COUNT(*) AS checks,
       COUNT_IF(result = 'MATCH') AS n_match, COUNT_IF(result = 'DIFF') AS n_diff,
       COUNT(*) - COUNT(DISTINCT check_name) AS duplicate_names, MAX(checked_at_utc) AS checked_at_utc
FROM INSIDERS.OPS.RECON_CHECK
WHERE checked_at_utc = (SELECT MAX(checked_at_utc) FROM INSIDERS.OPS.RECON_CHECK)
GROUP BY layer
ORDER BY layer;

SELECT check_name, source_value, warehouse_value, result, checked_at_utc
FROM INSIDERS.OPS.RECON_CHECK
WHERE checked_at_utc = (SELECT MAX(checked_at_utc) FROM INSIDERS.OPS.RECON_CHECK)
ORDER BY check_name;

WITH last2 AS (   -- k = 1 the newest batch, k = 2 the one before
  SELECT c.*, DENSE_RANK() OVER (ORDER BY c.checked_at_utc DESC) AS k
  FROM INSIDERS.OPS.RECON_CHECK c
  QUALIFY k <= 2
)
SELECT COALESCE(n.check_name, p.check_name) AS check_name,
       p.source_value AS prev_source_value, n.source_value AS source_value,
       p.warehouse_value AS prev_warehouse_value, n.warehouse_value AS warehouse_value,
       p.checked_at_utc AS prev_checked_at_utc, n.checked_at_utc AS checked_at_utc
FROM (SELECT * FROM last2 WHERE k = 1) n
FULL OUTER JOIN (SELECT * FROM last2 WHERE k = 2) p ON p.check_name = n.check_name
WHERE NOT EQUAL_NULL(n.source_value, p.source_value) OR NOT EQUAL_NULL(n.warehouse_value, p.warehouse_value)
   OR n.check_name IS NULL OR p.check_name IS NULL
ORDER BY check_name;
