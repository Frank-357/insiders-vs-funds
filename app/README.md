# Streamlit app (CLO-80)

One page so far: **flagged companies this quarter**, the companies where insiders are selling while
funds are buying (cell A of the 2×2, `cell = 'sell_buy'`), from `MART.SIGNAL_COMPANY_QUARTER WHERE
quarter = '2025Q3' AND in_universe`. Company names come from `MART.DIM_COMPANY` (the version valid on
the event date).

| File | What it does |
|---|---|
| `streamlit_app.py` | The page |
| `db.py` | The only place that talks to Snowflake: `run_query(sql)` over `st.connection("snowflake")` |
| `queries.py` | The SQL; no Streamlit import, tested without a connection |
| `check.py` | The Check expander: every number on the page next to the SQL that computes it |
| `tests/` | `test_app_queries.py` (SQL and checks), `test_app_page.py` (whole page via Streamlit's AppTest, with `db.run_query` replaced) |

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

`pages/2_Data_checks.py` shows the newest batch of each layer in `OPS.RECON_CHECK` (MATCH / DIFF counts
and the DIFF rows) and the id_map coverage of the quarter; its SQL is in `data_checks.py`, its tests in
`tests/test_data_checks.py` and `tests/test_data_checks_page.py`. The `AGENT` role reads only MART
(`snowflake/00_setup.sql`), so this page needs read access to `OPS.RECON_CHECK` (not granted yet).
