"""CLO-78: the price EDA's parameters, SQL building, numbers and report on tiny synthetic aggregates (no Snowflake)."""
import pandas as pd
import pytest

from ingestion.eda import price_eda as eda

CFG = {"version": 9,
       "backtest": {"first_quarter": "2018Q1", "last_quarter": "2018Q2", "checkin_quarter": "2018Q2"},
       "fund_buying": {"disclosure_lag_days": 41},
       "universe": {"require_form345_lookback_quarters": 3},
       "returns": {"windows_trading_days": [10, 20], "exit_price_lookback_days": 2,
                   "price_variable": "post-market_close_adjusted"}}


def test_params_from_config():
    p = eda.params_from_config(CFG)
    assert p == {"first_q": "2018Q1", "last_q": "2018Q2", "checkin_q": "2018Q2", "lag": 41, "lookback_q": 3,
                 "windows": [10, 20], "exit_lookback": 2, "price_variable": "post-market_close_adjusted",
                 "config_version": 9}
    bad = {**CFG, "backtest": {**CFG["backtest"], "first_quarter": "2018-Q1"}}
    with pytest.raises(ValueError):
        eda.params_from_config(bad)


def test_repo_config_loads():
    p = eda.load_params()
    assert p["windows"] and p["lag"] > 0 and p["first_q"] <= p["checkin_q"] <= p["last_q"]


def test_build_sql_takes_values_from_config():
    setup, queries = eda.build_sql(eda.params_from_config(CFG))
    assert list(queries) == eda.CSV_NAMES
    text = "\n".join(setup + list(queries.values()))
    for name in ("%(lag)s", "%(lookback_q)s", "%(first_q)s", "%(last_q)s", "%(checkin_q)s", "%(exit_lookback)s",
                 "%(price_variable)s"):
        assert name in text
    assert "VALUES (10), (20)" in queries["truncation"]
    assert "DATEADD(day, %(lag)s, q.q_end)" in setup[1]  # the lag is bound, never written into the SQL
    assert all("TEMPORARY TABLE" in s for s in setup)  # nothing permanent is created
    assert "'\\\\1.\\\\2'" in setup[2]                 # BF-B -> BF.B, as 04_price_snapshot.sql


def aggregates() -> dict[str, pd.DataFrame]:
    return {
        "source": pd.DataFrame([{"first_date": "2018-05-01", "last_date": "2018-12-31", "n_tickers": 10,
                                 "n_rows": 1000, "n_dates": 168, "n_nyse_days": 169,
                                 "missing_nyse_days": "2018-07-02", "queried_on_utc": "2019-03-31"}]),
        "source_gaps": pd.DataFrame([
            {"kind": "other", "n_tickers": 2, "n_priced_days": 200, "n_missing_days": 0, "n_gaps": 0,
             "n_tickers_with_gap": 0, "gaps_1_5": 0},
            {"kind": "stock", "n_tickers": 8, "n_priced_days": 900, "n_missing_days": 100, "n_gaps": 20,
             "n_tickers_with_gap": 4, "gaps_1_5": 15}]),
        "coverage": pd.DataFrame([
            {"quarter": "2018Q1", "event_date": "2018-05-15", "entry_date": "2018-05-16", "n_companies": 100,
             "priced": 70, "gap_at_entry": 5, "not_trading_at_entry": 10, "ticker_not_in_prices": 10, "no_ticker": 5},
            {"quarter": "2018Q2", "event_date": "2018-08-14", "entry_date": "2018-08-15", "n_companies": 100,
             "priced": 80, "gap_at_entry": 5, "not_trading_at_entry": 5, "ticker_not_in_prices": 5, "no_ticker": 5}]),
        "entry_late": pd.DataFrame([{"quarter": "2018Q1", "days_late": 1, "n": 4},
                                    {"quarter": "2018Q1", "days_late": 2, "n": 3},
                                    {"quarter": "2018Q2", "days_late": 7, "n": 2},
                                    {"quarter": "2018Q2", "days_late": None, "n": 1}]),
        "gap_lengths": pd.DataFrame([
            {"gap_len": "1", "min_gap": 1, "n_gaps": 60, "missing_days": 60, "n_tickers": 5},
            {"gap_len": "2", "min_gap": 2, "n_gaps": 20, "missing_days": 40, "n_tickers": 3},
            {"gap_len": "6-10", "min_gap": 7, "n_gaps": 15, "missing_days": 105, "n_tickers": 2},
            {"gap_len": ">60", "min_gap": 70, "n_gaps": 5, "missing_days": 400, "n_tickers": 2}]).assign(
                n_tickers_all=9, n_priced_days_all=5000, n_tickers_with_gap=6),
        "truncation": pd.DataFrame([
            {"quarter": "2018Q1", "n_days": 10, "n_priced": 70, "beyond_data": 0, "ended_before_exit": 3,
             "of_which_renamed": 1, "gap_at_exit": 1},
            {"quarter": "2018Q1", "n_days": 20, "n_priced": 70, "beyond_data": 0, "ended_before_exit": 6,
             "of_which_renamed": 1, "gap_at_exit": 1},
            {"quarter": "2018Q2", "n_days": 10, "n_priced": 80, "beyond_data": 0, "ended_before_exit": 2,
             "of_which_renamed": 0, "gap_at_exit": 0},
            {"quarter": "2018Q2", "n_days": 20, "n_priced": 80, "beyond_data": 40, "ended_before_exit": 4,
             "of_which_renamed": 0, "gap_at_exit": 0}]),
        "series_end": pd.DataFrame([
            {"end_year": "2018", "n_companies": 12, "of_which_renamed": 2, "filed_after_end": 1,
             "form345_last_filing": "2019-12-31"},
            {"end_year": "still_priced", "n_companies": 88, "of_which_renamed": 3, "filed_after_end": 0,
             "form345_last_filing": "2019-12-31"}]),
        "universe_no_price": pd.DataFrame([
            {"reason": "no_price_ticker", "n": 3, "examples": None, "n_passed_other_rules": 50, "config_version": 3},
            {"reason": "gap_at_entry", "n": 2, "examples": "ABCW XYZ", "n_passed_other_rules": 50,
             "config_version": 3}]),
    }


