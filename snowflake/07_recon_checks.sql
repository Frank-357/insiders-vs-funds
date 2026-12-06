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
-- equal, otherwise DIFF. No tolerance. Layers 1-4 and 7 compare counts, layer 8 compares totals; the
-- two value columns are NUMBER(38,6) so that totals with decimals (Form 4 shares are NUMBER(28,6),
-- CLO-67/68) are stored as they are instead of being rounded. A side that has no number (a file missing from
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
--                               SIGNATURE) and only the periods passed in. The id_map has no staged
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
--   7 13F SUMMARYPAGE vs INFOTABLE (filings)  CLO-67. A 13F's summary page states how many rows its
--                               information table has (TABLEENTRYTOTAL) and their total value
--                               (TABLEVALUETOTAL). OPS.RECON_13F_SUMMARYPAGE (section 2) compares both,
--                               one row per filing, with that filing's rows and SUM(VALUE) in
--                               STAGING.FORM13F_INFOTABLE: all rows, options and PRN included (before
--                               options are removed, docs/data_model.md). Both sides are as filed, in the
--                               filing's own unit, so the 2023-01-03 change from $1,000s to dollars does
--                               not enter. The check is one row per 13F data set period: source_value =
--                               filings, warehouse_value = filings whose two totals both equal their
--                               INFOTABLE's, so warehouse_value / source_value is the MATCH share. A row
--                               per filing would add 17,629 rows a run for the two check-in periods (all
--                               54 periods have 326,126 summary pages), so, as with layer 4, the filings
--                               are in the view and section 4 prints how many there are per period and
--                               diff_kind. This layer checks the source data, not the load: DIFFs are
--                               expected, because for those filings the two SEC files already disagree.
--                               The view's diff_kind says what each DIFF is (Linear CLO-67's groups).
--   8 STAGING -> MART (totals)  Layer 3 compares row counts only; this layer compares totals, so a line
--                               that is there but lost or doubled its number is caught too. Detail in
--                               OPS.RECON_MART_TOTALS (section 2b), one row per check:
--                               FACT_INSIDER_TXN: SUM(shares) per quarter x transaction_code against
--                               STAGING.TRANSACTION_LINE (not is_holding), quarter from transaction_date the
--                               way 05 sets it; a missing date or code is '(none)'.
--                               FACT_FUND_HOLDING: per quarter it holds, rows (SUM(n_infotable_rows)),
--                               SUM(shares) and SUM(value_usd) against the STAGING.FORM13F_INFOTABLE lines
--                               05 builds the fact from (section 5 of 05_mart.sql, copied here; a test checks
--                               the copy is the same). 0-share rows count on both sides (CLO-119: the fact
--                               keeps them). value_usd uses 05's unit rule ($1,000s before 2023-01-03 by
--                               filing date), so a MATCH says the load kept the amounts, not that the
--                               amounts are right: CLO-118 (Frank 12/4, option B) lists filings whose
--                               INFOTABLE is in the other unit.
--                               A total on one side only (a quarter or code the other side lacks) is NULL
--                               there, and the check is DIFF. Quarters 05 did not build are not compared.
-- Layers 5 and 6 are CLO-68's (Form 4 via Cloud SQL): ingestion/recon/form4_three_way.py writes its own
-- batch to OPS.RECON_CHECK (5 SEC file -> Cloud SQL, 6 Cloud SQL -> Snowflake), so 13F here is layer 7.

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
-- 2. Layer 7 detail (CLO-67): one row per 13F filing that has a summary page or information table
--    rows. A missing summary page gives NULL totals (DIFF); missing table rows count as 0 rows, $0.
--    Most 13F-NT notices have neither and are not here; the few with a summary page say 0 / 0.
--    diff_kind: why a filing is DIFF, the groups of Linear CLO-67 (11/30), tested in this order, the
--    first that holds wins. e / v = the summary page's TABLEENTRYTOTAL / TABLEVALUETOTAL, n / s = the
--    filing's INFOTABLE rows / SUM(VALUE), n_zero = its rows with VALUE = 0; all as filed, so "$"
--    is the filing's own unit. '00 MATCH' is the same as result = 'MATCH'. NULLIF in 09: a $0 summary
--    page that matches none of the groups above would otherwise stop the view with "Division by zero"
--    (one filing in the 54 periods, 0000950123-22-006577; it is '11').
-- =====================================================================
CREATE OR REPLACE VIEW INSIDERS.OPS.RECON_13F_SUMMARYPAGE
  COMMENT = 'CLO-67: per 13F filing, SUMMARYPAGE TABLEENTRYTOTAL / TABLEVALUETOTAL vs STAGING.FORM13F_INFOTABLE rows / SUM(VALUE)'
