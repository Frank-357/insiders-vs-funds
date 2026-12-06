-- snowflake/05_mart.sql
-- CLO-60 · P7-3 The star schema in MART: dimensions, facts and the bridge, built from STAGING.
-- CLO-61 · P7-4 all history, MERGEd by natural key.
-- Table contracts: docs/data_model.md (Snowflake section). Rules: docs/signal_spec.md.
--
-- Run after 02_staging.sql, 03_signal_config.py and 04_price_snapshot.sql (TRANSFORMER):
--   snow sql -c <connection_name> -f snowflake/05_mart.sql -D "HOLDING_QUARTERS='2025Q2','2025Q3'"
-- HOLDING_QUARTERS: the 13F quarters FACT_FUND_HOLDING holds, each one only if its filings up to
-- the event date are all loaded. check-in: 2025Q2 and 2025Q3 (staged files 01jun2025-31aug2025 and
-- 01sep2025-30nov2025, CLO-37). All history (signals 2018Q1-2025Q3 need the quarter before, spec 1):
--   -D "HOLDING_QUARTERS='2017Q4','2018Q1','2018Q2','2018Q3','2018Q4','2019Q1','2019Q2','2019Q3',
--       '2019Q4','2020Q1','2020Q2','2020Q3','2020Q4','2021Q1','2021Q2','2021Q3','2021Q4','2022Q1',
--       '2022Q2','2022Q3','2022Q4','2023Q1','2023Q2','2023Q3','2023Q4','2024Q1','2024Q2','2024Q3',
--       '2024Q4','2025Q1','2025Q2','2025Q3'"   (one line on the command line)
--
-- Re-runnable (data_model.md, M2: MERGE by natural key): sections 1-6 compute every table in full
-- into a temporary <TABLE>_NEW (later sections read the _NEW of earlier ones), then section 7 applies
-- the difference in one transaction: MERGE on the key (insert new keys, update changed rows), DELETE
-- keys that are gone. The result is what a full rebuild would give: FACT_FUND_HOLDING holds exactly
-- the HOLDING_QUARTERS passed in. A second run on the same STAGING, snapshot and HOLDING_QUARTERS
-- inserts, updates and deletes 0 rows; if a statement fails, snow sql stops before COMMIT, so nothing
-- is committed. Surrogate keys are deterministic MD5s (Q1), so a recomputed row keeps its key. MART
-- tables are CREATE IF NOT EXISTS (LIKE their _NEW), so a column change needs DROP TABLE and a re-run.
--
-- SCD2 (CLO-62): dim_company, dim_insider and dim_security keep one row per version (valid_from,
-- valid_to exclusive, is_current, hash_diff of the tracked columns). Versions are recomputed from the
-- whole history on every run and MERGEd on the surrogate key (section 7): a change adds a row and
-- closes the one before it (its valid_to / is_current are updated); nothing is overwritten.
--
-- Simplifications, also listed in Linear CLO-60 / CLO-62:
--   * dim_security has one version per run of identical id_map quarters; STAGING.ID_MAP holds the
--     quarters 01 loaded (2025Q3 so far), so a holding before the first one has no security_sk.
--     A version ends one quarter after its CUSIP leaves id_map (section 3, CLO-117).
--     Signals join 13F to id_map by CUSIP.
--   * dim_security.check_digit_ok stays NULL here (D9 is not applied yet).
--   * dim_company's ticker is the filed ticker cleaned up (section 2): no brackets or quotes around
--     it, no exchange label before or after it, placeholders such as NONE and N/A become NULL.
--     Filers that write the same company differently (GOOG / GOOGL, "LEN, LEN.B" / LEN) still make
--     versions that switch back and forth; section 9 counts them.
--   * 4/A: linked to its original only within the loaded data sets and only when the family
--     (issuer, form, owner set, original date) has exactly one original (data_model.md, fact_insider_txn).

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.MART;


