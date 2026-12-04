"""CLO-78 · P10-4: exploratory analysis of the daily stock prices (Snowflake Curated Data, CLO-63).

    python -m ingestion.eda.price_eda aggregate --connection <name>   # read-only SQL on Snowflake -> DATA_DIR/eda/price/*.csv
    python -m ingestion.eda.price_eda charts                          # those CSVs -> docs/eda/price/*.png and price_eda.md

<name> is an entry of your own ~/.snowflake/connections.toml (role TRANSFORMER, which can read the
Marketplace database and INSIDERS); SNOWFLAKE_CONNECTION_NAME works too. ``aggregate`` only creates
TEMPORARY tables (gone when the session ends) and runs SELECTs; it writes nothing to INSIDERS. It takes a
few minutes on an X-Small warehouse.

Three questions, all about whether a backtest event can get a price (docs/signal_spec.md sections 2, 4, 5):
  * coverage: does the company have a close on the entry day (first trading day after the event date)?
  * gaps: how often is a close missing inside a ticker's series, and for how long?
  * delistings: how often does the series stop before the exit day, and how many companies stop for good?

"Our companies" are issuers with at least one Form 3/4/5 in the look-back quarters up to the event date
(spec section 2, the same filter as 06_signal_quarter.sql), and their ticker is the one on their Form 3/4/5
filings (MART.dim_company, the version valid on the event date). id_map only covers 2025Q3 today, so the
other universe rules (common stock, at least 10 13F holders) are applied only in the 2025Q3 cross-check,
which reads MART.signal_company_quarter. Thresholds come from config/signals.yaml; what each number counts
is spelled out in the "口径" section of the generated price_eda.md.
"""
from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import pandas as pd
import yaml

from ingestion.eda.form4_eda import BLUE, INK, INK2, MUTED, ORANGE, _save, _style

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
AGG_DIR_DEFAULT = DATA_DIR / "eda" / "price"
FIG_DIR_DEFAULT = ROOT / "docs" / "eda" / "price"
CONFIG = ROOT / "config" / "signals.yaml"

PRICES = "SNOWFLAKE_CURATED_DATA_FREE.PUBLIC_DATA_FREE.STOCK_PRICE_TIMESERIES"
# Asset classes counted as stocks in the source-wide numbers (the same list as the CLO-63 spike).
STOCK_CLASSES = ("Equity", "Common Shares", "REIT", "Global Shares")
# Reporting choices of this EDA, not signal thresholds (those come from config/signals.yaml):
RENAME_DAYS = 5        # spec 5.3: a series stops and another ticker the same CIK filed with starts within this
                       # many trading days -> a rename (FB -> META), not a delisting
REUSE_GAP_DAYS = 60    # spec 5.4: after a gap longer than this the ticker may belong to another security (FB from
                       # 2025-06-26, BBBY from 2025-08-29), so the series is split there and a price after the gap
                       # never counts for the company that used the ticker before it
LATE_ENTRY_MAX = 20    # entry-day gap: how many trading days ahead to look for the next close
FILED_AFTER_DAYS = 90  # a company whose prices stopped but which still filed a Form 3/4/5 this much later
GAP_BUCKETS = [(1, 1, "1"), (2, 2, "2"), (3, 3, "3"), (4, 4, "4"), (5, 5, "5"), (6, 10, "6-10"),
               (11, 20, "11-20"), (21, REUSE_GAP_DAYS, f"21-{REUSE_GAP_DAYS}"),
               (REUSE_GAP_DAYS + 1, 10**6, f">{REUSE_GAP_DAYS}")]
COVERAGE_COLS = ["priced", "gap_at_entry", "not_trading_at_entry", "ticker_not_in_prices", "no_ticker"]
COVERAGE_LABELS = {"priced": "close on the entry day", "gap_at_entry": "trading, but no close that day",
                   "not_trading_at_entry": "series not running that day",
                   "ticker_not_in_prices": "ticker never in the price table", "no_ticker": "no ticker on the filings"}
COVERAGE_ZH = {"priced": "入场日有收盘价", "gap_at_entry": "在交易，但入场那天没有收盘价",
               "not_trading_at_entry": f"入场那天序列没在跑（还没开始、已经停了，或在超过 {REUSE_GAP_DAYS} 天的缺口里）",
               "ticker_not_in_prices": "ticker 在价格表里一天都没有", "no_ticker": "申报上没有 ticker"}
UNIVERSE_ZH = {"no_price_ticker": "`dim_security` 里没有取价用的 ticker",
               "ticker_not_in_prices": "ticker 在价格表里一天都没有",
               "starts_after_entry": "ticker 在入场日之后才开始有价",
               "ended_before_entry": "入场日之前价格就停了",
               "gap_at_entry": "在交易，但入场那天没有收盘价"}
FORM345 = "('3', '3/A', '4', '4/A', '5', '5/A')"
# Same session as 06_signal_quarter.sql: its temporary tables live in MART too (session-private, dropped at the end).
SESSION = ["USE ROLE TRANSFORMER", "USE WAREHOUSE TEAM6_WH", "USE SCHEMA INSIDERS.MART"]
# Check-in quarter tickers whose last close (checked 12/1: 2025-06-30 to 2025-09-11) matches a publicly reported
# acquisition or take-private closing. Only the ones that show up in the data are named in the report.
ACQUIRED_EXAMPLES = ["AZEK", "JNPR", "ANSS", "HES", "DNB", "WBA", "FL", "SKX"]
QUARTER_RE = re.compile(r"^\d{4}Q[1-4]$")
CSV_NAMES = ["source", "source_gaps", "coverage", "entry_late", "gap_lengths", "truncation", "series_end",
             "universe_no_price"]


def params_from_config(cfg: dict) -> dict:
    """The thresholds this EDA uses, from config/signals.yaml (never hard-coded, CLAUDE.md)."""
    p = {"first_q": str(cfg["backtest"]["first_quarter"]), "last_q": str(cfg["backtest"]["last_quarter"]),
         "checkin_q": str(cfg["backtest"]["checkin_quarter"]),
         "lag": int(cfg["fund_buying"]["disclosure_lag_days"]),
         "lookback_q": int(cfg["universe"]["require_form345_lookback_quarters"]),
         "windows": [int(n) for n in cfg["returns"]["windows_trading_days"]],
         "exit_lookback": int(cfg["returns"]["exit_price_lookback_days"]),
         "price_variable": str(cfg["returns"]["price_variable"]),
         "config_version": int(cfg["version"])}
    for k in ("first_q", "last_q", "checkin_q"):
        if not QUARTER_RE.match(p[k]):
            raise ValueError(f"{k} = {p[k]!r} is not a quarter like 2025Q3")
    if not p["windows"]:
        raise ValueError("returns.windows_trading_days is empty")
    return p


