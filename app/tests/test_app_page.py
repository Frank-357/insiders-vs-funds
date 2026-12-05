"""Runs the whole page with Streamlit's AppTest; db.run_query is replaced, so no Snowflake connection."""

import datetime as dt
from pathlib import Path

import pytest

pytest.importorskip("streamlit")    # skip, not a collection error, when streamlit is missing
pd = pytest.importorskip("pandas")
from streamlit.testing.v1 import AppTest  # noqa: E402

import db  # noqa: E402
from queries import (  # noqa: E402
    cell_counts_sql,
    flagged_companies_sql,
    flagged_count_sql,
    quarters_sql,
    universe_count_sql,
)

APP_FILE = str(Path(__file__).resolve().parents[1] / "streamlit_app.py")

FLAGGED = pd.DataFrame({
    "issuer_cik": ["0000000001", "0000000002", "0000000003"],
    "ticker": ["AAA", "BBB", "CCC"],
    "company_name": ["AAA Corp", "BBB Inc", "CCC Holdings"],
    "n_insider_sellers": [3, 4, 7],
    "insider_signal_date": [dt.date(2025, 8, 1), dt.date(2025, 9, 2), dt.date(2025, 7, 15)],
    "n_holders_prev": [40, 120, 15],
    "n_holders": [50, 140, 20],
    "holder_growth_pct": [0.25, 1 / 6, 1 / 3],
    "holder_growth_pctile": [0.95, 0.88, 0.99],
    "event_date": [dt.date(2025, 11, 14)] * 3,
    "config_version": [2, 2, 2],
})
# 3 + 10 + 20 + 3452 = 3485, the universe below.
CELLS = pd.DataFrame({
    "cell": ["nosell_buy", "nosell_nobuy", "sell_buy", "sell_nobuy"],
    "n_companies": [20, 3452, 3, 10],
})
# Another quarter, to see that the picker changes every query.
FLAGGED_Q2 = FLAGGED.iloc[:1].assign(event_date=dt.date(2025, 8, 14))
CELLS_Q2 = pd.DataFrame({"cell": ["nosell_nobuy", "sell_buy"], "n_companies": [99, 1]})


def _fake_run_query(n_flagged_in_sql=3, quarters=("2025Q3", "2025Q2"), cells=CELLS):
    results = {
        quarters_sql(): pd.DataFrame({"quarter": list(quarters)}),
        flagged_companies_sql("2025Q3"): FLAGGED,
        flagged_count_sql("2025Q3"): pd.DataFrame({"n_flagged": [n_flagged_in_sql]}),
        universe_count_sql("2025Q3"): pd.DataFrame({"n_universe": [3485]}),
        cell_counts_sql("2025Q3"): cells,
        flagged_companies_sql("2025Q2"): FLAGGED_Q2,
        flagged_count_sql("2025Q2"): pd.DataFrame({"n_flagged": [1]}),
        universe_count_sql("2025Q2"): pd.DataFrame({"n_universe": [100]}),
        cell_counts_sql("2025Q2"): CELLS_Q2,
    }
    return lambda sql: results[sql].copy()


def _run(monkeypatch, **kwargs):
    monkeypatch.setattr(db, "run_query", _fake_run_query(**kwargs))
    at = AppTest.from_file(APP_FILE, default_timeout=60).run()
    assert not at.exception, at.exception
    return at


def _two_by_two(at):
    return at.table[0].value


def test_page_shows_the_flagged_companies(monkeypatch):
    at = _run(monkeypatch)
    assert at.title[0].value == "Flagged companies · 2025Q3"
    assert [m.value for m in at.metric] == ["3", "3,485"]
    assert len(at.dataframe[0].value) == 3
    assert "Event date 2025-11-14" in at.caption[2].value
    assert "signal config version 2" in at.caption[2].value


def test_page_shows_the_two_by_two(monkeypatch):
    at = _run(monkeypatch)
    grid = _two_by_two(at)
    assert list(grid.index) == ["Insiders selling", "Insiders not selling"]
    assert list(grid.columns) == ["Funds buying", "Funds not buying"]
    assert grid.to_numpy().tolist() == [[3, 10], [20, 3452]]    # A B / C D


def test_a_cell_with_no_companies_shows_zero(monkeypatch):
    at = _run(monkeypatch, cells=CELLS[CELLS["cell"] != "sell_nobuy"])
    assert _two_by_two(at).loc["Insiders selling", "Funds not buying"] == 0
    # The four cells no longer add up to the universe, and the Check says so.
    assert at.expander[0].label == "Check ❌ 3/4 numbers on this page match SQL"


def test_quarter_picker_opens_on_the_check_in_quarter_and_switches(monkeypatch):
    at = _run(monkeypatch)
    picker = at.sidebar.selectbox[0]
    assert picker.label == "Quarter"
    assert picker.options == ["2025Q3", "2025Q2"]
    assert picker.value == "2025Q3"
    picker.set_value("2025Q2").run()
    assert not at.exception
    assert at.title[0].value == "Flagged companies · 2025Q2"
    assert [m.value for m in at.metric] == ["1", "100"]
    assert _two_by_two(at).to_numpy().tolist() == [[1, 0], [0, 99]]
    assert at.expander[0].label == "Check ✅ 4/4 numbers on this page match SQL"


def test_without_the_check_in_quarter_the_page_opens_on_the_newest(monkeypatch):
    at = _run(monkeypatch, quarters=("2025Q2",))
    assert at.sidebar.selectbox[0].value == "2025Q2"
    assert at.title[0].value == "Flagged companies · 2025Q2"


def test_an_empty_view_stops_with_a_warning(monkeypatch):
    at = _run(monkeypatch, quarters=())
    assert at.warning[0].value == "MART.SIGNAL_EVENT_V has no rows: no quarter to show."
    assert not at.metric and not at.title


def test_a_malformed_quarter_from_the_view_never_reaches_sql(monkeypatch):
    # The picker's values come from the view, but they still pass the format check before any SQL.
    bad = "2025Q3' OR '1'='1"
    fake, seen = _fake_run_query(quarters=(bad,)), []
    monkeypatch.setattr(db, "run_query", lambda sql: seen.append(sql) or fake(sql))
    at = AppTest.from_file(APP_FILE, default_timeout=60).run()
    assert at.exception and "quarter must look like 2025Q3" in at.exception[0].message
    assert seen == [quarters_sql()]


def test_check_expander_passes_when_numbers_match(monkeypatch):
    at = _run(monkeypatch)
    assert at.expander[0].label == "Check ✅ 4/4 numbers on this page match SQL"
    # Each number's SQL is on the page, followed by the SQL behind the table and the 2x2.
    q = "2025Q3"
    assert [c.value for c in at.code] == [
        flagged_count_sql(q), universe_count_sql(q), flagged_count_sql(q), universe_count_sql(q),
        flagged_companies_sql(q), cell_counts_sql(q),
    ]


def test_check_expander_flags_a_mismatch(monkeypatch):
    at = _run(monkeypatch, n_flagged_in_sql=4)
    # The table has 3 rows and cell A says 3; the count SQL says 4, so both of those checks fail.
    assert at.expander[0].label == "Check ❌ 2/4 numbers on this page match SQL"
    assert any("❌" in m.value and "SQL returns `4`" in m.value for m in at.markdown)
