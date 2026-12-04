# Streamlit app (CLO-80, CLO-82)

Two pages:

* **Flagged companies this quarter** (`streamlit_app.py`, CLO-80): the companies where insiders are
  selling while funds are buying (cell A of the 2×2, `cell = 'sell_buy'`), from
  `MART.SIGNAL_COMPANY_QUARTER WHERE quarter = '2025Q3' AND in_universe`. Company names come from
  `MART.DIM_COMPANY` (the version valid on the event date).
* **Company timeline** (`pages/1_Company_timeline.py`, CLO-82): pick a ticker (AMZN by default) and see
  the company's insider sales, the number of 13F funds holding it and its stock price on one shared time
  axis. Form 4 sales sit on the original filing date, with shares and value from the latest version,
  which a later 4/A may have changed or added (the tooltip and the table mark those lines as corrected
  later); a quarter's 13F holder count sits on its 13F deadline (quarter end + 45 days, next trading
  day; only filings made by then count). Sales are Form 4 Table I code `S` by officers and directors, 10b5-1 sales shown
  apart; holders are distinct 13F filers over the company's eligible common CUSIPs, tied to the company
  by the id_map version valid at the quarter end (`FACT_FUND_HOLDING.security_sk`). The rules are read
  from `config/signals.yaml` (the AGENT role cannot read `OPS.SIGNAL_CONFIG`), so `config/` has to ship
  with the app.

| File | What it does |
|---|---|
| `streamlit_app.py` | The flagged-companies page (the app's entry point) |
| `pages/1_Company_timeline.py` | The company timeline page |
| `db.py` | The only place that talks to Snowflake: `run_query(sql)` over `st.connection("snowflake")` |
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

Streamlit in Snowflake or Cloud Run is not decided yet (Linear CLO-80). `st.connection("snowflake")`
works in both: in Streamlit in Snowflake it uses the app's own session, on Cloud Run it reads
`[connections.snowflake]` from the secrets. The pages should not need to change; anything about the
connection stays in `db.py` and the secrets.

## Data checks page (CLO-84)

`pages/2_Data_checks.py` shows the reconciliation checks of `OPS.RECON_CHECK`, each check's newest row
(MATCH / DIFF counts per layer, each layer's oldest and newest check time, and the DIFF rows), and the
id_map coverage of the quarter's 13F CUSIPs; its SQL is in `data_checks.py`, its tests in
`tests/test_data_checks.py` and `tests/test_data_checks_page.py`. The `AGENT` role reads only MART
(`snowflake/00_setup.sql`), so the page reads `OPS.RECON_CHECK` through the view `MART.RECON_CHECK_V`:
run `snowflake/17_recon_check_view.sql` once (TRANSFORMER) before opening the page.
