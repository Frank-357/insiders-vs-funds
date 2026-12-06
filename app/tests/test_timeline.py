"""CLO-82 timeline: the SQL builders, the rules read from config/signals.yaml, data shaping and the chart."""

import datetime as dt
import math

import pytest

pd = pytest.importorskip("pandas")    # pandas and altair come with streamlit (requirements.txt)
pytest.importorskip("altair")

from queries import (  # noqa: E402
    DEFAULT_TICKER,
    TimelineRules,
    company_matches_sql,
    holder_count_sql,
    holders_sql,
    insider_sale_count_sql,
    insider_sales_sql,
    load_signal_config,
    normalize_ticker,
    price_days_sql,
    price_sql,
)
from timeline import PLAN_NO, PLAN_YES, sales_by_day, timeline_chart  # noqa: E402

CIK, CUSIP = "0001018724", "023135106"
RULES = TimelineRules.from_config(load_signal_config())


def test_rules_come_from_signals_yaml():
    # The page shows the signals' own definitions; these are the values in config/signals.yaml v5.
    assert RULES == TimelineRules(
        form_types=("4", "4/A"),
        transaction_codes=("S",),
        roles=("officer", "director"),
        security_categories=("common",),
        include_unknown_if_mapped=True,
        require_cusip_check_digit=True,
        disclosure_lag_days=45,
        require_positive_shares=True,
    )
    assert DEFAULT_TICKER == "AMZN"


def _config(version, **fund_buying):
    config = load_signal_config()
    fund = {k: v for k, v in config["fund_buying"].items() if k != "require_positive_shares"}
    return {**config, "version": version, "fund_buying": {**fund, **fund_buying}}


@pytest.mark.parametrize("version, fund_buying, expected", [
    (5, {"require_positive_shares": True}, True),
    (5, {"require_positive_shares": False}, False),
    (4, {}, False),                                   # v4 and earlier: missing = the old rule, 0-share rows count
    (3, {"require_positive_shares": True}, True),
])
def test_require_positive_shares_is_read_as_the_spec_says(version, fund_buying, expected):
    # docs/signal_spec.md 3.2 (12/4, Frank), the same rule as 06's -20007 check.
    assert TimelineRules.from_config(_config(version, **fund_buying)).require_positive_shares is expected


@pytest.mark.parametrize("version, fund_buying", [
    (5, {}),                                          # required from v5
    (5, {"require_positive_shares": "true"}),         # not a boolean, in any version
    (4, {"require_positive_shares": 1}),
    (4, {"require_positive_shares": None}),
])
def test_require_positive_shares_missing_or_not_boolean_stops(version, fund_buying):
    with pytest.raises(ValueError):
        TimelineRules.from_config(_config(version, **fund_buying))


@pytest.mark.parametrize("raw, ticker", [("amzn", "AMZN"), (" AMZN ", "AMZN"), ("brk.b", "BRK.B"), ("BF-B", "BF-B")])
def test_ticker_is_trimmed_and_upper_cased(raw, ticker):
    assert normalize_ticker(raw) == ticker


@pytest.mark.parametrize("bad", ["", "   ", "AMZN'; DROP", "A B", "TOOLONGTICKER", ".AMZN", None, 7])
def test_bad_tickers_are_refused(bad):
    with pytest.raises(ValueError):
        normalize_ticker(bad)
    if isinstance(bad, str):
        with pytest.raises(ValueError):
            company_matches_sql(bad)


@pytest.mark.parametrize("bad_cik", ["1018724", "000101872X", "0001018724' OR '1'='1", 1018724])
def test_cik_must_be_ten_digits(bad_cik):
    for build in (insider_sales_sql, insider_sale_count_sql, holders_sql):
        with pytest.raises(ValueError):
            build(bad_cik, RULES)


@pytest.mark.parametrize("bad_cusip", ["02313510", "023135106'", "023135106X"])
def test_cusip_must_be_nine_characters(bad_cusip):
    for build in (price_sql, price_days_sql):
        with pytest.raises(ValueError):
            build(bad_cusip)


