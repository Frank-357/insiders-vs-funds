"""CLO-72: the rules the full-history backtest SQL implements, recomputed in Python."""
import random
import sys
from pathlib import Path

import pytest

pd = pytest.importorskip("pandas")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backtest_check as bc  # noqa: E402


# ---- PERCENTILE_CONT and "strictly above" (spec 3.2) ------------------------------------------

def test_percentile_cont_interpolates_like_snowflake():
    # n = 5, p = 0.8: position 1 + 0.8 * 4 = 4.2 (1-based) -> 0.2 + 0.2 * (0.5 - 0.2)
    assert bc.percentile_cont([0.5, 0.0, 0.1, 0.2, 0.1], 0.8) == pytest.approx(0.26)
    assert bc.percentile_cont([7.0], 0.8) == 7.0


def test_percentile_cont_matches_pandas_linear_quantile():
    rng = random.Random(72)
    for n in (2, 3, 10, 101):
        xs = [rng.uniform(-1, 3) for _ in range(n)]
        assert bc.percentile_cont(xs, 0.8) == pytest.approx(pd.Series(xs).quantile(0.8))


def test_ties_at_the_cutoff_are_not_buying():
    # Integer holder counts give many equal growth rates (10 -> 11 is +0.1 for every stock).
    growth = [0.0] * 5 + [0.1] * 4 + [0.5]
    cut = bc.percentile_cont(growth, 0.8)
    assert cut == pytest.approx(0.1)
    assert [g > cut for g in growth].count(True) == 1   # only 0.5; the four at 0.1 are not "buying"


def test_cell_names():
    assert bc.cell(True, True) == "sell_buy"
    assert bc.cell(True, False) == "sell_nobuy"
    assert bc.cell(False, True) == "nosell_buy"
    assert bc.cell(False, False) == "nosell_nobuy"


# ---- D10 v4 rule B: which security's price is used ------------------------------------------

def _c(cusip, holders, value=None, priced=True):
    return {"cusip": cusip, "holders_prev": holders, "value_usd_prev": value, "has_entry_price": priced}


def test_most_held_last_quarter_wins():
    # CLO-54 example: Q2 class A 100 funds, class B 80 -> Q3 uses A, whatever B does in Q3.
    assert bc.pick_price_security([_c("B00000002", 80), _c("A00000001", 100)]) == ("A00000001", 1)


def test_tie_goes_to_value_then_cusip():
    assert bc.pick_price_security([_c("AAA000001", 50, 1e6), _c("BBB000002", 50, 2e6)]) == ("BBB000002", 1)
    assert bc.pick_price_security([_c("BBB000002", 50, 1e6), _c("AAA000001", 50, 1e6)]) == ("AAA000001", 1)
    # a missing value sorts after any value (SQL: value_usd DESC NULLS LAST)
    assert bc.pick_price_security([_c("AAA000001", 50, None), _c("BBB000002", 50, 0.0)]) == ("BBB000002", 1)


def test_no_entry_price_moves_to_the_next_candidate():
    picked = bc.pick_price_security([_c("A00000001", 100, priced=False), _c("B00000002", 80), _c("C00000003", 5)])
    assert picked == ("B00000002", 2)


def test_no_candidate_priced_means_no_backtest_row():
    assert bc.pick_price_security([_c("A00000001", 100, priced=False)]) is None
    assert bc.pick_price_security([]) is None


# ---- check_events: an exported BACKTEST_EVENT against the rules ------------------------------

def _events():
    growth = [0.0, 0.0, 0.1, 0.1, 0.5]
    cut = bc.percentile_cont(growth, 0.8)
    rows = []
    for i, g in enumerate(growth):
        sell = i % 2 == 0
        rows.append({"ISSUER_CIK": f"{i:010d}", "QUARTER": "2019Q2", "IN_UNIVERSE": True,
                     "IS_INSIDER_SELLING": sell, "HOLDER_GROWTH_PCT": g, "GROWTH_CUTOFF": cut,
                     "IS_FUND_BUYING": g > cut, "CELL": bc.cell(sell, g > cut)})
    rows.append({"ISSUER_CIK": "0000000099", "QUARTER": "2019Q2", "IN_UNIVERSE": False,
                 "IS_INSIDER_SELLING": False, "HOLDER_GROWTH_PCT": 9.0, "GROWTH_CUTOFF": None,
                 "IS_FUND_BUYING": None, "CELL": None})
    return pd.DataFrame(rows)


def test_consistent_events_pass():
    assert bc.check_events(_events(), 0.8).empty


def test_a_wrong_cell_or_cutoff_is_reported():
    ev = _events()
    ev.loc[0, "CELL"] = "sell_buy"
    assert len(bc.check_events(ev, 0.8)) == 1
    ev = _events()
    ev["GROWTH_CUTOFF"] = 0.05     # e.g. NTILE or PERCENT_RANK used instead of PERCENTILE_CONT
    assert len(bc.check_events(ev, 0.8)) == len(ev) - 1


def test_a_cell_outside_the_universe_is_reported():
    ev = _events()
    ev.loc[5, "CELL"] = "nosell_buy"
    assert len(bc.check_events(ev, 0.8)) == 1


def test_csv_round_trip_booleans(tmp_path):
    p = tmp_path / "events.csv"
    _events().to_csv(p, index=False)
    assert bc.check_events(pd.read_csv(p), 0.8).empty


# ---- summarize_returns: 12_backtest_report.sql statement 3 -----------------------------------

def _returns():
    return pd.DataFrame({
        "issuer_cik": ["1", "2", "3", "4", "1", "2"],
        "quarter": ["2019Q1", "2019Q1", "2019Q2", "2019Q2", "2019Q1", "2019Q1"],
        "cell": ["sell_buy"] * 6,
        "window_trading_days": [30, 30, 30, 30, 90, 90],
        "return_status": ["ok", "truncated", "no_price_after_entry", "ok", "ok", "window_not_available"],
        "is_truncated": [False, True, True, False, False, False],
        "excess_return": [0.10, -0.20, None, 0.30, 0.05, None],
    })


def test_summary_counts_and_statistics():
    s = bc.summarize_returns(_returns(), min_cell_n=30).set_index("window_trading_days")
    assert s.loc[30, "n"] == 4                      # no_price_after_entry counts in n ...
    assert s.loc[30, "n_with_return"] == 3          # ... but has no return
    assert s.loc[30, "n_quarters"] == 2
    assert s.loc[30, "mean_excess"] == pytest.approx(0.2 / 3)
    assert s.loc[30, "median_excess"] == pytest.approx(0.10)
    assert s.loc[30, "hit_rate"] == pytest.approx(2 / 3)
    assert s.loc[30, "truncated_share"] == pytest.approx(0.5)
    assert s.loc[90, "n"] == 1                      # window_not_available is left out


def test_t_only_with_enough_returns():
    assert bc.summarize_returns(_returns(), min_cell_n=30)["t_simple"].isna().all()
    s = bc.summarize_returns(_returns(), min_cell_n=3).set_index("window_trading_days")
    sd = pd.Series([0.10, -0.20, 0.30]).std()
    assert s.loc[30, "t_simple"] == pytest.approx((0.2 / 3) / (sd / 3 ** 0.5))
    assert pd.isna(s.loc[90, "t_simple"])


def test_cli_reads_real_config(tmp_path):
    pytest.importorskip("yaml")
    ev, rt = tmp_path / "ev.csv", tmp_path / "rt.csv"
    _events().to_csv(ev, index=False)
    _returns().to_csv(rt, index=False)
    assert bc.main(["--events", str(ev), "--returns", str(rt)]) == 0