-- =====================================================================
-- 1. dim_date: every day 2006-01-01 .. 2027-12-31. is_trading_day follows the NYSE calendar
--    (data_model.md), generated from the exchange's holiday rules plus its unscheduled closures,
--    and checked against SPY in OPS.RECON_TRADING_CALENDAR (section 8).
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE DIM_DATE_NEW AS
WITH years AS (
  SELECT 2005 + ROW_NUMBER() OVER (ORDER BY SEQ4()) AS y FROM TABLE(GENERATOR(ROWCOUNT => 22))
), e1 AS (   -- Easter Sunday, anonymous Gregorian algorithm
  SELECT y, MOD(y, 19) AS a, FLOOR(y / 100) AS b, MOD(y, 100) AS c FROM years
), e2 AS (
  SELECT y, a, b, c, FLOOR(b / 4) AS d, MOD(b, 4) AS e, FLOOR((b + 8) / 25) AS f FROM e1
), e3 AS (
  SELECT y, a, e, FLOOR(c / 4) AS i, MOD(c, 4) AS k, MOD(19 * a + b - d - FLOOR((b - f + 1) / 3) + 15, 30) AS h FROM e2
), e4 AS (
  SELECT y, a, h, MOD(32 + 2 * e + 2 * i - h - k, 7) AS l FROM e3
), good_friday AS (
  SELECT y, DATEADD(day, -2, DATE_FROM_PARTS(y, FLOOR((h + l - 7 * FLOOR((a + 11 * h + 22 * l) / 451) + 114) / 31),
                                               MOD(h + l - 7 * FLOOR((a + 11 * h + 22 * l) / 451) + 114, 31) + 1)) AS d
  FROM e4
), base AS (
  SELECT y, DATE_FROM_PARTS(y, 1, 1) AS jan1, DATE_FROM_PARTS(y, 2, 1) AS feb1, DATE_FROM_PARTS(y, 5, 31) AS may31,
         DATE_FROM_PARTS(y, 6, 19) AS jun19, DATE_FROM_PARTS(y, 7, 4) AS jul4, DATE_FROM_PARTS(y, 9, 1) AS sep1,
         DATE_FROM_PARTS(y, 11, 1) AS nov1, DATE_FROM_PARTS(y, 12, 25) AS dec25
  FROM years
), holidays AS (
  -- New Year's Day on a Saturday is not moved to Friday (NYSE rule); on a Sunday it moves to Monday.
  SELECT CASE DAYOFWEEKISO(jan1) WHEN 7 THEN DATEADD(day, 1, jan1) WHEN 6 THEN NULL ELSE jan1 END AS d,
         'New Year''s Day' AS holiday FROM base
  UNION ALL SELECT DATEADD(day, MOD(1 - DAYOFWEEKISO(jan1) + 7, 7) + 14, jan1), 'Martin Luther King Jr. Day' FROM base
  UNION ALL SELECT DATEADD(day, MOD(1 - DAYOFWEEKISO(feb1) + 7, 7) + 14, feb1), 'Washington''s Birthday' FROM base
  UNION ALL SELECT d, 'Good Friday' FROM good_friday
  UNION ALL SELECT DATEADD(day, 1 - DAYOFWEEKISO(may31), may31), 'Memorial Day' FROM base
  -- Saturday holidays move to Friday, Sunday holidays to Monday.
  UNION ALL SELECT CASE DAYOFWEEKISO(jun19) WHEN 6 THEN DATEADD(day, -1, jun19) WHEN 7 THEN DATEADD(day, 1, jun19) ELSE jun19 END,
                   'Juneteenth' FROM base WHERE y >= 2022
  UNION ALL SELECT CASE DAYOFWEEKISO(jul4) WHEN 6 THEN DATEADD(day, -1, jul4) WHEN 7 THEN DATEADD(day, 1, jul4) ELSE jul4 END,
                   'Independence Day' FROM base
  UNION ALL SELECT DATEADD(day, MOD(1 - DAYOFWEEKISO(sep1) + 7, 7), sep1), 'Labor Day' FROM base
  UNION ALL SELECT DATEADD(day, MOD(4 - DAYOFWEEKISO(nov1) + 7, 7) + 21, nov1), 'Thanksgiving Day' FROM base
  UNION ALL SELECT CASE DAYOFWEEKISO(dec25) WHEN 6 THEN DATEADD(day, -1, dec25) WHEN 7 THEN DATEADD(day, 1, dec25) ELSE dec25 END,
                   'Christmas Day' FROM base
  -- Unscheduled full-day closures.
  UNION ALL SELECT column1::DATE, column2 FROM (VALUES
    ('2007-01-02', 'National Day of Mourning, Gerald R. Ford'),
    ('2012-10-29', 'Hurricane Sandy'),
    ('2012-10-30', 'Hurricane Sandy'),
    ('2018-12-05', 'National Day of Mourning, George H. W. Bush'),
    ('2025-01-09', 'National Day of Mourning, Jimmy Carter'))
), closed AS (
  SELECT d, LISTAGG(holiday, '; ') AS holiday FROM holidays WHERE d IS NOT NULL GROUP BY d
), days AS (
  SELECT DATEADD(day, ROW_NUMBER() OVER (ORDER BY SEQ4()) - 1, '2006-01-01'::DATE) AS date
  FROM TABLE(GENERATOR(ROWCOUNT => 8035))   -- 2006-01-01 .. 2027-12-31
), flagged AS (
  SELECT x.date, c.holiday, DAYOFWEEKISO(x.date) <= 5 AND c.d IS NULL AS is_trading_day
  FROM days x LEFT JOIN closed c ON c.d = x.date
)
SELECT date,
       YEAR(date)                               AS year,
       YEAR(date) || 'Q' || QUARTER(date)       AS quarter,            -- '2025Q3'
       LAST_DAY(date, 'quarter')                AS quarter_end_date,
       is_trading_day,
       IFF(is_trading_day, ROW_NUMBER() OVER (PARTITION BY is_trading_day ORDER BY date), NULL) AS trading_day_seq,
       holiday                                  AS nyse_holiday        -- why the exchange is closed on a weekday
FROM flagged
ORDER BY date;
CREATE TABLE IF NOT EXISTS DIM_DATE LIKE DIM_DATE_NEW;