def test_summarize_numbers():
    s = eda.summarize(aggregates(), windows=[10, 20], exit_lookback=2)
    assert s["lag_days"] == 90
    assert s["stock_gap_ticker_share"] == pytest.approx(0.5)
    assert s["stock_missing_share"] == pytest.approx(0.1)            # 100 missing of 1,000 expected days
    assert (s["cov_lo"].quarter, s["cov_hi"].quarter) == ("2018Q1", "2018Q2")
    assert s["cov_n"] == 200 and s["cov_total"]["priced"] == 150
    assert (s["late_n"], s["late_1"], s["late_within"], s["late_over_max"]) == (10, 4, 7, 1)
    assert s["gap_within_share"] == pytest.approx(80 / 100)          # gaps of 1 and 2 days, look-back 2
    assert s["gap_long_n"] == 5
    r = s["trunc_by_window"]
    assert r[10]["2018Q1"] == pytest.approx(2 / 70)                 # ended 3, of which 1 is a rename
    assert r[20]["2018Q2"] == pytest.approx(4 / 40)                 # 40 windows run past the data
    assert (s["se_total"], s["se_still"], s["se_ended_n"], s["se_renamed"]) == (100, 88, 12, 5)
    assert (s["se_filed_after"], s["se_filed_after_base"]) == (1, 12)
    assert (s["uni_n"], s["uni_base"], s["uni_gap_warrants"]) == (5, 50, ["ABCW"])
    assert s["uni_gap_n"] == 2                                       # gap_at_entry only, not no_price_ticker


def test_charts_and_report(tmp_path):
    agg, fig = tmp_path / "agg", tmp_path / "fig"
    agg.mkdir()
    for name, df in aggregates().items():
        df.to_csv(agg / f"{name}.csv", index=False)
    p = eda.params_from_config(CFG)
    pd.DataFrame([{**{k: v for k, v in p.items() if k != "windows"}, "windows": "10 20"}]).to_csv(
        agg / "params.csv", index=False)
    eda.cmd_charts(agg, fig)
    for png in ("1_entry_coverage", "2_gap_lengths", "3_truncated_share", "4_series_end"):
        assert (fig / f"{png}.png").stat().st_size > 0
    md = (fig / "price_eda.md").read_text(encoding="utf-8")
    assert "70.0%（2018Q1）到 80.0%（2018Q2）" in md
    assert "| 申报上没有 ticker | 10 | 5.0% |" in md
    assert "5 家（10.0%）" in md                                      # 2018Q2 universe cross-check
    assert "ABCW" in md and "v9" in md and "季度末 + 41 天" in md
    # Frank's PR #73 review (12/2): design item 4 says its count is our companies, not the universe,
    # and gives the universe's count next to it
    item4 = next(line for line in md.splitlines() if line.startswith("4. **入场日要不要也往后找几天**"))
    assert "不是 universe" in item4 and "10 个公司 × 季度" in item4
    assert "universe 里只因为这一条被排除的，2018Q2 是 2 / 50 家（4.0%" in item4