AS
WITH info AS (
  SELECT SOURCE_PERIOD, ACCESSION_NUMBER, COUNT(*) AS infotable_rows, SUM(VALUE) AS infotable_value,
         COUNT_IF(VALUE = 0) AS infotable_zero_rows
  FROM INSIDERS.STAGING.FORM13F_INFOTABLE
  GROUP BY SOURCE_PERIOD, ACCESSION_NUMBER
),
filing AS (
  SELECT COALESCE(p.SOURCE_PERIOD, i.SOURCE_PERIOD) AS source_period,
         COALESCE(p.ACCESSION_NUMBER, i.ACCESSION_NUMBER) AS accession_number,
         p.ISCONFIDENTIALOMITTED AS is_confidential_omitted,
         p.OTHERINCLUDEDMANAGERSCOUNT AS other_included_managers,
         p.TABLEENTRYTOTAL AS table_entry_total, COALESCE(i.infotable_rows, 0) AS infotable_rows,
         p.TABLEVALUETOTAL AS table_value_total, COALESCE(i.infotable_value, 0) AS infotable_value,
         COALESCE(i.infotable_zero_rows, 0) AS infotable_zero_rows
  FROM INSIDERS.STAGING.FORM13F_SUMMARYPAGE p
  FULL OUTER JOIN info i ON i.SOURCE_PERIOD = p.SOURCE_PERIOD AND i.ACCESSION_NUMBER = p.ACCESSION_NUMBER
),
classified AS (
  SELECT *,
         CASE
           WHEN e = n AND v = s THEN '00 MATCH'
           WHEN e IS NULL OR v IS NULL THEN '00b no summary page or blank total'
           WHEN e = n AND ABS(s - v) <= n THEN '01 value: rounding, |diff| <= $1 per row'
           WHEN e = n AND ABS(v / 1000 - s) <= n THEN '02 value: INFOTABLE in $000, SUMMARYPAGE in $'
           WHEN e = n AND ABS(s / 1000 - v) <= n THEN '03 value: SUMMARYPAGE in $000, INFOTABLE in $'
           WHEN e = 0 AND v = 0 AND n_zero = n THEN '04 summary 0 rows / $0, INFOTABLE rows all VALUE 0'
           WHEN e = 0 AND v = 0 THEN '05 summary 0 rows / $0, INFOTABLE has holdings'
           WHEN v > 0 AND v IN (n, e) AND v <> s THEN '05b TABLEVALUETOTAL holds a row count'
           WHEN v = s AND ABS(n - e) = 1 THEN '06 entries off by 1, value equal'
           WHEN v = s THEN '07 entries off by more than 1, value equal'
           WHEN conf AND (e > n OR v > s) THEN '08 ISCONFIDENTIALOMITTED = Y, summary above the public table'
           WHEN e = n AND ((s / NULLIF(v, 0)) BETWEEN 9.9 AND 10.1 OR (s / NULLIF(v, 0)) BETWEEN 0.099 AND 0.101)
             THEN '09 value only: x10 or /10'
           WHEN e = n AND REGEXP_LIKE(TO_VARCHAR(ABS(s - v)), '[1-9]0*') THEN '10 value only: diff is one digit (1-9 x 10^k)'
           WHEN e = n THEN '11 value only: no pattern'
           ELSE '12 entries and value both differ'
         END AS diff_kind
  FROM (SELECT *, table_entry_total AS e, infotable_rows AS n, table_value_total AS v, infotable_value AS s,
               is_confidential_omitted AS conf, infotable_zero_rows AS n_zero
        FROM filing)
)
SELECT f.source_period, f.accession_number, s.CIK AS filer_cik, s.SUBMISSIONTYPE AS submission_type,
       c.REPORTTYPE AS report_type, c.AMENDMENTTYPE AS amendment_type, s.FILING_DATE AS filing_date,
       f.is_confidential_omitted, f.other_included_managers,
       f.table_entry_total, f.infotable_rows, f.table_value_total, f.infotable_value,
       IFF(f.table_entry_total = f.infotable_rows, 'MATCH', 'DIFF') AS entries_result,   -- a NULL side gives DIFF
       IFF(f.table_value_total = f.infotable_value, 'MATCH', 'DIFF') AS value_result,
       IFF(entries_result = 'MATCH' AND value_result = 'MATCH', 'MATCH', 'DIFF') AS result,
       f.diff_kind