def load_params(path: Path = CONFIG) -> dict:
    return params_from_config(yaml.safe_load(path.read_text(encoding="utf-8")))


def price_ticker_sql(col: str) -> str:
    """Ticker in price-table form, the rule of 04_price_snapshot.sql / dim_security.price_ticker: BF-B -> BF.B."""
    return f"REGEXP_REPLACE({col}, '^([A-Z]+)-([A-Z])$', '\\\\1.\\\\2')"


def bucket_case(col: str) -> str:
    whens = " ".join(f"WHEN {col} BETWEEN {lo} AND {hi} THEN '{label}'" for lo, hi, label in GAP_BUCKETS)
    return f"CASE {whens} END"


def build_sql(p: dict) -> tuple[list[str], dict[str, str]]:
    """Setup statements (temporary tables) and the named SELECTs whose results become the CSVs.

    Values from signals.yaml are bound as pyformat parameters (%(name)s); the window list is inlined as
    integers. Every table is TEMPORARY, so nothing is left behind in INSIDERS.
    """
    windows = ", ".join(f"({int(n)})" for n in p["windows"])
    stock_classes = ", ".join(f"'{c}'" for c in STOCK_CLASSES)
    setup = [
        # NYSE trading days in the source's range. source_missing = the whole source has no row that day
        # (CLO-60: 2025-04-14); eff_seq skips those days so they are not counted as a gap of every ticker.
        # Return windows still count them (spec section 4), so they use seq.
        f"""CREATE OR REPLACE TEMPORARY TABLE PE_CAL AS
WITH src AS (SELECT DISTINCT date FROM {PRICES} WHERE variable = %(price_variable)s),
cal AS (
  SELECT d.date, d.trading_day_seq AS seq, s.date IS NULL AS source_missing
  FROM INSIDERS.MART.DIM_DATE d LEFT JOIN src s ON s.date = d.date
  WHERE d.is_trading_day AND d.date BETWEEN (SELECT MIN(date) FROM src) AND (SELECT MAX(date) FROM src)
)
SELECT date, seq, source_missing,
       seq - SUM(IFF(source_missing, 1, 0)) OVER (ORDER BY date ROWS UNBOUNDED PRECEDING) AS eff_seq
FROM cal""",
        # quarters: event date = quarter end + lag, next trading day if needed; entry = the trading day after
        """CREATE OR REPLACE TEMPORARY TABLE PE_QUARTERS AS
WITH qs AS (
  SELECT quarter, MIN(date) AS q_start, MAX(date) AS q_end FROM INSIDERS.MART.DIM_DATE
  WHERE quarter BETWEEN %(first_q)s AND %(last_q)s GROUP BY quarter
), ev AS (
  SELECT q.quarter, q.q_start, q.q_end, DATEADD(quarter, -(%(lookback_q)s - 1), q.q_start) AS form345_from,
         (SELECT MIN(d.date) FROM INSIDERS.MART.DIM_DATE d
          WHERE d.is_trading_day AND d.date >= DATEADD(day, %(lag)s, q.q_end)) AS event_date
  FROM qs q
)
SELECT e.*, d.date AS entry_date, d.trading_day_seq AS entry_seq
FROM ev e JOIN INSIDERS.MART.DIM_DATE d
  ON d.date = (SELECT MIN(x.date) FROM INSIDERS.MART.DIM_DATE x WHERE x.is_trading_day AND x.date > e.event_date)""",
        # our companies per quarter, with the Form 3/4/5 ticker valid on the event date
        f"""CREATE OR REPLACE TEMPORARY TABLE PE_CAND AS
WITH c AS (
  SELECT DISTINCT q.quarter, q.event_date, q.entry_date, q.entry_seq, f.issuer_cik AS cik
  FROM INSIDERS.STAGING.FILING f JOIN PE_QUARTERS q ON f.filing_date BETWEEN q.form345_from AND q.event_date
  WHERE f.document_type IN {FORM345}
)
SELECT c.*, dc.ticker, {price_ticker_sql("dc.ticker")} AS price_ticker
FROM c LEFT JOIN INSIDERS.MART.DIM_COMPANY dc
  ON dc.cik = c.cik AND dc.valid_from <= c.event_date AND dc.valid_to > c.event_date
QUALIFY ROW_NUMBER() OVER (PARTITION BY c.quarter, c.cik ORDER BY dc.valid_from DESC NULLS LAST) = 1""",
        # every ticker these companies ever filed with (renames come from here)
        f"""CREATE OR REPLACE TEMPORARY TABLE PE_TICKERS AS
SELECT cik, {price_ticker_sql("ticker")} AS price_ticker, MAX(valid_to) AS last_valid_to
FROM INSIDERS.MART.DIM_COMPANY
WHERE ticker IS NOT NULL AND cik IN (SELECT cik FROM PE_CAND)
GROUP BY 1, 2""",
        # their daily closes; gap = NYSE trading days missing just before this close (source-wide missing
        # days left out); the segment number goes up after every gap longer than REUSE_GAP_DAYS
        f"""CREATE OR REPLACE TEMPORARY TABLE PE_PRICES AS
WITH p AS (
  SELECT DISTINCT ticker, date FROM {PRICES}
  WHERE variable = %(price_variable)s AND value IS NOT NULL
    AND ticker IN (SELECT price_ticker FROM PE_TICKERS)
), s AS (
  SELECT p.ticker, p.date, c.seq,
         c.eff_seq - LAG(c.eff_seq) OVER (PARTITION BY p.ticker ORDER BY p.date) - 1 AS gap
  FROM p JOIN PE_CAL c ON c.date = p.date
)
SELECT ticker, date, seq, gap,
       SUM(IFF(gap > {REUSE_GAP_DAYS}, 1, 0)) OVER (PARTITION BY ticker ORDER BY date ROWS UNBOUNDED PRECEDING)
         AS segment
FROM s""",
        """CREATE OR REPLACE TEMPORARY TABLE PE_SEGMENTS AS
SELECT ticker, segment, MIN(date) AS first_date, MAX(date) AS last_date, MIN(seq) AS first_seq, MAX(seq) AS last_seq
FROM PE_PRICES GROUP BY 1, 2""",
        # spec 5.3: a segment that is continued by a segment of another ticker the same CIK filed with
        f"""CREATE OR REPLACE TEMPORARY TABLE PE_RENAMES AS
SELECT t.cik, s.ticker, s.segment, MAX(s2.last_date) AS next_last_date, MAX(s2.last_seq) AS next_last_seq
FROM PE_TICKERS t
JOIN PE_SEGMENTS s ON s.ticker = t.price_ticker
JOIN PE_TICKERS t2 ON t2.cik = t.cik AND t2.price_ticker <> t.price_ticker AND t2.last_valid_to > s.last_date
JOIN PE_SEGMENTS s2 ON s2.ticker = t2.price_ticker AND s2.first_seq BETWEEN s.last_seq + 1 AND s.last_seq + {RENAME_DAYS}
GROUP BY 1, 2, 3""",
        # one row per company-quarter with a close on the entry day, and the segment it is in
        """CREATE OR REPLACE TEMPORARY TABLE PE_ENTRIES AS
SELECT c.quarter, c.cik, c.price_ticker, c.entry_seq, e.segment, s.last_seq, s.last_date
FROM PE_CAND c
JOIN PE_PRICES e ON e.ticker = c.price_ticker AND e.date = c.entry_date
JOIN PE_SEGMENTS s ON s.ticker = e.ticker AND s.segment = e.segment""",
    ]

    queries = {
        # the source as a whole
        "source": f"""WITH p AS (
  SELECT MIN(date) AS first_date, MAX(date) AS last_date, COUNT(DISTINCT ticker) AS n_tickers,
         COUNT(*) AS n_rows, COUNT(DISTINCT date) AS n_dates
  FROM {PRICES} WHERE variable = %(price_variable)s AND value IS NOT NULL
)
SELECT p.*, (SELECT COUNT(*) FROM PE_CAL) AS n_nyse_days,
       (SELECT LISTAGG(date::VARCHAR, ' ') WITHIN GROUP (ORDER BY date) FROM PE_CAL WHERE source_missing)
         AS missing_nyse_days,
       CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::DATE AS queried_on_utc
FROM p""",
        "source_gaps": f"""WITH p AS (
  SELECT ticker, ANY_VALUE(asset_class) AS asset_class, date FROM {PRICES}
  WHERE variable = %(price_variable)s AND value IS NOT NULL GROUP BY ticker, date
), g AS (
  SELECT p.ticker, p.asset_class,
         c.eff_seq - LAG(c.eff_seq) OVER (PARTITION BY p.ticker ORDER BY p.date) - 1 AS gap
  FROM p JOIN PE_CAL c ON c.date = p.date
)
SELECT IFF(asset_class IN ({stock_classes}), 'stock', 'other') AS kind,
       COUNT(DISTINCT ticker) AS n_tickers, COUNT(*) AS n_priced_days,
       SUM(IFF(gap > 0, gap, 0)) AS n_missing_days, COUNT_IF(gap > 0) AS n_gaps,
       COUNT(DISTINCT IFF(gap > 0, ticker, NULL)) AS n_tickers_with_gap,
       COUNT_IF(gap BETWEEN 1 AND 5) AS gaps_1_5
FROM g GROUP BY 1 ORDER BY 1""",
        # our companies: entry-day coverage by quarter
        "coverage": """SELECT c.quarter, MIN(c.event_date) AS event_date, MIN(c.entry_date) AS entry_date,
       COUNT(*) AS n_companies,
       COUNT_IF(e.ticker IS NOT NULL) AS priced,
       COUNT_IF(e.ticker IS NULL AND seg.ticker IS NOT NULL) AS gap_at_entry,
       COUNT_IF(e.ticker IS NULL AND seg.ticker IS NULL AND k.ticker IS NOT NULL) AS not_trading_at_entry,
       COUNT_IF(c.ticker IS NOT NULL AND k.ticker IS NULL) AS ticker_not_in_prices,
       COUNT_IF(c.ticker IS NULL) AS no_ticker
FROM PE_CAND c
LEFT JOIN (SELECT DISTINCT ticker FROM PE_SEGMENTS) k ON k.ticker = c.price_ticker
LEFT JOIN PE_PRICES e ON e.ticker = c.price_ticker AND e.date = c.entry_date
LEFT JOIN PE_SEGMENTS seg ON seg.ticker = c.price_ticker AND c.entry_seq BETWEEN seg.first_seq AND seg.last_seq
GROUP BY 1 ORDER BY 1""",
        # entry-day gaps: trading days until the next close in the same segment (empty = more than LATE_ENTRY_MAX)
        "entry_late": f"""WITH g AS (
  SELECT c.quarter, c.cik, c.price_ticker, c.entry_seq, seg.segment
  FROM PE_CAND c
  JOIN PE_SEGMENTS seg ON seg.ticker = c.price_ticker AND c.entry_seq BETWEEN seg.first_seq AND seg.last_seq
  LEFT JOIN PE_PRICES e ON e.ticker = c.price_ticker AND e.date = c.entry_date
  WHERE e.ticker IS NULL
), n AS (
  SELECT g.quarter, g.cik, MIN(z.seq) - g.entry_seq AS days_late
  FROM g LEFT JOIN PE_PRICES z ON z.ticker = g.price_ticker AND z.segment = g.segment
    AND z.seq > g.entry_seq AND z.seq <= g.entry_seq + {LATE_ENTRY_MAX}
  GROUP BY g.quarter, g.cik, g.entry_seq
)
SELECT quarter, days_late, COUNT(*) AS n FROM n GROUP BY 1, 2 ORDER BY 1, 2""",
        # gap lengths inside the series of our companies' tickers
        "gap_lengths": f"""WITH t AS (
  SELECT COUNT(DISTINCT ticker) AS n_tickers_all, COUNT(*) AS n_priced_days_all,
         COUNT(DISTINCT IFF(gap > 0, ticker, NULL)) AS n_tickers_with_gap
  FROM PE_PRICES
), b AS (
  SELECT {bucket_case("gap")} AS gap_len, MIN(gap) AS min_gap, COUNT(*) AS n_gaps, SUM(gap) AS missing_days,
         COUNT(DISTINCT ticker) AS n_tickers
  FROM PE_PRICES WHERE gap > 0 GROUP BY 1
)
SELECT b.*, t.* FROM b CROSS JOIN t ORDER BY b.min_gap""",
        # no close in the exit window (spec 5.1: the exit day or up to exit_lookback trading days before it)
        "truncation": f"""WITH w AS (SELECT column1 AS n_days FROM VALUES {windows}),
x AS (
  SELECT e.quarter, e.cik, e.price_ticker, e.segment, e.last_seq, w.n_days, e.entry_seq + w.n_days AS exit_seq
  FROM PE_ENTRIES e CROSS JOIN w
), hit AS (
  SELECT x.quarter, x.cik, x.n_days, COUNT(z.seq) > 0 AS has_exit
  FROM x LEFT JOIN PE_PRICES z ON z.ticker = x.price_ticker AND z.segment = x.segment
    AND z.seq BETWEEN x.exit_seq - %(exit_lookback)s AND x.exit_seq
  GROUP BY 1, 2, 3
), y AS (
  SELECT x.*, h.has_exit, r.cik IS NOT NULL AS renamed,
         x.exit_seq > (SELECT MAX(seq) FROM PE_CAL) AS beyond_data
  FROM x JOIN hit h ON h.quarter = x.quarter AND h.cik = x.cik AND h.n_days = x.n_days
  LEFT JOIN PE_RENAMES r ON r.cik = x.cik AND r.ticker = x.price_ticker AND r.segment = x.segment
)
SELECT quarter, n_days, COUNT(*) AS n_priced, COUNT_IF(beyond_data) AS beyond_data,
       COUNT_IF(NOT beyond_data AND NOT has_exit AND last_seq < exit_seq - %(exit_lookback)s) AS ended_before_exit,
       COUNT_IF(NOT beyond_data AND NOT has_exit AND last_seq < exit_seq - %(exit_lookback)s AND renamed)
         AS of_which_renamed,
       COUNT_IF(NOT beyond_data AND NOT has_exit AND last_seq >= exit_seq - %(exit_lookback)s) AS gap_at_exit
FROM y GROUP BY 1, 2 ORDER BY 1, 2""",
        # companies whose prices stopped for good, by year: the segment of their last priced entry, one rename hop
        "series_end": f"""WITH last_entry AS (
  SELECT * FROM PE_ENTRIES QUALIFY ROW_NUMBER() OVER (PARTITION BY cik ORDER BY entry_seq DESC) = 1
), fin AS (
  SELECT l.cik, COALESCE(r.next_last_date, l.last_date) AS end_date, COALESCE(r.next_last_seq, l.last_seq) AS end_seq,
         r.cik IS NOT NULL AS renamed
  FROM last_entry l LEFT JOIN PE_RENAMES r ON r.cik = l.cik AND r.ticker = l.price_ticker AND r.segment = l.segment
), filed AS (
  SELECT issuer_cik AS cik, MAX(filing_date) AS last_filing FROM INSIDERS.STAGING.FILING
  WHERE issuer_cik IN (SELECT cik FROM fin) GROUP BY 1
)
SELECT IFF(fin.end_seq >= (SELECT MAX(seq) FROM PE_CAL) - {RENAME_DAYS}, 'still_priced', YEAR(fin.end_date)::VARCHAR)
         AS end_year,
       COUNT(*) AS n_companies, COUNT_IF(fin.renamed) AS of_which_renamed,
       COUNT_IF(fd.last_filing > DATEADD(day, {FILED_AFTER_DAYS}, fin.end_date)) AS filed_after_end,
       (SELECT MAX(filing_date) FROM INSIDERS.STAGING.FILING) AS form345_last_filing
FROM fin LEFT JOIN filed fd ON fd.cik = fin.cik
GROUP BY 1 ORDER BY 1""",
        # cross-check against the real universe of the check-in quarter (MART.signal_company_quarter)
        "universe_no_price": f"""WITH s AS (
  SELECT s.issuer_cik, s.event_date, ds.price_ticker,
         (SELECT MIN(date) FROM INSIDERS.MART.DIM_DATE WHERE is_trading_day AND date > s.event_date) AS entry_date
  FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER s
  LEFT JOIN INSIDERS.MART.DIM_SECURITY ds ON ds.cusip = s.primary_cusip
       AND ds.valid_from <= s.event_date AND ds.valid_to > s.event_date
  WHERE s.quarter = %(checkin_q)s AND s.exclude_reason = 'no_entry_price'
), px AS (
  SELECT ticker, MIN(date) AS first_date, MAX(date) AS last_date FROM {PRICES}
  WHERE variable = %(price_variable)s AND value IS NOT NULL AND ticker IN (SELECT price_ticker FROM s) GROUP BY ticker
)
SELECT CASE WHEN s.price_ticker IS NULL THEN 'no_price_ticker'
            WHEN x.ticker IS NULL THEN 'ticker_not_in_prices'
            WHEN s.entry_date < x.first_date THEN 'starts_after_entry'
            WHEN s.entry_date > x.last_date THEN 'ended_before_entry'
            ELSE 'gap_at_entry' END AS reason,
       COUNT(*) AS n,
       LISTAGG(DISTINCT s.price_ticker, ' ') WITHIN GROUP (ORDER BY s.price_ticker) AS examples,
       (SELECT COUNT(*) FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER WHERE quarter = %(checkin_q)s
          AND (exclude_reason IS NULL OR exclude_reason = 'no_entry_price')) AS n_passed_other_rules,
       (SELECT MAX(config_version) FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER WHERE quarter = %(checkin_q)s)
         AS config_version
FROM s LEFT JOIN px x ON x.ticker = s.price_ticker
GROUP BY 1 ORDER BY 2 DESC""",
    }
    assert list(queries) == CSV_NAMES
    return setup, queries


