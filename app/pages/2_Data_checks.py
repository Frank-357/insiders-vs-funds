"""CLO-84 · Data checks: the reconciliation checks in OPS.RECON_CHECK and the id_map coverage.

Run from the repo root:  streamlit run app/streamlit_app.py   (this page is in the sidebar; setup: app/README.md)
Reads OPS.RECON_CHECK, the P8 check table (snowflake/07_recon_checks.sql; CLO-66, CLO-67, CLO-68), through
MART.RECON_CHECK_V (snowflake/17_recon_check_view.sql), and for the coverage MART.DIM_SECURITY,
FACT_FUND_HOLDING, FACT_INSIDER_TXN and DIM_DATE (snowflake/05_mart.sql).
"""

import pandas as pd
import streamlit as st

import db
from check import Check, render_check_expander
from data_checks import (
    COVERAGE_MEASURES,
    NO_ID_MAP,
    coverage_check_sqls,
    id_map_categories_sql,
    id_map_coverage_sql,
    recon_check_count_sql,
    recon_diffs_sql,
    recon_equal_count_sql,
    recon_layers_sql,
    recon_retired_count_sql,
    recon_retired_sql,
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
    "OPS.RECON_CHECK, the P8 check table (read through MART.RECON_CHECK_V): one row per check per run, "
    "MATCH when the source number equals the warehouse number, otherwise DIFF (a missing number is DIFF). "
    "A check's layer is the part of its name before ' | '. Only checks still written count, each once with "
    "its newest row: in a layer of snowflake/07_recon_checks.sql, the checks of the layer's newest run (07 "
    "writes all of its checks every run); in layers 5 and 6, which the Form 4 three-way check (CLO-68) writes "
    "one quarter at a time, each check's newest row, so those layers can show an oldest and a newest check "
    "time. A check that no run writes any more (renamed, or a period no longer checked) is retired: it is "
    "listed at the end of this section and not counted."
)

layers_sql, diffs_sql, retired_sql = recon_layers_sql(), recon_diffs_sql(), recon_retired_sql()
layers = db.run_query(layers_sql)
diffs = db.run_query(diffs_sql)
retired = db.run_query(retired_sql)
n_checks, n_match, n_diff = (int(layers[c].sum()) for c in ("n_checks", "n_match", "n_diff"))

col_checks, col_match, col_diff = st.columns(3)
col_checks.metric("Checks (still written)", f"{n_checks:,}")
col_match.metric("MATCH", f"{n_match:,}")
col_diff.metric("DIFF", f"{n_diff:,}")

st.dataframe(
    layers,
    hide_index=True,
    column_config={
        "layer": st.column_config.TextColumn("Layer"),
        "n_checks": st.column_config.NumberColumn("Checks"),
        "n_match": st.column_config.NumberColumn("MATCH"),
        "n_diff": st.column_config.NumberColumn("DIFF"),
        "oldest_at_utc": st.column_config.DatetimeColumn("Oldest check (UTC)"),
        "newest_at_utc": st.column_config.DatetimeColumn("Newest check (UTC)"),
    },
)

st.subheader("DIFF checks")
if diffs.empty:
    st.success("No check still written is DIFF.")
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
            "checked_at_utc": st.column_config.DatetimeColumn("Checked (UTC)"),
        },
    )

n_retired = len(retired)
n_retired_diff = int((retired["result"] == "DIFF").sum()) if n_retired else 0
with st.expander(f"Retired checks: {n_retired:,} no longer written, not counted above "
                 f"({n_retired_diff:,} of them DIFF on their last row)"):
    st.caption(
        "Each retired check with its last row: a name that the newest run of its layer no longer writes, "
        "e.g. layer 2's 'cloudsql/live/<table> -> (none)' of 12/2, renamed since. Kept in OPS.RECON_CHECK "
        "for history; its MATCH / DIFF says nothing about the data loaded now."
    )
    st.dataframe(
        retired,
        hide_index=True,
        column_config={
            "layer": st.column_config.TextColumn("Layer"),
            "check_name": st.column_config.TextColumn("Check"),
            "result": st.column_config.TextColumn("Last result"),
            "source_value": st.column_config.NumberColumn("Source", format="localized"),
            "warehouse_value": st.column_config.NumberColumn("Warehouse", format="localized"),
            "checked_at_utc": st.column_config.DatetimeColumn("Last written (UTC)"),
        },
    )

# ---- id_map coverage -------------------------------------------------------------------------
st.header(f"id_map coverage · {QUARTER}")
st.caption(
    "How much of the 13F side and of the Form 4 side the CUSIP → issuer CIK mapping (id_map) reaches. "
    "id_map is MART.DIM_SECURITY; each CUSIP held in the quarter's 13F (MART.FACT_FUND_HOLDING) is taken "
    "with the version its holdings point to, the one valid on the quarter end. "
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
st.caption(   # the {QUARTER} sentence assumes it was filed from 2023-01-03 on (the test checks QUARTER >= 2023Q1)
    "13F holding value tied to an issuer CIK (USD): a known data issue (CLO-118, not fixed). 13F `VALUE` is "
    "not an exact dollar amount. SEC switched it from thousands of dollars to dollars for filings from 2023-01-03, "
    "and `snowflake/05_mart.sql` converts by filing date, but some filers did not follow the rule. "
    f"All {QUARTER} filings came after the switch, so the issue here is filings that still report thousands: "
    "their value_usd is about 1,000 times too small (for some, the share count may be 1,000 times too large "
    "instead). Filings before 2023-01-03 (not in this quarter) can be off the other way: some already reported "
    "dollars and get multiplied by 1,000 again. So this value-weighted share is only indicative. The other three "
    "rows count holdings, CUSIPs and issuers, not value, and are not affected. "
    "Numbers: `docs/data_sources.md`, section 2 (13F), known issues."
)

st.subheader("13F CUSIPs by id_map category")
st.caption(
    "The quarter's 13F CUSIPs by the category of their id_map version; only CUSIPs with an issuer CIK can be "
    f"tied to a company. {NO_ID_MAP}: mostly CUSIPs held by one filer, since id_map lists only the CUSIPs held "
    "by at least 2 13F filers."
)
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
        label="Checks still written (found by a GROUP BY join)",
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
    Check(
        label="Retired checks (check names not among the checks still written)",
        page_value=n_retired,
        sql=recon_retired_count_sql(),
        sql_value=_sql_number(recon_retired_count_sql()),
    ),
]
check_sqls = coverage_check_sqls(QUARTER)
for m in COVERAGE_MEASURES:
    covered_sql, total_sql = check_sqls[m.key]
    checks.append(Check(f"{m.label}: covered", covered[m.key], covered_sql, _sql_number(covered_sql)))
    checks.append(Check(f"{m.label}: total", total[m.key], total_sql, _sql_number(total_sql)))
cusips_covered_sql, cusips_total_sql = check_sqls["cusips"]
checks.append(Check(
    "13F CUSIPs, the category table added up",
    int(categories["n_cusips"].sum()), cusips_total_sql, _sql_number(cusips_total_sql),
))
checks.append(Check(
    "13F CUSIPs with an issuer CIK, the category table added up",
    int(categories["n_with_cik"].sum()), cusips_covered_sql, _sql_number(cusips_covered_sql),
))
render_check_expander(checks)

with st.expander("SQL behind the tables"):
    for query in (layers_sql, diffs_sql, retired_sql, coverage_sql, categories_sql):
        st.code(query, language="sql")
