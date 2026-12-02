-- snowflake/16_perf_clustering.sql
-- CLO-64 · P7-7 Performance: would a clustering key on MART.FACT_INSIDER_TXN let Snowflake skip
-- micro-partitions? Measured on sorted TEMPORARY copies; no MART table is changed.
-- Record, numbers and the suggested key: docs/results/perf_clustering.md.
--
-- What it does, all in one session:
--   1. Context: the warehouse (size) and how the MART fact tables are laid out today
--      (SYSTEM$CLUSTERING_INFORMATION on the keys the app, the MCP server and 06 filter on).
--   2. Two TEMPORARY copies of MART.FACT_INSIDER_TXN: PERF_TXN_BY_CIK (ORDER BY issuer_cik) and
--      PERF_TXN_BY_QUARTER (ORDER BY quarter). They hold the same rows as the MART table (checked
--      with COUNT and HASH_AGG) and are dropped when the session ends.
--   3. Two real queries, each on the three layouts (mart, by_cik, by_quarter), RUNS = 5 times,
--      interleaved, with the result cache off (USE_CACHED_RESULT = FALSE):
--        company  one company's Form 4 lines: txn_summary_sql of the MCP server (PR #70,
--                 mcp/signal_tools.py); the app's timeline (PR #67, app/queries.py) filters the
--                 same table on the same column. The connector fills %(cik)s in on the client, so
--                 Snowflake sees this literal.
--        quarter  one quarter's insider-selling lines: the `lines` CTE of 06_signal_quarter.sql
--                 section 3, unchanged except SQ_PARAMS -> PERF_PARAMS; its rows (one per filing)
--                 are counted instead of stored.
--      Each run has QUERY_TAG 'CLO-64|<query>|<layout>|<run>'. After run 1 of each pair the query
--      profile (GET_QUERY_OPERATOR_STATS) is kept in PERF_OPS_<QUERY>_<LAYOUT>.
--   4. Report from this session's INFORMATION_SCHEMA.QUERY_HISTORY_BY_SESSION and the profiles:
--      one row per run, the medians per query x layout, the operator tree of the company query
--      before / after, and how long the session kept the warehouse busy.
-- Times depend on the warehouse cache and on other queries on TEAM6_WH at the same time (queued_ms
-- shows the wait); partitions scanned does not, so compare that first.
--
-- Not done here: ALTER TABLE ... CLUSTER BY (automatic clustering spends credits for as long as it
-- is on and changes a shared table; the suggestion in the record is Frank's call), and no change to
-- the warehouse. Creates only TEMPORARY tables; the statements are USE, ALTER SESSION, SHOW, SELECT
-- and CREATE OR REPLACE TEMPORARY TABLE (snowflake/tests/test_perf_clustering_sql.py checks this).
--
-- Run (TRANSFORMER: the copies are temporary tables in INSIDERS.MART; about 35 s on X-Small):
--   snow sql -c <connection_name> -f snowflake/16_perf_clustering.sql \
--     -D "CIK=0001018724" -D "QUARTER=2025Q3" --format json > perf_runs.json
--   python analysis/perf_clustering.py perf_runs.json --out docs/results/perf_clustering
-- CIK 0001018724 is AMZN, the test case of the app's timeline (CLO-82). QUARTER is a 06 quarter.

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.MART;
ALTER SESSION SET USE_CACHED_RESULT = FALSE;
ALTER SESSION SET QUERY_TAG = 'CLO-64|setup';


-- =====================================================================
-- 1. Context. size and resource_constraint (Gen 1 / Gen 2) of the warehouse; rows and bytes of the
--    table under test; then, per fact table and candidate key, how many micro-partitions a value can
--    fall in (average_depth: 1 = each partition holds one value range, = total_partition_count =
--    every partition overlaps).
-- =====================================================================
SHOW WAREHOUSES LIKE 'TEAM6_WH';
SHOW TABLES LIKE 'FACT_INSIDER_TXN' IN SCHEMA INSIDERS.MART;

SELECT table_name, clustering_key,
       info:total_partition_count::INT AS total_partitions,
       info:total_constant_partition_count::INT AS constant_partitions,
       info:average_overlaps::FLOAT AS average_overlaps,
       info:average_depth::FLOAT AS average_depth
FROM (
  SELECT 'FACT_INSIDER_TXN' AS table_name, '(issuer_cik)' AS clustering_key,
         PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('INSIDERS.MART.FACT_INSIDER_TXN', '(issuer_cik)')) AS info
  UNION ALL SELECT 'FACT_INSIDER_TXN', '(quarter)',
         PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('INSIDERS.MART.FACT_INSIDER_TXN', '(quarter)'))
  UNION ALL SELECT 'FACT_INSIDER_TXN', '(filing_date)',
         PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('INSIDERS.MART.FACT_INSIDER_TXN', '(filing_date)'))
  UNION ALL SELECT 'FACT_FUND_HOLDING', '(quarter)',
         PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('INSIDERS.MART.FACT_FUND_HOLDING', '(quarter)'))
  UNION ALL SELECT 'FACT_FUND_HOLDING', '(security_sk)',
         PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('INSIDERS.MART.FACT_FUND_HOLDING', '(security_sk)'))
  UNION ALL SELECT 'FACT_DAILY_PRICE', '(ticker)',
         PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('INSIDERS.MART.FACT_DAILY_PRICE', '(ticker)'))
  UNION ALL SELECT 'BRIDGE_FILING_OWNER', '(accession)',
         PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('INSIDERS.MART.BRIDGE_FILING_OWNER', '(accession)'))
)
ORDER BY table_name, clustering_key;


