-- snowflake/04_price_snapshot.sql
-- CLO-60 · P7-3 Snapshot of the Marketplace daily prices into RAW.PRICE_SNAPSHOT.
--
-- Adjusted prices are revised after the fact (spec 5.5, CLO-63), so results are reproducible
-- only against a stored copy. Each run stores the prices as they are today, tagged with
-- snapshot_date (UTC). MART.FACT_DAILY_PRICE (05_mart.sql) reads one snapshot.
--
-- Run after 02_staging.sql (TRANSFORMER: reads SNOWFLAKE_CURATED_DATA_FREE, writes RAW):
--   snow sql -c <connection_name> -f snowflake/04_price_snapshot.sql -D "PRICE_FROM=2025-07-01"
-- check-in: PRICE_FROM=2025-07-01 (docs/data_model.md, fact_daily_price). M2: 2018-05-01.
--
-- Re-runnable: a second run on the same UTC day replaces that day's snapshot; other days'
-- snapshots are kept.
--
-- Which tickers (data_model.md, fact_daily_price): every ticker the companies may have used,
-- plus SPY, so that a rename is not mistaken for a delisting (spec 5.3):
--   STAGING.ID_MAP.ticker, and the same ticker in price-table form (dim_security.price_ticker,
--   see 05_mart.sql: class shares are BF-B in id_map and BF.B in the price table);
--   STAGING.FILING.issuer_ticker_as_filed (Form 3/4/5 as filed);
--   SPY (benchmark, signals.yaml benchmark.ticker).
-- Tickers with no prices simply add nothing.

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.RAW;

CREATE TABLE IF NOT EXISTS INSIDERS.RAW.PRICE_SNAPSHOT (
  ticker        VARCHAR       NOT NULL,
  date          DATE          NOT NULL,
  variable      VARCHAR       NOT NULL,   -- post-market_close_adjusted | post-market_close
  value         FLOAT,
  snapshot_date DATE          NOT NULL,   -- UTC day the copy was taken
  _loaded_at    TIMESTAMP_LTZ NOT NULL
) COMMENT = 'Daily closes copied from SNOWFLAKE_CURATED_DATA_FREE.PUBLIC_DATA_FREE.STOCK_PRICE_TIMESERIES (CLO-60)';

CREATE OR REPLACE TEMPORARY TABLE PRICE_TICKERS AS
SELECT ticker FROM INSIDERS.STAGING.ID_MAP WHERE ticker IS NOT NULL
UNION
SELECT REGEXP_REPLACE(ticker, '^([A-Z]+)-([A-Z])$', '\\1.\\2') FROM INSIDERS.STAGING.ID_MAP WHERE ticker IS NOT NULL
UNION
SELECT issuer_ticker_as_filed FROM INSIDERS.STAGING.FILING WHERE issuer_ticker_as_filed IS NOT NULL
UNION
SELECT (SELECT config:benchmark:ticker::VARCHAR FROM INSIDERS.OPS.SIGNAL_CONFIG
        QUALIFY ROW_NUMBER() OVER (ORDER BY version DESC) = 1);

DELETE FROM INSIDERS.RAW.PRICE_SNAPSHOT
WHERE snapshot_date = CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::DATE;

INSERT INTO INSIDERS.RAW.PRICE_SNAPSHOT
SELECT p.TICKER, p.DATE, p.VARIABLE, p.VALUE,
       CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::DATE, CURRENT_TIMESTAMP()
FROM SNOWFLAKE_CURATED_DATA_FREE.PUBLIC_DATA_FREE.STOCK_PRICE_TIMESERIES p
JOIN PRICE_TICKERS t ON t.ticker = p.TICKER
WHERE p.VARIABLE IN ('post-market_close_adjusted', 'post-market_close')
  AND p.DATE >= '<% PRICE_FROM %>'::DATE;

SELECT snapshot_date, COUNT(*) AS n_rows, COUNT(DISTINCT ticker) AS n_tickers, MIN(date) AS first_date, MAX(date) AS last_date
FROM INSIDERS.RAW.PRICE_SNAPSHOT GROUP BY 1 ORDER BY 1;
