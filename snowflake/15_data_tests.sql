-- snowflake/15_data_tests.sql
-- CLO-69 · P8-4 Data tests on MART: primary keys unique, key columns not null, foreign keys found,
-- SCD2 versions not overlapping. Snowflake does not enforce PRIMARY KEY, UNIQUE or FOREIGN KEY, so
-- these are checked here. The keys are the ones in docs/data_model.md.
--
-- Run after 05_mart.sql and 06_signal_quarter.sql (TRANSFORMER), no -D values:
--   snow sql -c <connection_name> -f snowflake/15_data_tests.sql
-- Read only: the tests go into a TEMPORARY table (gone when the session ends); no table is created or
-- changed. Every test counts bad rows, and every test expects 0. Section 2 prints one row per test,
-- section 3 prints the reports (counts that are not 0 today and do not fail the run), and section 4
-- then fails the run (error -20006) when any test has bad rows.
--
-- One row of DATA_TESTS = one test:
--   kind        pk | not_null | fk | scd2
--   table_name  the MART table tested
--   test        pk: the key columns; not_null: the column; fk: column -> table.column;
--               scd2: the rule
--   n_bad       pk: rows whose key another row also has; not_null: rows with the column NULL;
--               fk: rows (column not NULL) with no matching row; scd2: versions breaking the rule
--
-- The kinds:
--   pk        the primary key of every MART table; for the SCD2 dimensions also natural key + valid_from,
--             for dim_fund (SCD1) the natural key alone.
--   not_null  key columns: primary and natural keys, the SCD2 columns, and the *_sk a fact or bridge row
--             must carry (05 links them as of the filing date, data_model.md "键").
--   fk        the lines of the ER diagram in data_model.md that exist on main. A *_sk must point to the
--             version of the same natural key that is valid on the row's date. The bridge has no date
--             column, so its insider_sk test takes the filing's public date from STAGING.FILING by the
--             rule of 05's FILING_PUBLIC_DATE (CLO-47). Nullable columns are tested only where they are
--             not NULL. Three counts are reports (section 3), not tests (Tianrun, 12/1; Frank, 12/2,
--             PR #74): dim_security.issuer_cik -> dim_company and signal_company_quarter rows outside
--             the universe -> dim_company (dim_company has only issuers with a Form 3/4/5 in
--             STAGING.FILING; both lines are optional in the diagram, and the universe requires a
--             Form 3/4/5, so the universe rows are tested), and fact_insider_txn.transaction_date ->
--             dim_date (dates as filed, e.g. 0025-07-25, kept as filed).
--   scd2      dim_company, dim_insider, dim_security: valid_from before valid_to; a version does not
--             overlap the next one of the same key; is_current is the version with valid_to 9999-12-31
--             (data_model.md "SCD2 的列"). Current versions: exactly one per cik / owner_cik; for
--             dim_security exactly one per CUSIP in the latest STAGING.ID_MAP quarter and none for the
--             other CUSIPs, because a version ends one loaded quarter after its CUSIP leaves id_map
--             (CLO-117; the same rule as 05's check in section 9). A CUSIP of the latest quarter with no
--             version at all also counts as bad.
--
-- snowflake/tests/test_data_tests.py checks offline (in CI) that every MART table in data_model.md
-- has its pk and not_null tests here, every SCD2 dimension its scd2 tests, and every line of the ER
-- diagram an fk test or a report; with SNOWFLAKE_TEST_CONNECTION set to a connection name it also
-- runs this file and expects 0 everywhere.

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.MART;


-- =====================================================================
-- 1. The tests. Each branch is one test: kind, table_name, test, n_bad.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE DATA_TESTS AS

-- pk: rows whose key another row also has.
SELECT 'pk' AS kind, 'DIM_DATE' AS table_name, 'date' AS test,
       COALESCE(SUM(n), 0) AS n_bad FROM (SELECT COUNT(*) AS n FROM DIM_DATE GROUP BY date HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'DIM_COMPANY', 'company_sk',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM DIM_COMPANY GROUP BY company_sk HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'DIM_COMPANY', 'cik, valid_from',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM DIM_COMPANY GROUP BY cik, valid_from HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'DIM_INSIDER', 'insider_sk',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM DIM_INSIDER GROUP BY insider_sk HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'DIM_INSIDER', 'owner_cik, valid_from',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM DIM_INSIDER GROUP BY owner_cik, valid_from HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'DIM_SECURITY', 'security_sk',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM DIM_SECURITY GROUP BY security_sk HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'DIM_SECURITY', 'cusip, valid_from',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM DIM_SECURITY GROUP BY cusip, valid_from HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'DIM_FUND', 'fund_sk',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM DIM_FUND GROUP BY fund_sk HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'DIM_FUND', 'fund_cik',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM DIM_FUND GROUP BY fund_cik HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'FACT_INSIDER_TXN', 'accession, table_kind, is_holding, line_no',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM FACT_INSIDER_TXN
                                 GROUP BY accession, table_kind, is_holding, line_no HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'FACT_INSIDER_TXN', 'txn_sk',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM FACT_INSIDER_TXN GROUP BY txn_sk HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'BRIDGE_FILING_OWNER', 'accession, owner_cik',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM BRIDGE_FILING_OWNER GROUP BY accession, owner_cik HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'FACT_FUND_HOLDING', 'fund_cik, cusip, quarter',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM FACT_FUND_HOLDING GROUP BY fund_cik, cusip, quarter HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'FACT_DAILY_PRICE', 'ticker, date',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM FACT_DAILY_PRICE GROUP BY ticker, date HAVING COUNT(*) > 1)
UNION ALL SELECT 'pk', 'SIGNAL_COMPANY_QUARTER', 'issuer_cik, quarter',
       COALESCE(SUM(n), 0) FROM (SELECT COUNT(*) AS n FROM SIGNAL_COMPANY_QUARTER GROUP BY issuer_cik, quarter HAVING COUNT(*) > 1)

-- not_null: rows with the column NULL.
UNION ALL SELECT 'not_null', 'DIM_DATE', 'date', COUNT_IF(date IS NULL) FROM DIM_DATE
UNION ALL SELECT 'not_null', 'DIM_COMPANY', 'company_sk', COUNT_IF(company_sk IS NULL) FROM DIM_COMPANY
UNION ALL SELECT 'not_null', 'DIM_COMPANY', 'cik', COUNT_IF(cik IS NULL) FROM DIM_COMPANY
UNION ALL SELECT 'not_null', 'DIM_COMPANY', 'valid_from', COUNT_IF(valid_from IS NULL) FROM DIM_COMPANY
UNION ALL SELECT 'not_null', 'DIM_COMPANY', 'valid_to', COUNT_IF(valid_to IS NULL) FROM DIM_COMPANY
UNION ALL SELECT 'not_null', 'DIM_COMPANY', 'is_current', COUNT_IF(is_current IS NULL) FROM DIM_COMPANY
UNION ALL SELECT 'not_null', 'DIM_COMPANY', 'hash_diff', COUNT_IF(hash_diff IS NULL) FROM DIM_COMPANY
UNION ALL SELECT 'not_null', 'DIM_INSIDER', 'insider_sk', COUNT_IF(insider_sk IS NULL) FROM DIM_INSIDER
UNION ALL SELECT 'not_null', 'DIM_INSIDER', 'owner_cik', COUNT_IF(owner_cik IS NULL) FROM DIM_INSIDER
UNION ALL SELECT 'not_null', 'DIM_INSIDER', 'valid_from', COUNT_IF(valid_from IS NULL) FROM DIM_INSIDER
UNION ALL SELECT 'not_null', 'DIM_INSIDER', 'valid_to', COUNT_IF(valid_to IS NULL) FROM DIM_INSIDER
UNION ALL SELECT 'not_null', 'DIM_INSIDER', 'is_current', COUNT_IF(is_current IS NULL) FROM DIM_INSIDER
UNION ALL SELECT 'not_null', 'DIM_INSIDER', 'hash_diff', COUNT_IF(hash_diff IS NULL) FROM DIM_INSIDER
UNION ALL SELECT 'not_null', 'DIM_SECURITY', 'security_sk', COUNT_IF(security_sk IS NULL) FROM DIM_SECURITY
UNION ALL SELECT 'not_null', 'DIM_SECURITY', 'cusip', COUNT_IF(cusip IS NULL) FROM DIM_SECURITY
UNION ALL SELECT 'not_null', 'DIM_SECURITY', 'valid_from', COUNT_IF(valid_from IS NULL) FROM DIM_SECURITY
UNION ALL SELECT 'not_null', 'DIM_SECURITY', 'valid_to', COUNT_IF(valid_to IS NULL) FROM DIM_SECURITY
UNION ALL SELECT 'not_null', 'DIM_SECURITY', 'is_current', COUNT_IF(is_current IS NULL) FROM DIM_SECURITY
UNION ALL SELECT 'not_null', 'DIM_SECURITY', 'hash_diff', COUNT_IF(hash_diff IS NULL) FROM DIM_SECURITY
UNION ALL SELECT 'not_null', 'DIM_FUND', 'fund_sk', COUNT_IF(fund_sk IS NULL) FROM DIM_FUND
UNION ALL SELECT 'not_null', 'DIM_FUND', 'fund_cik', COUNT_IF(fund_cik IS NULL) FROM DIM_FUND
UNION ALL SELECT 'not_null', 'FACT_INSIDER_TXN', 'accession', COUNT_IF(accession IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'not_null', 'FACT_INSIDER_TXN', 'table_kind', COUNT_IF(table_kind IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'not_null', 'FACT_INSIDER_TXN', 'is_holding', COUNT_IF(is_holding IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'not_null', 'FACT_INSIDER_TXN', 'line_no', COUNT_IF(line_no IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'not_null', 'FACT_INSIDER_TXN', 'txn_sk', COUNT_IF(txn_sk IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'not_null', 'FACT_INSIDER_TXN', 'issuer_cik', COUNT_IF(issuer_cik IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'not_null', 'FACT_INSIDER_TXN', 'company_sk', COUNT_IF(company_sk IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'not_null', 'BRIDGE_FILING_OWNER', 'accession', COUNT_IF(accession IS NULL) FROM BRIDGE_FILING_OWNER
UNION ALL SELECT 'not_null', 'BRIDGE_FILING_OWNER', 'owner_cik', COUNT_IF(owner_cik IS NULL) FROM BRIDGE_FILING_OWNER
UNION ALL SELECT 'not_null', 'BRIDGE_FILING_OWNER', 'insider_sk', COUNT_IF(insider_sk IS NULL) FROM BRIDGE_FILING_OWNER
UNION ALL SELECT 'not_null', 'FACT_FUND_HOLDING', 'fund_cik', COUNT_IF(fund_cik IS NULL) FROM FACT_FUND_HOLDING
UNION ALL SELECT 'not_null', 'FACT_FUND_HOLDING', 'cusip', COUNT_IF(cusip IS NULL) FROM FACT_FUND_HOLDING
UNION ALL SELECT 'not_null', 'FACT_FUND_HOLDING', 'quarter', COUNT_IF(quarter IS NULL) FROM FACT_FUND_HOLDING
UNION ALL SELECT 'not_null', 'FACT_FUND_HOLDING', 'fund_sk', COUNT_IF(fund_sk IS NULL) FROM FACT_FUND_HOLDING
UNION ALL SELECT 'not_null', 'FACT_FUND_HOLDING', 'period_end_date', COUNT_IF(period_end_date IS NULL) FROM FACT_FUND_HOLDING
UNION ALL SELECT 'not_null', 'FACT_DAILY_PRICE', 'ticker', COUNT_IF(ticker IS NULL) FROM FACT_DAILY_PRICE
UNION ALL SELECT 'not_null', 'FACT_DAILY_PRICE', 'date', COUNT_IF(date IS NULL) FROM FACT_DAILY_PRICE
UNION ALL SELECT 'not_null', 'SIGNAL_COMPANY_QUARTER', 'issuer_cik', COUNT_IF(issuer_cik IS NULL) FROM SIGNAL_COMPANY_QUARTER
UNION ALL SELECT 'not_null', 'SIGNAL_COMPANY_QUARTER', 'quarter', COUNT_IF(quarter IS NULL) FROM SIGNAL_COMPANY_QUARTER

-- fk: rows (column not NULL) with no matching row. A *_sk must be the version valid on the row's date.
UNION ALL SELECT 'fk', 'FACT_INSIDER_TXN', 'company_sk -> DIM_COMPANY.company_sk (same cik, valid on filing_date)',
       COUNT(*) FROM FACT_INSIDER_TXN t
       WHERE t.company_sk IS NOT NULL
         AND NOT EXISTS (SELECT 1 FROM DIM_COMPANY c WHERE c.company_sk = t.company_sk AND c.cik = t.issuer_cik
                           AND t.filing_date >= c.valid_from AND t.filing_date < c.valid_to)
UNION ALL SELECT 'fk', 'FACT_INSIDER_TXN', 'accession -> BRIDGE_FILING_OWNER.accession',
       COUNT(*) FROM FACT_INSIDER_TXN t
       WHERE NOT EXISTS (SELECT 1 FROM BRIDGE_FILING_OWNER b WHERE b.accession = t.accession)
UNION ALL SELECT 'fk', 'BRIDGE_FILING_OWNER', 'insider_sk -> DIM_INSIDER.insider_sk (same owner_cik, valid on the public date)',
       COUNT(*) FROM BRIDGE_FILING_OWNER b
       JOIN (SELECT accession, COALESCE(filing_date, CONVERT_TIMEZONE('UTC', 'America/New_York', accepted_at_utc)::DATE) AS public_date FROM INSIDERS.STAGING.FILING) p ON p.accession = b.accession
       WHERE b.insider_sk IS NOT NULL
         AND NOT EXISTS (SELECT 1 FROM DIM_INSIDER i WHERE i.insider_sk = b.insider_sk AND i.owner_cik = b.owner_cik
                           AND p.public_date >= i.valid_from AND p.public_date < i.valid_to)
UNION ALL SELECT 'fk', 'FACT_FUND_HOLDING', 'fund_sk -> DIM_FUND.fund_sk (same fund_cik)',
       COUNT(*) FROM FACT_FUND_HOLDING h
       WHERE h.fund_sk IS NOT NULL
         AND NOT EXISTS (SELECT 1 FROM DIM_FUND f WHERE f.fund_sk = h.fund_sk AND f.fund_cik = h.fund_cik)
UNION ALL SELECT 'fk', 'FACT_FUND_HOLDING', 'security_sk -> DIM_SECURITY.security_sk (same cusip, valid on period_end_date)',
       COUNT(*) FROM FACT_FUND_HOLDING h
       WHERE h.security_sk IS NOT NULL
         AND NOT EXISTS (SELECT 1 FROM DIM_SECURITY s WHERE s.security_sk = h.security_sk AND s.cusip = h.cusip
                           AND h.period_end_date >= s.valid_from AND h.period_end_date < s.valid_to)
UNION ALL SELECT 'fk', 'FACT_FUND_HOLDING', 'period_end_date, quarter -> DIM_DATE.quarter_end_date, quarter',
       COUNT(*) FROM FACT_FUND_HOLDING h
       WHERE h.period_end_date IS NOT NULL
         AND NOT EXISTS (SELECT 1 FROM DIM_DATE d WHERE d.date = h.period_end_date
                           AND d.quarter_end_date = h.period_end_date AND d.quarter = h.quarter)
UNION ALL SELECT 'fk', 'FACT_DAILY_PRICE', 'date -> DIM_DATE.date',
       COUNT(*) FROM FACT_DAILY_PRICE p
       WHERE NOT EXISTS (SELECT 1 FROM DIM_DATE d WHERE d.date = p.date)
UNION ALL SELECT 'fk', 'SIGNAL_COMPANY_QUARTER', 'issuer_cik -> DIM_COMPANY.cik (in_universe rows)',
       COUNT(*) FROM SIGNAL_COMPANY_QUARTER s
       WHERE s.in_universe AND NOT EXISTS (SELECT 1 FROM DIM_COMPANY c WHERE c.cik = s.issuer_cik)
UNION ALL SELECT 'fk', 'SIGNAL_COMPANY_QUARTER', 'quarter -> DIM_DATE.quarter',
       COUNT(*) FROM SIGNAL_COMPANY_QUARTER s
       WHERE NOT EXISTS (SELECT 1 FROM DIM_DATE d WHERE d.quarter = s.quarter)
UNION ALL SELECT 'fk', 'SIGNAL_COMPANY_QUARTER', 'primary_cusip -> DIM_SECURITY.cusip',
       COUNT(*) FROM SIGNAL_COMPANY_QUARTER s
       WHERE s.primary_cusip IS NOT NULL AND NOT EXISTS (SELECT 1 FROM DIM_SECURITY x WHERE x.cusip = s.primary_cusip)

-- scd2: versions breaking the rule.
UNION ALL SELECT 'scd2', 'DIM_COMPANY', 'valid_from < valid_to', COUNT_IF(NOT (valid_from < valid_to)) FROM DIM_COMPANY
UNION ALL SELECT 'scd2', 'DIM_COMPANY', 'no overlap with the next version of the same cik',
       COUNT_IF(next_from < valid_to) FROM (SELECT valid_to, LEAD(valid_from) OVER (PARTITION BY cik ORDER BY valid_from) AS next_from FROM DIM_COMPANY)
UNION ALL SELECT 'scd2', 'DIM_COMPANY', 'exactly one current version per cik',
       COUNT(*) FROM (SELECT cik FROM DIM_COMPANY GROUP BY cik HAVING COUNT_IF(is_current) <> 1)
UNION ALL SELECT 'scd2', 'DIM_COMPANY', 'is_current = (valid_to = 9999-12-31)',
       COUNT_IF(is_current IS DISTINCT FROM (valid_to = '9999-12-31'::DATE)) FROM DIM_COMPANY
UNION ALL SELECT 'scd2', 'DIM_INSIDER', 'valid_from < valid_to', COUNT_IF(NOT (valid_from < valid_to)) FROM DIM_INSIDER
UNION ALL SELECT 'scd2', 'DIM_INSIDER', 'no overlap with the next version of the same owner_cik',
       COUNT_IF(next_from < valid_to) FROM (SELECT valid_to, LEAD(valid_from) OVER (PARTITION BY owner_cik ORDER BY valid_from) AS next_from FROM DIM_INSIDER)
UNION ALL SELECT 'scd2', 'DIM_INSIDER', 'exactly one current version per owner_cik',
       COUNT(*) FROM (SELECT owner_cik FROM DIM_INSIDER GROUP BY owner_cik HAVING COUNT_IF(is_current) <> 1)
UNION ALL SELECT 'scd2', 'DIM_INSIDER', 'is_current = (valid_to = 9999-12-31)',
       COUNT_IF(is_current IS DISTINCT FROM (valid_to = '9999-12-31'::DATE)) FROM DIM_INSIDER
UNION ALL SELECT 'scd2', 'DIM_SECURITY', 'valid_from < valid_to', COUNT_IF(NOT (valid_from < valid_to)) FROM DIM_SECURITY
UNION ALL SELECT 'scd2', 'DIM_SECURITY', 'no overlap with the next version of the same cusip',
       COUNT_IF(next_from < valid_to) FROM (SELECT valid_to, LEAD(valid_from) OVER (PARTITION BY cusip ORDER BY valid_from) AS next_from FROM DIM_SECURITY)
UNION ALL SELECT 'scd2', 'DIM_SECURITY', 'exactly one current version per cusip in the latest id_map quarter, none for the others',
       COUNT(*) FROM (SELECT COALESCE(d.cusip, l.cusip) AS cusip FROM DIM_SECURITY d
                      FULL OUTER JOIN (SELECT DISTINCT cusip FROM INSIDERS.STAGING.ID_MAP
                                       WHERE quarter = (SELECT MAX(quarter) FROM INSIDERS.STAGING.ID_MAP)) l ON l.cusip = d.cusip
                      GROUP BY COALESCE(d.cusip, l.cusip) HAVING COUNT_IF(d.is_current) <> IFF(MAX(l.cusip) IS NULL, 0, 1))
UNION ALL SELECT 'scd2', 'DIM_SECURITY', 'is_current = (valid_to = 9999-12-31)',
       COUNT_IF(is_current IS DISTINCT FROM (valid_to = '9999-12-31'::DATE)) FROM DIM_SECURITY;


-- =====================================================================
-- 2. One row per test, the failing ones first.
-- =====================================================================
SELECT kind, table_name, test, n_bad, IFF(n_bad = 0, 'PASS', 'FAIL') AS result
FROM DATA_TESTS
ORDER BY n_bad = 0, kind, table_name, test;


-- =====================================================================
-- 3. Reports: rows the ER diagram allows to have no match, and dates kept as filed (see the header).
--    Printed only; they do not fail the run.
-- =====================================================================
SELECT 'report: DIM_SECURITY versions whose issuer_cik is not in DIM_COMPANY' AS item, COUNT(*) AS n
FROM DIM_SECURITY s WHERE s.issuer_cik IS NOT NULL AND NOT EXISTS (SELECT 1 FROM DIM_COMPANY c WHERE c.cik = s.issuer_cik)
UNION ALL SELECT 'report: DIM_SECURITY issuer_ciks not in DIM_COMPANY', COUNT(DISTINCT s.issuer_cik)
FROM DIM_SECURITY s WHERE s.issuer_cik IS NOT NULL AND NOT EXISTS (SELECT 1 FROM DIM_COMPANY c WHERE c.cik = s.issuer_cik)
UNION ALL SELECT 'report: SIGNAL_COMPANY_QUARTER rows outside the universe whose issuer_cik is not in DIM_COMPANY', COUNT(*)
FROM SIGNAL_COMPANY_QUARTER s WHERE NOT s.in_universe AND NOT EXISTS (SELECT 1 FROM DIM_COMPANY c WHERE c.cik = s.issuer_cik)
UNION ALL SELECT 'report: FACT_INSIDER_TXN lines whose transaction_date is not in DIM_DATE', COUNT(*)
FROM FACT_INSIDER_TXN t WHERE t.transaction_date IS NOT NULL AND NOT EXISTS (SELECT 1 FROM DIM_DATE d WHERE d.date = t.transaction_date)
UNION ALL SELECT 'report: FACT_INSIDER_TXN filings with such a line', COUNT(DISTINCT t.accession)
FROM FACT_INSIDER_TXN t WHERE t.transaction_date IS NOT NULL AND NOT EXISTS (SELECT 1 FROM DIM_DATE d WHERE d.date = t.transaction_date)
ORDER BY item;


-- =====================================================================
-- 4. Fail the run when any test has bad rows (snow sql then exits with an error).
-- =====================================================================
EXECUTE IMMEDIATE $$
DECLARE
  data_test_failed EXCEPTION (-20006, 'A data test on MART has bad rows. See the FAIL rows of the SELECT above (kind, table_name, test, n_bad).');
  n_failed INTEGER;
BEGIN
  n_failed := (SELECT COUNT(*) FROM DATA_TESTS WHERE n_bad <> 0);
  IF (n_failed > 0) THEN
    RAISE data_test_failed;
  END IF;
  RETURN 'all data tests passed';
END;
$$;