FROM classified f
LEFT JOIN INSIDERS.STAGING.FORM13F_SUBMISSION s ON s.ACCESSION_NUMBER = f.accession_number
LEFT JOIN INSIDERS.STAGING.FORM13F_COVERPAGE c ON c.ACCESSION_NUMBER = f.accession_number;


-- =====================================================================
-- 2b. Layer 8 detail: STAGING totals against MART totals, one row per check.
--     cfg ... lines: the INFOTABLE lines FACT_FUND_HOLDING is built from, the same CTEs as section 5
--     of 05_mart.sql (snowflake/tests/test_recon_totals.py checks they are the same text), with
--     MART.DIM_DATE for DIM_DATE_NEW and, instead of HOLDING_QUARTERS, the quarters the fact holds.
--     The event date reads the newest OPS.SIGNAL_CONFIG: if a config with another disclosure_lag_days
--     was loaded after 05 ran, the 13F totals are DIFF until 05 is re-run.
-- =====================================================================
CREATE OR REPLACE VIEW INSIDERS.OPS.RECON_MART_TOTALS
  COMMENT = 'CLO-66: MART totals against STAGING (Form 4 shares per quarter x transaction_code; 13F rows, shares, value_usd per quarter)'
AS
WITH cfg AS (
  SELECT config FROM INSIDERS.OPS.SIGNAL_CONFIG QUALIFY ROW_NUMBER() OVER (ORDER BY version DESC) = 1
), quarters AS (
  SELECT quarter, MAX(quarter_end_date) AS period_end FROM INSIDERS.MART.DIM_DATE
  WHERE quarter IN (SELECT DISTINCT quarter FROM INSIDERS.MART.FACT_FUND_HOLDING) GROUP BY quarter
), q AS (
  SELECT qs.quarter, qs.period_end, MIN(d.date) AS event_date
  FROM quarters qs CROSS JOIN cfg
  JOIN INSIDERS.MART.DIM_DATE d ON d.is_trading_day AND d.date >= DATEADD(day, cfg.config:fund_buying:disclosure_lag_days::INT, qs.period_end)
  GROUP BY qs.quarter, qs.period_end
), sub AS (
  SELECT s.ACCESSION_NUMBER AS acc, s.CIK AS fund_cik, s.FILING_DATE AS filing_date, q.quarter, q.period_end,
         s.SUBMISSIONTYPE = '13F-HR/A' OR COALESCE(c.ISAMENDMENT, FALSE) AS is_amend, c.AMENDMENTTYPE AS amendment_type
  FROM INSIDERS.STAGING.FORM13F_SUBMISSION s
  JOIN INSIDERS.STAGING.FORM13F_COVERPAGE c USING (ACCESSION_NUMBER)
  JOIN q ON q.period_end = s.PERIODOFREPORT
  WHERE s.SUBMISSIONTYPE IN ('13F-HR', '13F-HR/A')
    AND c.REPORTTYPE IN ('13F HOLDINGS REPORT', '13F COMBINATION REPORT')
    AND s.FILING_DATE <= q.event_date
), base0 AS (   -- the latest restatement, else the latest original
  SELECT fund_cik, quarter, acc AS base_acc, filing_date AS base_date, is_amend AS base_is_restatement
  FROM sub WHERE NOT is_amend OR amendment_type = 'RESTATEMENT'
  QUALIFY ROW_NUMBER() OVER (PARTITION BY fund_cik, quarter ORDER BY is_amend DESC, filing_date DESC, acc DESC) = 1
), orphan_base AS (   -- no original and no restatement: the earliest NEW HOLDINGS
  SELECT fund_cik, quarter, acc AS base_acc, filing_date AS base_date, FALSE AS base_is_restatement
  FROM sub s
  WHERE s.is_amend AND s.amendment_type = 'NEW HOLDINGS'
    AND NOT EXISTS (SELECT 1 FROM base0 b WHERE b.fund_cik = s.fund_cik AND b.quarter = s.quarter)
  QUALIFY ROW_NUMBER() OVER (PARTITION BY fund_cik, quarter ORDER BY filing_date, acc) = 1
), base AS (
  SELECT * FROM base0 UNION ALL SELECT * FROM orphan_base
), used AS (   -- an orphan base meets itself below and fails both tests, so it is not added twice
  SELECT b.fund_cik, b.quarter, b.base_acc AS acc, b.base_is_restatement AS is_amendment, b.base_acc, b.base_date FROM base b
  UNION ALL
  SELECT s.fund_cik, s.quarter, s.acc, TRUE, b.base_acc, b.base_date
  FROM sub s JOIN base b USING (fund_cik, quarter)
  WHERE s.is_amend AND s.amendment_type = 'NEW HOLDINGS'
    AND (s.filing_date > b.base_date OR (s.filing_date = b.base_date AND s.acc > b.base_acc))
), lines AS (
  SELECT u.fund_cik, u.quarter, i.CUSIP AS cusip, u.base_acc, u.base_date, u.is_amendment,
         i.SSHPRNAMT AS shares,
         i.VALUE * IFF(s.FILING_DATE < '2023-01-03'::DATE, 1000, 1) AS value_usd
  FROM used u
  JOIN INSIDERS.STAGING.FORM13F_INFOTABLE i ON i.ACCESSION_NUMBER = u.acc
  JOIN INSIDERS.STAGING.FORM13F_SUBMISSION s ON s.ACCESSION_NUMBER = u.acc
  WHERE i.SSHPRNAMTTYPE = 'SH' AND i.PUTCALL IS NULL
), fund_staging AS (
  SELECT quarter, COUNT(*) AS n_rows, COALESCE(SUM(shares), 0) AS shares, COALESCE(SUM(value_usd), 0) AS value_usd
  FROM lines GROUP BY quarter
), fund_mart AS (
  SELECT quarter, SUM(n_infotable_rows) AS n_rows, COALESCE(SUM(shares), 0) AS shares, COALESCE(SUM(value_usd), 0) AS value_usd
  FROM INSIDERS.MART.FACT_FUND_HOLDING GROUP BY quarter
), fund AS (
  SELECT COALESCE(s.quarter, m.quarter) AS quarter,
         s.n_rows AS s_rows, m.n_rows AS m_rows, s.shares AS s_shares, m.shares AS m_shares,
         s.value_usd AS s_value, m.value_usd AS m_value
  FROM fund_staging s FULL OUTER JOIN fund_mart m ON m.quarter = s.quarter
), txn_staging AS (   -- quarter as 05 sets it (section 4); a missing date or code is '(none)' on both sides
  SELECT COALESCE(YEAR(transaction_date) || 'Q' || QUARTER(transaction_date), '(none)') AS quarter,
         COALESCE(transaction_code, '(none)') AS transaction_code, COALESCE(SUM(shares), 0) AS shares
  FROM INSIDERS.STAGING.TRANSACTION_LINE
  WHERE NOT is_holding
  GROUP BY 1, 2
), txn_mart AS (
  SELECT COALESCE(quarter, '(none)') AS quarter, COALESCE(transaction_code, '(none)') AS transaction_code,
         COALESCE(SUM(shares), 0) AS shares
  FROM INSIDERS.MART.FACT_INSIDER_TXN
  GROUP BY 1, 2
)
SELECT 'FACT_INSIDER_TXN' AS mart_table, 'STAGING.TRANSACTION_LINE, not is_holding' AS source,
       COALESCE(s.quarter, m.quarter) AS quarter, COALESCE(s.transaction_code, m.transaction_code) AS transaction_code,
       'SUM(shares)' AS measure, s.shares AS source_value, m.shares AS mart_value