-- =====================================================================
-- 2. dim_company (SCD2 on name, ticker) and dim_insider (SCD2 on name). History from what each
--    filing says (Q7): one row per entity and filing day, a new version when the normalized name or
--    the cleaned ticker changes. valid_to is exclusive; current = 9999-12-31.
--    The day's filing: one with both name and ticker (dim_insider: with a name) first, then the
--    highest accession. Accession is not time order (its first 10 digits are the filer agent's CIK)
--    and the data sets have no accepted_at_utc, so it only breaks ties. Without the first rule a
--    filing with no name made a one-day empty version (Meta 2021-02-16: 0000950103-21-002352 has
--    Facebook Inc, -002353 no name). Nothing is carried over from another day.
--    Ticker (CLO-62): the filed ticker (STAGING keeps it as filed, upper case) without brackets,
--    parentheses or quotes around it ("(SIRI)", '"OMEX"'), without an exchange label in front
--    ("NYSE: KRC", "NASDAQ:RMR", "(NYSE:FBC)") or behind ("NTIP-NYSE", "DYSL:OB"); then a placeholder
--    (empty, NONE, N/A, NA, N.A., -, --) is NULL. Anything else stays as filed, lists of share classes
--    ("LEN, LEN.B") included. On the 2017q1-2025q4 SEC data sets (1,812,771 filings) 22,302 filings
--    end up with no ticker, the cleanup turns 18,373 company versions into 17,397, and picking the
--    day's filing as above turns them into 17,032 (dim_insider: 142,605 into 142,524).
--    The day is the filing's public date (CLO-47; Frank, Linear CLO-61, 12/1): filing_date when the
--    data set or the daily index gave one, otherwise the New York date of SEC acceptance. Filings from
--    the live feed (ingestion/form4/poll.py) have only accepted_at_utc until a data set fills in
--    filing_date, the same rule load.py uses. Versions, the dimension joins and the 4/A chain
--    (section 4) all use it; STAGING keeps both columns as Cloud SQL has them. For every filing with a
--    filing_date the public date is that date, so only live filings are affected.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE FILING_PUBLIC_DATE AS
SELECT accession,
       COALESCE(filing_date, CONVERT_TIMEZONE('UTC', 'America/New_York', accepted_at_utc)::DATE) AS public_date
FROM INSIDERS.STAGING.FILING;

CREATE OR REPLACE TEMPORARY TABLE DIM_COMPANY_NEW AS
WITH filed AS (
  SELECT issuer_cik AS cik, public_date, accession, issuer_name_as_filed AS name,
         TRIM(REGEXP_REPLACE(REGEXP_REPLACE(REGEXP_REPLACE(issuer_ticker_as_filed,
           '^[("[]+|[])"]+$', ''),
           '^(NYSE|NASDAQ|AMEX|OTC|OTCBB|OTCQB|OTCQX|ASX|TSX|TSXV|CSE) *[:/;] *', ''),
           ' *[-:/;( ] *(NYSE|NASDAQ|AMEX|OTC|OTCBB|OTCQB|OTCQX|ASX|TSX|TSXV|CSE|OB)[)]?$', '')) AS ticker_clean
  FROM INSIDERS.STAGING.FILING JOIN FILING_PUBLIC_DATE USING (accession)
  WHERE public_date IS NOT NULL
), daily AS (
  SELECT cik, public_date, name,
         IFF(ticker_clean IN ('', 'NONE', 'N/A', 'NA', 'N.A.', '-', '--'), NULL, ticker_clean) AS ticker,
         TRIM(REGEXP_REPLACE(REGEXP_REPLACE(UPPER(name), '[^A-Z0-9 ]', ''), ' +', ' ')) AS name_norm
  FROM filed
  QUALIFY ROW_NUMBER() OVER (PARTITION BY cik, public_date
            ORDER BY IFF(name_norm IS NULL OR name_norm = '', 1, 0) + IFF(ticker IS NULL, 1, 0), accession DESC) = 1
), versions AS (
  SELECT *, MD5(COALESCE(name_norm, '') || '|' || COALESCE(ticker, '')) AS hash_diff
  FROM daily
  QUALIFY LAG(MD5(COALESCE(name_norm, '') || '|' || COALESCE(ticker, '')))
            OVER (PARTITION BY cik ORDER BY public_date) IS DISTINCT FROM hash_diff
)
SELECT MD5(cik || '|' || TO_VARCHAR(public_date)) AS company_sk, cik, name, ticker,
       public_date AS valid_from,
       COALESCE(LEAD(public_date) OVER (PARTITION BY cik ORDER BY public_date), '9999-12-31'::DATE) AS valid_to,
       valid_to = '9999-12-31'::DATE AS is_current,
       hash_diff
FROM versions;
CREATE TABLE IF NOT EXISTS DIM_COMPANY LIKE DIM_COMPANY_NEW;

CREATE OR REPLACE TEMPORARY TABLE DIM_INSIDER_NEW AS
WITH daily AS (
  SELECT o.owner_cik, p.public_date, o.owner_name_as_filed AS name,
         TRIM(REGEXP_REPLACE(REGEXP_REPLACE(UPPER(o.owner_name_as_filed), '[^A-Z0-9 ]', ''), ' +', ' ')) AS name_norm
  FROM INSIDERS.STAGING.FILING_OWNER o JOIN FILING_PUBLIC_DATE p USING (accession)
  WHERE p.public_date IS NOT NULL
  QUALIFY ROW_NUMBER() OVER (PARTITION BY o.owner_cik, p.public_date
            ORDER BY IFF(name_norm IS NULL OR name_norm = '', 1, 0), o.accession DESC) = 1
), versions AS (
  SELECT *, MD5(COALESCE(name_norm, '')) AS hash_diff
  FROM daily
  QUALIFY LAG(MD5(COALESCE(name_norm, ''))) OVER (PARTITION BY owner_cik ORDER BY public_date) IS DISTINCT FROM hash_diff
)
SELECT MD5(owner_cik || '|' || TO_VARCHAR(public_date)) AS insider_sk, owner_cik, name,
       public_date AS valid_from,
       COALESCE(LEAD(public_date) OVER (PARTITION BY owner_cik ORDER BY public_date), '9999-12-31'::DATE) AS valid_to,
       valid_to = '9999-12-31'::DATE AS is_current,
       hash_diff
FROM versions;
CREATE TABLE IF NOT EXISTS DIM_INSIDER LIKE DIM_INSIDER_NEW;


-- =====================================================================
-- 3. dim_security (SCD2 on ticker, issuer_cik, name_13f; Q5) from the id_map files, one version
--    per run of identical quarters, valid from the first day of the quarter. dim_fund (SCD1).
--    End of a version (CLO-117): a CUSIP missing from the next id_map quarter (held by fewer than 2
--    filers, or gone) stays valid through that quarter and ends on the first day of the quarter after
--    it. So a ticker that later belongs to another security is not priced as this one (spec 5.4), and
--    a company that leaves 13F in the quarter after a signal still has its entry-day price. Missing
--    for one quarter and back with the same columns: one version; missing for two or more: the
--    version ends and the CUSIP starts a new one when it comes back. "Next quarter" is the next one
--    loaded in STAGING.ID_MAP; only CUSIPs in the latest loaded quarter have a current version.
--    price_ticker: the ticker as the price table writes it. id_map (OpenFIGI) writes class shares
--    with a dash (BF-B, BRK-A), STOCK_PRICE_TIMESERIES with a dot (BF.B, BRK.A) and keeps dashes
--    for preferreds (BFS-D), so only common shares of the form LETTERS-LETTER are converted.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE DIM_SECURITY_NEW AS
WITH q AS (
  SELECT m.*,
         DATE_FROM_PARTS(LEFT(m.quarter, 4)::INT, (RIGHT(m.quarter, 1)::INT - 1) * 3 + 1, 1) AS quarter_start,
         MD5(COALESCE(m.ticker, '') || '|' || COALESCE(m.cik, '') || '|' || COALESCE(m.name_13f, '')) AS hash_diff
  FROM INSIDERS.STAGING.ID_MAP m
), loaded AS (
  -- covered_to: a CUSIP in this quarter stays valid until the end of the next loaded quarter
  SELECT quarter_start,
         COALESCE(DATEADD(quarter, 1, LEAD(quarter_start) OVER (ORDER BY quarter_start)), '9999-12-31'::DATE) AS covered_to
  FROM (SELECT DISTINCT quarter_start FROM q)
), flagged AS (
  SELECT q.*, l.covered_to,
         IFF(LAG(q.hash_diff) OVER (PARTITION BY q.cusip ORDER BY q.quarter_start) IS DISTINCT FROM q.hash_diff
             OR LAG(l.covered_to) OVER (PARTITION BY q.cusip ORDER BY q.quarter_start) < q.quarter_start,
             1, 0) AS starts_version
  FROM q JOIN loaded l ON l.quarter_start = q.quarter_start
), runs AS (
  SELECT *, SUM(starts_version) OVER (PARTITION BY cusip ORDER BY quarter_start ROWS UNBOUNDED PRECEDING) AS version_no
  FROM flagged
), versions AS (
  -- one row per version: the columns of its first quarter, covered until its last quarter's covered_to
  SELECT *, MAX(covered_to) OVER (PARTITION BY cusip, version_no) AS version_covered_to
  FROM runs
  QUALIFY ROW_NUMBER() OVER (PARTITION BY cusip, version_no ORDER BY quarter_start) = 1
)
SELECT MD5(cusip || '|' || TO_VARCHAR(quarter_start)) AS security_sk, cusip, cusip6, category, name_13f, title_13f,
       cik AS issuer_cik, ticker,
       IFF(category = 'common', REGEXP_REPLACE(ticker, '^([A-Z]+)-([A-Z])$', '\\1.\\2'), ticker) AS price_ticker,
       composite_figi, method AS id_map_method, needs_review,
       NULL::BOOLEAN AS check_digit_ok,          -- comes with the id_map re-run (CLO-49); D9 applies then
       quarter AS id_map_quarter,
       quarter_start AS valid_from,
       LEAST(version_covered_to,
             COALESCE(LEAD(quarter_start) OVER (PARTITION BY cusip ORDER BY quarter_start), '9999-12-31'::DATE)) AS valid_to,
       valid_to = '9999-12-31'::DATE AS is_current,
       hash_diff
FROM versions;
CREATE TABLE IF NOT EXISTS DIM_SECURITY LIKE DIM_SECURITY_NEW;

CREATE OR REPLACE TEMPORARY TABLE DIM_FUND_NEW AS
SELECT MD5(s.CIK) AS fund_sk, s.CIK AS fund_cik, c.FILINGMANAGER_NAME AS name
FROM INSIDERS.STAGING.FORM13F_SUBMISSION s
JOIN INSIDERS.STAGING.FORM13F_COVERPAGE c USING (ACCESSION_NUMBER)
QUALIFY ROW_NUMBER() OVER (PARTITION BY s.CIK ORDER BY s.FILING_DATE DESC, s.ACCESSION_NUMBER DESC) = 1;
CREATE TABLE IF NOT EXISTS DIM_FUND LIKE DIM_FUND_NEW;


-- =====================================================================
-- 4. fact_insider_txn: one transaction line (holdings stay in STAGING), all versions (Q2).
--    Version chain, check-in form (data_model.md): a family is issuer + form (4/A belongs to 4) +
--    the exact set of reporting owners + the original's public date (an amendment's
--    date_of_original_submission). In a family with at most one original, versions are ordered
--    original first, then by public date: root_accession = the first, amends_accession = the one
--    before, superseded_filing_date = the next one's public date, is_current_version = the last.
--    Public date: FILING_PUBLIC_DATE (section 2). filing_date, root_filing_date and
--    superseded_filing_date are public dates (Frank, PR #75 review, 12/2), so a live filing has a
--    filing_date before a data set fills one in; STAGING.FILING keeps the original value.
--    Families with several originals the same day are not linked (each filing is its own root).
--    10b5-1 (D8, spec 3.1): the checkbox when the filing has one; when it is NULL, a footnote or the
--    remarks mention Rule 10b5-1 without a "not ..." before it in the same sentence.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE FACT_INSIDER_TXN_NEW AS
WITH owners AS (
  SELECT accession, COUNT(*) AS n_owners, LISTAGG(owner_cik, ',') WITHIN GROUP (ORDER BY owner_cik) AS owner_set
  FROM INSIDERS.STAGING.FILING_OWNER GROUP BY accession
), fam AS (
  SELECT f.accession, p.public_date, f.document_type LIKE '%/A' AS is_amend,
         f.issuer_cik || '|' || REPLACE(f.document_type, '/A', '') || '|' || o.owner_set || '|'
           || TO_VARCHAR(IFF(f.document_type LIKE '%/A', f.date_of_original_submission, p.public_date)) AS family
  FROM INSIDERS.STAGING.FILING f JOIN owners o USING (accession) JOIN FILING_PUBLIC_DATE p USING (accession)
  WHERE p.public_date IS NOT NULL
    AND IFF(f.document_type LIKE '%/A', f.date_of_original_submission, p.public_date) IS NOT NULL
), fam_n AS (
  SELECT *, COUNT_IF(NOT is_amend) OVER (PARTITION BY family) AS n_originals FROM fam
), chain AS (
  SELECT accession,
         FIRST_VALUE(accession) OVER (PARTITION BY family ORDER BY is_amend, public_date, accession) AS root_accession,
         LAG(accession)  OVER (PARTITION BY family ORDER BY is_amend, public_date, accession) AS prev_accession,
         LEAD(public_date) OVER (PARTITION BY family ORDER BY is_amend, public_date, accession) AS next_public_date,
         LEAD(accession) OVER (PARTITION BY family ORDER BY is_amend, public_date, accession) AS next_accession
  FROM fam_n WHERE n_originals <= 1
), fn AS (
  SELECT accession,
         BOOLOR_AGG(REGEXP_INSTR(footnote_text, $$10b5\s*-\s*1$$, 1, 1, 0, 'i') > 0
                    AND REGEXP_INSTR(footnote_text, $$(^|[^a-z])not[^a-z][^.]{0,60}10b5\s*-\s*1$$, 1, 1, 0, 'i') = 0) AS positive
  FROM INSIDERS.STAGING.FOOTNOTE GROUP BY accession
), tenb5 AS (
  SELECT f.accession,
         CASE WHEN f.aff10b5_one THEN 'checkbox'
              WHEN f.aff10b5_one IS NULL
                   AND (COALESCE(fn.positive, FALSE)
                        OR (REGEXP_INSTR(COALESCE(f.remarks, ''), $$10b5\s*-\s*1$$, 1, 1, 0, 'i') > 0
                            AND REGEXP_INSTR(COALESCE(f.remarks, ''), $$(^|[^a-z])not[^a-z][^.]{0,60}10b5\s*-\s*1$$, 1, 1, 0, 'i') = 0))
                   THEN 'footnote'
              ELSE 'none' END AS tenb5_1_source
  FROM INSIDERS.STAGING.FILING f LEFT JOIN fn USING (accession)
)
SELECT MD5(t.accession || '|' || t.table_kind || '|' || TO_VARCHAR(t.is_holding) || '|' || TO_VARCHAR(t.line_no)) AS txn_sk,
       t.accession, t.table_kind, t.is_holding, t.line_no,
       f.issuer_cik, c.company_sk,
       YEAR(t.transaction_date) || 'Q' || QUARTER(t.transaction_date) AS quarter,
       t.transaction_date, p.public_date AS filing_date, f.accepted_at_utc, f.document_type,
       t.transaction_code, t.acquired_disposed, t.shares, t.price_per_share_usd,
       t.shares * t.price_per_share_usd AS value_usd,
       t.shares_owned_after, t.direct_indirect,
       tb.tenb5_1_source <> 'none' AS is_10b5_1, tb.tenb5_1_source,
       o.n_owners,
       IFF(f.document_type LIKE '%/A', ch.prev_accession, NULL) AS amends_accession,
       COALESCE(ch.root_accession, t.accession) AS root_accession,
       COALESCE(rp.public_date, p.public_date) AS root_filing_date,
       ch.next_accession IS NULL AS is_current_version,
       ch.next_public_date AS superseded_filing_date,
       f.source
FROM INSIDERS.STAGING.TRANSACTION_LINE t
JOIN INSIDERS.STAGING.FILING f ON f.accession = t.accession
JOIN FILING_PUBLIC_DATE p ON p.accession = t.accession
LEFT JOIN owners o ON o.accession = t.accession
LEFT JOIN chain ch ON ch.accession = t.accession
LEFT JOIN FILING_PUBLIC_DATE rp ON rp.accession = ch.root_accession
LEFT JOIN tenb5 tb ON tb.accession = t.accession
LEFT JOIN DIM_COMPANY_NEW c ON c.cik = f.issuer_cik AND p.public_date >= c.valid_from AND p.public_date < c.valid_to
WHERE NOT t.is_holding;
CREATE TABLE IF NOT EXISTS FACT_INSIDER_TXN LIKE FACT_INSIDER_TXN_NEW;

-- One row per filing x reporting owner; roles as of that filing (Q6). insider_sk as of the public date.
CREATE OR REPLACE TEMPORARY TABLE BRIDGE_FILING_OWNER_NEW AS
SELECT o.accession, o.owner_cik, i.insider_sk,
       o.is_director, o.is_officer, o.is_ten_percent_owner, o.is_other, o.officer_title, o.owner_name_as_filed,
       COUNT(*) OVER (PARTITION BY o.accession) AS n_owners
FROM INSIDERS.STAGING.FILING_OWNER o
JOIN FILING_PUBLIC_DATE p ON p.accession = o.accession
LEFT JOIN DIM_INSIDER_NEW i ON i.owner_cik = o.owner_cik AND p.public_date >= i.valid_from AND p.public_date < i.valid_to;
CREATE TABLE IF NOT EXISTS BRIDGE_FILING_OWNER LIKE BRIDGE_FILING_OWNER_NEW;


-- =====================================================================
-- 5. fact_fund_holding: fund x CUSIP x quarter end, as visible on the quarter's event date
--    (quarter end + fund_buying.disclosure_lag_days, moved to the next trading day). Spec 3.2:
--    13F-HR / 13F-HR/A holdings and combination reports filed on or before the event date; the
--    latest RESTATEMENT replaces what came before it, NEW HOLDINGS amendments filed after the base are
--    added; late filings stay in STAGING. Only SSHPRNAMTTYPE = 'SH' and PUTCALL empty.
--    A fund-quarter with no original and no RESTATEMENT, only NEW HOLDINGS, takes the earliest NEW HOLDINGS
--    as its base (an original with the wrong box ticked; spec 3.2, 11/13).
--    An amendment is SUBMISSIONTYPE 13F-HR/A or ISAMENDMENT = Y (ISAMENDMENT is blank on most
--    originals). VALUE: thousands of USD in filings before 2023-01-03, USD from that day (by filing date).
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE FACT_FUND_HOLDING_NEW AS
WITH cfg AS (
  SELECT config FROM INSIDERS.OPS.SIGNAL_CONFIG QUALIFY ROW_NUMBER() OVER (ORDER BY version DESC) = 1
), quarters AS (
  SELECT quarter, MAX(quarter_end_date) AS period_end FROM DIM_DATE_NEW WHERE quarter IN (<% HOLDING_QUARTERS %>) GROUP BY quarter
), q AS (
  SELECT qs.quarter, qs.period_end, MIN(d.date) AS event_date
  FROM quarters qs CROSS JOIN cfg
  JOIN DIM_DATE_NEW d ON d.is_trading_day AND d.date >= DATEADD(day, cfg.config:fund_buying:disclosure_lag_days::INT, qs.period_end)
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
)
SELECT l.fund_cik, l.cusip, l.quarter,
       f.fund_sk, sec.security_sk,
       q.period_end AS period_end_date,
       SUM(l.shares) AS shares, SUM(l.value_usd) AS value_usd, COUNT(*) AS n_infotable_rows,
       l.base_acc AS source_accession, l.base_date AS filing_date, BOOLOR_AGG(l.is_amendment) AS is_amendment
FROM lines l
JOIN q USING (quarter)
LEFT JOIN DIM_FUND_NEW f ON f.fund_cik = l.fund_cik
LEFT JOIN DIM_SECURITY_NEW sec ON sec.cusip = l.cusip AND q.period_end >= sec.valid_from AND q.period_end < sec.valid_to
GROUP BY l.fund_cik, l.cusip, l.quarter, f.fund_sk, sec.security_sk, q.period_end, l.base_acc, l.base_date;
CREATE TABLE IF NOT EXISTS FACT_FUND_HOLDING LIKE FACT_FUND_HOLDING_NEW;


-- =====================================================================
-- 6. fact_daily_price: ticker x trading day from the latest snapshot in RAW.PRICE_SNAPSHOT.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE FACT_DAILY_PRICE_NEW AS
SELECT ticker, date,
       MAX(IFF(variable = 'post-market_close_adjusted', value, NULL)) AS close_adj_usd,
       MAX(IFF(variable = 'post-market_close', value, NULL))          AS close_raw_usd,
       snapshot_date
FROM INSIDERS.RAW.PRICE_SNAPSHOT
WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM INSIDERS.RAW.PRICE_SNAPSHOT)
GROUP BY ticker, date, snapshot_date;
CREATE TABLE IF NOT EXISTS FACT_DAILY_PRICE LIKE FACT_DAILY_PRICE_NEW;