def cmd_aggregate(connection: str, agg_dir: Path) -> None:
    import snowflake.connector

    p = load_params()
    setup, queries = build_sql(p)
    binds = {k: v for k, v in p.items() if not isinstance(v, list)}   # the window list is inlined, not bound
    agg_dir.mkdir(parents=True, exist_ok=True)
    sf = snowflake.connector.connect(connection_name=connection)
    try:
        cur = sf.cursor()
        for sql in SESSION:
            cur.execute(sql)
        for i, sql in enumerate(setup, 1):
            print(f"setup {i}/{len(setup)}", flush=True)
            cur.execute(sql, binds)
        for name, sql in queries.items():
            print(f"query {name}", flush=True)
            cur.execute(sql, binds)
            df = pd.DataFrame(cur.fetchall(), columns=[c[0].lower() for c in cur.description])
            df.to_csv(agg_dir / f"{name}.csv", index=False)
    finally:
        sf.close()
    pd.DataFrame([{**binds, "windows": " ".join(map(str, p["windows"]))}]).to_csv(agg_dir / "params.csv", index=False)
    print("wrote", ", ".join(f"{n}.csv" for n in CSV_NAMES + ["params"]), "->", agg_dir)


# ----------------------------------------------------------------------------------- numbers

def _pct(x: float) -> str:
    return f"{x:.1%}"