-- =====================================================================
-- 2. The sorted copies, and the parameters 06 reads from SQ_PARAMS (only the columns its `lines`
--    CTE uses: the quarter and the latest OPS.SIGNAL_CONFIG).
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE PERF_TXN_BY_CIK AS
SELECT * FROM INSIDERS.MART.FACT_INSIDER_TXN ORDER BY issuer_cik;

CREATE OR REPLACE TEMPORARY TABLE PERF_TXN_BY_QUARTER AS
SELECT * FROM INSIDERS.MART.FACT_INSIDER_TXN ORDER BY quarter;

CREATE OR REPLACE TEMPORARY TABLE PERF_PARAMS AS
SELECT '<% QUARTER %>' AS quarter, version AS config_version, config AS c
FROM INSIDERS.OPS.SIGNAL_CONFIG QUALIFY ROW_NUMBER() OVER (ORDER BY version DESC) = 1;

-- Same rows in all three layouts (else the comparison is off): n_rows and content_hash must match.
SELECT 'mart' AS layout, COUNT(*) AS n_rows, HASH_AGG(*) AS content_hash FROM INSIDERS.MART.FACT_INSIDER_TXN
UNION ALL SELECT 'by_cik', COUNT(*), HASH_AGG(*) FROM PERF_TXN_BY_CIK
UNION ALL SELECT 'by_quarter', COUNT(*), HASH_AGG(*) FROM PERF_TXN_BY_QUARTER
ORDER BY layout;

SELECT layout, clustering_key,
       info:total_partition_count::INT AS total_partitions,
       info:average_overlaps::FLOAT AS average_overlaps,
       info:average_depth::FLOAT AS average_depth
FROM (
  SELECT 'by_cik' AS layout, '(issuer_cik)' AS clustering_key,
         PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('PERF_TXN_BY_CIK', '(issuer_cik)')) AS info
  UNION ALL SELECT 'by_cik', '(quarter)', PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('PERF_TXN_BY_CIK', '(quarter)'))
  UNION ALL SELECT 'by_quarter', '(issuer_cik)', PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('PERF_TXN_BY_QUARTER', '(issuer_cik)'))
  UNION ALL SELECT 'by_quarter', '(quarter)', PARSE_JSON(SYSTEM$CLUSTERING_INFORMATION('PERF_TXN_BY_QUARTER', '(quarter)'))
)
ORDER BY layout, clustering_key;


-- =====================================================================
-- 3. The runs. Same text on every layout except the table name (the test checks this).
-- =====================================================================
-- company, run 1
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|mart|1';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM INSIDERS.MART.FACT_INSIDER_TXN
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
CREATE OR REPLACE TEMPORARY TABLE PERF_OPS_COMPANY_MART AS
SELECT 'company' AS query_name, 'mart' AS layout, s.* FROM TABLE(GET_QUERY_OPERATOR_STATS(LAST_QUERY_ID())) s;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_cik|1';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_CIK
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
CREATE OR REPLACE TEMPORARY TABLE PERF_OPS_COMPANY_BY_CIK AS
SELECT 'company' AS query_name, 'by_cik' AS layout, s.* FROM TABLE(GET_QUERY_OPERATOR_STATS(LAST_QUERY_ID())) s;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_quarter|1';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_QUARTER
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
CREATE OR REPLACE TEMPORARY TABLE PERF_OPS_COMPANY_BY_QUARTER AS
SELECT 'company' AS query_name, 'by_quarter' AS layout, s.* FROM TABLE(GET_QUERY_OPERATOR_STATS(LAST_QUERY_ID())) s;

