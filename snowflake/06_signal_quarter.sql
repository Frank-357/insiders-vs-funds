-- snowflake/06_signal_quarter.sql
-- CLO-60 · P7-3 MART.SIGNAL_COMPANY_QUARTER for one quarter: universe, the two signals, the 2x2 cell.
-- Rules: docs/signal_spec.md sections 2-4. Every threshold comes from OPS.SIGNAL_CONFIG (the latest
-- version, loaded from config/signals.yaml by 03_signal_config.py); none is written here.
--
-- Run after 05_mart.sql (TRANSFORMER):
--   snow sql -c <connection_name> -f snowflake/06_signal_quarter.sql -D "QUARTER=2025Q3"
-- Re-runnable: the quarter's rows are deleted and rebuilt; other quarters are left alone.
--
-- One row per candidate company: every issuer CIK that the quarter's id_map maps a CUSIP to,
-- in the universe or not (data_model.md: all candidates, so the four cells can be compared).
--
-- check-in notes (also in Linear CLO-60):
--   * One id_map quarter, so the current and the previous quarter use the same primary CUSIP: the
--     company's eligible CUSIP most held in the previous quarter (D10). Spec 3.2 wants each quarter's
--     own primary CUSIP; that needs the previous quarter's id_map (M2, CLO-50).
--   * D10 here is the v3 rule, universe.multi_class = most_held_cusip. If the latest config has any
--     other multi_class (signals.yaml v4 and later, CLO-54 / PR #55), the run stops after section 1,
--     before any row is deleted or written, until this file is rewritten for it.
--   * Holders count only 13F rows with shares > 0 when fund_buying.require_positive_shares is true
--     (signals.yaml v5, CLO-119 option A); FACT_FUND_HOLDING keeps the 0-share rows. A config of
--     version <= 4 without the key is read as the old rule (every row counts, 0 shares too); from v5
--     the key must be true or false, or the run stops after section 1 (-20007). But the multi_class
--     check (-20003) runs first and passes only multi_class = most_held_cusip (v2, v3), so today 06
--     runs only on v3 (the latest loaded), without the key: holders are counted by the old rule, as
--     before CLO-119. The v5 path is reached only once 06 is rewritten for the v4 multi_class.
--   * D9 (bad CUSIP check digit) applies once dim_security.check_digit_ok is filled (CLO-49).
--   * The Form 3/4/5 look-back reads STAGING.FILING: MART has no filing-level table, and the
--     2024q4-2025q2 data sets were loaded as SUBMISSION only.
--   * PERCENTILE_CONT needs a constant percentile, and ours comes from the config table, so the 80th
--     percentile is computed with PERCENTILE_CONT's own definition: sort the n values, take position
--     1 + p * (n - 1), interpolate linearly between its neighbours.

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.MART;

CREATE TABLE IF NOT EXISTS SIGNAL_COMPANY_QUARTER (
  issuer_cik            VARCHAR(10)  NOT NULL,
  quarter               VARCHAR(6)   NOT NULL,
  primary_cusip         VARCHAR(9),             -- eligible CUSIP most held last quarter (D10)
  ticker                VARCHAR(20),            -- id_map ticker of primary_cusip; prices use dim_security.price_ticker
  in_universe           BOOLEAN      NOT NULL,
  exclude_reason        VARCHAR(32),            -- first failed rule: adr, not_common, no_form345_4q, prev_holders_lt_10, bad_check_digit, no_entry_price
  n_insider_sellers     NUMBER(10,0) NOT NULL,
  insider_signal_date   DATE,                   -- filing date that brought in the min_distinct_people-th seller (reference only)
  is_insider_selling    BOOLEAN      NOT NULL,
  n_holders             NUMBER(10,0),
  n_holders_prev        NUMBER(10,0),
  holder_growth_pct     FLOAT,                  -- decimal: 0.15 = +15%
  holder_growth_pctile  FLOAT,                  -- PERCENT_RANK within the quarter's universe
  is_fund_buying        BOOLEAN,                -- growth strictly above the universe's PERCENTILE_CONT(growth_percentile)
  event_date            DATE         NOT NULL,  -- quarter end + disclosure_lag_days, next trading day if needed
  cell                  VARCHAR(12),            -- sell_buy | sell_nobuy | nosell_buy | nosell_nobuy (universe only)
  config_version        NUMBER(10,0) NOT NULL,
  passes_health_screen  BOOLEAN,                -- spec section 7, M2
  PRIMARY KEY (issuer_cik, quarter)
) COMMENT = 'Company x quarter signals and 2x2 cell (CLO-60; snowflake/06_signal_quarter.sql)';


-- =====================================================================
-- 1. Parameters of the quarter.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE SQ_PARAMS AS
WITH cfg AS (
  SELECT version, config AS c FROM INSIDERS.OPS.SIGNAL_CONFIG QUALIFY ROW_NUMBER() OVER (ORDER BY version DESC) = 1
), q AS (
  SELECT quarter, MIN(date) AS q_start, MAX(date) AS q_end FROM DIM_DATE WHERE quarter = '<% QUARTER %>' GROUP BY quarter
), ev AS (
  SELECT MIN(d.date) AS event_date
  FROM DIM_DATE d CROSS JOIN q CROSS JOIN cfg
  WHERE d.is_trading_day AND d.date >= DATEADD(day, cfg.c:fund_buying:disclosure_lag_days::INT, q.q_end)
)
SELECT q.quarter, q.q_start, q.q_end,
       YEAR(DATEADD(quarter, -1, q.q_start)) || 'Q' || QUARTER(DATEADD(quarter, -1, q.q_start)) AS prev_quarter,
       DATEADD(quarter, -(cfg.c:universe:require_form345_lookback_quarters::INT - 1), q.q_start) AS form345_from,
       ev.event_date,
       (SELECT MIN(date) FROM DIM_DATE WHERE is_trading_day AND date > (SELECT event_date FROM ev)) AS entry_date,
       cfg.version AS config_version, cfg.c
FROM q CROSS JOIN ev CROSS JOIN cfg;

SELECT quarter, prev_quarter, q_end, event_date, entry_date, form345_from, config_version FROM SQ_PARAMS;

-- Sections 2-4 compute universe.multi_class = most_held_cusip (v3) only. Any other value, a v4
-- mapping or a missing key, stops the run here (snow sql exits at the first error), so v3 numbers
-- are never written under another config_version. AS_VARCHAR is NULL for anything but a string.
EXECUTE IMMEDIATE $$
DECLARE
  multi_class_not_v3 EXCEPTION (-20003, '06_signal_quarter.sql computes only universe.multi_class = most_held_cusip (signals.yaml v3); the latest OPS.SIGNAL_CONFIG has another value (v4 and later, D10: CLO-54 / PR #55) that 06 is not rewritten for yet. No rows were deleted or written.');
  n_bad INTEGER;
BEGIN
  n_bad := (SELECT COUNT(*) FROM SQ_PARAMS p
            WHERE NOT IFNULL(AS_VARCHAR(p.c:universe:multi_class) = 'most_held_cusip', FALSE));
  IF (n_bad > 0) THEN
    RAISE multi_class_not_v3;
  END IF;
  RETURN 'multi_class ok: most_held_cusip';
END;
$$;

-- fund_buying.require_positive_shares (signals.yaml v5, CLO-119): true counts a fund as a holder only
-- on rows with shares > 0, false counts every row (the rule up to v4). Configs up to version 4 were
-- written before the key existed, so there a missing key means the old rule (false). From version 5
-- the key must be named: missing stops the run here. A key that is there but not a boolean (a string,
-- a number, null) stops the run at any version. IS NULL is true only for a missing key (SQL NULL), not
-- for a JSON null.
EXECUTE IMMEDIATE $$
DECLARE
  positive_shares_unknown EXCEPTION (-20007, '06_signal_quarter.sql: fund_buying.require_positive_shares in the latest OPS.SIGNAL_CONFIG must be true or false. It is required from signals.yaml v5 (CLO-119); only version 4 or earlier may leave it out (read as false, the old rule). It is missing at version 5 or later, or present but not a boolean. Load config/signals.yaml with 03_signal_config.py. No rows were deleted or written.');
  n_bad INTEGER;
BEGIN
  n_bad := (SELECT COUNT(*) FROM SQ_PARAMS p
            WHERE NOT IFNULL(IS_BOOLEAN(p.c:fund_buying:require_positive_shares), FALSE)
              AND NOT (p.c:fund_buying:require_positive_shares IS NULL AND p.config_version <= 4));
  IF (n_bad > 0) THEN
    RAISE positive_shares_unknown;
  END IF;
  RETURN 'require_positive_shares ok';
END;
$$;


-- =====================================================================
-- 2. High-level inputs: securities, holder counts, the Form 3/4/5 look-back, entry prices.
-- =====================================================================
-- Eligible security (spec 2): category in universe.security_categories (common; no ADR, D1), or
-- 'unknown' already mapped to a CIK whose 13F class title does not look like a preferred, debt,
-- warrant, unit or fund.
CREATE OR REPLACE TEMPORARY TABLE SQ_SECURITY AS
SELECT s.issuer_cik, s.cusip, s.ticker, s.price_ticker, s.category, s.check_digit_ok,
       ARRAY_CONTAINS(s.category::VARIANT, p.c:universe:security_categories)
         OR (p.c:universe:include_unknown_if_mapped::BOOLEAN AND s.category = 'unknown'
             AND NOT REGEXP_LIKE(UPPER(COALESCE(s.title_13f, '')),
                                 '.*(PFD|PREF|NOTE|BOND|DEBT|WT|WARRANT|RIGHT|UNIT|ETF|FUND).*')) AS eligible
FROM DIM_SECURITY s CROSS JOIN SQ_PARAMS p
WHERE s.issuer_cik IS NOT NULL AND p.q_end >= s.valid_from AND p.q_end < s.valid_to;

-- Holder count = distinct 13F filers per CUSIP and quarter, only from FACT_FUND_HOLDING (spec 3.2).
-- With fund_buying.require_positive_shares, a row with shares = 0 is not a holder (CLO-119):
-- FACT_FUND_HOLDING keeps those rows, the rule is applied here, where holders are counted.
-- A missing key gets here only for version <= 4 (check -20007), where the default is the old rule
-- (false: every row counts); the version >= 5 default (true) is never used, -20007 stops first.
CREATE OR REPLACE TEMPORARY TABLE SQ_HOLDERS AS
SELECT h.quarter, h.cusip, COUNT(DISTINCT h.fund_cik) AS n_holders
FROM FACT_FUND_HOLDING h CROSS JOIN SQ_PARAMS p
WHERE h.quarter IN (p.quarter, p.prev_quarter)
  AND (h.shares > 0 OR NOT COALESCE(AS_BOOLEAN(p.c:fund_buying:require_positive_shares), p.config_version >= 5))
GROUP BY h.quarter, h.cusip;

CREATE OR REPLACE TEMPORARY TABLE SQ_COMPANY AS
WITH ranked AS (
  SELECT s.*, COALESCE(hp.n_holders, 0) AS n_prev, COALESCE(hc.n_holders, 0) AS n_cur,
         BOOLOR_AGG(s.category = 'adr') OVER (PARTITION BY s.issuer_cik) AS any_adr,
         ROW_NUMBER() OVER (PARTITION BY s.issuer_cik
                            ORDER BY s.eligible DESC, COALESCE(hp.n_holders, 0) DESC, COALESCE(hc.n_holders, 0) DESC, s.cusip) AS rk
  FROM SQ_SECURITY s CROSS JOIN SQ_PARAMS p
  LEFT JOIN SQ_HOLDERS hp ON hp.cusip = s.cusip AND hp.quarter = p.prev_quarter
  LEFT JOIN SQ_HOLDERS hc ON hc.cusip = s.cusip AND hc.quarter = p.quarter
)
SELECT * FROM ranked WHERE rk = 1;

-- Issuer filed at least one Form 3/4/5 in the look-back quarters up to the event date (spec 2).
CREATE OR REPLACE TEMPORARY TABLE SQ_FORM345 AS
SELECT DISTINCT f.issuer_cik
FROM INSIDERS.STAGING.FILING f CROSS JOIN SQ_PARAMS p
WHERE f.document_type IN ('3', '3/A', '4', '4/A', '5', '5/A')
  AND f.filing_date BETWEEN p.form345_from AND p.event_date;


-- =====================================================================
-- 3. Insider selling (spec 3.1). A qualifying line: transaction date in the quarter, a form in
--    form_types, Table I, a code in transaction_codes, not 10b5-1 (when exclude_10b5_1). Counted when
--    the version was the latest one on the event date and the original was filed by then (D4). Each
--    filing counts once, for its qualifying owner (officer or director, per roles) with the smallest CIK.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE SQ_INSIDER_FILING AS
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.root_accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM FACT_INSIDER_TXN t CROSS JOIN SQ_PARAMS p
  WHERE t.quarter = p.quarter
    AND ARRAY_CONTAINS(t.document_type::VARIANT, p.c:insider_selling:form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)
    AND NOT (p.c:insider_selling:exclude_10b5_1::BOOLEAN AND t.is_10b5_1)
)
SELECT l.*, MIN(b.owner_cik) AS person_cik,
       l.filing_date <= p.event_date AND l.root_filing_date <= p.event_date
         AND (l.superseded_filing_date IS NULL OR l.superseded_filing_date > p.event_date) AS counts_as_of_event,
       l.root_filing_date > p.event_date AS is_late