def test_ticker_matches_id_map_and_price_table_forms():
    sql = company_matches_sql("brk.b")
    assert "(s.ticker = 'BRK.B' OR s.price_ticker = 'BRK.B')" in sql
    assert "GROUP BY s.issuer_cik, s.cusip, c.name" in sql
    assert "c.is_current" in sql


def test_price_uses_the_ticker_valid_on_each_day():
    # spec 5.4: a ticker is joined only while DIM_SECURITY gives it to this CUSIP.
    for sql in (price_sql(CUSIP), price_days_sql(CUSIP)):
        assert "p.date >= s.valid_from AND p.date < s.valid_to" in sql
        assert "p.ticker = s.price_ticker" in sql
        assert f"WHERE s.cusip = '{CUSIP}'" in sql
    assert "COUNT(DISTINCT p.date)" in price_days_sql(CUSIP)


def test_sales_table_and_count_use_the_same_line_filter():
    table, count = insider_sales_sql(CIK, RULES), insider_sale_count_sql(CIK, RULES)
    for clause in (
        f"t.issuer_cik = '{CIK}'",
        "t.document_type IN ('4', '4/A')",
        "t.table_kind = 'N'",
        "t.transaction_code IN ('S')",
        "t.is_current_version",
        "(b.is_officer OR b.is_director)",
    ):
        assert clause in table
        assert clause in count
    # 10b5-1 sales are shown and flagged, not dropped; the x position is the original filing date.
    assert "t.is_10b5_1," in table and "NOT t.is_10b5_1" not in table
    assert "t.root_filing_date AS public_date" in table
    # numbers are the latest version: lines a later 4/A changed or added are marked (Frank, #67)
    assert "t.filing_date > t.root_filing_date AS corrected_later" in table


def test_roles_must_be_officer_or_director():
    rules = TimelineRules(**{**RULES.__dict__, "roles": ("officer", "ten_percent_owner")})
    with pytest.raises(ValueError):
        insider_sales_sql(CIK, rules)
    only_directors = TimelineRules(**{**RULES.__dict__, "roles": ("director",)})
    assert "(b.is_director)" in insider_sales_sql(CIK, only_directors)


def test_holders_are_counted_point_in_time_over_eligible_cusips():
    sql = holders_sql(CIK, RULES)
    assert "COUNT(DISTINCT h.fund_cik)" in sql
    assert "JOIN eligible e ON e.security_sk = h.security_sk" in sql     # version valid at the quarter end
    assert "s.category IN ('common')" in sql
    assert "s.category = 'unknown'" in sql and "PFD|PREF|NOTE|BOND|DEBT|WT|WARRANT|RIGHT|UNIT|ETF|FUND" in sql
    assert "s.check_digit_ok IS DISTINCT FROM FALSE" in sql
    assert "DATEADD(day, 45, q.period_end_date)" in sql and "d.is_trading_day" in sql


def test_holders_count_only_positive_shares_under_v5():
    # signals.yaml v5 (CLO-119): a 13F row with 0 shares is not a holder, in the chart and in its check.
    assert "WHERE h.shares > 0\n  GROUP BY h.quarter" in holders_sql(CIK, RULES)
    assert holder_count_sql(CIK, "2025Q3", RULES).endswith("  )\n  AND h.shares > 0")
    old_rule = TimelineRules(**{**RULES.__dict__, "require_positive_shares": False})
    for sql in (holders_sql(CIK, old_rule), holder_count_sql(CIK, "2025Q3", old_rule)):
        assert "shares" not in sql


def test_holder_eligibility_follows_the_universe_switches():
    strict = TimelineRules(**{**RULES.__dict__, "include_unknown_if_mapped": False, "require_cusip_check_digit": False})
    sql = holders_sql(CIK, strict)
    assert "s.category IN ('common')" in sql
    assert "'unknown'" not in sql and "check_digit_ok" not in sql


