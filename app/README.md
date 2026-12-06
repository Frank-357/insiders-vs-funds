# Streamlit app (CLO-80, CLO-82, CLO-83)

Two pages:

* **Flagged companies** (`streamlit_app.py`, CLO-80 / CLO-83): pick a quarter in the sidebar (it opens on
  2025Q3, or on the newest quarter if 2025Q3 is not there) and see the 2×2 (companies in the universe per
  cell: insiders selling or not × funds buying or not) and the companies where insiders are selling while
  funds are buying (cell A, `cell = 'sell_buy'`). Everything comes from `MART.SIGNAL_EVENT_V`
  (`snowflake/13_signal_event_view.sql`, `WHERE quarter = ... AND in_universe`): today the view is over
  `MART.SIGNAL_COMPANY_QUARTER` (2025Q3 only); after the full backtest it is repointed at
  `MART.BACKTEST_EVENT` (every quarter) with the same columns, and the page needs no change. Company names
  come from `MART.DIM_COMPANY` (the version valid on the event date).
* **Company timeline** (`pages/1_Company_timeline.py`, CLO-82): pick a ticker (AMZN by default) and see
  the company's insider sales, the number of 13F funds holding it and its stock price on one shared time
  axis. Form 4 sales sit on the original filing date, with shares and value from the latest version,
  which a later 4/A may have changed or added (the tooltip and the table mark those lines as corrected
  later); a quarter's 13F holder count sits on its 13F deadline (quarter end + 45 days, next trading
  day; only filings made by then count). Sales are Form 4 Table I code `S` by officers and directors, 10b5-1 sales shown
  apart; holders are distinct 13F filers over the company's eligible common CUSIPs (only lines with more than 0
  shares, `fund_buying.require_positive_shares` in signals.yaml v5), tied to the company
  by the id_map version valid at the quarter end (`FACT_FUND_HOLDING.security_sk`). The rules are read
  from `config/signals.yaml` (the AGENT role cannot read `OPS.SIGNAL_CONFIG`), so `config/` has to ship
  with the app.

| File | What it does |
|---|---|
| `streamlit_app.py` | The flagged-companies page with the quarter picker and the 2×2 (the app's entry point) |
| `pages/1_Company_timeline.py` | The company timeline page |
| `db.py` | The only place that talks to Snowflake: `run_query(sql)` over `st.connection(...)` (local secrets, or the Cloud Run key pair) |
| `queries.py` | The SQL; no Streamlit import, tested without a connection |
| `timeline.py` | The timeline's data shaping and its Altair chart; no Streamlit import |
| `check.py` | The Check expander: every number on the page next to the SQL that computes it |
| `tests/` | `test_app_queries.py` (SQL and checks), `test_app_page.py` (whole page via Streamlit's AppTest, with `db.run_query` replaced); `test_timeline.py` and `test_timeline_page.py` the same for the timeline |

## Run it locally

1. Install the dependencies (`streamlit`, `snowflake-connector-python[pandas]` are in `requirements.txt`):
   `python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt`
2. From the repo root, copy the secrets template and put in the name of your connection in
   `~/.snowflake/connections.toml`:
   `cp .streamlit/secrets.toml.example .streamlit/secrets.toml`
   Only the connection name, the role and the warehouse go in this file; the account and the
   credentials stay in `connections.toml`. The app uses the read-only `AGENT` role
   (`snowflake/00_setup.sql`). `.streamlit/secrets.toml` is git-ignored.
3. From the repo root: `./.venv/bin/python -m streamlit run app/streamlit_app.py`

Tests: `./.venv/bin/python -m pytest -q app/tests` (no Snowflake connection needed).

## Check expander

Each page ends with a Check expander. For each number on the page it shows the value the page
displays, the SQL that computes the same number on its own, and what that SQL returned. The
expander's title shows how many match, and it opens by itself if one does not. The SQL is exactly
what ran (the quarter is written in as a literal, not a bind parameter), so it can be pasted into
Snowsight as is.

Query results are cached for 10 minutes (`db.CACHE_TTL_SECONDS`), so after MART is rebuilt the page
catches up within that time.

## Where it runs

Final: Cloud Run (Frank, 11/14 in Linear CLO-80). How to deploy: `deploy/app/README.md`. On Cloud Run
`db.py` logs in with a key pair as the read-only service user (role `AGENT`), from environment variables
and a private key mounted from Secret Manager; with no `SNOWFLAKE_PRIVATE_KEY_FILE` in the environment it
uses `st.connection("snowflake")` as before, so local runs do not change. The pages do not know the
difference; anything about the connection stays in `db.py`.

## Data checks page (CLO-84)

`pages/2_Data_checks.py` shows the reconciliation checks of `OPS.RECON_CHECK` that are still written
(MATCH / DIFF counts per layer, each layer's oldest and newest check time, and the DIFF rows; checks no run
writes any more are listed apart as retired and not counted, see `data_checks.py`), and the
id_map coverage of the quarter's 13F CUSIPs; its SQL is in `data_checks.py`, its tests in
`tests/test_data_checks.py` and `tests/test_data_checks_page.py`. The `AGENT` role reads only MART
(`snowflake/00_setup.sql`), so the page reads `OPS.RECON_CHECK` through the view `MART.RECON_CHECK_V`:
run `snowflake/17_recon_check_view.sql` once (TRANSFORMER) before opening the page.