FROM lines l CROSS JOIN SQ_PARAMS p
JOIN BRIDGE_FILING_OWNER b ON b.accession = l.accession
WHERE (ARRAY_CONTAINS('officer'::VARIANT, p.c:insider_selling:roles) AND b.is_officer)
   OR (ARRAY_CONTAINS('director'::VARIANT, p.c:insider_selling:roles) AND b.is_director)
GROUP BY l.issuer_cik, l.accession, l.root_accession, l.root_filing_date, l.filing_date, l.superseded_filing_date, p.event_date;

CREATE OR REPLACE TEMPORARY TABLE SQ_INSIDER AS
WITH people AS (
  SELECT issuer_cik, person_cik, MIN(root_filing_date) AS first_filing_date
  FROM SQ_INSIDER_FILING WHERE counts_as_of_event GROUP BY issuer_cik, person_cik
), ordered AS (
  SELECT people.*, ROW_NUMBER() OVER (PARTITION BY issuer_cik ORDER BY first_filing_date, person_cik) AS nth FROM people
)
SELECT o.issuer_cik, COUNT(*) AS n_insider_sellers,
       MAX(IFF(o.nth = p.c:insider_selling:min_distinct_people::INT, o.first_filing_date, NULL)) AS insider_signal_date
FROM ordered o CROSS JOIN SQ_PARAMS p
GROUP BY o.issuer_cik;