def test_holder_check_counts_one_quarter_with_the_same_securities():
    sql = holder_count_sql(CIK, "2025Q3", RULES)
    assert "h.quarter = '2025Q3'" in sql and "COUNT(DISTINCT h.fund_cik)" in sql
    assert "h.security_sk IN (" in sql and "s.check_digit_ok IS DISTINCT FROM FALSE" in sql
    with pytest.raises(ValueError):
        holder_count_sql(CIK, "2025q3", RULES)


# --- shaping and chart ---


def _sales():
    return pd.DataFrame({
        "public_date": [dt.date(2025, 7, 3), dt.date(2025, 7, 3), dt.date(2025, 7, 3), dt.date(2025, 8, 1)],
        "insiders": ["BEZOS JEFFREY P", "BEZOS JEFFREY P", "Jassy Andrew R", "Doe Jane"],
        "shares": [100.0, 50.0, 10.0, 5.0],
        "value_usd": [22000.0, 11000.0, 2200.0, None],   # price only in a footnote on the last line
        "is_10b5_1": [True, True, False, False],
        "accession": ["a1", "a1", "a2", "a3"],
        "corrected_later": [True, False, None, False],   # None: no filing_date and no accepted_at_utc (CLO-47)
    })


def test_sales_by_day_sums_per_date_and_plan():
    out = sales_by_day(_sales())
    assert list(out.columns) == ["public_date", "plan", "n_lines", "n_corrected", "shares", "value_usd", "insiders"]
    assert len(out) == 3
    plan = out[(out["public_date"] == pd.Timestamp("2025-07-03")) & (out["plan"] == PLAN_YES)].iloc[0]
    assert (plan["n_lines"], plan["n_corrected"], plan["shares"], plan["value_usd"]) == (2, 1, 150.0, 33000.0)
    assert plan["insiders"] == "BEZOS JEFFREY P"
    no_plan = out[(out["public_date"] == pd.Timestamp("2025-07-03")) & (out["plan"] == PLAN_NO)].iloc[0]
    assert no_plan["insiders"] == "Jassy Andrew R"
    assert no_plan["n_corrected"] == 0


def test_a_day_without_any_price_has_no_value_not_zero():
    out = sales_by_day(_sales())
    last = out[out["public_date"] == pd.Timestamp("2025-08-01")].iloc[0]
    assert math.isnan(last["value_usd"]) and last["shares"] == 5.0


def test_sales_by_day_of_no_sales_is_empty():
    assert sales_by_day(_sales().iloc[0:0]).empty


def test_chart_has_three_panels_on_one_shared_time_axis():
    prices = pd.DataFrame({"date": [dt.date(2025, 7, 1), dt.date(2025, 7, 2)], "ticker": ["AMZN"] * 2,
                           "close_adj_usd": [220.65, 220.0]})
    holders = pd.DataFrame({"quarter": ["2025Q3"], "period_end_date": [dt.date(2025, 9, 30)],
                            "public_date": [dt.date(2025, 11, 14)], "n_funds": [5295], "cusips": ["023135106"]})
    spec = timeline_chart(prices, sales_by_day(_sales()), holders).to_dict()
    assert len(spec["vconcat"]) == 3
    assert spec["resolve"]["scale"]["x"] == "shared"
    y_titles = [p["encoding"]["y"].get("title") for p in spec["vconcat"]]
    assert y_titles == ["Adjusted close (USD)", None, "13F funds holding (count)"]
    assert spec["vconcat"][1]["encoding"]["size"]["title"] == "Value sold (USD)"
    assert all(p["encoding"]["x"]["field"] == "date" for p in spec["vconcat"])


def test_chart_draws_with_empty_series():
    empty_prices = pd.DataFrame(columns=["date", "ticker", "close_adj_usd"])
    empty_holders = pd.DataFrame(columns=["quarter", "period_end_date", "public_date", "n_funds", "cusips"])
    spec = timeline_chart(empty_prices, sales_by_day(_sales().iloc[0:0]), empty_holders).to_dict()
    assert len(spec["vconcat"]) == 3