FROM txn_staging s
FULL OUTER JOIN txn_mart m ON m.quarter = s.quarter AND m.transaction_code = s.transaction_code
UNION ALL
SELECT 'FACT_FUND_HOLDING', 'STAGING.FORM13F_INFOTABLE, the lines 05 selects', quarter, NULL, 'rows', s_rows, m_rows FROM fund
UNION ALL
SELECT 'FACT_FUND_HOLDING', 'STAGING.FORM13F_INFOTABLE, the lines 05 selects', quarter, NULL, 'SUM(shares)', s_shares, m_shares FROM fund
UNION ALL
SELECT 'FACT_FUND_HOLDING', 'STAGING.FORM13F_INFOTABLE, the lines 05 selects', quarter, NULL, 'SUM(value_usd)', s_value, m_value FROM fund;


-- =====================================================================
-- 3. Run every check and append the batch.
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
  UNION ALL SELECT _SOURCE_FILE, _FILE_LAST_MODIFIED, COUNT(*) FROM INSIDERS.RAW.FORM13F_SUMMARYPAGE GROUP BY 1, 2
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
  UNION ALL
  SELECT '7 13F SUMMARYPAGE vs INFOTABLE (filings) | 13f/' || source_period
         || ': filings vs filings whose TABLEENTRYTOTAL and TABLEVALUETOTAL equal their INFOTABLE rows and SUM(VALUE)',
         COUNT(*), COUNT_IF(result = 'MATCH')
  FROM INSIDERS.OPS.RECON_13F_SUMMARYPAGE
  GROUP BY source_period
  UNION ALL
  SELECT '8 STAGING -> MART (totals) | ' || mart_table || ' ' || quarter
         || IFF(transaction_code IS NULL, '', ' code ' || transaction_code) || ': ' || measure || ' vs ' || source,
         source_value, mart_value
  FROM INSIDERS.OPS.RECON_MART_TOTALS
)
SELECT check_name, source_value, warehouse_value,
       IFF(source_value = warehouse_value, 'MATCH', 'DIFF'),   -- a NULL side gives DIFF
       CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ
FROM checks;


-- =====================================================================
-- 4. The newest batch: one line per layer (for the slide), then every check, then layer 7's filings
--    per period and diff_kind, then layer 8's totals that differ. duplicate_names should be 0 (check
--    names are the key within a run).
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

-- Layer 7: filings per period and diff_kind (why a filing is DIFF; '00 MATCH' are the MATCHes). The
-- DIFF filings themselves:
--   SELECT * FROM INSIDERS.OPS.RECON_13F_SUMMARYPAGE WHERE result = 'DIFF' ORDER BY source_period, diff_kind, accession_number;
SELECT source_period, diff_kind, COUNT(*) AS filings
FROM INSIDERS.OPS.RECON_13F_SUMMARYPAGE
GROUP BY source_period, diff_kind
ORDER BY source_period, diff_kind;

-- Layer 8: the totals that differ, with the difference (no rows when every layer 8 check is MATCH).
SELECT mart_table, quarter, transaction_code, measure, source_value, mart_value, mart_value - source_value AS diff
FROM INSIDERS.OPS.RECON_MART_TOTALS
WHERE NOT EQUAL_NULL(source_value, mart_value)
ORDER BY mart_table, quarter, transaction_code, measure;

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