-- =====================================================================
-- 4. Universe, fund buying, cell.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE SQ_ROWS AS
SELECT c.issuer_cik, p.quarter, c.cusip AS primary_cusip, c.ticker, c.price_ticker,
       CASE WHEN NOT c.eligible THEN IFF(c.any_adr, 'adr', 'not_common')
            WHEN f.issuer_cik IS NULL THEN 'no_form345_4q'
            WHEN c.n_prev < p.c:fund_buying:min_holders::INT THEN 'prev_holders_lt_10'
            WHEN p.c:universe:require_cusip_check_digit::BOOLEAN AND c.check_digit_ok = FALSE THEN 'bad_check_digit'
            WHEN p.c:universe:require_entry_price::BOOLEAN AND px.close_adj_usd IS NULL THEN 'no_entry_price'
       END AS exclude_reason,
       COALESCE(i.n_insider_sellers, 0) AS n_insider_sellers, i.insider_signal_date,
       COALESCE(i.n_insider_sellers, 0) >= p.c:insider_selling:min_distinct_people::INT AS is_insider_selling,
       c.n_cur AS n_holders, c.n_prev AS n_holders_prev,
       -- FLOAT division: dividing two integers in Snowflake rounds to 6 decimals (3/31 - 1 would become 0.096774).
       IFF(c.n_prev > 0, c.n_cur::FLOAT / c.n_prev - 1, NULL) AS holder_growth_pct,
       c.category, c.check_digit_ok,
       p.event_date, p.config_version
