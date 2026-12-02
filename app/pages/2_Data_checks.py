"""CLO-84 · Data checks: the reconciliation checks in OPS.RECON_CHECK and the id_map coverage.

Run from the repo root:  streamlit run app/streamlit_app.py   (this page is in the sidebar; setup: app/README.md)
Reads OPS.RECON_CHECK, the P8 check table (snowflake/07_recon_checks.sql; CLO-66, CLO-67, CLO-68), and
for the coverage MART.DIM_SECURITY, FACT_FUND_HOLDING, FACT_INSIDER_TXN and DIM_DATE (snowflake/05_mart.sql).
"""

import pandas as pd
import streamlit as st

import db
from check import Check, render_check_expander
from data_checks import (
    COVERAGE_MEASURES,
    coverage_check_sqls,
    id_map_categories_sql,
    id_map_coverage_sql,
    recon_check_count_sql,
    recon_diffs_sql,
    recon_equal_count_sql,
    recon_layers_sql,
    recon_unequal_count_sql,
)
from queries import QUARTER

st.set_page_config(page_title="Data checks · Insiders vs. funds", layout="wide")

st.title("Data checks")


def _sql_number(sql: str) -> int:
    return int(db.run_query(sql).iloc[0, 0])


# ---- Reconciliation checks -------------------------------------------------------------------
st.header("Reconciliation checks")
st.caption(
    "OPS.RECON_CHECK, the P8 check table: one row per check per run, MATCH when the source number equals "
    "the warehouse number, otherwise DIFF (a missing number is DIFF). A check's layer is the part of its "
    "name before ' | '. The rows one run writes are a batch and share one checked_at_utc. "
    "snowflake/07_recon_checks.sql writes its layers in one batch and the Form 4 three-way check (CLO-68) "
    "writes its layers in another, so each layer below is its own newest batch."
)

layers_sql, diffs_sql = recon_layers_sql(), recon_diffs_sql()
layers = db.run_query(layers_sql)
diffs = db.run_query(diffs_sql)
n_checks, n_match, n_diff = (int(layers[c].sum()) for c in ("n_checks", "n_match", "n_diff"))

col_checks, col_match, col_diff = st.columns(3)
col_checks.metric("Checks in the newest batches", f"{n_checks:,}")
col_match.metric("MATCH", f"{n_match:,}")
col_diff.metric("DIFF", f"{n_diff:,}")

st.dataframe(
    layers,
    hide_index=True,
    column_config={
        "layer": st.column_config.TextColumn("Layer"),
        "checked_at_utc": st.column_config.DatetimeColumn("Newest batch (UTC)"),
        "n_checks": st.column_config.NumberColumn("Checks"),
        "n_match": st.column_config.NumberColumn("MATCH"),
        "n_diff": st.column_config.NumberColumn("DIFF"),
    },
)

st.subheader("DIFF checks")
if diffs.empty:
    st.success("No DIFF in the newest batches.")
else:
    st.caption(
        "Difference = warehouse value − source value. When a DIFF is expected, its check name says why "
        "(see also snowflake/07_recon_checks.sql)."
    )
    st.dataframe(
        diffs,
        hide_index=True,
        column_config={
            "layer": st.column_config.TextColumn("Layer"),
            "check_name": st.column_config.TextColumn("Check"),
            "source_value": st.column_config.NumberColumn("Source", format="localized"),
            "warehouse_value": st.column_config.NumberColumn("Warehouse", format="localized"),
            "difference": st.column_config.NumberColumn("Difference", format="localized"),
            "checked_at_utc": st.column_config.DatetimeColumn("Batch (UTC)"),
        },
    )

# ---- id_map coverage -------------------------------------------------------------------------
st.header(f"id_map coverage · {QUARTER}")
st.caption(
    "How much of the 13F side and of the Form 4 side the CUSIP → issuer CIK mapping (id_map) reaches. "
    "id_map is MART.DIM_SECURITY, the version valid at the quarter end; it has one quarter so far. "
    "Share = covered / total; each row says what one unit of its total is and when it counts as covered."
)

