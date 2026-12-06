-- snowflake/11_backtest.sql
-- CLO-72 · P9-3 Full-history backtest: every signal quarter from backtest.first_quarter to
-- backtest.last_quarter (2018Q1-2025Q3), the 2x2 cell of every company, and its excess return over
-- the benchmark at every window in returns.windows_trading_days.
--
-- Builds two MART tables, both rebuilt whole on every run (data_model.md: derived tables):
--   MART.BACKTEST_EVENT  one row per candidate company x signal quarter (universe, signals, cell,
--                        the security whose price is used, entry date and price)
--   MART.EVENT_RETURN    one row per in-universe company x quarter x window (data_model.md)
-- The 2x2 tables are in 12_backtest_report.sql, which only reads these two.
--
-- Rules: docs/signal_spec.md (sections 2-6) with D10 as in signals.yaml v4 (Linear CLO-54, 11/23) and
-- fund_buying.require_positive_shares = true from v5 (Linear CLO-119, 12/4: 13F rows with 0 shares
-- are not holders):
--   * Fund side from the Databricks Gold tables (CLO-54, published by CLO-56; columns in
--     docs/gold_13f_fund_buying.md):
--       STAGING.GOLD_13F_FUND_BUYING      holders / holders_prev per (quarter, issuer CIK). v4: all of
--                                         the company's eligible common shares, distinct fund CIKs.
--                                         Its holders_rule column names the rule Gold counted with; it
--                                         must equal universe.multi_class.holders, else the run stops.
--       STAGING.GOLD_13F_HOLDERS_BY_CUSIP holders per (quarter, CUSIP): picks the price security.
--     Gold applies three universe rules (security class, check digit, prior holders) with its own
--     constants; here they are applied again from OPS.SIGNAL_CONFIG, together with the two Gold cannot
--     see (Form 3/4/5 look-back, entry price). The percentile is recomputed on that universe.
--     Holders: this file does not count them, it reads Gold's. So the 0-share rule (v5) must be applied
--     by Gold when it counts. Section 0 stops unless the config says require_positive_shares = true.
--     Gold writes the value it counted with into every GOLD_13F_FUND_BUYING row as
--     require_positive_shares (CLO-119, PR #88), the same way as holders_rule: section 0 stops when
--     the column is missing, section 2 when a row read is NULL or differs from the config.
--     GOLD_13F_HOLDERS_BY_CUSIP (it picks the price security) carries neither column, so section 2
--     also requires every row read from the two tables to come from the same Gold run (_RUN_ID,
--     written by spark/04_publish_gold.py, one value per notebook run): then the rule columns of
--     GOLD_13F_FUND_BUYING vouch for it too.
--   Known limit: holders_rule and require_positive_shares say how Gold counted holders, not which
--     securities it counted. Gold's own eligibility rules (security class, D9 check digit) have no
--     column, so this file cannot check that they match universe.security_categories and
--     universe.require_cusip_check_digit. Holders are trusted on that point; the universe itself is
--     re-applied here from the config (above).
--   * Fallback (c) (P9-6, decided at the Gold cut-off, 12/8): the fund side from MART.FACT_FUND_HOLDING
--     instead of Gold. Chosen by one session variable, BT_FUND_SOURCE; not set = 'gold' (above):
--       SET BT_FUND_SOURCE = 'fact_fund_holding';   -- in the same session, before this file
--     Then holders are counted here, as data_model.md (fact_fund_holding) says: each holding row is
--     mapped to its company by the DIM_SECURITY version valid on that quarter's period end (the
--     quarter's own id_map, so last quarter's holdings use last quarter's map; spec 2), only rows with
--     shares > 0 count (fund_buying.require_positive_shares, v5), distinct fund CIKs over all of the
--     company's eligible common CUSIPs (D10 v4 rule A). Eligible = the same rules as for Gold below:
--     category from the config, Gold's token rule on the 13F class title, check digit from id_map.
--     FACT_FUND_HOLDING is already point-in-time (filings up to the quarter's event date, amendments
--     by spec 3.2; 05_mart.sql section 5). Gold's tables are not read at all in this mode, and the
--     Gold-only checks (-20104, -20106) are skipped; -20105, -20107 and -20108 still run and pass on
--     the values this mode writes (holders_rule, require_positive_shares, one run_id).
--   * Insider side as in 06_signal_quarter.sql section 3, for every quarter at once.
--   * Price security (D10 rule B): last quarter's eligible common CUSIPs of the company that have an
--     id_map ticker, most held first, ties by last quarter's value_usd, then CUSIP; the first with an
--     entry price is used; none priced = no_entry_price.
--   * Prices by CUSIP, not by ticker. Entry: the ticker DIM_SECURITY gives the CUSIP at the end of the
--     signal quarter (known on the event date), else the one valid on the entry day, else another
--     version's. After entry the series stays on the entry ticker while it has closes; after its last
--     close in the window it moves to another ticker of the same CUSIP (a rename, FB -> META, is one
--     security; spec 5.3 and rule B item 5). It does not switch day by day: id_map gives some CUSIPs
--     a wrong ticker in some quarters (42330P107 Helix: HLX, HOS (Hornbeck), HLX, ...), and following
--     DIM_SECURITY day by day mixed two companies' prices (first Snowflake trial run, 12/6).
--   * Returns as in 08_checkin_result.sql, except that a company with no close at all after entry now
--     gets a NULL return, not 0 (CLO-71 review), and that the return is chain-linked across a ticker
--     change (section 6), not the ratio of two tickers' closes.
-- Every threshold comes from OPS.SIGNAL_CONFIG (latest version); the rule names this SQL implements
-- are checked against it first, so a config with a different rule stops the run instead of being
-- silently ignored. The same goes for Gold: a GOLD_13F_FUND_BUYING without holders_rule or
-- require_positive_shares, with a value other than the config's, or from another Gold run than
-- GOLD_13F_HOLDERS_BY_CUSIP, stops the run (sections 0 and 2). A BT_FUND_SOURCE other than 'gold' or
-- 'fact_fund_holding' stops it too (-20113, section 0).
--
-- Inputs that must be complete before this is meaningful (Linear CLO-72):
--   Gold 13F for 2017Q4-2025Q3 (CLO-54 v4 / CLO-56), MART Form 4 history from 2017Q2 (CLO-114 /
--   CLO-61), DIM_SECURITY from id_map v2 for every quarter (CLO-50), price snapshot from 2018-05-01
--   (04_price_snapshot.sql with PRICE_FROM=2018-05-01).
-- Checked before anything is built (PR #56 review): Gold (section 2, -20103: GOLD_13F_FUND_BUYING for
-- every backtest quarter, GOLD_13F_HOLDERS_BY_CUSIP also for the quarter before), STAGING.ID_MAP and
-- DIM_SECURITY for every backtest quarter and the quarter before it, FACT_DAILY_PRICE from the first
-- entry day (section 1b, -20109 / -20110). Form 3/4/5 history is not checked here: STAGING.FILING
-- starts 2017-01-03 since CLO-61 (Tianrun, 12/2).
--
-- Run after 05_mart.sql and 10_gold_publish.sql (TRANSFORMER):
--   snow sql -c <connection_name> -f snowflake/11_backtest.sql
-- No parameters: the quarter range is backtest.first_quarter .. backtest.last_quarter.
-- Fallback (c), fund side from FACT_FUND_HOLDING (10_gold_publish.sql not needed; 05_mart.sql must have
-- run with HOLDING_QUARTERS covering 2017Q4-2025Q3 and STAGING.ID_MAP must hold the same quarters):
--   { echo "SET BT_FUND_SOURCE = 'fact_fund_holding';"; cat snowflake/11_backtest.sql; } \
--     | snow sql -c <connection_name> --stdin

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.MART;


-- =====================================================================
-- 0. Config: the latest signals.yaml, and the rules this file implements.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE BT_CFG AS
SELECT version AS config_version, config AS c
FROM INSIDERS.OPS.SIGNAL_CONFIG
QUALIFY ROW_NUMBER() OVER (ORDER BY version DESC) = 1;

-- Fund-side source (fallback (c), P9-6): the session variable BT_FUND_SOURCE, 'gold' when it is not
-- set. GETVARIABLE gives NULL for a variable that was never SET (an unset $BT_FUND_SOURCE would be an
-- error); SET without quotes stores the name in upper case, as read here. Checked below (-20113).
CREATE OR REPLACE TEMPORARY TABLE BT_SRC AS
SELECT COALESCE(GETVARIABLE('BT_FUND_SOURCE'), 'gold')::VARCHAR AS fund_source;

CREATE OR REPLACE TEMPORARY TABLE BT_P AS
SELECT config_version, (SELECT fund_source FROM BT_SRC) AS fund_source,
       c:backtest:first_quarter::VARCHAR                    AS first_quarter,
       c:backtest:last_quarter::VARCHAR                     AS last_quarter,
       c:fund_buying:disclosure_lag_days::INT               AS disclosure_lag_days,
       c:fund_buying:min_holders::INT                       AS min_holders,
       c:fund_buying:growth_percentile::FLOAT               AS growth_percentile,
       AS_BOOLEAN(c:fund_buying:require_positive_shares)    AS require_positive_shares,   -- TRUE past -20102
       c:insider_selling:min_distinct_people::INT           AS min_distinct_people,
       c:insider_selling:form_types                         AS form_types,
       c:insider_selling:transaction_codes                  AS transaction_codes,
       c:insider_selling:roles                              AS roles,
       c:insider_selling:exclude_10b5_1::BOOLEAN            AS exclude_10b5_1,
       c:universe:security_categories                       AS security_categories,
       c:universe:include_unknown_if_mapped::BOOLEAN        AS include_unknown_if_mapped,
       c:universe:require_form345_lookback_quarters::INT    AS form345_lookback_quarters,
       c:universe:require_cusip_check_digit::BOOLEAN        AS require_cusip_check_digit,
       c:universe:require_entry_price::BOOLEAN              AS require_entry_price,
       c:universe:multi_class:holders::VARCHAR              AS multi_class_holders,
       c:returns:windows_trading_days                       AS windows_trading_days,
       c:returns:exit_price_lookback_days::INT              AS exit_price_lookback_days,
       c:benchmark:ticker::VARCHAR                          AS benchmark_ticker
FROM BT_CFG;

-- Stop when a value is missing, or when the config names a rule other than the one written below.
-- fund_buying.require_positive_shares (signals.yaml v5, CLO-119) passes only as the boolean true. Read
-- as in 06 (docs/signal_spec.md section 3.2): a version <= 4 config without the key means the old rule
-- (false, 0-share rows count), which this file does not implement; from version 5 a missing key is an
-- error; a key that is not a boolean (the string 'true', a number, a JSON null) is an error at any
-- version. All of these stop here. AS_BOOLEAN gives NULL for anything but a boolean, so does a missing
-- key; IFNULL turns that NULL into FALSE. ::BOOLEAN would read the string 'true' as true.
EXECUTE IMMEDIATE $$
DECLARE
  missing_value EXCEPTION (-20101, 'OPS.SIGNAL_CONFIG is missing a value 11_backtest.sql needs (see BT_P). Load config/signals.yaml with 03_signal_config.py.');
  other_rule    EXCEPTION (-20102, 'OPS.SIGNAL_CONFIG names a rule 11_backtest.sql does not implement (D10 v4, fund_buying.require_positive_shares = true (v5, CLO-119), PERCENTILE_CONT strictly above, simple buy-and-hold, truncation). Update this file first.');
BEGIN
  IF (EXISTS (SELECT 1 FROM BT_P
              WHERE first_quarter IS NULL OR last_quarter IS NULL OR disclosure_lag_days IS NULL
                 OR min_holders IS NULL OR growth_percentile IS NULL OR min_distinct_people IS NULL
                 OR form_types IS NULL OR transaction_codes IS NULL OR roles IS NULL OR exclude_10b5_1 IS NULL
                 OR security_categories IS NULL OR include_unknown_if_mapped IS NULL
                 OR form345_lookback_quarters IS NULL OR require_cusip_check_digit IS NULL
                 OR require_entry_price IS NULL OR windows_trading_days IS NULL
                 OR exit_price_lookback_days IS NULL OR benchmark_ticker IS NULL)) THEN
    RAISE missing_value;
  END IF;
  IF (NOT EXISTS (SELECT 1 FROM BT_CFG
                  WHERE c:universe:multi_class:holders::VARCHAR = 'combine_distinct_funds'
                    AND c:universe:multi_class:price_security::VARCHAR = 'prior_quarter_most_held'
                    AND ARRAY_TO_STRING(c:universe:multi_class:tie_break::ARRAY, ',') = 'prior_quarter_value_usd,cusip'
                    AND c:universe:multi_class:no_entry_price::VARCHAR = 'next_candidate'
                    AND c:fund_buying:link_quarters_by::VARCHAR = 'cik'
                    AND c:fund_buying:min_holders_basis::VARCHAR = 'prior_quarter'
                    AND c:fund_buying:percentile_method::VARCHAR = 'percentile_cont_strictly_above'
                    AND IFNULL(AS_BOOLEAN(c:fund_buying:require_positive_shares), FALSE)
                    AND c:insider_selling:quarter_basis::VARCHAR = 'transaction_date'
                    AND c:returns:trading_calendar::VARCHAR = 'NYSE'
                    AND c:returns:entry::VARCHAR = 'next_trading_day_close'
                    AND c:returns:exit_rule::VARCHAR = 'entry_seq_plus_n'
                    AND c:returns:return_type::VARCHAR = 'simple_buy_and_hold'
                    AND c:returns:delisting::VARCHAR = 'truncate'
                    AND c:benchmark:excess_return::VARCHAR = 'difference')) THEN
    RAISE other_rule;
  END IF;
  RETURN 'config ok';
END;
$$;

-- The fund-side source is one of the two this file implements. A typo stops here, before anything is
-- read, instead of silently falling back to Gold.
EXECUTE IMMEDIATE $$
DECLARE
  src VARCHAR;
  other_fund_source EXCEPTION (-20113, 'BT_FUND_SOURCE must be gold (not set = gold) or fact_fund_holding (fallback (c), P9-6). SET BT_FUND_SOURCE = ''fact_fund_holding''; before this file, or UNSET BT_FUND_SOURCE; for Gold.');
BEGIN
  IF (NOT EXISTS (SELECT 1 FROM BT_P WHERE fund_source IN ('gold', 'fact_fund_holding'))) THEN
    RAISE other_fund_source;
  END IF;
  src := (SELECT fund_source FROM BT_P);
  RETURN 'fund side from ' || src;
END;
$$;

-- Gold must say how it counted holders. holders_rule (CLO-54 / PR #52, carried by CLO-56) is the
-- universe.multi_class.holders value Gold implements. Without it a v3 Gold (one primary CUSIP per
-- company) would be read as v4 with no error. require_positive_shares (CLO-119 / PR #88) is the
-- fund_buying.require_positive_shares value Gold counted with: without it a Gold that still counts
-- 0-share rows would be read as v5. Here: the table and both columns exist (a missing table also
-- gives -20104). Section 2: every row the backtest reads has the config's values. Gold mode only: with
-- fact_fund_holding Gold is not read.
EXECUTE IMMEDIATE $$
DECLARE
  src VARCHAR;
  no_holders_rule EXCEPTION (-20104, 'STAGING.GOLD_13F_FUND_BUYING does not exist or has no holders_rule column, so nothing shows that its holders follow universe.multi_class.holders. Expected holders_rule = combine_distinct_funds (OPS.SIGNAL_CONFIG, D10 v4); seen: no such table or column. Gold must write it (CLO-54, PR #52) and 10_gold_publish.sql must carry it (CLO-56).');
  no_positive_shares EXCEPTION (-20106, 'STAGING.GOLD_13F_FUND_BUYING has no require_positive_shares column, so nothing shows that its holders leave out 0-share 13F rows. Expected require_positive_shares = true (OPS.SIGNAL_CONFIG fund_buying.require_positive_shares, v5); seen: no such column. Gold must write it (CLO-119, PR #88) and 10_gold_publish.sql must add it (ALTER TABLE ... ADD COLUMN IF NOT EXISTS REQUIRE_POSITIVE_SHARES) before publishing again (CLO-56).');
BEGIN
  src := (SELECT fund_source FROM BT_P);
  IF (src <> 'gold') THEN
    RETURN 'fund side from fact_fund_holding: Gold not read';
  END IF;
  IF (NOT EXISTS (SELECT 1 FROM INSIDERS.INFORMATION_SCHEMA.COLUMNS
                  WHERE table_schema = 'STAGING' AND table_name = 'GOLD_13F_FUND_BUYING'
                    AND column_name = 'HOLDERS_RULE')) THEN
    RAISE no_holders_rule;
  END IF;
  IF (NOT EXISTS (SELECT 1 FROM INSIDERS.INFORMATION_SCHEMA.COLUMNS
                  WHERE table_schema = 'STAGING' AND table_name = 'GOLD_13F_FUND_BUYING'
                    AND column_name = 'REQUIRE_POSITIVE_SHARES')) THEN
    RAISE no_positive_shares;
  END IF;
  RETURN 'Gold has holders_rule and require_positive_shares';
END;
$$;


-- =====================================================================
-- 1. Quarters: event date = quarter end + disclosure_lag_days, next trading day if needed (spec 4);
--    entry = first trading day after it (D3); last_exit_date = entry + the longest window.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE BT_QUARTER AS
WITH q AS (
  SELECT d.quarter, MIN(d.date) AS q_start, MAX(d.date) AS q_end
  FROM DIM_DATE d CROSS JOIN BT_P p
  WHERE d.quarter BETWEEN p.first_quarter AND p.last_quarter   -- 'YYYYQn' sorts as text
  GROUP BY d.quarter
), ev AS (
  SELECT q.quarter, MIN(d.date) AS event_date
  FROM q CROSS JOIN BT_P p
  JOIN DIM_DATE d ON d.is_trading_day AND d.date >= DATEADD(day, p.disclosure_lag_days, q.q_end)
  GROUP BY q.quarter
), en AS (
  SELECT ev.quarter, MIN(d.date) AS entry_date
  FROM ev JOIN DIM_DATE d ON d.is_trading_day AND d.date > ev.event_date
  GROUP BY ev.quarter
), mx AS (
  SELECT MAX(w.value::INT) AS max_window FROM BT_P p, LATERAL FLATTEN(input => p.windows_trading_days) w
)
SELECT q.quarter, q.q_start, q.q_end,
       YEAR(DATEADD(quarter, -1, q.q_start)) || 'Q' || QUARTER(DATEADD(quarter, -1, q.q_start)) AS prev_quarter,
       -- same look-back as 06_signal_quarter.sql: from the start of the (N-1)-th quarter before
       DATEADD(quarter, -(p.form345_lookback_quarters - 1), q.q_start) AS form345_from,
       ev.event_date, en.entry_date, de.trading_day_seq AS entry_seq,
       dx.date AS last_exit_date
FROM q
JOIN ev ON ev.quarter = q.quarter
JOIN en ON en.quarter = q.quarter
JOIN DIM_DATE de ON de.date = en.entry_date
CROSS JOIN mx CROSS JOIN BT_P p
LEFT JOIN DIM_DATE dx ON dx.trading_day_seq = de.trading_day_seq + mx.max_window;

SELECT quarter, prev_quarter, q_end, event_date, entry_date, last_exit_date, form345_from FROM BT_QUARTER ORDER BY quarter;


-- =====================================================================
-- 1b. The other inputs cover every quarter (PR #56 review, Tianrun 11/24 item 2). Without these an
--     incomplete load still runs to the end: a quarter missing from id_map / DIM_SECURITY has no
--     price ticker, prices that start late leave no entry price, and every company of those quarters
--     drops out as no_price_security / no_entry_price with no error. Listed first, then enforced.
--     DIM_SECURITY rows are versions (05 section 3): a version starts on the first day of its first
--     id_map quarter and can cover later quarters, so a quarter counts the versions valid on its first
--     day, not id_map_quarter = quarter.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE BT_INPUT_COVER AS
WITH qs AS (
  SELECT quarter, DATE_FROM_PARTS(LEFT(quarter, 4)::INT, (RIGHT(quarter, 1)::INT - 1) * 3 + 1, 1) AS q_start
  FROM (SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER)
), idm AS (
  SELECT quarter, COUNT(*) AS n FROM INSIDERS.STAGING.ID_MAP GROUP BY quarter
)
SELECT qs.quarter, qs.q_start,
       COALESCE(MAX(idm.n), 0)  AS id_map_rows,
       COUNT(s.security_sk)     AS dim_security_versions_valid
FROM qs
LEFT JOIN idm ON idm.quarter = qs.quarter
LEFT JOIN DIM_SECURITY s ON s.valid_from <= qs.q_start AND s.valid_to > qs.q_start
GROUP BY qs.quarter, qs.q_start;

SELECT * FROM BT_INPUT_COVER ORDER BY quarter;

SELECT (SELECT MIN(entry_date) FROM BT_QUARTER) AS first_entry_date,
       (SELECT MIN(date) FROM FACT_DAILY_PRICE)  AS first_price_date,
       (SELECT MAX(date) FROM FACT_DAILY_PRICE)  AS last_price_date;

EXECUTE IMMEDIATE $$
DECLARE
  missing_id_map EXCEPTION (-20109, 'A backtest quarter, or the quarter before it, has no rows in STAGING.ID_MAP or no DIM_SECURITY version valid on its first day (see BT_INPUT_COVER above: id_map_rows, dim_security_versions_valid). Load id_map v2 for every quarter (CLO-50), then run 02_staging.sql and 05_mart.sql.');
  late_prices    EXCEPTION (-20110, 'MART.FACT_DAILY_PRICE starts after the first entry day, or is empty (see first_price_date / first_entry_date above). Take a price snapshot from the first entry day or earlier (04_price_snapshot.sql with PRICE_FROM=2018-05-01), then run 05_mart.sql.');
BEGIN
  IF (EXISTS (SELECT 1 FROM BT_INPUT_COVER WHERE id_map_rows = 0 OR dim_security_versions_valid = 0)) THEN
    RAISE missing_id_map;
  END IF;
  IF (NOT EXISTS (SELECT 1 FROM FACT_DAILY_PRICE
                  WHERE date <= (SELECT MIN(entry_date) FROM BT_QUARTER))) THEN
    RAISE late_prices;
  END IF;
  RETURN 'id_map, DIM_SECURITY and prices cover every quarter';
END;
$$;


-- =====================================================================
-- 2. Fund side, for every backtest quarter and the quarter before it: the Gold tables, or (fallback
--    (c), BT_FUND_SOURCE = 'fact_fund_holding') the same two tables counted from FACT_FUND_HOLDING.
--    Either way: BT_FUND_CO   one row per (quarter, issuer CIK): holders (D10 v4 rule A), holders_prev,
--                             holders_rule, require_positive_shares, run_id;
--                BT_FUND_SEC  one row per (quarter, CUSIP) with an issuer CIK: holders, value_usd,
--                             category_ok, check_digit_ok, run_id (picks the price security, section 4).
--    One block, so the source not chosen is never read: Gold's tables need not exist in fallback mode.
-- =====================================================================
-- Eligible security (spec 2, from the config, not Gold's in_universe_lakehouse): a category in
-- universe.security_categories, or 'unknown' mapped to a CIK whose 13F class title does not look like a
-- preferred, debt, warrant, unit or fund (Gold's title_looks_non_common, token rule); a good check digit
-- when universe.require_cusip_check_digit (D9).
-- fact_fund_holding mode:
--   BT_FFH_MAP  each quarter's securities: the DIM_SECURITY version valid on the quarter's period end
--               (data_model.md, fact_fund_holding: join by CUSIP to the version valid that quarter), so
--               last quarter's holdings are mapped with last quarter's id_map (spec 2). Class title rule:
--               the regex of spark/jobs/gold_13f.py non_common_title_regex() (token rule, so UNITED
--               STATES STL stays common; a test pins the two equal), on the id_map's 13F title. Check
--               digit: DIM_SECURITY.check_digit_ok, which 05 leaves NULL so far, else the id_map's
--               own check_digit_ok (CLO-49) for the same CUSIP and id_map quarter.
--   Holders: shares > 0 only (fund_buying.require_positive_shares, v5: -20102 lets only true through,
--   so the condition is written as is, and require_positive_shares is written TRUE for -20107),
--   COUNT(DISTINCT fund_cik): per CUSIP for BT_FUND_SEC, per company over the eligible CUSIPs for
--   BT_FUND_CO. holders_prev is left NULL: BT_CO takes last quarter's own row (spec 3.2, by CIK).
--   run_id is the constant 'fact_fund_holding' in both tables (-20108 then sees one run).
EXECUTE IMMEDIATE $$
DECLARE
  src VARCHAR;
BEGIN
  src := (SELECT fund_source FROM BT_P);
  IF (src = 'gold') THEN
    CREATE OR REPLACE TEMPORARY TABLE BT_FUND_CO AS
    SELECT g.quarter, g.cik AS issuer_cik, g.holders::INT AS holders, g.holders_prev::INT AS holders_prev,
           g.prev_quarter, g.holder_growth::FLOAT AS gold_holder_growth, g.holders_rule::VARCHAR AS holders_rule,
           g.require_positive_shares AS require_positive_shares, g._run_id::VARCHAR AS run_id
    FROM INSIDERS.STAGING.GOLD_13F_FUND_BUYING g
    WHERE g.cik IS NOT NULL
      AND g.quarter IN (SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER);

    CREATE OR REPLACE TEMPORARY TABLE BT_FUND_SEC AS
    SELECT h.quarter, h.cusip, h.cik AS issuer_cik, h.ticker, h.category, h.holders::INT AS holders, h.value_usd,
           COALESCE(ARRAY_CONTAINS(h.category::VARIANT, p.security_categories), FALSE)
             OR (p.include_unknown_if_mapped AND h.category = 'unknown' AND NOT COALESCE(h.title_looks_non_common, FALSE))
             AS category_ok,
           NOT (p.require_cusip_check_digit AND COALESCE(h.cusip_check_digit_ok, TRUE) = FALSE) AS check_digit_ok,
           h._run_id::VARCHAR AS run_id
    FROM INSIDERS.STAGING.GOLD_13F_HOLDERS_BY_CUSIP h CROSS JOIN BT_P p
    WHERE h.cik IS NOT NULL
      AND h.quarter IN (SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER);
    RETURN 'fund side from Gold';
  END IF;

  CREATE OR REPLACE TEMPORARY TABLE BT_FFH_MAP AS
  WITH qs AS (
    SELECT d.quarter, MAX(d.date) AS period_end
    FROM DIM_DATE d
    WHERE d.quarter IN (SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER)
    GROUP BY d.quarter
  )
  SELECT qs.quarter, s.cusip, s.issuer_cik, s.ticker, s.category, s.id_map_quarter,
         COALESCE(ARRAY_CONTAINS(s.category::VARIANT, p.security_categories), FALSE)
           OR (p.include_unknown_if_mapped AND s.category = 'unknown'
               AND NOT COALESCE(REGEXP_INSTR(UPPER(s.title_13f), '(^|[^A-Z0-9])((PFD|PREF|NOTE|BOND|DEBT|WARRANT|RIGHT|ETF)[A-Z0-9]*|(WT|UNIT|FUND)S?)($|[^A-Z0-9])') > 0, FALSE))
           AS category_ok,
         NOT (p.require_cusip_check_digit AND COALESCE(s.check_digit_ok, m.check_digit_ok, TRUE) = FALSE) AS check_digit_ok
  FROM qs
  JOIN DIM_SECURITY s ON qs.period_end >= s.valid_from AND qs.period_end < s.valid_to
  LEFT JOIN INSIDERS.STAGING.ID_MAP m ON m.quarter = s.id_map_quarter AND m.cusip = s.cusip
  CROSS JOIN BT_P p
  WHERE s.issuer_cik IS NOT NULL;

  CREATE OR REPLACE TEMPORARY TABLE BT_FUND_SEC AS
  SELECT m.quarter, m.cusip, m.issuer_cik, m.ticker, m.category,
         COUNT(DISTINCT h.fund_cik)::INT AS holders, SUM(h.value_usd) AS value_usd,
         m.category_ok, m.check_digit_ok, 'fact_fund_holding'::VARCHAR AS run_id
  FROM INSIDERS.MART.FACT_FUND_HOLDING h
  JOIN BT_FFH_MAP m ON m.quarter = h.quarter AND m.cusip = h.cusip
  WHERE h.shares > 0
  GROUP BY m.quarter, m.cusip, m.issuer_cik, m.ticker, m.category, m.category_ok, m.check_digit_ok;

  -- holders_rule / require_positive_shares: what this statement implements (rule A, shares > 0); -20102
  -- already requires the config to say so.
  CREATE OR REPLACE TEMPORARY TABLE BT_FUND_CO AS
  SELECT m.quarter, m.issuer_cik, COUNT(DISTINCT h.fund_cik)::INT AS holders,
         NULL::INT AS holders_prev, NULL::VARCHAR AS prev_quarter, NULL::FLOAT AS gold_holder_growth,
         'combine_distinct_funds'::VARCHAR AS holders_rule, TRUE AS require_positive_shares,
         'fact_fund_holding'::VARCHAR AS run_id
  FROM INSIDERS.MART.FACT_FUND_HOLDING h
  JOIN BT_FFH_MAP m ON m.quarter = h.quarter AND m.cusip = h.cusip
  WHERE m.category_ok AND m.check_digit_ok AND h.shares > 0
  GROUP BY m.quarter, m.issuer_cik;
  RETURN 'fund side from MART.FACT_FUND_HOLDING';
END;
$$;

-- Every backtest quarter must be in both Gold tables; the quarter before it must be in
-- GOLD_13F_HOLDERS_BY_CUSIP (the price candidates and the prior-quarter eligibility are read there).
-- GOLD_13F_FUND_BUYING is not required for the quarter before the first backtest quarter: Gold writes a
-- quarter only when it also has the quarter before it (spark/03_gold_13f.py NO_PREVIOUS,
-- docs/gold_13f_fund_buying.md section 5), so with id_map from 2017Q4 its first quarter is 2018Q1, and
-- 2018Q1's holders_prev already holds 2017Q4's count. Listed first, then enforced.
-- fact_fund_holding mode also needs the quarter's own id_map in STAGING.ID_MAP: without it DIM_SECURITY
-- still maps the quarter with the version of the quarter before (05 keeps a version one quarter past its
-- last id_map), which is not point-in-time; Gold would skip the quarter.
SELECT q.quarter, p.fund_source,
       q.quarter IN (SELECT quarter FROM BT_QUARTER)                    AS is_backtest_quarter,
       (SELECT COUNT(*) FROM BT_FUND_CO g WHERE g.quarter = q.quarter)  AS fund_company_rows,
       (SELECT COUNT(*) FROM BT_FUND_SEC s WHERE s.quarter = q.quarter) AS fund_cusip_rows,
       IFF(p.fund_source = 'gold', NULL,
           (SELECT COUNT(*) FROM INSIDERS.STAGING.ID_MAP m WHERE m.quarter = q.quarter)) AS id_map_rows
FROM (SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER) q
CROSS JOIN BT_P p
ORDER BY q.quarter;

EXECUTE IMMEDIATE $$
DECLARE
  src VARCHAR;
  missing_gold EXCEPTION (-20103, 'A backtest quarter has no rows in the fund-side company table or the fund-side CUSIP table, or the quarter before one has no rows in the fund-side CUSIP table (see the query above). Gold mode: STAGING.GOLD_13F_FUND_BUYING / STAGING.GOLD_13F_HOLDERS_BY_CUSIP; publish Gold first (CLO-56). fact_fund_holding mode: MART.FACT_FUND_HOLDING joined to DIM_SECURITY; run 05_mart.sql with HOLDING_QUARTERS covering the quarter.');
  missing_id_map EXCEPTION (-20114, 'fact_fund_holding mode: a backtest quarter, or the quarter before it, has no rows in STAGING.ID_MAP (id_map_rows = 0 above), so its holdings would be mapped with an older id_map. Load that id_map quarter (01, 02, 05; CLO-49 / CLO-120).');
BEGIN
  IF (EXISTS (SELECT 1 FROM BT_QUARTER q
              WHERE NOT EXISTS (SELECT 1 FROM BT_FUND_CO g WHERE g.quarter = q.quarter))
      OR EXISTS (SELECT 1 FROM (SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER) q
                 WHERE NOT EXISTS (SELECT 1 FROM BT_FUND_SEC s WHERE s.quarter = q.quarter))) THEN
    RAISE missing_gold;
  END IF;
  src := (SELECT fund_source FROM BT_P);
  IF (src = 'fact_fund_holding'
      AND EXISTS (SELECT 1 FROM (SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER) q
                  WHERE NOT EXISTS (SELECT 1 FROM INSIDERS.STAGING.ID_MAP m WHERE m.quarter = q.quarter))) THEN
    RAISE missing_id_map;
  END IF;
  RETURN 'fund side covers every quarter';
END;
$$;

-- Gold's holders must be counted by universe.multi_class.holders (D10 v4: all eligible common classes,
-- distinct fund CIKs) and with fund_buying.require_positive_shares (v5: a fund whose shares of the
-- CUSIP sum to 0 or less is not a holder) in every row read above. Listed first (the values seen), then
-- enforced; NULL fails both (a row published before the column existed).
SELECT g.holders_rule AS gold_holders_rule, p.multi_class_holders AS config_holders_rule,
       g.require_positive_shares AS gold_require_positive_shares,
       p.require_positive_shares AS config_require_positive_shares,
       COUNT(*) AS gold_company_rows, MIN(g.quarter) AS min_quarter, MAX(g.quarter) AS max_quarter
FROM BT_FUND_CO g CROSS JOIN BT_P p
GROUP BY g.holders_rule, p.multi_class_holders, g.require_positive_shares, p.require_positive_shares
ORDER BY g.holders_rule, g.require_positive_shares;

EXECUTE IMMEDIATE $$
DECLARE
  other_holders_rule EXCEPTION (-20105, 'STAGING.GOLD_13F_FUND_BUYING.holders_rule is not universe.multi_class.holders in every row of a backtest quarter or the quarter before it. Expected combine_distinct_funds (OPS.SIGNAL_CONFIG, D10 v4); seen: gold_holders_rule in the query above (NULL also fails). Gold counted holders another way, e.g. v3 one primary CUSIP per company. Rebuild Gold with the v4 rule (CLO-54, PR #52) and publish again (CLO-56).');
  other_positive_shares EXCEPTION (-20107, 'STAGING.GOLD_13F_FUND_BUYING.require_positive_shares is not fund_buying.require_positive_shares in every row of a backtest quarter or the quarter before it. Expected true (OPS.SIGNAL_CONFIG, v5); seen: gold_require_positive_shares in the query above (NULL also fails: published before the column). Gold counted 0-share 13F rows as holders. Rebuild Gold with the v5 rule (CLO-119, PR #88) and publish again (CLO-56).');
BEGIN
  IF (EXISTS (SELECT 1 FROM BT_FUND_CO g CROSS JOIN BT_P p
              WHERE g.holders_rule IS NULL OR g.holders_rule <> p.multi_class_holders)) THEN
    RAISE other_holders_rule;
  END IF;
  IF (EXISTS (SELECT 1 FROM BT_FUND_CO g CROSS JOIN BT_P p
              WHERE g.require_positive_shares IS NULL OR p.require_positive_shares IS NULL
                 OR g.require_positive_shares <> p.require_positive_shares)) THEN
    RAISE other_positive_shares;
  END IF;
  RETURN 'Gold holders_rule and require_positive_shares match the config';
END;
$$;

-- GOLD_13F_HOLDERS_BY_CUSIP has no rule columns, but it picks the price security and its holders order
-- the candidates (rule B). It is vouched for by GOLD_13F_FUND_BUYING only if both come from the same
-- Gold run: one notebook run writes both tables with one _RUN_ID (spark/04_publish_gold.py), and
-- 10_gold_publish.sql rebuilds each STAGING table from its own MAX(_RUN_ID), so a run that published
-- one table and failed on the other would leave them apart. Every row read from both must carry the
-- same, non-NULL _RUN_ID (Tianrun's 12/2 suggestion 1). Listed first, then enforced.
SELECT 'STAGING.GOLD_13F_FUND_BUYING' AS gold_table, COUNT(DISTINCT run_id) AS n_run_ids,
       MIN(run_id) AS min_run_id, MAX(run_id) AS max_run_id, COUNT_IF(run_id IS NULL) AS rows_without_run_id
FROM BT_FUND_CO
UNION ALL
SELECT 'STAGING.GOLD_13F_HOLDERS_BY_CUSIP', COUNT(DISTINCT run_id), MIN(run_id), MAX(run_id), COUNT_IF(run_id IS NULL)
FROM BT_FUND_SEC;

EXECUTE IMMEDIATE $$
DECLARE
  other_gold_run EXCEPTION (-20108, 'STAGING.GOLD_13F_FUND_BUYING and STAGING.GOLD_13F_HOLDERS_BY_CUSIP do not come from one Gold run: the rows read carry more than one _RUN_ID, or a NULL one (see the query above). The rule columns of GOLD_13F_FUND_BUYING (-20105 / -20107) then say nothing about GOLD_13F_HOLDERS_BY_CUSIP. Publish both tables of one run with 10_gold_publish.sql (CLO-56).');
BEGIN
  IF (EXISTS (SELECT 1
              FROM (SELECT COUNT_IF(run_id IS NULL) AS rows_without_run_id, COUNT(DISTINCT run_id) AS n_run_ids
                    FROM (SELECT run_id FROM BT_FUND_CO UNION ALL SELECT run_id FROM BT_FUND_SEC))
              WHERE rows_without_run_id > 0 OR n_run_ids <> 1)) THEN
    RAISE other_gold_run;
  END IF;
  RETURN 'Both Gold tables come from one run';
END;
$$;

-- Candidate companies: every issuer CIK Gold has for the quarter, or had last quarter. A company held last
-- quarter and by nobody now has no Gold row this quarter; it stays in with 0 holders, otherwise the
-- stocks funds sold out of would drop out of "funds not buying" (spec 2, D2).
-- holders_prev: Gold's own holders_prev, else last quarter's Gold holders (the same number by
-- construction; section 6 counts where they differ). A company with no Gold row this quarter in the
-- first backtest quarter has neither: GOLD_13F_FUND_BUYING does not have the quarter before the first
-- (section 2, -20103). Then the most held of its eligible CUSIPs last quarter in
-- GOLD_13F_HOLDERS_BY_CUSIP is used: the same number when it has one CUSIP, a lower bound (D10 v4
-- counts distinct funds over all of them) when it has more. Only the min_holders test reads it: with 0
-- holders now its growth is -100% whatever the number. Section 7b counts these rows.
CREATE OR REPLACE TEMPORARY TABLE BT_CO AS
WITH keys AS (
  SELECT q.quarter, g.issuer_cik FROM BT_QUARTER q JOIN BT_FUND_CO g ON g.quarter = q.quarter
  UNION
  SELECT q.quarter, s.issuer_cik FROM BT_QUARTER q JOIN BT_FUND_SEC s ON s.quarter IN (q.quarter, q.prev_quarter)
), flags AS (
  SELECT q.quarter, s.issuer_cik,
         BOOLOR_AGG(s.category_ok)                                           AS any_category_ok,
         BOOLOR_AGG(s.category = 'adr')                                      AS any_adr,
         BOOLOR_AGG(s.quarter = q.prev_quarter AND s.category_ok)            AS prev_category_ok,
         BOOLOR_AGG(s.quarter = q.prev_quarter AND s.category_ok AND s.check_digit_ok) AS prev_eligible,
         MAX(IFF(s.quarter = q.prev_quarter AND s.category_ok AND s.check_digit_ok, s.holders, NULL))
                                                                             AS prev_max_cusip_holders
  FROM BT_QUARTER q JOIN BT_FUND_SEC s ON s.quarter IN (q.quarter, q.prev_quarter)
  GROUP BY q.quarter, s.issuer_cik
), gold_quarters AS (
  SELECT DISTINCT quarter FROM BT_FUND_CO
)
SELECT k.quarter, k.issuer_cik,
       COALESCE(gc.holders, 0)                       AS n_holders,
       COALESCE(gc.holders_prev, gp.holders,
                IFF(gq.quarter IS NULL, f.prev_max_cusip_holders, NULL), 0) AS n_holders_prev,
       gc.issuer_cik IS NOT NULL                     AS in_gold_quarter,
       gc.holders_prev IS NULL AND gp.holders IS NULL AND gq.quarter IS NULL
         AND f.prev_max_cusip_holders IS NOT NULL    AS prev_holders_from_cusip_table,
       gc.holders_prev                               AS gold_holders_prev,
       gp.holders                                    AS gold_prev_quarter_holders,
       gc.gold_holder_growth,
       COALESCE(f.any_category_ok, FALSE)            AS any_category_ok,
       COALESCE(f.any_adr, FALSE)                    AS any_adr,
       COALESCE(f.prev_category_ok, FALSE)           AS prev_category_ok,
       COALESCE(f.prev_eligible, FALSE)              AS prev_eligible
FROM keys k
JOIN BT_QUARTER q ON q.quarter = k.quarter
LEFT JOIN BT_FUND_CO gc ON gc.quarter = k.quarter AND gc.issuer_cik = k.issuer_cik
LEFT JOIN BT_FUND_CO gp ON gp.quarter = q.prev_quarter AND gp.issuer_cik = k.issuer_cik
LEFT JOIN gold_quarters gq ON gq.quarter = q.prev_quarter
LEFT JOIN flags f ON f.quarter = k.quarter AND f.issuer_cik = k.issuer_cik;


-- =====================================================================
-- 3. Form 3/4/5 look-back (spec 2) and insider selling (spec 3.1), every quarter at once.
--    Same rules and same tables as 06_signal_quarter.sql sections 2-3.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE BT_FORM345 AS
SELECT DISTINCT q.quarter, f.issuer_cik
FROM INSIDERS.STAGING.FILING f
JOIN BT_QUARTER q ON f.filing_date BETWEEN q.form345_from AND q.event_date
WHERE f.document_type IN ('3', '3/A', '4', '4/A', '5', '5/A');

CREATE OR REPLACE TEMPORARY TABLE BT_INSIDER_FILING AS
WITH lines AS (
  SELECT DISTINCT t.issuer_cik, t.quarter, t.accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM FACT_INSIDER_TXN t
  JOIN BT_QUARTER q ON q.quarter = t.quarter
  CROSS JOIN BT_P p
  WHERE ARRAY_CONTAINS(t.document_type::VARIANT, p.form_types)
    AND t.table_kind = 'N'
    AND ARRAY_CONTAINS(t.transaction_code::VARIANT, p.transaction_codes)
    AND NOT (p.exclude_10b5_1 AND t.is_10b5_1)
)
SELECT l.issuer_cik, l.quarter, l.accession, l.root_filing_date, l.filing_date, l.superseded_filing_date,
       MIN(b.owner_cik) AS person_cik,
       l.filing_date <= q.event_date AND l.root_filing_date <= q.event_date
         AND (l.superseded_filing_date IS NULL OR l.superseded_filing_date > q.event_date) AS counts_as_of_event,
       l.root_filing_date > q.event_date AS is_late
FROM lines l
JOIN BT_QUARTER q ON q.quarter = l.quarter
CROSS JOIN BT_P p
JOIN BRIDGE_FILING_OWNER b ON b.accession = l.accession
WHERE (ARRAY_CONTAINS('officer'::VARIANT, p.roles) AND b.is_officer)
   OR (ARRAY_CONTAINS('director'::VARIANT, p.roles) AND b.is_director)
GROUP BY l.issuer_cik, l.quarter, l.accession, l.root_filing_date, l.filing_date, l.superseded_filing_date, q.event_date;

CREATE OR REPLACE TEMPORARY TABLE BT_INSIDER AS
WITH people AS (
  SELECT quarter, issuer_cik, person_cik, MIN(root_filing_date) AS first_filing_date
  FROM BT_INSIDER_FILING WHERE counts_as_of_event
  GROUP BY quarter, issuer_cik, person_cik
), ordered AS (
  SELECT people.*,
         ROW_NUMBER() OVER (PARTITION BY quarter, issuer_cik ORDER BY first_filing_date, person_cik) AS nth
  FROM people
)
SELECT o.quarter, o.issuer_cik, COUNT(*) AS n_insider_sellers,
       MAX(IFF(o.nth = p.min_distinct_people, o.first_filing_date, NULL)) AS insider_signal_date
FROM ordered o CROSS JOIN BT_P p
GROUP BY o.quarter, o.issuer_cik;


-- =====================================================================
-- 4. Price security (D10 v4 rule B) and the price series by CUSIP.
-- =====================================================================
-- Candidates: last quarter's eligible CUSIPs of the company with an id_map ticker, in rule B order.
CREATE OR REPLACE TEMPORARY TABLE BT_CANDIDATE AS
SELECT q.quarter, s.issuer_cik, s.cusip, s.category, s.holders AS holders_prev_cusip, s.value_usd AS value_usd_prev,
       ROW_NUMBER() OVER (PARTITION BY q.quarter, s.issuer_cik
                          ORDER BY s.holders DESC, s.value_usd DESC NULLS LAST, s.cusip) AS candidate_rank
FROM BT_QUARTER q
JOIN BT_FUND_SEC s ON s.quarter = q.prev_quarter
WHERE s.category_ok AND s.check_digit_ok AND s.ticker IS NOT NULL;

-- Every price-table ticker a candidate CUSIP had in DIM_SECURITY between the quarter start and the
-- last exit day.
CREATE OR REPLACE TEMPORARY TABLE BT_CAND_TICKER AS
SELECT DISTINCT c.quarter, c.cusip, s.price_ticker, s.valid_from, s.valid_to
FROM (SELECT DISTINCT quarter, cusip FROM BT_CANDIDATE) c
JOIN BT_QUARTER q ON q.quarter = c.quarter
JOIN DIM_SECURITY s ON s.cusip = c.cusip
WHERE s.price_ticker IS NOT NULL
  AND s.valid_from <= COALESCE(q.last_exit_date, '9999-12-31'::DATE)
  AND s.valid_to > q.q_start;

-- The entry close of a CUSIP: the ticker valid at the end of the signal quarter first, then the one
-- valid on the entry day, then the newest other version, then by ticker.
CREATE OR REPLACE TEMPORARY TABLE BT_CAND_ENTRY AS
SELECT t.quarter, t.cusip, t.price_ticker AS entry_ticker, px.close_adj_usd AS entry_price_usd
FROM BT_CAND_TICKER t
JOIN BT_QUARTER q ON q.quarter = t.quarter
JOIN FACT_DAILY_PRICE px ON px.ticker = t.price_ticker AND px.date = q.entry_date AND px.close_adj_usd > 0
QUALIFY ROW_NUMBER() OVER (PARTITION BY t.quarter, t.cusip
                           ORDER BY (q.q_end >= t.valid_from AND q.q_end < t.valid_to) DESC,
                                    (q.entry_date >= t.valid_from AND q.entry_date < t.valid_to) DESC,
                                    t.valid_from DESC, t.price_ticker) = 1;

-- Rule B items 2-4: the first candidate, in order, with an entry price.
CREATE OR REPLACE TEMPORARY TABLE BT_PRICE_PICK AS
WITH x AS (
  SELECT c.quarter, c.issuer_cik, c.cusip, c.category, c.candidate_rank, e.entry_ticker, e.entry_price_usd,
         COUNT(*) OVER (PARTITION BY c.quarter, c.issuer_cik) AS n_price_candidates,
         ROW_NUMBER() OVER (PARTITION BY c.quarter, c.issuer_cik
                            ORDER BY e.entry_price_usd IS NULL, c.candidate_rank) AS pick
  FROM BT_CANDIDATE c
  LEFT JOIN BT_CAND_ENTRY e ON e.quarter = c.quarter AND e.cusip = c.cusip
)
SELECT quarter, issuer_cik, n_price_candidates,
       IFF(entry_price_usd IS NOT NULL, cusip, NULL)          AS price_cusip,
       IFF(entry_price_usd IS NOT NULL, category, NULL)       AS price_category,
       IFF(entry_price_usd IS NOT NULL, candidate_rank, NULL) AS price_candidate_rank,
       entry_ticker, entry_price_usd
FROM x WHERE pick = 1;


-- =====================================================================
-- 5. MART.BACKTEST_EVENT: universe, the two signals, the cell.
--    exclude_reason = the first rule that fails, in the order of 06_signal_quarter.sql, plus
--    no_price_security (no eligible CUSIP with a ticker last quarter) before no_entry_price.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE BT_ROWS AS
SELECT c.issuer_cik, c.quarter, q.prev_quarter,
       CASE WHEN NOT c.any_category_ok THEN IFF(c.any_adr, 'adr', 'not_common')
            WHEN f.issuer_cik IS NULL THEN 'no_form345_4q'
            WHEN c.n_holders_prev < p.min_holders THEN 'prev_holders_lt_10'   -- name kept from 06; the number is min_holders
            WHEN NOT c.prev_eligible THEN IFF(c.prev_category_ok, 'bad_check_digit', 'not_common')
            WHEN COALESCE(pp.n_price_candidates, 0) = 0 THEN 'no_price_security'
            WHEN p.require_entry_price AND pp.price_cusip IS NULL THEN 'no_entry_price'
       END AS exclude_reason,
       COALESCE(i.n_insider_sellers, 0) AS n_insider_sellers, i.insider_signal_date,
       COALESCE(i.n_insider_sellers, 0) >= p.min_distinct_people AS is_insider_selling,
       c.n_holders, c.n_holders_prev,
       -- FLOAT division: dividing two integers in Snowflake rounds to 6 decimals.
       IFF(c.n_holders_prev > 0, c.n_holders::FLOAT / c.n_holders_prev - 1, NULL) AS holder_growth_pct,
       c.in_gold_quarter, c.gold_holders_prev, c.gold_prev_quarter_holders, c.gold_holder_growth,
       c.prev_holders_from_cusip_table,
       q.event_date, q.entry_date,
       pp.price_cusip, pp.price_category, pp.entry_ticker AS price_ticker, pp.price_candidate_rank,
       COALESCE(pp.n_price_candidates, 0) AS n_price_candidates, pp.entry_price_usd,
       p.fund_source, p.config_version
FROM BT_CO c
JOIN BT_QUARTER q ON q.quarter = c.quarter
CROSS JOIN BT_P p
LEFT JOIN BT_FORM345 f    ON f.quarter = c.quarter AND f.issuer_cik = c.issuer_cik
LEFT JOIN BT_INSIDER i    ON i.quarter = c.quarter AND i.issuer_cik = c.issuer_cik
LEFT JOIN BT_PRICE_PICK pp ON pp.quarter = c.quarter AND pp.issuer_cik = c.issuer_cik;

-- PERCENTILE_CONT(growth_percentile) per quarter over the universe, written out because
-- PERCENTILE_CONT needs a literal and ours comes from the config (same formula as 06): sort the n values,
-- take position 1 + p * (n - 1), interpolate linearly between its neighbours.
CREATE OR REPLACE TEMPORARY TABLE BT_CUTOFF AS
WITH u AS (
  SELECT quarter, holder_growth_pct AS g,
         ROW_NUMBER() OVER (PARTITION BY quarter ORDER BY holder_growth_pct) AS rn,
         COUNT(*) OVER (PARTITION BY quarter) AS n
  FROM BT_ROWS WHERE exclude_reason IS NULL AND holder_growth_pct IS NOT NULL
), pos AS (
  SELECT u.quarter, MAX(u.n) AS n, 1 + MAX(p.growth_percentile) * (MAX(u.n) - 1) AS rn_f
  FROM u CROSS JOIN BT_P p
  GROUP BY u.quarter
)
SELECT pos.quarter, pos.n AS n_universe,
       MAX(IFF(u.rn = FLOOR(pos.rn_f), u.g, NULL))
       + (pos.rn_f - FLOOR(pos.rn_f))
         * (MAX(IFF(u.rn = CEIL(pos.rn_f), u.g, NULL)) - MAX(IFF(u.rn = FLOOR(pos.rn_f), u.g, NULL))) AS growth_cutoff
FROM pos JOIN u ON u.quarter = pos.quarter
GROUP BY pos.quarter, pos.n, pos.rn_f;

CREATE OR REPLACE TABLE BACKTEST_EVENT (
  issuer_cik            VARCHAR(10)  NOT NULL,
  quarter               VARCHAR(6)   NOT NULL,   -- signal quarter
  prev_quarter          VARCHAR(6)   NOT NULL,
  in_universe           BOOLEAN      NOT NULL,
  exclude_reason        VARCHAR(32),             -- adr, not_common, no_form345_4q, prev_holders_lt_10, bad_check_digit, no_price_security, no_entry_price
  n_insider_sellers     NUMBER(10,0) NOT NULL,
  insider_signal_date   DATE,                    -- filing date that brought in the min_distinct_people-th seller (reference only)
  is_insider_selling    BOOLEAN      NOT NULL,
  n_holders             NUMBER(10,0) NOT NULL,   -- distinct 13F filers of any eligible common share of the company (D10 v4; from fund_source)
  n_holders_prev        NUMBER(10,0) NOT NULL,   -- the same, previous quarter
  holder_growth_pct     FLOAT,                   -- decimal: 0.15 = +15%
  holder_growth_pctile  FLOAT,                   -- PERCENT_RANK within the quarter's universe (reference only)
  growth_cutoff         FLOAT,                   -- the quarter's PERCENTILE_CONT(growth_percentile) over the universe
  is_fund_buying        BOOLEAN,                 -- holder_growth_pct strictly above growth_cutoff (universe only)
  cell                  VARCHAR(12),             -- sell_buy | sell_nobuy | nosell_buy | nosell_nobuy (universe only)
  event_date            DATE         NOT NULL,
  entry_date            DATE         NOT NULL,
  price_cusip           VARCHAR(9),              -- D10 rule B: the security whose prices are used
  price_category        VARCHAR(16),
  price_ticker          VARCHAR(20),             -- the price-table ticker that had the entry close
  price_candidate_rank  NUMBER(5,0),             -- 1 = most held last quarter; > 1 = earlier candidates had no entry price
  n_price_candidates    NUMBER(5,0)  NOT NULL,
  entry_price_usd       FLOAT,
  gold_holder_growth    FLOAT,                   -- Gold's holder_growth, kept to reconcile (section 7b); NULL with fact_fund_holding
  fund_source           VARCHAR(20)  NOT NULL,   -- gold | fact_fund_holding (BT_FUND_SOURCE, fallback (c), P9-6)
  config_version        NUMBER(10,0) NOT NULL,
  built_at_utc          TIMESTAMP_NTZ NOT NULL,
  PRIMARY KEY (issuer_cik, quarter)
) COMMENT = 'Full-history backtest events: company x signal quarter, universe, signals, 2x2 cell, price security (CLO-72; snowflake/11_backtest.sql)';

INSERT INTO BACKTEST_EVENT
SELECT r.issuer_cik, r.quarter, r.prev_quarter,
       r.exclude_reason IS NULL AS in_universe, r.exclude_reason,
       r.n_insider_sellers, r.insider_signal_date, r.is_insider_selling,
       r.n_holders, r.n_holders_prev, r.holder_growth_pct,
       IFF(r.exclude_reason IS NULL,
           PERCENT_RANK() OVER (PARTITION BY r.quarter, r.exclude_reason IS NULL ORDER BY r.holder_growth_pct), NULL),
       IFF(r.exclude_reason IS NULL, k.growth_cutoff, NULL),
       IFF(r.exclude_reason IS NULL, COALESCE(r.holder_growth_pct > k.growth_cutoff, FALSE), NULL),
       IFF(r.exclude_reason IS NULL,
           IFF(r.is_insider_selling, 'sell', 'nosell') || '_'
             || IFF(COALESCE(r.holder_growth_pct > k.growth_cutoff, FALSE), 'buy', 'nobuy'),
           NULL),
       r.event_date, r.entry_date,
       r.price_cusip, r.price_category, r.price_ticker, r.price_candidate_rank, r.n_price_candidates, r.entry_price_usd,
       r.gold_holder_growth, r.fund_source, r.config_version,
       CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ
FROM BT_ROWS r
LEFT JOIN BT_CUTOFF k ON k.quarter = r.quarter;


-- =====================================================================
-- 6. MART.EVENT_RETURN (spec 5): entry = the event's entry close; exit = close on
--    trading_day_seq(entry) + N; no close that day -> the latest within exit_price_lookback_days trading
--    days before it; still none -> truncated at the last close after entry, benchmark over the same days
--    (D5); no close at all after entry -> NULL return. The benchmark uses the same entry and exit days.
--    The stock return is chain-linked: day-to-day returns within one price-table ticker, multiplied
--    from the entry close. Where the series moves to another ticker of the same CUSIP (a rename:
--    FB -> META, MURF -> CDT) the two tickers' adjusted closes are not on one basis (each is
--    back-adjusted only for its own later splits, so a later 1-for-1000 reverse split makes the new
--    ticker's old closes 1000x the old ticker's), so that one step counts as 0, not as the ratio of
--    the two closes (first Snowflake trial run, 12/6: 2023-02-15 MURF 10.32 -> 2023-11-02 CDT
--    2,025,000,000 read as +196,220,929x). A close of 0 is a missing close, not a -100% return.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE BT_WINDOW AS
SELECT w.value::INT AS window_trading_days FROM BT_P p, LATERAL FLATTEN(input => p.windows_trading_days) w;

CREATE OR REPLACE TEMPORARY TABLE BT_SCHED AS
SELECT e.issuer_cik, e.quarter, e.cell, e.price_cusip, e.entry_date, e.entry_price_usd,
       w.window_trading_days, d.date AS exit_date, d.trading_day_seq AS exit_seq
FROM BACKTEST_EVENT e
JOIN BT_QUARTER q ON q.quarter = e.quarter
CROSS JOIN BT_WINDOW w
JOIN DIM_DATE d ON d.trading_day_seq = q.entry_seq + w.window_trading_days
WHERE e.in_universe AND e.entry_price_usd IS NOT NULL;

-- Closes after entry, up to the longest window, of the securities actually used: the entry ticker's
-- closes up to its last one before a gap, then one other ticker of the CUSIP per day (valid that day
-- first, then the newest version, then by ticker). A gap = more than exit_price_lookback_days trading
-- days without a close, the same span after which an exit has no price (D5): the security stopped
-- trading there, and closes after it under the same ticker are another security's (spec 5.4: GPOR's
-- old shares stop 2020-11-25, the ticker comes back 2021-05-17 for the post-bankruptcy shares, read as
-- +402x in the first trial run). The series ends at the first gap of what is left.
CREATE OR REPLACE TEMPORARY TABLE BT_SERIES AS
WITH used AS (
  SELECT e.quarter, e.cusip, e.entry_ticker, q.entry_date, q.entry_seq, q.last_exit_date
  FROM BT_CAND_ENTRY e
  JOIN (SELECT DISTINCT quarter, price_cusip FROM BACKTEST_EVENT WHERE in_universe) u
    ON u.quarter = e.quarter AND u.price_cusip = e.cusip
  JOIN BT_QUARTER q ON q.quarter = e.quarter
), first_raw AS (
  SELECT u.quarter, u.cusip, px.date, d.trading_day_seq, px.close_adj_usd, u.entry_ticker AS price_ticker,
         u.entry_seq
  FROM used u
  JOIN FACT_DAILY_PRICE px ON px.ticker = u.entry_ticker AND px.close_adj_usd > 0
                          AND px.date > u.entry_date AND px.date <= u.last_exit_date
  JOIN DIM_DATE d ON d.date = px.date
), first_ticker AS (
  SELECT quarter, cusip, date, trading_day_seq, close_adj_usd, price_ticker
  FROM (SELECT g.*,
               SUM(IFF(g.trading_day_seq - g.prev_seq > p.exit_price_lookback_days + 1, 1, 0))
                 OVER (PARTITION BY g.quarter, g.cusip ORDER BY g.date ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS gaps
        FROM (SELECT f.*,
                     COALESCE(LAG(f.trading_day_seq) OVER (PARTITION BY f.quarter, f.cusip ORDER BY f.date), f.entry_seq) AS prev_seq
              FROM first_raw f) g
        CROSS JOIN BT_P p)
  WHERE gaps = 0
), first_end AS (
  SELECT u.quarter, u.cusip, u.entry_ticker, u.entry_seq, u.last_exit_date,
         COALESCE(MAX(f.date), u.entry_date) AS last_first_date
  FROM used u
  LEFT JOIN first_ticker f ON f.quarter = u.quarter AND f.cusip = u.cusip
  GROUP BY u.quarter, u.cusip, u.entry_ticker, u.entry_seq, u.last_exit_date, u.entry_date
), later AS (
  SELECT t.quarter, t.cusip, px.date, d.trading_day_seq, px.close_adj_usd, t.price_ticker
  FROM first_end fe
  JOIN BT_CAND_TICKER t ON t.quarter = fe.quarter AND t.cusip = fe.cusip AND t.price_ticker <> fe.entry_ticker
  JOIN FACT_DAILY_PRICE px ON px.ticker = t.price_ticker AND px.close_adj_usd > 0
                          AND px.date > fe.last_first_date AND px.date <= fe.last_exit_date
  JOIN DIM_DATE d ON d.date = px.date
  QUALIFY ROW_NUMBER() OVER (PARTITION BY t.quarter, t.cusip, px.date
                             ORDER BY (px.date >= t.valid_from AND px.date < t.valid_to) DESC,
                                      t.valid_from DESC, t.price_ticker) = 1
), all_rows AS (
  SELECT * FROM first_ticker UNION ALL SELECT * FROM later
)
SELECT quarter, cusip, date, trading_day_seq, close_adj_usd, price_ticker
FROM (SELECT g.*,
             SUM(IFF(g.trading_day_seq - g.prev_seq > p.exit_price_lookback_days + 1, 1, 0))
               OVER (PARTITION BY g.quarter, g.cusip ORDER BY g.date ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS gaps
      FROM (SELECT a.*,
                   COALESCE(LAG(a.trading_day_seq) OVER (PARTITION BY a.quarter, a.cusip ORDER BY a.date), q.entry_seq) AS prev_seq
            FROM all_rows a JOIN BT_QUARTER q ON q.quarter = a.quarter) g
      CROSS JOIN BT_P p)
WHERE gaps = 0;

-- Cumulative gross return from the entry close to each later close of the series (1 = flat), and the
-- number of ticker changes so far. Within a ticker: close / previous close; at a change: 1.
CREATE OR REPLACE TEMPORARY TABLE BT_GROWTH AS
WITH s AS (
  SELECT quarter, cusip, date, close_adj_usd, price_ticker FROM BT_SERIES
  UNION ALL
  SELECT e.quarter, e.cusip, q.entry_date, e.entry_price_usd, e.entry_ticker
  FROM BT_CAND_ENTRY e
  JOIN BT_QUARTER q ON q.quarter = e.quarter
  JOIN (SELECT DISTINCT quarter, price_cusip FROM BACKTEST_EVENT WHERE in_universe) u
    ON u.quarter = e.quarter AND u.price_cusip = e.cusip
), r AS (
  SELECT s.*,
         LAG(close_adj_usd) OVER (PARTITION BY quarter, cusip ORDER BY date) AS prev_close,
         LAG(price_ticker)  OVER (PARTITION BY quarter, cusip ORDER BY date) AS prev_ticker
  FROM s
)
SELECT quarter, cusip, date, close_adj_usd, price_ticker,
       EXP(SUM(LN(IFF(price_ticker = prev_ticker, close_adj_usd / prev_close, 1)))
           OVER (PARTITION BY quarter, cusip ORDER BY date ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)) AS growth,
       SUM(IFF(price_ticker <> prev_ticker, 1, 0))
           OVER (PARTITION BY quarter, cusip ORDER BY date ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS ticker_changes
FROM r;

CREATE OR REPLACE TEMPORARY TABLE BT_BENCH AS
SELECT px.date, px.close_adj_usd
FROM FACT_DAILY_PRICE px JOIN BT_P p ON px.ticker = p.benchmark_ticker
WHERE px.close_adj_usd IS NOT NULL;

CREATE OR REPLACE TEMPORARY TABLE BT_EXIT AS
WITH x AS (
  SELECT s.issuer_cik, s.quarter, s.window_trading_days,
         MAX(IFF(z.trading_day_seq >= s.exit_seq - p.exit_price_lookback_days, z.date, NULL)) AS near_exit_date,
         MAX(z.date) AS last_price_date
  FROM BT_SCHED s
  CROSS JOIN BT_P p
  LEFT JOIN BT_SERIES z ON z.quarter = s.quarter AND z.cusip = s.price_cusip AND z.date <= s.exit_date
  GROUP BY s.issuer_cik, s.quarter, s.window_trading_days
)
SELECT s.*, x.near_exit_date, x.last_price_date,
       CASE WHEN (SELECT MAX(date) FROM BT_BENCH) < s.exit_date THEN 'window_not_available'   -- prices end before the exit day
            WHEN x.near_exit_date IS NOT NULL THEN 'ok'
            WHEN x.last_price_date IS NOT NULL THEN 'truncated'
            ELSE 'no_price_after_entry' END AS return_status
FROM BT_SCHED s
JOIN x ON x.issuer_cik = s.issuer_cik AND x.quarter = s.quarter AND x.window_trading_days = s.window_trading_days;

CREATE OR REPLACE TEMPORARY TABLE BT_EXIT_EFF AS
SELECT x.*,
       CASE x.return_status WHEN 'ok' THEN x.near_exit_date WHEN 'truncated' THEN x.last_price_date END AS eff_exit_date
FROM BT_EXIT x;

-- Benchmark close on the stock's exit day, or the latest one before it.
CREATE OR REPLACE TEMPORARY TABLE BT_BENCH_EXIT AS
SELECT e.issuer_cik, e.quarter, e.window_trading_days, b.date AS bench_exit_date, b.close_adj_usd AS bench_exit_usd
FROM BT_EXIT_EFF e
ASOF JOIN BT_BENCH b MATCH_CONDITION (e.eff_exit_date >= b.date);

CREATE OR REPLACE TABLE EVENT_RETURN (
  issuer_cik            VARCHAR(10)  NOT NULL,
  quarter               VARCHAR(6)   NOT NULL,
  window_trading_days   NUMBER(5,0)  NOT NULL,
  cell                  VARCHAR(12)  NOT NULL,
  price_cusip           VARCHAR(9)   NOT NULL,
  entry_date            DATE         NOT NULL,   -- day 0
  exit_date             DATE         NOT NULL,   -- scheduled: trading_day_seq(entry_date) + window
  eff_exit_date         DATE,                    -- the close actually used (lookback or truncation)
  return_status         VARCHAR(24)  NOT NULL,   -- ok | truncated | no_price_after_entry | window_not_available
  is_truncated          BOOLEAN      NOT NULL,   -- truncated or no_price_after_entry (delisting sensitivity, CLO-73)
  truncated_at_date     DATE,                    -- last close after entry; entry_date when there is none
  entry_price_usd       FLOAT        NOT NULL,
  exit_price_usd        FLOAT,
  exit_ticker           VARCHAR(20),
  bench_entry_usd       FLOAT,
  bench_exit_usd        FLOAT,
  bench_exit_date       DATE,
  stock_return          FLOAT,                   -- P_exit / P_entry - 1
  spy_return            FLOAT,                   -- benchmark.ticker over the same days
  excess_return         FLOAT,                   -- stock_return - spy_return; NULL unless ok or truncated
  config_version        NUMBER(10,0) NOT NULL,
  built_at_utc          TIMESTAMP_NTZ NOT NULL,
  PRIMARY KEY (issuer_cik, quarter, window_trading_days)
) COMMENT = 'Excess return over the benchmark per event and window (CLO-72; snowflake/11_backtest.sql)';

INSERT INTO EVENT_RETURN
SELECT e.issuer_cik, e.quarter, e.window_trading_days, e.cell, e.price_cusip,
       e.entry_date, e.exit_date, e.eff_exit_date, e.return_status,
       e.return_status IN ('truncated', 'no_price_after_entry') AS is_truncated,
       CASE e.return_status WHEN 'truncated' THEN e.last_price_date WHEN 'no_price_after_entry' THEN e.entry_date END,
       e.entry_price_usd, z.close_adj_usd, z.price_ticker,
       be.close_adj_usd, bx.bench_exit_usd, bx.bench_exit_date,
       gz.growth - 1                                                                AS stock_return,
       bx.bench_exit_usd / be.close_adj_usd - 1                                    AS spy_return,
       (gz.growth - 1) - (bx.bench_exit_usd / be.close_adj_usd - 1)               AS excess_return,
       p.config_version,
       CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ
FROM BT_EXIT_EFF e
CROSS JOIN BT_P p
LEFT JOIN BT_SERIES z ON z.quarter = e.quarter AND z.cusip = e.price_cusip AND z.date = e.eff_exit_date
LEFT JOIN BT_GROWTH gz ON gz.quarter = e.quarter AND gz.cusip = e.price_cusip AND gz.date = e.eff_exit_date
LEFT JOIN BT_BENCH be ON be.date = e.entry_date
LEFT JOIN BT_BENCH_EXIT bx
  ON bx.issuer_cik = e.issuer_cik AND bx.quarter = e.quarter AND bx.window_trading_days = e.window_trading_days;


-- =====================================================================
-- 7. Checks (numbers for the Linear comment). Return values are left to 12_backtest_report.sql,
--    which checks the sample size before it shows any (spec 8).
-- =====================================================================
-- 7a. Per quarter: candidates, universe, exclusions, cells, D10 fallbacks.
SELECT quarter,
       COUNT(*)                                          AS candidates,
       COUNT_IF(in_universe)                             AS in_universe,
       COUNT_IF(exclude_reason = 'adr')                  AS x_adr,
       COUNT_IF(exclude_reason = 'not_common')           AS x_not_common,
       COUNT_IF(exclude_reason = 'no_form345_4q')        AS x_no_form345_4q,
       COUNT_IF(exclude_reason = 'prev_holders_lt_10')   AS x_prev_holders,
       COUNT_IF(exclude_reason = 'bad_check_digit')      AS x_bad_check_digit,
       COUNT_IF(exclude_reason = 'no_price_security')    AS x_no_price_security,
       COUNT_IF(exclude_reason = 'no_entry_price')       AS x_no_entry_price,
       COUNT_IF(cell = 'sell_buy')                       AS a_sell_buy,
       COUNT_IF(cell = 'sell_nobuy')                     AS b_sell_nobuy,
       COUNT_IF(cell = 'nosell_buy')                     AS c_nosell_buy,
       COUNT_IF(cell = 'nosell_nobuy')                   AS d_nosell_nobuy,
       COUNT_IF(in_universe AND price_category = 'unknown') AS universe_via_unknown,
       COUNT_IF(in_universe AND price_candidate_rank > 1)   AS price_not_first_candidate,
       COUNT_IF(in_universe AND n_price_candidates > 1)     AS multi_class_companies,
       MAX(growth_cutoff)                                AS growth_cutoff
FROM BACKTEST_EVENT
GROUP BY quarter
ORDER BY quarter;

-- 7b. Reconciliation with Gold and the inputs (expect 0 unless noted).
SELECT 'Gold holders_prev <> last quarter''s Gold holders (company, quarter)' AS item, COUNT(*) AS n
FROM BT_ROWS WHERE gold_holders_prev IS NOT NULL AND gold_prev_quarter_holders IS NOT NULL
               AND gold_holders_prev <> gold_prev_quarter_holders
UNION ALL SELECT 'Gold holder_growth differs from holders / holders_prev - 1 by > 1e-9', COUNT(*)
FROM BT_ROWS WHERE gold_holder_growth IS NOT NULL AND ABS(gold_holder_growth - holder_growth_pct) > 1e-9
UNION ALL SELECT 'in universe with no fund-side row this quarter (0 holders now; expected, not 0)', COUNT(*)
FROM BT_ROWS WHERE exclude_reason IS NULL AND NOT in_gold_quarter
UNION ALL SELECT 'first quarter, no Gold row now: n_holders_prev from HOLDERS_BY_CUSIP (expected, not 0)', COUNT(*)
FROM BT_ROWS WHERE prev_holders_from_cusip_table
UNION ALL SELECT 'first quarter, n_holders_prev from HOLDERS_BY_CUSIP, in universe', COUNT(*)
FROM BT_ROWS WHERE prev_holders_from_cusip_table AND exclude_reason IS NULL
UNION ALL SELECT 'price candidates (quarter, CUSIP) with no ticker in DIM_SECURITY', COUNT(*)
FROM (SELECT DISTINCT quarter, cusip FROM BT_CANDIDATE) c
WHERE NOT EXISTS (SELECT 1 FROM BT_CAND_TICKER t WHERE t.quarter = c.quarter AND t.cusip = c.cusip)
UNION ALL SELECT 'qualifying Form 4 filings filed after the event date (not counted, D4)', COUNT(*)
FROM BT_INSIDER_FILING WHERE is_late
UNION ALL SELECT 'backtest quarters', COUNT(*) FROM BT_QUARTER
UNION ALL SELECT 'quarters whose last window ends after DIM_DATE', COUNT_IF(last_exit_date IS NULL) FROM BT_QUARTER
ORDER BY item;

-- 7c. Return status per window. window_not_available and no_price_after_entry should be rare;
--     exit_date must be the same for every row of a quarter and window.
SELECT window_trading_days, return_status, COUNT(*) AS n, COUNT(excess_return) AS n_with_return,
       MIN(eff_exit_date) AS first_eff_exit, MAX(eff_exit_date) AS last_eff_exit
FROM EVENT_RETURN
GROUP BY window_trading_days, return_status
ORDER BY window_trading_days, return_status;

-- 7d. Returns whose series changed ticker between entry and exit (chain-linked, section 6).
SELECT r.window_trading_days, COUNT(*) AS n_with_return, COUNT_IF(g.ticker_changes > 0) AS n_ticker_changed,
       COUNT_IF(g.ticker_changes > 1) AS n_more_than_one_change, MAX(g.ticker_changes) AS max_ticker_changes
FROM EVENT_RETURN r
JOIN BT_GROWTH g ON g.quarter = r.quarter AND g.cusip = r.price_cusip AND g.date = r.eff_exit_date
GROUP BY r.window_trading_days
ORDER BY r.window_trading_days;
