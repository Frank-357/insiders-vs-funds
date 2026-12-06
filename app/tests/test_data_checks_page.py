"""Runs the data checks page with Streamlit's AppTest; db.run_query is replaced, so no Snowflake connection."""

import datetime as dt
from pathlib import Path

import pytest

pytest.importorskip("streamlit")    # skip, not a collection error, when streamlit is missing
pd = pytest.importorskip("pandas")
from streamlit.testing.v1 import AppTest  # noqa: E402

import db  # noqa: E402
from data_checks import (  # noqa: E402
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
from queries import QUARTER  # noqa: E402

PAGE_FILE = str(Path(__file__).resolve().parents[1] / "pages" / "2_Data_checks.py")

BATCH_07 = dt.datetime(2026, 12, 1, 8, 28, 7)
BATCH_3WAY = dt.datetime(2026, 11, 30, 22, 53, 23)
BATCH_OLD = dt.datetime(2026, 11, 27, 0, 14, 38)
LAYERS = pd.DataFrame({
    "layer": ["1 SEC file -> RAW (rows)", "4 NYSE calendar vs SPY (days)", "5 SEC file -> Cloud SQL (rows)"],
    "n_checks": [10, 1, 5],
    "n_match": [10, 0, 5],
    "n_diff": [0, 1, 0],
    "oldest_at_utc": [BATCH_OLD, BATCH_07, BATCH_3WAY],
    "newest_at_utc": [BATCH_07, BATCH_07, BATCH_3WAY],
})
DIFFS = pd.DataFrame({
    "layer": ["4 NYSE calendar vs SPY (days)"],
    "check_name": ["4 NYSE calendar vs SPY (days) | days SPY has a price vs NYSE trading days"],
    "source_value": [2095.0],
    "warehouse_value": [2096.0],
    "difference": [1.0],
    "checked_at_utc": [BATCH_07],
})
BATCH_RENAMED = dt.datetime(2026, 12, 2, 7, 50, 19)
RETIRED = pd.DataFrame({   # check names the newest run of their layer no longer writes (12/6 page: 7 DIFFs)
    "layer": ["2 RAW -> STAGING (rows)", "2 RAW -> STAGING (rows)"],
    "check_name": ["2 RAW -> STAGING (rows) | cloudsql/live/SUBMISSION -> (none)",
                   "2 RAW -> STAGING (rows) | form345/2025q3/SUBMISSION -> FILING"],
    "result": ["DIFF", "MATCH"],
    "source_value": [317.0, 35457.0],
    "warehouse_value": [None, 35457.0],
    "checked_at_utc": [BATCH_RENAMED, BATCH_OLD],
})
COVERAGE = pd.DataFrame({   # the SQL returns the measures in any order
    "measure": ["cusips", "holding_rows", "form4_issuers", "holding_value_usd"],
    "n_covered": [75, 800, 30, 9_000],
    "n_total": [100, 1_000, 40, 10_000],
})
CATEGORIES = pd.DataFrame({
    "category": ["common", "etf_fund", NO_ID_MAP, "adr"],
    "n_cusips": [50, 30, 10, 10],
    "n_with_cik": [50, 15, 0, 10],
})
EMPTY_QUARTER = COVERAGE.assign(n_covered=0, n_total=0)   # what the SQL gives for a quarter with no 13F rows


def _fake_run_query(n_unequal_in_sql=1, diffs=DIFFS, layers=LAYERS, retired=RETIRED, coverage=COVERAGE,
                    categories=CATEGORIES):
    checks = coverage_check_sqls(QUARTER)
    covered = coverage.set_index("measure")
    results = {
        recon_layers_sql(): layers,
        recon_diffs_sql(): diffs,
        recon_retired_sql(): retired,
        recon_retired_count_sql(): pd.DataFrame({"n_retired": [len(retired)]}),
        recon_check_count_sql(): pd.DataFrame({"n_checks": [int(layers["n_checks"].sum())]}),
        recon_equal_count_sql(): pd.DataFrame({"n_equal": [int(layers["n_match"].sum())]}),
        recon_unequal_count_sql(): pd.DataFrame({"n_unequal": [n_unequal_in_sql]}),
        id_map_coverage_sql(QUARTER): coverage,
        id_map_categories_sql(QUARTER): categories,
    }
    for key, (covered_sql, total_sql) in checks.items():
        results[covered_sql] = pd.DataFrame({"n_covered": [covered.at[key, "n_covered"]]})
        results[total_sql] = pd.DataFrame({"n_total": [covered.at[key, "n_total"]]})
    return lambda sql: results[sql].copy()


def _run(monkeypatch, **kwargs):
    monkeypatch.setattr(db, "run_query", _fake_run_query(**kwargs))
    at = AppTest.from_file(PAGE_FILE, default_timeout=60).run()
    assert not at.exception, at.exception
    return at


def _check_expander(at):
    (expander,) = [e for e in at.expander if e.label.startswith("Check ")]
    return expander


def test_page_shows_each_layer_with_its_oldest_and_newest_check(monkeypatch):
    at = _run(monkeypatch)
    assert at.title[0].value == "Data checks"
    assert [h.value for h in at.header] == ["Reconciliation checks", "id_map coverage · 2025Q3"]
    assert [m.value for m in at.metric] == ["16", "15", "1"]
    layers, diffs = at.dataframe[0].value, at.dataframe[1].value
    assert list(layers["layer"]) == list(LAYERS["layer"])
    assert list(layers["oldest_at_utc"]) == list(LAYERS["oldest_at_utc"])
    assert list(layers["newest_at_utc"]) == list(LAYERS["newest_at_utc"])
    assert list(diffs["check_name"]) == list(DIFFS["check_name"])
    assert list(diffs["checked_at_utc"]) == list(DIFFS["checked_at_utc"])


def test_retired_checks_are_listed_apart_and_not_counted(monkeypatch):
    # 12/6: the page counted 7 DIFFs of layer 2 check names 07 no longer writes. Retired checks are only in
    # their own expander; the metrics and the DIFF table come from the checks still written.
    at = _run(monkeypatch)
    assert [m.value for m in at.metric] == ["16", "15", "1"]
    assert at.expander[0].label == "Retired checks: 2 no longer written, not counted above (1 of them DIFF on their last row)"
    retired = at.dataframe[2].value
    assert list(retired["check_name"]) == list(RETIRED["check_name"])
    assert list(retired["result"]) == ["DIFF", "MATCH"]
    assert RETIRED["check_name"][0] not in list(at.dataframe[1].value["check_name"])


def test_coverage_table_is_in_the_measure_order(monkeypatch):
    at = _run(monkeypatch)
    coverage = at.dataframe[3].value
    assert list(coverage["measure"]) == [
        "13F holdings tied to an issuer CIK",
        "13F holding value tied to an issuer CIK (USD)",
        "13F CUSIPs tied to an issuer CIK",
        "Form 4 issuers tied to a 13F CUSIP",
    ]
    assert list(coverage["covered"]) == [800, 9_000, 75, 30]
    assert list(coverage["total"]) == [1_000, 10_000, 100, 40]
    assert list(coverage["share"]) == [0.8, 0.9, 0.75, 0.75]
    categories = at.dataframe[4].value
    assert list(categories["category"]) == list(CATEGORIES["category"])
    assert list(categories["share"]) == [1.0, 0.5, 0.0, 1.0]


def test_value_weighted_row_carries_the_13f_value_unit_caveat(monkeypatch):
    # CLO-118 (plan B, 12/4): value_usd is a known data issue, so the value-weighted row says so, in its own
    # "one unit" text and in a note right below the coverage table, and the other rows do not.
    at = _run(monkeypatch)
    coverage = at.dataframe[3].value.set_index("measure")
    value_row = "13F holding value tied to an issuer CIK (USD)"
    assert "not an exact dollar amount" in coverage.at[value_row, "one_row"]
    assert "see the note below the table" in coverage.at[value_row, "one_row"]
    assert not coverage.drop(index=value_row)["one_row"].str.contains("not an exact dollar amount").any()
    (note,) = [c.value for c in at.caption if c.value.startswith(value_row + ":")]
    assert "CLO-118" in note and "only indicative" in note
    # The page's quarter is filed after the 2023-01-03 switch, so the note names that direction for it.
    assert QUARTER >= "2023Q1", "the note says all of QUARTER's filings came after the 2023-01-03 switch"
    assert f"All {QUARTER} filings came after the switch" in note and "about 1,000 times too small" in note
    assert "(not in this quarter)" in note
    assert "`docs/data_sources.md`, section 2 (13F)" in note
    # The note sits between the coverage table and the category table.
    captions = [c.value for c in at.caption]
    assert captions.index(note) == captions.index(next(c for c in captions if c.startswith("The quarter's 13F CUSIPs"))) - 1


def test_check_expander_passes_when_numbers_match(monkeypatch):
    at = _run(monkeypatch)
    assert _check_expander(at).label == "Check ✅ 15/15 numbers on this page match SQL"
    shown = [c.value for c in at.code]
    assert recon_equal_count_sql() in shown and recon_unequal_count_sql() in shown
    assert recon_retired_count_sql() in shown
    # The SQL behind the tables comes last.
    assert shown[-5:] == [recon_layers_sql(), recon_diffs_sql(), recon_retired_sql(), id_map_coverage_sql(QUARTER),
                          id_map_categories_sql(QUARTER)]


def test_check_expander_flags_a_mismatch(monkeypatch):
    # The values say 2 checks differ, the result column only 1: both DIFF checks fail.
    at = _run(monkeypatch, n_unequal_in_sql=2)
    assert _check_expander(at).label == "Check ❌ 13/15 numbers on this page match SQL"
    assert sum("❌" in m.value and "SQL returns `2`" in m.value for m in at.markdown) == 2


def test_no_diff(monkeypatch):
    layers = LAYERS.assign(n_match=LAYERS["n_checks"], n_diff=0)
    at = _run(monkeypatch, n_unequal_in_sql=0, diffs=DIFFS.iloc[0:0], layers=layers)
    assert at.success[0].value == "No check still written is DIFF."
    assert [m.value for m in at.metric] == ["16", "16", "0"]
    assert _check_expander(at).label == "Check ✅ 15/15 numbers on this page match SQL"


def test_no_retired_check(monkeypatch):
    at = _run(monkeypatch, retired=RETIRED.iloc[0:0])
    assert at.expander[0].label == "Retired checks: 0 no longer written, not counted above (0 of them DIFF on their last row)"
    assert _check_expander(at).label == "Check ✅ 15/15 numbers on this page match SQL"


def test_a_quarter_without_13f_rows_still_renders(monkeypatch):
    # PR #76 review item 4: the SQL gives 0 (COALESCE), and the page shows 0 / 0 instead of stopping.
    at = _run(monkeypatch, coverage=EMPTY_QUARTER, categories=CATEGORIES.iloc[0:0])
    coverage = at.dataframe[3].value
    assert list(coverage["covered"]) == [0, 0, 0, 0] and list(coverage["total"]) == [0, 0, 0, 0]
    assert _check_expander(at).label == "Check ✅ 15/15 numbers on this page match SQL"