-- company, run 2
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|mart|2';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM INSIDERS.MART.FACT_INSIDER_TXN
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_cik|2';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_CIK
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_quarter|2';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_QUARTER
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;

-- company, run 3
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|mart|3';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM INSIDERS.MART.FACT_INSIDER_TXN
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_cik|3';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_CIK
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_quarter|3';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_QUARTER
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;

-- company, run 4
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|mart|4';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM INSIDERS.MART.FACT_INSIDER_TXN
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_cik|4';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_CIK
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_quarter|4';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_QUARTER
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;

-- company, run 5
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|mart|5';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM INSIDERS.MART.FACT_INSIDER_TXN
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_cik|5';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_CIK
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;
ALTER SESSION SET QUERY_TAG = 'CLO-64|company|by_quarter|5';
SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM PERF_TXN_BY_QUARTER
WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed;


-- quarter, run 1
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|mart|1';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM INSIDERS.MART.FACT_INSIDER_TXN t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
CREATE OR REPLACE TEMPORARY TABLE PERF_OPS_QUARTER_MART AS
SELECT 'quarter' AS query_name, 'mart' AS layout, s.* FROM TABLE(GET_QUERY_OPERATOR_STATS(LAST_QUERY_ID())) s;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_cik|1';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_CIK t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
CREATE OR REPLACE TEMPORARY TABLE PERF_OPS_QUARTER_BY_CIK AS
SELECT 'quarter' AS query_name, 'by_cik' AS layout, s.* FROM TABLE(GET_QUERY_OPERATOR_STATS(LAST_QUERY_ID())) s;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_quarter|1';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_QUARTER t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
CREATE OR REPLACE TEMPORARY TABLE PERF_OPS_QUARTER_BY_QUARTER AS
SELECT 'quarter' AS query_name, 'by_quarter' AS layout, s.* FROM TABLE(GET_QUERY_OPERATOR_STATS(LAST_QUERY_ID())) s;

-- quarter, run 2
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|mart|2';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM INSIDERS.MART.FACT_INSIDER_TXN t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_cik|2';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_CIK t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_quarter|2';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_QUARTER t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;

-- quarter, run 3
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|mart|3';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM INSIDERS.MART.FACT_INSIDER_TXN t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_cik|3';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_CIK t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_quarter|3';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_QUARTER t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;

-- quarter, run 4
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|mart|4';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM INSIDERS.MART.FACT_INSIDER_TXN t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_cik|4';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_CIK t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_quarter|4';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_QUARTER t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;

-- quarter, run 5
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|mart|5';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM INSIDERS.MART.FACT_INSIDER_TXN t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_cik|5';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_CIK t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;
ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter|by_quarter|5';
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM PERF_TXN_BY_QUARTER t CROSS JOIN PERF_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT COUNT(*) AS n_filings, COUNT(DISTINCT issuer_cik) AS n_companies FROM lines;


-- =====================================================================
-- 4. Report.
-- =====================================================================
ALTER SESSION SET QUERY_TAG = 'CLO-64|report';

-- One row per run. Times in ms: elapsed = compile + queue + execution; bytes_scanned is the whole query.
CREATE OR REPLACE TEMPORARY TABLE PERF_RUNS AS
SELECT SPLIT_PART(query_tag, '|', 2) AS query_name,
       SPLIT_PART(query_tag, '|', 3) AS layout,
       SPLIT_PART(query_tag, '|', 4)::INT AS run,
       query_id, start_time, end_time, warehouse_size,
       total_elapsed_time AS elapsed_ms, compilation_time AS compilation_ms,
       queued_overload_time + queued_provisioning_time AS queued_ms, execution_time AS execution_ms,
       bytes_scanned, rows_produced
FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY_BY_SESSION(RESULT_LIMIT => 1000))
WHERE (query_tag LIKE 'CLO-64|company|%' OR query_tag LIKE 'CLO-64|quarter|%')
  AND query_type = 'SELECT' AND execution_status = 'SUCCESS';

