"""CLO-80 / CLO-83 · Flagged companies in a quarter: insiders selling while funds are buying (cell A).

Run from the repo root:  streamlit run app/streamlit_app.py   (setup: app/README.md)
Reads MART.SIGNAL_EVENT_V (snowflake/13_signal_event_view.sql) and MART.DIM_COMPANY.
"""

import pandas as pd
import streamlit as st

import db
from check import Check, render_check_expander
from queries import (
    CELLS,
    cell_counts_sql,
    default_quarter,
    flagged_companies_sql,
    flagged_count_sql,
    quarters_sql,
    universe_count_sql,
)

st.set_page_config(page_title="Insiders vs. funds", layout="wide")

quarters = list(db.run_query(quarters_sql())["quarter"])
if not quarters:
    st.warning("MART.SIGNAL_EVENT_V has no rows: no quarter to show.")
    st.stop()
quarter = st.sidebar.selectbox("Quarter", options=quarters, index=quarters.index(default_quarter(quarters)))

st.title(f"Flagged companies · {quarter}")
st.caption(
    "Insiders are selling while funds are buying: cell A of the 2×2 (`cell = 'sell_buy'`), "
    "companies in the universe only. Rules: docs/signal_spec.md; thresholds: config/signals.yaml."
)

table_sql = flagged_companies_sql(quarter)
count_sql = flagged_count_sql(quarter)
universe_sql = universe_count_sql(quarter)
cells_sql = cell_counts_sql(quarter)

flagged = db.run_query(table_sql)
n_universe = int(db.run_query(universe_sql).iloc[0, 0])
cells = db.run_query(cells_sql)
cell_counts = dict(zip(cells["cell"], cells["n_companies"]))
two_by_two = pd.DataFrame(
    {
        label: [int(cell_counts.get(CELLS[(selling, buying)], 0)) for selling in (True, False)]
        for label, buying in (("Funds buying", True), ("Funds not buying", False))
    },
    index=["Insiders selling", "Insiders not selling"],
)

col_flagged, col_universe = st.columns(2)
col_flagged.metric("Flagged companies", f"{len(flagged):,}")
col_universe.metric("Companies in the universe", f"{n_universe:,}")

st.subheader("The 2×2: companies in the universe per cell")
st.table(two_by_two)
st.caption(
    "Cells A (top left: the flagged companies below), B, C and D of docs/signal_spec.md section 6. "
    "Insiders selling: at least insider_selling.min_distinct_people officers or directors sold in the "
    "quarter; funds buying: 13F holder growth above the quarter's fund_buying.growth_percentile "
    "(config/signals.yaml, the version in config_version)."
)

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

n_flagged_sql = int(db.run_query(count_sql).iloc[0, 0])
render_check_expander([
    Check(
        label="Flagged companies = rows in the table above",
        page_value=len(flagged),
        sql=count_sql,
        sql_value=n_flagged_sql,
    ),
    Check(
        label="Companies in the universe (the metric is this query's result)",
        page_value=n_universe,
        sql=universe_sql,
        sql_value=n_universe,
    ),
    Check(
        label="Cell A of the 2×2 (top left) = flagged companies",
        page_value=int(two_by_two.loc["Insiders selling", "Funds buying"]),
        sql=count_sql,
        sql_value=n_flagged_sql,
    ),
    Check(
        label="The 2×2's four cells add up to the companies in the universe",
        page_value=int(two_by_two.to_numpy().sum()),
        sql=universe_sql,
        sql_value=n_universe,
    ),
])

with st.expander("SQL behind the table and the 2×2"):
    st.code(table_sql, language="sql")
    st.code(cells_sql, language="sql")