-- =====================================================================
-- 7. Apply: MERGE each <TABLE>_NEW into its table on the key, then delete the keys that are
--    gone, in one transaction (no DDL inside it: DDL would commit it). snow sql prints the rows
--    inserted / updated / deleted per statement; a re-run on the same inputs gives 0 everywhere.
--    HASH(t.*) <> HASH(s.*) compares whole rows, so unchanged rows are not rewritten. Dimension
--    keys are the surrogate keys (one per version); facts and the bridge use their natural keys.
-- =====================================================================
BEGIN;

MERGE INTO DIM_DATE t USING DIM_DATE_NEW s
  ON t.date = s.date
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM DIM_DATE t WHERE NOT EXISTS (SELECT 1 FROM DIM_DATE_NEW s WHERE s.date = t.date);

MERGE INTO DIM_COMPANY t USING DIM_COMPANY_NEW s
  ON t.company_sk = s.company_sk
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM DIM_COMPANY t WHERE NOT EXISTS (SELECT 1 FROM DIM_COMPANY_NEW s WHERE s.company_sk = t.company_sk);

MERGE INTO DIM_INSIDER t USING DIM_INSIDER_NEW s
  ON t.insider_sk = s.insider_sk
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM DIM_INSIDER t WHERE NOT EXISTS (SELECT 1 FROM DIM_INSIDER_NEW s WHERE s.insider_sk = t.insider_sk);