-- The fact-table scan of each query x layout (run 1): partitions and bytes the TableScan read.
CREATE OR REPLACE TEMPORARY TABLE PERF_SCAN AS
SELECT query_name, layout, query_id,
       operator_attributes:table_name::VARCHAR AS table_name,
       operator_statistics:pruning:partitions_scanned::INT AS partitions_scanned,
       operator_statistics:pruning:partitions_total::INT AS partitions_total,
       operator_statistics:io:bytes_scanned::INT AS scan_bytes,
       operator_statistics:io:percentage_scanned_from_cache::FLOAT AS scan_from_cache,
       operator_statistics:output_rows::INT AS scan_output_rows
FROM (
  SELECT * FROM PERF_OPS_COMPANY_MART UNION ALL SELECT * FROM PERF_OPS_COMPANY_BY_CIK
  UNION ALL SELECT * FROM PERF_OPS_COMPANY_BY_QUARTER UNION ALL SELECT * FROM PERF_OPS_QUARTER_MART
  UNION ALL SELECT * FROM PERF_OPS_QUARTER_BY_CIK UNION ALL SELECT * FROM PERF_OPS_QUARTER_BY_QUARTER
)
WHERE operator_type = 'TableScan'
  AND operator_attributes:table_name::VARCHAR IN ('INSIDERS.MART.FACT_INSIDER_TXN',
                                                  'INSIDERS.MART.PERF_TXN_BY_CIK',
                                                  'INSIDERS.MART.PERF_TXN_BY_QUARTER');

-- Every run with its layout's scan (the input of analysis/perf_clustering.py).
SELECT r.query_name, r.layout, r.run, r.start_time, r.warehouse_size,
       r.elapsed_ms, r.compilation_ms, r.queued_ms, r.execution_ms, r.bytes_scanned, r.rows_produced,
       s.partitions_scanned, s.partitions_total, s.scan_bytes, s.scan_from_cache, r.query_id
FROM PERF_RUNS r
JOIN PERF_SCAN s ON s.query_name = r.query_name AND s.layout = r.layout
ORDER BY r.query_name, r.layout, r.run;

-- The slide table: medians over the runs. n_runs must be 5 for every row.
SELECT r.query_name, r.layout, COUNT(*) AS n_runs,
       s.partitions_scanned, s.partitions_total, s.scan_bytes,
       MEDIAN(r.elapsed_ms) AS median_elapsed_ms, MIN(r.elapsed_ms) AS min_elapsed_ms, MAX(r.elapsed_ms) AS max_elapsed_ms,
       MEDIAN(r.execution_ms) AS median_execution_ms, MEDIAN(r.compilation_ms) AS median_compilation_ms,
       MAX(r.queued_ms) AS max_queued_ms, MEDIAN(r.bytes_scanned) AS median_bytes_scanned,
       ANY_VALUE(r.warehouse_size) AS warehouse_size
FROM PERF_RUNS r
JOIN PERF_SCAN s ON s.query_name = r.query_name AND s.layout = r.layout
GROUP BY r.query_name, r.layout, s.partitions_scanned, s.partitions_total, s.scan_bytes
ORDER BY r.query_name, r.layout;

-- Query profile of the company query before (mart) and after (by_cik): every operator of run 1.
SELECT layout, operator_id, parent_operators, operator_type,
       operator_statistics:input_rows::INT AS input_rows,
       operator_statistics:output_rows::INT AS output_rows,
       operator_statistics:pruning:partitions_scanned::INT AS partitions_scanned,
       operator_statistics:pruning:partitions_total::INT AS partitions_total,
       operator_statistics:io:bytes_scanned::INT AS bytes_scanned,
       execution_time_breakdown:overall_percentage::FLOAT AS pct_of_time
FROM (SELECT * FROM PERF_OPS_COMPANY_MART UNION ALL SELECT * FROM PERF_OPS_COMPANY_BY_CIK)
ORDER BY layout DESC, operator_id;

-- How long this session's queries kept TEAM6_WH busy (an upper bound for the credits it used:
-- seconds x the warehouse's credits per hour / 3600; WAREHOUSE_METERING_HISTORY has the billed hour).
SELECT COUNT(*) AS n_queries,
       MIN(start_time) AS first_start, MAX(end_time) AS last_end,
       DATEDIFF('millisecond', MIN(start_time), MAX(end_time)) / 1000 AS wall_clock_s,
       SUM(execution_time) / 1000 AS sum_execution_s
FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY_BY_SESSION(RESULT_LIMIT => 1000))
WHERE query_tag LIKE 'CLO-64|%' AND execution_status = 'SUCCESS';