def summarize(d: dict[str, pd.DataFrame], windows: list[int], exit_lookback: int) -> dict:
    """Every number the report quotes, from the aggregate CSVs (kept separate from the wording so it can be tested)."""
    out: dict = {}
    src = d["source"].iloc[0]
    out["src"] = src
    out["lag_days"] = (pd.Timestamp(src.queried_on_utc) - pd.Timestamp(src.last_date)).days
    st = d["source_gaps"].set_index("kind").loc["stock"]
    out["stock"] = st
    out["stock_gap_ticker_share"] = st.n_tickers_with_gap / st.n_tickers
    out["stock_missing_share"] = st.n_missing_days / (st.n_priced_days + st.n_missing_days)
    out["stock_short_gap_share"] = st.gaps_1_5 / st.n_gaps

    cov = d["coverage"].copy()
    cov["share"] = cov.priced / cov.n_companies
    out["cov"] = cov
    tot = cov[COVERAGE_COLS].sum()
    out["cov_total"] = tot
    out["cov_n"] = int(cov.n_companies.sum())
    lo, hi = cov.loc[cov.share.idxmin()], cov.loc[cov.share.idxmax()]
    out["cov_lo"], out["cov_hi"] = lo, hi

    late = d["entry_late"]
    n_late = int(late.n.sum())
    known = late[late.days_late.notna()]
    out["late_n"] = n_late
    out["late_1"] = int(known.loc[known.days_late == 1, "n"].sum())
    out["late_within"] = int(known.loc[known.days_late <= exit_lookback, "n"].sum())
    out["late_over_max"] = int(late.loc[late.days_late.isna(), "n"].sum())

    g = d["gap_lengths"].copy()
    out["gaps"] = g
    out["gap_tickers_all"] = int(g.n_tickers_all.iloc[0])
    out["gap_tickers_with_gap"] = int(g.n_tickers_with_gap.iloc[0])
    out["gap_n"] = int(g.n_gaps.sum())
    out["gap_1_share"] = g.loc[g.min_gap == 1, "n_gaps"].sum() / out["gap_n"]
    out["gap_within_share"] = g.loc[g.min_gap <= exit_lookback, "n_gaps"].sum() / out["gap_n"]
    long = g[g.min_gap > REUSE_GAP_DAYS]
    out["gap_long_n"] = int(long.n_gaps.sum())
    out["gap_long_tickers"] = int(long.n_tickers.sum())

    tr = d["truncation"].copy()
    tr["n_eval"] = tr.n_priced - tr.beyond_data
    tr["truncated"] = tr.ended_before_exit - tr.of_which_renamed
    tr["rate"] = tr.truncated / tr.n_eval
    out["trunc"] = tr
    out["trunc_by_window"] = {n: tr[tr.n_days == n].set_index("quarter").rate for n in windows}
    out["trunc_renamed"] = {n: int(tr.loc[tr.n_days == n, "of_which_renamed"].sum()) for n in windows}
    out["trunc_gap_exit"] = {n: int(tr.loc[tr.n_days == n, "gap_at_exit"].sum()) for n in windows}

    se = d["series_end"].copy()
    out["se"] = se
    ended = se[se.end_year != "still_priced"].copy()
    ended["year"] = ended.end_year.astype(int)
    out["se_ended"] = ended.sort_values("year")
    out["se_total"] = int(se.n_companies.sum())
    out["se_still"] = int(se.loc[se.end_year == "still_priced", "n_companies"].sum())
    out["se_ended_n"] = int(ended.n_companies.sum())
    out["se_renamed"] = int(se.of_which_renamed.sum())
    out["se_form345_last"] = str(se.form345_last_filing.iloc[0])
    upto = ended[pd.to_datetime(ended.year.astype(str) + "-12-31") <=
                 pd.Timestamp(out["se_form345_last"]) - pd.Timedelta(days=FILED_AFTER_DAYS)]
    out["se_filed_after"] = int(upto.filed_after_end.sum())
    out["se_filed_after_years"] = f"{upto.year.min()}–{upto.year.max()}" if len(upto) else "—"
    out["se_filed_after_base"] = int(upto.n_companies.sum())

    u = d["universe_no_price"].copy()
    out["uni"] = u
    out["uni_n"] = int(u.n.sum())
    out["uni_gap_n"] = int(u.loc[u.reason == "gap_at_entry", "n"].sum())
    out["uni_base"] = int(u.n_passed_other_rules.iloc[0]) if len(u) else 0
    out["uni_version"] = int(u.config_version.iloc[0]) if len(u) else None
    ex = u.loc[u.reason == "gap_at_entry", "examples"]
    tickers = str(ex.iloc[0]).split() if len(ex) and pd.notna(ex.iloc[0]) else []
    out["uni_gap_warrants"] = [t for t in tickers if t.endswith("W")]
    out["uni_gap_tickers"] = tickers
    return out