FROM SQ_COMPANY c CROSS JOIN SQ_PARAMS p
LEFT JOIN SQ_FORM345 f ON f.issuer_cik = c.issuer_cik
LEFT JOIN SQ_INSIDER i ON i.issuer_cik = c.issuer_cik
LEFT JOIN FACT_DAILY_PRICE px ON px.ticker = c.price_ticker AND px.date = p.entry_date;

-- PERCENTILE_CONT(growth_percentile) over the universe, written out (see the header).
CREATE OR REPLACE TEMPORARY TABLE SQ_CUTOFF AS
WITH u AS (
  SELECT holder_growth_pct AS g, ROW_NUMBER() OVER (ORDER BY holder_growth_pct) AS rn, COUNT(*) OVER () AS n
  FROM SQ_ROWS WHERE exclude_reason IS NULL
), pos AS (
  SELECT 1 + p.c:fund_buying:growth_percentile::FLOAT * (MAX(u.n) - 1) AS rn_f FROM u CROSS JOIN SQ_PARAMS p GROUP BY p.c
)
SELECT MAX(IFF(u.rn = FLOOR(pos.rn_f), u.g, NULL))
       + (pos.rn_f - FLOOR(pos.rn_f))
         * (MAX(IFF(u.rn = CEIL(pos.rn_f), u.g, NULL)) - MAX(IFF(u.rn = FLOOR(pos.rn_f), u.g, NULL))) AS growth_cutoff,
       MAX(u.n) AS n_universe