MERGE INTO DIM_SECURITY t USING DIM_SECURITY_NEW s
  ON t.security_sk = s.security_sk
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM DIM_SECURITY t WHERE NOT EXISTS (SELECT 1 FROM DIM_SECURITY_NEW s WHERE s.security_sk = t.security_sk);

MERGE INTO DIM_FUND t USING DIM_FUND_NEW s
  ON t.fund_cik = s.fund_cik
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM DIM_FUND t WHERE NOT EXISTS (SELECT 1 FROM DIM_FUND_NEW s WHERE s.fund_cik = t.fund_cik);

MERGE INTO FACT_INSIDER_TXN t USING FACT_INSIDER_TXN_NEW s
  ON t.accession = s.accession AND t.table_kind = s.table_kind AND t.is_holding = s.is_holding AND t.line_no = s.line_no
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FACT_INSIDER_TXN t
  WHERE NOT EXISTS (SELECT 1 FROM FACT_INSIDER_TXN_NEW s
                    WHERE s.accession = t.accession AND s.table_kind = t.table_kind
                      AND s.is_holding = t.is_holding AND s.line_no = t.line_no);

MERGE INTO BRIDGE_FILING_OWNER t USING BRIDGE_FILING_OWNER_NEW s
  ON t.accession = s.accession AND t.owner_cik = s.owner_cik
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM BRIDGE_FILING_OWNER t
  WHERE NOT EXISTS (SELECT 1 FROM BRIDGE_FILING_OWNER_NEW s WHERE s.accession = t.accession AND s.owner_cik = t.owner_cik);

