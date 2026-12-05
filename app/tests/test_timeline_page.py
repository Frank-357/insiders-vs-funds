"""Runs the company timeline page with Streamlit's AppTest; db.run_query is replaced, so no Snowflake connection."""

import datetime as dt
from pathlib import Path

import pytest

pytest.importorskip("streamlit")    # skip, not a collection error, when streamlit is missing
pd = pytest.importorskip("pandas")
from streamlit.testing.v1 import AppTest  # noqa: E402

import db  # noqa: E402
from queries import (  # noqa: E402
    TimelineRules,
    company_matches_sql,
    holder_count_sql,
    holders_sql,
    insider_sale_count_sql,
    insider_sales_sql,
    load_signal_config,
    price_days_sql,
    price_sql,
)

PAGE_FILE = str(Path(__file__).resolve().parents[1] / "pages" / "1_Company_timeline.py")
RULES = TimelineRules.from_config(load_signal_config())
CIK, CUSIP = "0001018724", "023135106"


def _match(cik=CIK, cusip=CUSIP, name="AMAZON COM INC"):
    return {"issuer_cik": cik, "cusip": cusip, "company_name": name, "name_13f": name, "tickers": "AMZN",
            "first_valid_from": dt.date(2025, 7, 1), "last_valid_to": dt.date(9999, 12, 31)}


PRICES = pd.DataFrame({
    "date": [dt.date(2025, 7, 1), dt.date(2025, 7, 2), dt.date(2025, 7, 3)],
    "ticker": ["AMZN"] * 3,
    "close_adj_usd": [220.65, 220.0, 223.05],
    "close_raw_usd": [220.65, 220.0, 223.05],
    "snapshot_date": [dt.date(2026, 11, 27)] * 3,
})
SALES = pd.DataFrame({
    "public_date": [dt.date(2025, 7, 3), dt.date(2025, 7, 3)],
    "transaction_date": [dt.date(2025, 7, 1), dt.date(2025, 7, 1)],
    "filing_date": [dt.date(2025, 7, 3), dt.date(2025, 7, 3)],
    "corrected_later": [False, False],
    "document_type": ["4", "4"],
    "insiders": ["BEZOS JEFFREY P", "Jassy Andrew R"],
    "officer_titles": ["Executive Chair", "President and CEO"],
    "shares": [1000.0, 10.0],
    "price_per_share_usd": [220.0, 220.0],
    "value_usd": [220000.0, 2200.0],
    "is_10b5_1": [True, False],
    "accession": ["a1", "a2"],
    "line_no": [0, 0],
})
HOLDERS = pd.DataFrame({
    "quarter": ["2025Q3"],
    "period_end_date": [dt.date(2025, 9, 30)],
    "public_date": [dt.date(2025, 11, 14)],
    "n_funds": [5295],
    "cusips": ["023135106, 023135906"],
})


def _fake_run_query(matches, n_sale_lines_in_sql=2):
    results = {
        price_sql(CUSIP): PRICES,
        price_days_sql(CUSIP): pd.DataFrame({"n_price_days": [3]}),
        insider_sales_sql(CIK, RULES): SALES,
        insider_sale_count_sql(CIK, RULES): pd.DataFrame({"n_sale_lines": [n_sale_lines_in_sql]}),
        holders_sql(CIK, RULES): HOLDERS,
        holder_count_sql(CIK, "2025Q3", RULES): pd.DataFrame({"n_funds": [5295]}),
    }
    by_ticker = {company_matches_sql(t): rows for t, rows in matches.items()}

    def run_query(sql):
        if sql in by_ticker:
            return pd.DataFrame(by_ticker[sql], columns=list(_match()))
        return results[sql].copy()
    return run_query


def _run(monkeypatch, matches=None, **kwargs):
    monkeypatch.setattr(db, "run_query", _fake_run_query(matches or {"AMZN": [_match()]}, **kwargs))
    at = AppTest.from_file(PAGE_FILE, default_timeout=60).run()
    assert not at.exception, at.exception
    return at


def test_page_opens_on_amzn(monkeypatch):
    at = _run(monkeypatch)
    assert at.title[0].value == "Company timeline"
    assert at.text_input[0].value == "AMZN"
    assert at.subheader[0].value == "AMZN · AMAZON COM INC"
    assert [(m.label, m.value) for m in at.metric] == [
        ("Trading days with a price", "3"),
        ("Insider sale lines", "2"),
        ("13F funds holding, 2025Q3", "5,295"),
    ]
    assert "1 of 2 sale lines were under a 10b5-1 plan" in at.caption[2].value
    assert "13F quarters: 2025Q3" in at.caption[2].value
    assert len(at.get("vega_lite_chart")) == 1
    assert [len(d.value) for d in at.dataframe] == [2, 1]
    # signals.yaml v5: the holders table says that 0-share lines are not counted.
    assert any("with more than 0 shares" in c.value for c in at.caption)


def test_check_expander_passes_when_numbers_match(monkeypatch):
    at = _run(monkeypatch)
    assert at.expander[2].label == "Check ✅ 3/3 numbers on this page match SQL"
    # The three checks' SQL, then the SQL behind the chart and tables.
    assert [c.value for c in at.code] == [
        price_days_sql(CUSIP), insider_sale_count_sql(CIK, RULES), holder_count_sql(CIK, "2025Q3", RULES),
        company_matches_sql("AMZN"), price_sql(CUSIP), insider_sales_sql(CIK, RULES), holders_sql(CIK, RULES),
    ]


def test_check_expander_flags_a_mismatch(monkeypatch):
    at = _run(monkeypatch, n_sale_lines_in_sql=3)
    assert at.expander[2].label == "Check ❌ 2/3 numbers on this page match SQL"
    assert any("❌" in m.value and "SQL returns `3`" in m.value for m in at.markdown)


def test_unknown_ticker_stops_with_a_warning(monkeypatch):
    at = _run(monkeypatch, matches={"AMZN": [_match()], "ZZZZ": []})
    at.text_input[0].set_value("zzzz").run()
    assert not at.exception
    assert at.warning[0].value == "No security in MART.DIM_SECURITY has used the ticker ZZZZ."
    assert not at.metric


def test_malformed_ticker_is_refused_before_any_query(monkeypatch):
    at = _run(monkeypatch)
    at.text_input[0].set_value("AMZN'; --").run()
    assert not at.exception
    assert at.error and not at.metric


def test_several_securities_ask_which_one(monkeypatch):
    other = _match(cik="0000000002", cusip="000000002", name="OTHER CO")
    at = _run(monkeypatch, matches={"AMZN": [_match(), other]})
    assert at.selectbox[0].label == "2 securities have used AMZN; pick one"
    assert at.selectbox[0].options[0].startswith("AMAZON COM INC · CIK 0001018724 · CUSIP 023135106")
    assert at.subheader[0].value == "AMZN · AMAZON COM INC"