# ----------------------------------------------------------------------------------- charts and report

def _examples(s, k: int = 12) -> str:
    if pd.isna(s) or not str(s).strip():
        return "—"
    t = str(s).split()
    return " ".join(t[:k]) + (f" 等 {len(t)} 个" if len(t) > k else "")


def cmd_charts(agg_dir: Path, fig_dir: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig_dir.mkdir(parents=True, exist_ok=True)
    d = {n: pd.read_csv(agg_dir / f"{n}.csv") for n in CSV_NAMES}
    prm = pd.read_csv(agg_dir / "params.csv").iloc[0]
    windows = [int(x) for x in str(prm.windows).split()]
    lb = int(prm.exit_lookback)
    s = summarize(d, windows, lb)
    src, cov = s["src"], s["cov"]

    # 1. entry-day coverage by quarter ----------------------------------------------------
    colors = {"priced": BLUE, "gap_at_entry": ORANGE, "not_trading_at_entry": INK2,
              "ticker_not_in_prices": MUTED, "no_ticker": "#dcdbd5"}
    fig, ax = plt.subplots(figsize=(10, 4.6))
    bottom = pd.Series(0.0, index=cov.index)
    for c in COVERAGE_COLS:
        share = cov[c] / cov.n_companies
        ax.bar(cov.quarter, share, bottom=bottom, color=colors[c], width=0.8, label=COVERAGE_LABELS[c])
        bottom += share
    _style(ax, "Does the company have a close on the entry day?",
           f"Issuers with a Form 3/4/5 in the {int(prm.lookback_q)} quarters up to the event date, "
           f"{prm.first_q}–{prm.last_q}; ticker as filed (dim_company)")
    ax.set_ylim(0, 1)
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.set_xticks(range(0, len(cov), 4))
    ax.set_xticklabels(cov.quarter.iloc[::4])
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, -0.32), ncol=3, frameon=False, fontsize=8.5)
    _save(fig, fig_dir / "1_entry_coverage.png")
    plt.close(fig)

    # 2. gap lengths ----------------------------------------------------------------------
    g = s["gaps"]
    fig, ax = plt.subplots(figsize=(10, 4.2))
    bar_colors = [BLUE if m <= lb else (ORANGE if m > REUSE_GAP_DAYS else MUTED) for m in g.min_gap]
    ax.bar(g.gap_len.astype(str), g.n_gaps, color=bar_colors, width=0.7)
    _style(ax, "Missing closes inside a ticker's series",
           f"NYSE trading days between two closes; {s['gap_tickers_all']:,} tickers. "
           f"Blue: within the {lb}-day exit look-back; orange: series split (spec 5.4)")
    ax.yaxis.set_major_formatter(lambda v, _: "0" if v == 0 else f"{v / 1000:.0f}k")
    for x, v in enumerate(g.n_gaps):
        ax.text(x, v, f"{v:,}", ha="center", va="bottom", fontsize=8.5, color=INK)
    _save(fig, fig_dir / "2_gap_lengths.png")
    plt.close(fig)

    # 3. truncated events by quarter --------------------------------------------------------
    fig, ax = plt.subplots(figsize=(10, 4.2))
    line_colors = [MUTED, BLUE, ORANGE, INK2]
    for i, n in enumerate(windows):
        r = s["trunc_by_window"][n]
        ax.plot(r.index, r.values, marker="o", ms=3, color=line_colors[i % len(line_colors)], label=f"{n} trading days")
    _style(ax, "Entries whose prices stop before the exit day",
           f"Share of company-quarters with an entry close; no close in the last {lb + 1} trading days of the window, "
           "series ended, not a rename")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.set_ylim(bottom=0)
    ax.set_xticks(range(0, len(cov), 4))
    ax.set_xticklabels(cov.quarter.iloc[::4])
    ax.legend(frameon=False, fontsize=9, loc="upper left")
    _save(fig, fig_dir / "3_truncated_share.png")
    plt.close(fig)

    # 4. companies whose prices stopped, by year --------------------------------------------
    e = s["se_ended"]
    first_year, last_year = pd.Timestamp(src.first_date).year, pd.Timestamp(src.last_date).year
    fig, ax = plt.subplots(figsize=(9, 4.2))
    ax.bar(e.year.astype(str), e.n_companies,
           color=[MUTED if y in (first_year, last_year) else BLUE for y in e.year], width=0.7)
    _style(ax, "Companies whose prices stopped for good, by year",
           f"{s['se_total']:,} companies with an entry close in {prm.first_q}–{prm.last_q}; grey = part of a year "
           f"({src.first_date} → {src.last_date})")
    for x, v in enumerate(e.n_companies):
        ax.text(x, v, f"{v:,}", ha="center", va="bottom", fontsize=9, color=INK)
    _save(fig, fig_dir / "4_series_end.png")
    plt.close(fig)

    (fig_dir / "price_eda.md").write_text(report(s, prm, windows), encoding="utf-8")
    print("wrote", fig_dir)