MERGE INTO FACT_FUND_HOLDING t USING FACT_FUND_HOLDING_NEW s
  ON t.fund_cik = s.fund_cik AND t.cusip = s.cusip AND t.quarter = s.quarter
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FACT_FUND_HOLDING t
  WHERE NOT EXISTS (SELECT 1 FROM FACT_FUND_HOLDING_NEW s
                    WHERE s.fund_cik = t.fund_cik AND s.cusip = t.cusip AND s.quarter = t.quarter);

MERGE INTO FACT_DAILY_PRICE t USING FACT_DAILY_PRICE_NEW s
  ON t.ticker = s.ticker AND t.date = s.date
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FACT_DAILY_PRICE t
  WHERE NOT EXISTS (SELECT 1 FROM FACT_DAILY_PRICE_NEW s WHERE s.ticker = t.ticker AND s.date = t.date);

COMMIT;


-- =====================================================================
-- 8. Reconciliation views.
-- =====================================================================
-- Days where the NYSE calendar and SPY's price dates disagree, over SPY's whole range in the
-- Marketplace table (not only the snapshot). Expected: 2025-04-14, a trading day with no prices at all.
CREATE OR REPLACE VIEW INSIDERS.OPS.RECON_TRADING_CALENDAR
  COMMENT = 'CLO-60: NYSE calendar (MART.DIM_DATE) vs days SPY has a price'
