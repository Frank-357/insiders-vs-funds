"""CLO-80 · Flagged companies this quarter: insiders selling while funds are buying (cell A).

Run from the repo root:  streamlit run app/streamlit_app.py   (setup: app/README.md)
Reads MART.SIGNAL_COMPANY_QUARTER (snowflake/06_signal_quarter.sql) and MART.DIM_COMPANY.
"""

import streamlit as st

import db
from check import Check, render_check_expander
from queries import QUARTER, flagged_companies_sql, flagged_count_sql, universe_count_sql

st.set_page_config(page_title="Insiders vs. funds", layout="wide")

st.title(f"Flagged companies · {QUARTER}")
st.caption(
    "Insiders are selling while funds are buying: cell A of the 2×2 (`cell = 'sell_buy'`), "
    "companies in the universe only. Rules: docs/signal_spec.md; thresholds: config/signals.yaml."
)

table_sql = flagged_companies_sql(QUARTER)
count_sql = flagged_count_sql(QUARTER)
universe_sql = universe_count_sql(QUARTER)

flagged = db.run_query(table_sql)
n_universe = int(db.run_query(universe_sql).iloc[0, 0])

col_flagged, col_universe = st.columns(2)
col_flagged.metric("Flagged companies", f"{len(flagged):,}")
col_universe.metric("Companies in the universe", f"{n_universe:,}")

event_dates = ", ".join(sorted({str(d) for d in flagged["event_date"]}))
versions = ", ".join(sorted({str(v) for v in flagged["config_version"]}))
st.caption(f"Event date {event_dates} (quarter end + disclosure lag); signal config version {versions}.")

st.dataframe(
    flagged,
    hide_index=True,
    column_order=[
        "ticker", "company_name", "issuer_cik", "n_insider_sellers", "insider_signal_date",
        "n_holders_prev", "n_holders", "holder_growth_pct", "holder_growth_pctile",
    ],
    column_config={
        "ticker": st.column_config.TextColumn("Ticker"),
        "company_name": st.column_config.TextColumn("Company (as filed)"),
        "issuer_cik": st.column_config.TextColumn("Issuer CIK"),
        "n_insider_sellers": st.column_config.NumberColumn("Insider sellers"),
        "insider_signal_date": st.column_config.DateColumn(
            "Insider signal date", help="Filing date that brought in the seller who met the threshold"
        ),
        "n_holders_prev": st.column_config.NumberColumn("Funds holding, last quarter"),
        "n_holders": st.column_config.NumberColumn("Funds holding, this quarter"),
        "holder_growth_pct": st.column_config.NumberColumn("Holder growth", format="percent"),
        "holder_growth_pctile": st.column_config.NumberColumn(
            "Growth percentile", help="PERCENT_RANK of holder growth within the quarter's universe",
            format="percent",
        ),
    },
)

render_check_expander([
    Check(
        label="Flagged companies = rows in the table above",
        page_value=len(flagged),
        sql=count_sql,
        sql_value=int(db.run_query(count_sql).iloc[0, 0]),
    ),
    Check(
        label="Companies in the universe (the metric is this query's result)",
        page_value=n_universe,
        sql=universe_sql,
        sql_value=n_universe,
    ),
])

with st.expander("SQL behind the table"):
    st.code(table_sql, language="sql")