def report(s: dict, prm, windows: list[int]) -> str:
    src, st, cov, tot = s["src"], s["stock"], s["cov"], s["cov_total"]
    lb = int(prm.exit_lookback)
    first_q, last_q, checkin_q = prm.first_q, prm.last_q, prm.checkin_q
    md = ["# 股价覆盖 EDA（CLO-78）", "",
          f"数据：Snowflake Curated Data (Free) 的 `STOCK_PRICE_TIMESERIES`（CLO-63），变量 `{prm.price_variable}`，"
          f"{src.queried_on_utc}（UTC）查询。门槛来自 `config/signals.yaml` v{int(prm.config_version)}。"
          "图在 `docs/eda/price/*.png`，重跑方法见 `ingestion/eda/price_eda.py`。", "",
          "## 口径（每个数字数的是什么）", "",
          "- **一天的股价** = 一个 ticker 在一个交易日有一条不为空的收盘价。交易日按 NYSE 日历（`MART.dim_date`）。",
          f"- **我们的公司** = {first_q}–{last_q} 每个季度，事件日前 {int(prm.lookback_q)} 个季度内至少有 1 份 "
          "Form 3/4/5 的发行公司 CIK（spec 第 2 节，和 `06_signal_quarter.sql` 同一条规则）。一行 = 一家公司 × 一个季度。"
          "**这不是 universe**：普通股、上季度至少 10 家 13F 持有这两条要用 id_map，而 id_map 现在只有 2025Q3，"
          f"所以 universe 只在第 2 节最后用 {checkin_q} 交叉核对。",
          "- **ticker** = 这家公司 Form 3/4/5 申报上写的、事件日那天有效的版本（`MART.dim_company`，CLO-62 清理过），"
          "按 `04_price_snapshot.sql` 的规则换成价格表的写法（`BF-B` → `BF.B`）。回测本身用的是 id_map 的 ticker（spec 5.4），"
          "这里用申报上的，是因为 2025Q3 以前没有 id_map。",
          f"- **事件日 / 入场日** = 季度末 + {int(prm.lag)} 天，落在非交易日就顺延；入场日是事件日之后的第一个交易日（spec 第 4 节）。",
          f"- **缺口** = 同一个 ticker 两个有价交易日之间缺了几个交易日。整张源表都没有数据的日子（{src.missing_nyse_days}）不算缺口。",
          f"- **分段**：缺口超过 {REUSE_GAP_DAYS} 个交易日，就把这个 ticker 的序列切开，之后的价格不算给之前用这个 ticker 的公司"
          "（spec 5.4：ticker 会被别的证券再用）。这个天数是这份 EDA 自己定的。",
          f"- **改名** = 序列停了以后 {RENAME_DAYS} 个交易日内，同一个 CIK 申报上用过的另一个 ticker 开始有价（spec 5.3，比如 FB → META）。"
          "改名不算退市。只跟一次。",
          f"- **截断** = 入场后第 N 个交易日（N = {' / '.join(map(str, windows))}）往前 {lb} 个交易日内都没有收盘价，"
          "而且序列已经停了、不是改名（spec 5.1、5.2）。", ""]

    lag_m = s["lag_days"] / 30.4
    md += ["## 1. 股价源本身", "",
           f"- 范围：{src.first_date} → {src.last_date}，{int(src.n_tickers):,} 个 ticker，{int(src.n_rows):,} 个 ticker-日，"
           f"{int(src.n_dates):,} 个交易日。最后一天比查询日早 {s['lag_days']} 天（约 {lag_m:.1f} 个月），"
           "就是免费版的延迟（CLO-63）。",
           f"- 和 NYSE 日历比：这段时间 NYSE 有 {int(src.n_nyse_days):,} 个交易日，源表有 {int(src.n_dates):,} 天，"
           f"只缺 {src.missing_nyse_days}（CLO-60 查过，是数据源缺了一天，spec 第 4 节写了怎么处理）。没有多出来的非交易日。",
           f"- 单只股票自己的序列里缺天很常见：股票类（{', '.join(STOCK_CLASSES)}）{int(st.n_tickers):,} 个 ticker 里，"
           f"{int(st.n_tickers_with_gap):,} 个（{_pct(s['stock_gap_ticker_share'])}）至少缺过一天；"
           f"缺的天数占应有天数的 {_pct(s['stock_missing_share'])}；{int(st.n_gaps):,} 个缺口里 {_pct(s['stock_short_gap_share'])} 在 1–5 天。"
           "多半是成交很少的小股票那天没有成交，没有逐个核实（未验证）。", ""]

    lo, hi = s["cov_lo"], s["cov_hi"]
    n = s["cov_n"]
    md += ["## 2. 我们的公司在入场日有没有股价", "",
           "![](1_entry_coverage.png)", "",
           f"- 每个季度 {int(cov.n_companies.min()):,}–{int(cov.n_companies.max()):,} 家公司，"
           f"入场日有收盘价的占 {_pct(lo.share)}（{lo.quarter}）到 {_pct(hi.share)}（{hi.quarter}）。",
           f"- {len(cov)} 个季度合起来 {n:,} 行，原因拆开：", "",
           "| 情况 | 公司 × 季度 | 占比 |", "|---|--:|--:|"]
    md += [f"| {COVERAGE_ZH[c]} | {int(tot[c]):,} | {_pct(tot[c] / n)} |" for c in COVERAGE_COLS]
    md += ["",
           "- \"ticker 在价格表里一天都没有\"：CLO-63 查过，退市后在 OTC 交易的价格这个源里没有（SIVBQ、BBBYQ）；"
           "这里多半也是这类 ticker，没有逐个核实（未验证）。",
           "- 这个集合里有很多上季度不到 10 家 13F 持有的小公司，进不了 universe，所以覆盖率比下面的 universe 低。", ""]
    u = s["uni"]
    if s["uni_base"]:
        md += [f"**{checkin_q} 的 universe 交叉核对**（`MART.signal_company_quarter`，config v{s['uni_version']}）："
               f"前面几条规则都过了的 {s['uni_base']:,} 家公司里，{s['uni_n']:,} 家（{_pct(s['uni_n'] / s['uni_base'])}）"
               "只因为入场日没价被排除（`no_entry_price`）。按原因拆开：", "",
               "| 原因 | 家数 | ticker 例子 |", "|---|--:|---|"]
        md += [f"| {UNIVERSE_ZH.get(r.reason, r.reason)} | {int(r.n):,} | {_examples(r.examples)} |"
               for r in u.itertuples()]
        ended = u.loc[u.reason == "ended_before_entry", "examples"]
        ended = str(ended.iloc[0]).split() if len(ended) and pd.notna(ended.iloc[0]) else []
        deals = [t for t in ACQUIRED_EXAMPLES if t in ended]
        md += [""]
        if deals:
            md += [f"- \"入场日之前价格就停了\"：例子里的 {'、'.join(deals)} 是 2025 年 7–9 月完成收购或私有化的公司（按公开报道），"
                   "价格停在完成那几天；上季度还有 13F 持有，所以过了门槛，但入场那天已经买不到了，按 spec 第 2 节排除是对的。"
                   "其余的没有逐个核实（未验证）。"]
        md += ["- \"ticker 在入场日之后才开始有价\"：多半是 id_map 给了后来的 ticker（OpenFIGI 返回的是现在的 ticker，spec 5.4），"
               "当时用的 ticker 没接上。没有逐个核实（未验证）。"]
        if s["uni_gap_warrants"]:
            md += [f"- \"入场那天没有收盘价\"的 {len(s['uni_gap_tickers'])} 个 ticker 里，{len(s['uni_gap_warrants'])} 个以 W 结尾"
                   f"（{' '.join(s['uni_gap_warrants'])}），看起来是权证被当成了普通股（CLO-116 在修 OpenFIGI 'Equity WRT'）。"
                   "没有逐个核实（未验证）。"]
        md += [""]

    md += ["## 3. 缺口", "",
           "![](2_gap_lengths.png)", "",
           f"- 我们的公司申报上用过的 ticker 里，{s['gap_tickers_all']:,} 个在价格表里有价，"
           f"{s['gap_tickers_with_gap']:,} 个至少缺过一天，一共 {s['gap_n']:,} 个缺口。",
           f"- {_pct(s['gap_1_share'])} 只缺 1 天，{_pct(s['gap_within_share'])} 在 {lb} 天以内。"
           f"所以出场日往前找 {lb} 个交易日（spec 5.1）能接住绝大多数缺口。",
           f"- 超过 {REUSE_GAP_DAYS} 天的缺口有 {s['gap_long_n']:,} 个，这里把序列切开（见口径）：缺口之后可能是另一家公司在用这个 ticker。",
           f"- **入场日没有往后找的规则**（spec 2 只要求入场那天有价）。入场那天在交易但没收盘价的一共 {s['late_n']:,} 个公司 × 季度：",
           f"  其中 {s['late_1']:,} 个（{_pct(s['late_1'] / s['late_n'])}）第二个交易日就有价，"
           f"{s['late_within']:,} 个（{_pct(s['late_within'] / s['late_n'])}）在 {lb} 个交易日内有价，"
           f"{s['late_over_max']:,} 个超过 {LATE_ENTRY_MAX} 个交易日。", ""]

    tw = s["trunc_by_window"]
    last = windows[-1]
    md += ["## 4. 退市和截断", "",
           "![](3_truncated_share.png)", "",
           "入场日有价的公司 × 季度里，收益窗口结束前价格就停了（截断）的占比："]
    md += ["", "| 窗口 | 最低 | 中位数 | 最高 | " + f"{last_q} |", "|---|--:|--:|--:|--:|"]
    for w in windows:
        r = tw[w]
        md += [f"| {w} 个交易日 | {_pct(r.min())}（{r.idxmin()}） | {_pct(r.median())} | {_pct(r.max())}（{r.idxmax()}） | "
               f"{_pct(r.get(last_q, float('nan')))} |"]
    renamed = "、".join(f"{w} 天 {s['trunc_renamed'][w]:,}" for w in windows)
    gap_exit = "、".join(f"{w} 天 {s['trunc_gap_exit'][w]:,}" for w in windows)
    md += ["",
           f"- 算成改名、没算截断的（全部季度合计）：{renamed} 个。",
           f"- 序列没停、只是出场前 {lb + 1} 天正好没价的：{gap_exit} 个。"
           "spec 5.1 会把它们也按退市处理。",
           f"- 最近几个季度偏高，有一部分是看不到改名：Form 3/4/5 只到 {s['se_form345_last']}，"
           "之后才改的 ticker 不在 `dim_company` 里，这里会算成截断。回测用下一季度的 id_map 接改名（spec 5.3），不受这个影响。", "",
           "![](4_series_end.png)", "",
           f"- 至少一个季度入场日有价的公司一共 {s['se_total']:,} 家。到 {src.last_date}，"
           f"{s['se_still']:,} 家还有价，{s['se_ended_n']:,} 家（{_pct(s['se_ended_n'] / s['se_total'])}）的价格已经停了"
           f"（已经跟过改名的有 {s['se_renamed']:,} 家）。",
           f"- 停了以后 {FILED_AFTER_DAYS} 天以上还交过 Form 3/4/5 的只有 {s['se_filed_after']:,} 家"
           f"（只看 {s['se_filed_after_years']} 年停的 {s['se_filed_after_base']:,} 家：Form 3/4/5 只到 {s['se_form345_last']}，"
           f"更晚停的看不满 {FILED_AFTER_DAYS} 天）。"
           "其余的价格停了、申报也停了，多半是被收购、退市或破产；还在申报的可能改了我们没认出来的 ticker，或者转去 OTC 交易。都没有逐个核实（未验证）。", ""]

    md += ["## 对设计的影响", "",
           "已经写进 spec 的，这份 EDA 给了数字：", "",
           f"1. **主结果要保留截断的事件**（spec 5.2）。{s['se_total']:,} 家有过价格的公司里 {_pct(s['se_ended_n'] / s['se_total'])} "
           f"到今天已经没价了；只用现在还在交易的公司，等于把它们全部扔掉。{last} 天窗口里截断的占比是 "
           f"{_pct(tw[last].min())}–{_pct(tw[last].max())}，spec 5.2 要求每组都报这个占比。",
           f"2. **出场往前找 {lb} 个交易日**（spec 5.1）：{_pct(s['gap_within_share'])} 的缺口在 {lb} 天以内。",
           f"3. **按日期限定 ticker**（spec 5.4）：超过 {REUSE_GAP_DAYS} 天的缺口后面可能是别的证券，这里切段处理；"
           f"{checkin_q} 的 universe 里也有 id_map 给了后来 ticker 的公司。", "",
           "要 Frank 定的：", "",
           f"4. **入场日要不要也往后找几天**。现在只看入场那天。在\"我们的公司\"（交过 Form 3/4/5 的发行公司，"
           f"不是 universe，见口径）里，{s['late_n']:,} 个公司 × 季度因为那天正好没成交、入场日没价，"
           f"其中 {_pct(s['late_within'] / s['late_n'])} 在 {lb} 个交易日内就有价；这里面很多公司 13F 持有家数不够，"
           "本来就进不了 universe。"
           + (f"universe 里只因为这一条被排除的，{checkin_q} 是 {s['uni_gap_n']:,} / {s['uni_base']:,} 家"
              f"（{_pct(s['uni_gap_n'] / s['uni_base'])}，第 2 节交叉核对的\"{UNIVERSE_ZH['gap_at_entry']}\"）。"
              if s["uni_base"] else "")
           + "往后找不会偷看未来（信息早就公开了），但入场日会因股票而异。不改的话，至少在报告里写明丢了多少。",
           f"5. **以 W 结尾、像是权证的 ticker 进了 {checkin_q} 的 universe**（见第 2 节，未逐个核实），"
           "和 CLO-116 可能是同一个问题。", ""]
    return "\n".join(md)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["aggregate", "charts"])
    ap.add_argument("--connection", default=os.environ.get("SNOWFLAKE_CONNECTION_NAME"),
                    help="name in ~/.snowflake/connections.toml (aggregate only)")
    ap.add_argument("--agg-dir", type=Path, default=AGG_DIR_DEFAULT)
    ap.add_argument("--fig-dir", type=Path, default=FIG_DIR_DEFAULT)
    a = ap.parse_args()
    if a.step == "aggregate":
        if not a.connection:
            raise SystemExit("pass --connection <name> (or set SNOWFLAKE_CONNECTION_NAME)")
        cmd_aggregate(a.connection, a.agg_dir)
    else:
        cmd_charts(a.agg_dir, a.fig_dir)


if __name__ == "__main__":
    main()