coverage_sql, categories_sql = id_map_coverage_sql(QUARTER), id_map_categories_sql(QUARTER)
coverage = db.run_query(coverage_sql).set_index("measure")
categories = db.run_query(categories_sql)

covered = {m.key: int(coverage.at[m.key, "n_covered"]) for m in COVERAGE_MEASURES}
total = {m.key: int(coverage.at[m.key, "n_total"]) for m in COVERAGE_MEASURES}
table = pd.DataFrame({
    "measure": [m.label for m in COVERAGE_MEASURES],
    "covered": [covered[m.key] for m in COVERAGE_MEASURES],
    "total": [total[m.key] for m in COVERAGE_MEASURES],
    "one_row": [m.one_row for m in COVERAGE_MEASURES],
    "covered_when": [m.covered for m in COVERAGE_MEASURES],
})
table.insert(3, "share", table["covered"] / table["total"])

st.dataframe(
    table,
    hide_index=True,
    column_config={
        "measure": st.column_config.TextColumn("Measure"),
        "covered": st.column_config.NumberColumn("Covered", format="localized"),
        "total": st.column_config.NumberColumn("Total", format="localized"),
        "share": st.column_config.NumberColumn("Share", format="percent"),
        "one_row": st.column_config.TextColumn("One unit of the total is"),
        "covered_when": st.column_config.TextColumn("Covered when"),
    },
)

st.subheader("id_map CUSIPs by category")
st.caption("id_map's own category of each CUSIP; only CUSIPs with an issuer CIK can be tied to a company.")
st.dataframe(
    categories.assign(share=categories["n_with_cik"] / categories["n_cusips"]),
    hide_index=True,
    column_config={
        "category": st.column_config.TextColumn("Category"),
        "n_cusips": st.column_config.NumberColumn("CUSIPs", format="localized"),
        "n_with_cik": st.column_config.NumberColumn("With an issuer CIK", format="localized"),
        "share": st.column_config.NumberColumn("Share", format="percent"),
    },
)

# ---- Check expander --------------------------------------------------------------------------
checks = [
    Check(
        label="Checks in the newest batches (each layer's newest batch found by a GROUP BY join)",
        page_value=n_checks,
        sql=recon_check_count_sql(),
        sql_value=_sql_number(recon_check_count_sql()),
    ),
    Check(
        label="MATCH (recounted from the two values, not from the result column)",
        page_value=n_match,
        sql=recon_equal_count_sql(),
        sql_value=_sql_number(recon_equal_count_sql()),
    ),
    Check(
        label="DIFF (recounted from the two values, not from the result column)",
        page_value=n_diff,
        sql=recon_unequal_count_sql(),
        sql_value=_sql_number(recon_unequal_count_sql()),
    ),
    Check(
        label="Rows in the DIFF table",
        page_value=len(diffs),
        sql=recon_unequal_count_sql(),
        sql_value=_sql_number(recon_unequal_count_sql()),
    ),
]
check_sqls = coverage_check_sqls(QUARTER)
for m in COVERAGE_MEASURES:
    covered_sql, total_sql = check_sqls[m.key]
    checks.append(Check(f"{m.label}: covered", covered[m.key], covered_sql, _sql_number(covered_sql)))
    checks.append(Check(f"{m.label}: total", total[m.key], total_sql, _sql_number(total_sql)))
cusips_covered_sql, cusips_total_sql = check_sqls["id_map_cusips"]
checks.append(Check(
    "id_map CUSIPs, the category table added up",
    int(categories["n_cusips"].sum()), cusips_total_sql, _sql_number(cusips_total_sql),
))
checks.append(Check(
    "id_map CUSIPs with an issuer CIK, the category table added up",
    int(categories["n_with_cik"].sum()), cusips_covered_sql, _sql_number(cusips_covered_sql),
))
render_check_expander(checks)

with st.expander("SQL behind the tables"):
    for query in (layers_sql, diffs_sql, coverage_sql, categories_sql):
        st.code(query, language="sql")
