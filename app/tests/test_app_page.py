"""Runs the whole page with Streamlit's AppTest; db.run_query is replaced, so no Snowflake connection."""

import datetime as dt
from pathlib import Path

import pytest

pytest.importorskip("streamlit")    # skip, not a collection error, when streamlit is missing
pd = pytest.importorskip("pandas")
from streamlit.testing.v1 import AppTest  # noqa: E402

import db  # noqa: E402
from queries import QUARTER, flagged_companies_sql, flagged_count_sql, universe_count_sql  # noqa: E402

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


def _fake_run_query(n_flagged_in_sql):
    results = {
        flagged_companies_sql(QUARTER): FLAGGED,
        flagged_count_sql(QUARTER): pd.DataFrame({"n_flagged": [n_flagged_in_sql]}),
        universe_count_sql(QUARTER): pd.DataFrame({"n_universe": [3485]}),
    }
    return lambda sql: results[sql].copy()


def _run(monkeypatch, n_flagged_in_sql):
    monkeypatch.setattr(db, "run_query", _fake_run_query(n_flagged_in_sql))
    at = AppTest.from_file(APP_FILE, default_timeout=60).run()
    assert not at.exception, at.exception
    return at


def test_page_shows_the_flagged_companies(monkeypatch):
    at = _run(monkeypatch, n_flagged_in_sql=3)
    assert at.title[0].value == "Flagged companies · 2025Q3"
    assert [m.value for m in at.metric] == ["3", "3,485"]
    assert len(at.dataframe[0].value) == 3
    assert "Event date 2025-11-14" in at.caption[1].value
    assert "signal config version 2" in at.caption[1].value


def test_check_expander_passes_when_numbers_match(monkeypatch):
    at = _run(monkeypatch, n_flagged_in_sql=3)
    assert at.expander[0].label == "Check ✅ 2/2 numbers on this page match SQL"
    # Each number's SQL is on the page, followed by the SQL behind the table.
    assert [c.value for c in at.code] == [
        flagged_count_sql(QUARTER), universe_count_sql(QUARTER), flagged_companies_sql(QUARTER),
    ]


def test_check_expander_flags_a_mismatch(monkeypatch):
    at = _run(monkeypatch, n_flagged_in_sql=4)
    assert at.expander[0].label == "Check ❌ 1/2 numbers on this page match SQL"
    assert any("❌" in m.value and "SQL returns `4`" in m.value for m in at.markdown)