AS
WITH spy AS (
  SELECT DATE AS date FROM SNOWFLAKE_CURATED_DATA_FREE.PUBLIC_DATA_FREE.STOCK_PRICE_TIMESERIES
  WHERE TICKER = 'SPY' AND VARIABLE = 'post-market_close_adjusted' AND VALUE IS NOT NULL
)
SELECT d.date, d.is_trading_day, s.date IS NOT NULL AS has_spy_price, d.nyse_holiday
FROM INSIDERS.MART.DIM_DATE d LEFT JOIN spy s ON s.date = d.date
WHERE d.date BETWEEN (SELECT MIN(date) FROM spy) AND (SELECT MAX(date) FROM spy)
  AND d.is_trading_day <> (s.date IS NOT NULL);

-- Rows per MART fact and dimension against their STAGING source (expect diff = 0 where a diff is shown).
CREATE OR REPLACE VIEW INSIDERS.OPS.RECON_MART_ROWS
  COMMENT = 'CLO-60: MART row counts against STAGING'
AS
SELECT 'FACT_INSIDER_TXN' AS mart_table, (SELECT COUNT(*) FROM INSIDERS.MART.FACT_INSIDER_TXN) AS mart_rows,
       'STAGING.TRANSACTION_LINE, not is_holding' AS source, (SELECT COUNT_IF(NOT is_holding) FROM INSIDERS.STAGING.TRANSACTION_LINE) AS source_rows
UNION ALL
SELECT 'BRIDGE_FILING_OWNER', (SELECT COUNT(*) FROM INSIDERS.MART.BRIDGE_FILING_OWNER),
       'STAGING.FILING_OWNER', (SELECT COUNT(*) FROM INSIDERS.STAGING.FILING_OWNER)
UNION ALL
SELECT 'DIM_SECURITY distinct cusip', (SELECT COUNT(DISTINCT cusip) FROM INSIDERS.MART.DIM_SECURITY),
       'STAGING.ID_MAP distinct cusip', (SELECT COUNT(DISTINCT cusip) FROM INSIDERS.STAGING.ID_MAP)
UNION ALL
SELECT 'DIM_FUND', (SELECT COUNT(*) FROM INSIDERS.MART.DIM_FUND),
       'STAGING.FORM13F_SUBMISSION distinct CIK', (SELECT COUNT(DISTINCT CIK) FROM INSIDERS.STAGING.FORM13F_SUBMISSION)
UNION ALL
SELECT 'DIM_COMPANY distinct cik', (SELECT COUNT(DISTINCT cik) FROM INSIDERS.MART.DIM_COMPANY),
       'STAGING.FILING distinct issuer_cik', (SELECT COUNT(DISTINCT issuer_cik) FROM INSIDERS.STAGING.FILING)
UNION ALL
SELECT 'DIM_INSIDER distinct owner_cik', (SELECT COUNT(DISTINCT owner_cik) FROM INSIDERS.MART.DIM_INSIDER),
       'STAGING.FILING_OWNER distinct owner_cik', (SELECT COUNT(DISTINCT owner_cik) FROM INSIDERS.STAGING.FILING_OWNER);

SELECT mart_table, mart_rows, source, source_rows, mart_rows - source_rows AS diff FROM INSIDERS.OPS.RECON_MART_ROWS;
SELECT * FROM INSIDERS.OPS.RECON_TRADING_CALENDAR ORDER BY date;