FROM u CROSS JOIN pos
GROUP BY pos.rn_f;

DELETE FROM SIGNAL_COMPANY_QUARTER WHERE quarter = '<% QUARTER %>';

INSERT INTO SIGNAL_COMPANY_QUARTER
SELECT r.issuer_cik, r.quarter, r.primary_cusip, r.ticker,
       r.exclude_reason IS NULL AS in_universe, r.exclude_reason,
       r.n_insider_sellers, r.insider_signal_date, r.is_insider_selling,
       r.n_holders, r.n_holders_prev, r.holder_growth_pct,
       IFF(r.exclude_reason IS NULL,
           PERCENT_RANK() OVER (PARTITION BY r.exclude_reason IS NULL ORDER BY r.holder_growth_pct), NULL) AS holder_growth_pctile,
       IFF(r.exclude_reason IS NULL, r.holder_growth_pct > k.growth_cutoff, NULL) AS is_fund_buying,
       r.event_date,
       IFF(r.exclude_reason IS NULL,
           IFF(r.is_insider_selling, 'sell', 'nosell') || '_' || IFF(r.holder_growth_pct > k.growth_cutoff, 'buy', 'nobuy'),
           NULL) AS cell,
       r.config_version,
       NULL AS passes_health_screen
FROM SQ_ROWS r CROSS JOIN SQ_CUTOFF k;


-- =====================================================================
-- 5. Report (numbers for the Linear comment and the check-in slide).
-- =====================================================================
SELECT 'candidates' AS item, COUNT(*) AS n FROM SIGNAL_COMPANY_QUARTER WHERE quarter = '<% QUARTER %>'
UNION ALL SELECT 'in universe', COUNT_IF(in_universe) FROM SIGNAL_COMPANY_QUARTER WHERE quarter = '<% QUARTER %>'
UNION ALL SELECT 'excluded: ' || exclude_reason, COUNT(*) FROM SIGNAL_COMPANY_QUARTER
          WHERE quarter = '<% QUARTER %>' AND NOT in_universe GROUP BY exclude_reason
UNION ALL SELECT 'cell ' || cell, COUNT(*) FROM SIGNAL_COMPANY_QUARTER WHERE quarter = '<% QUARTER %>' AND in_universe GROUP BY cell
UNION ALL SELECT 'universe via category unknown', COUNT(*) FROM SQ_ROWS WHERE exclude_reason IS NULL AND category = 'unknown'
UNION ALL SELECT 'universe primary CUSIPs with check_digit_ok still NULL (D9 not applied yet)', COUNT(*)
          FROM SQ_ROWS WHERE exclude_reason IS NULL AND check_digit_ok IS NULL
UNION ALL SELECT 'insider sellers counted (all candidates)', COUNT(DISTINCT issuer_cik || person_cik) FROM SQ_INSIDER_FILING WHERE counts_as_of_event
UNION ALL SELECT 'qualifying Form 4 filings filed after the event date (not counted, D4)', COUNT(*) FROM SQ_INSIDER_FILING WHERE is_late
UNION ALL SELECT 'qualifying filings replaced by a 4/A filed by the event date', COUNT(*) FROM SQ_INSIDER_FILING
          WHERE superseded_filing_date IS NOT NULL AND superseded_filing_date <= (SELECT event_date FROM SQ_PARAMS)
ORDER BY item;

SELECT growth_cutoff, n_universe FROM SQ_CUTOFF;