-- =====================================================================
-- 9. Checks. Keys and SCD2 rules (Snowflake does not enforce them); expect 0 everywhere.
--    The 4/A and 13F lines are counts to report, not errors.
-- =====================================================================
SELECT 'DIM_DATE duplicate date' AS check_name, COUNT(*) - COUNT(DISTINCT date) AS n FROM DIM_DATE
UNION ALL SELECT 'DIM_COMPANY duplicate company_sk', COUNT(*) - COUNT(DISTINCT company_sk) FROM DIM_COMPANY
UNION ALL SELECT 'DIM_INSIDER duplicate insider_sk', COUNT(*) - COUNT(DISTINCT insider_sk) FROM DIM_INSIDER
UNION ALL SELECT 'DIM_SECURITY duplicate security_sk', COUNT(*) - COUNT(DISTINCT security_sk) FROM DIM_SECURITY
UNION ALL SELECT 'DIM_FUND duplicate fund_cik', COUNT(*) - COUNT(DISTINCT fund_cik) FROM DIM_FUND
UNION ALL SELECT 'SCD2 valid_from >= valid_to (company, insider, security)',
  (SELECT COUNT_IF(valid_from >= valid_to) FROM DIM_COMPANY) + (SELECT COUNT_IF(valid_from >= valid_to) FROM DIM_INSIDER)
  + (SELECT COUNT_IF(valid_from >= valid_to) FROM DIM_SECURITY)
UNION ALL SELECT 'SCD2 not exactly one current version (company, insider; security: CUSIPs in the latest id_map quarter, none for the others)',
  (SELECT COUNT(*) FROM (SELECT cik FROM DIM_COMPANY GROUP BY cik HAVING COUNT_IF(is_current) <> 1))
  + (SELECT COUNT(*) FROM (SELECT owner_cik FROM DIM_INSIDER GROUP BY owner_cik HAVING COUNT_IF(is_current) <> 1))
  + (SELECT COUNT(*) FROM (SELECT d.cusip FROM DIM_SECURITY d
                           LEFT JOIN (SELECT DISTINCT cusip FROM INSIDERS.STAGING.ID_MAP
                                      WHERE quarter = (SELECT MAX(quarter) FROM INSIDERS.STAGING.ID_MAP)) l ON l.cusip = d.cusip
                           GROUP BY d.cusip HAVING COUNT_IF(d.is_current) <> IFF(MAX(l.cusip) IS NULL, 0, 1)))
UNION ALL SELECT 'FACT_INSIDER_TXN duplicate key', COUNT(*) - COUNT(DISTINCT accession, table_kind, is_holding, line_no) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'FACT_INSIDER_TXN without company_sk', COUNT_IF(company_sk IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'BRIDGE_FILING_OWNER duplicate key', COUNT(*) - COUNT(DISTINCT accession, owner_cik) FROM BRIDGE_FILING_OWNER
UNION ALL SELECT 'BRIDGE_FILING_OWNER without insider_sk', COUNT_IF(insider_sk IS NULL) FROM BRIDGE_FILING_OWNER
UNION ALL SELECT 'FACT_FUND_HOLDING duplicate key', COUNT(*) - COUNT(DISTINCT fund_cik, cusip, quarter) FROM FACT_FUND_HOLDING
UNION ALL SELECT 'FACT_DAILY_PRICE duplicate key', COUNT(*) - COUNT(DISTINCT ticker, date) FROM FACT_DAILY_PRICE
UNION ALL SELECT 'RAW.PRICE_SNAPSHOT duplicate (ticker, date, variable) in the latest snapshot',
  COUNT(*) - COUNT(DISTINCT ticker, date, variable) FROM INSIDERS.RAW.PRICE_SNAPSHOT
  WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM INSIDERS.RAW.PRICE_SNAPSHOT)
ORDER BY check_name;

SELECT 'report: 4/A lines linked to an earlier version' AS item, COUNT_IF(amends_accession IS NOT NULL) AS n FROM FACT_INSIDER_TXN
UNION ALL SELECT 'report: 4/A lines whose original is not in the loaded data', COUNT_IF(document_type LIKE '%/A' AND amends_accession IS NULL) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'report: lines superseded by a later version', COUNT_IF(NOT is_current_version) FROM FACT_INSIDER_TXN
UNION ALL SELECT 'report: lines flagged 10b5-1 by checkbox', COUNT_IF(tenb5_1_source = 'checkbox') FROM FACT_INSIDER_TXN
UNION ALL SELECT 'report: lines flagged 10b5-1 by footnote or remarks', COUNT_IF(tenb5_1_source = 'footnote') FROM FACT_INSIDER_TXN
UNION ALL SELECT 'report: fund-quarters using an amendment (RESTATEMENT base or NEW HOLDINGS added)', COUNT(DISTINCT IFF(is_amendment, fund_cik || quarter, NULL)) FROM FACT_FUND_HOLDING
UNION ALL SELECT 'report: fund-quarters ' || quarter, COUNT(DISTINCT fund_cik) FROM FACT_FUND_HOLDING GROUP BY quarter
UNION ALL SELECT 'report: SCD2 ' || dim || ' keys with more than one version', COUNT_IF(n > 1)
          FROM (SELECT 'DIM_COMPANY' AS dim, cik AS k, COUNT(*) AS n FROM DIM_COMPANY GROUP BY cik
                UNION ALL SELECT 'DIM_INSIDER', owner_cik, COUNT(*) FROM DIM_INSIDER GROUP BY owner_cik
                UNION ALL SELECT 'DIM_SECURITY', cusip, COUNT(*) FROM DIM_SECURITY GROUP BY cusip) GROUP BY dim
UNION ALL SELECT 'report: SCD2 ' || dim || ' versions equal to the one two before (switching back and forth)', COUNT_IF(hash_diff = h2)
          FROM (SELECT 'DIM_COMPANY' AS dim, hash_diff, LAG(hash_diff, 2) OVER (PARTITION BY cik ORDER BY valid_from) AS h2 FROM DIM_COMPANY
                UNION ALL SELECT 'DIM_INSIDER', hash_diff, LAG(hash_diff, 2) OVER (PARTITION BY owner_cik ORDER BY valid_from) FROM DIM_INSIDER
                UNION ALL SELECT 'DIM_SECURITY', hash_diff, LAG(hash_diff, 2) OVER (PARTITION BY cusip ORDER BY valid_from) FROM DIM_SECURITY)
          GROUP BY dim
ORDER BY item;
