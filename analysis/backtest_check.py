"""CLO-72 · P9-3 Check the full-history backtest tables against the rules, outside Snowflake.

snowflake/11_backtest.sql writes the 2x2 cell of every company quarter into MART.BACKTEST_EVENT
and the returns into MART.EVENT_RETURN; 12_backtest_report.sql summarizes them. This script
recomputes, from CSV exports of those two tables, what can be recomputed from the rows alone:

* the fund-buying cutoff of every quarter: PERCENTILE_CONT(growth_percentile) over the universe,
  "buying" = growth strictly above it (spec 3.2), and the cell of every row (spec 6);
* the cell x window table of 12_backtest_report.sql statement 3 (n, mean, median, hit rate, sd,
  truncated share, simple t when n >= reporting.min_cell_n).

    python analysis/backtest_check.py --events backtest_event.csv --returns event_return.csv

Thresholds come from config/signals.yaml. Exit code 1 when a row disagrees with the rules.

`chain_linked_return` writes how 11 links a price series across a ticker change (first Snowflake
trial run, 12/6), pinned by tests.

`pick_price_security` writes D10 rule B (signals.yaml v4, Linear CLO-54) as code, so the order the
SQL uses (most held last quarter, then value, then CUSIP; skip those without an entry price) is
pinned by tests.
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CELL_ORDER = ["sell_buy", "sell_nobuy", "nosell_buy", "nosell_nobuy"]


def percentile_cont(values, p: float) -> float:
    """Snowflake's PERCENTILE_CONT(p): sort, take position 1 + p * (n - 1), interpolate linearly."""
    xs = sorted(v for v in values if v is not None and not (isinstance(v, float) and math.isnan(v)))
    if not xs:
        return float("nan")
    pos = p * (len(xs) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (pos - lo) * (xs[hi] - xs[lo])


def cell(is_insider_selling: bool, is_fund_buying: bool) -> str:
    return ("sell" if is_insider_selling else "nosell") + "_" + ("buy" if is_fund_buying else "nobuy")


def pick_price_security(candidates):
    """D10 rule B. candidates: dicts with cusip, holders_prev, value_usd_prev, has_entry_price.

    Returns (cusip, rank) of the first candidate in rule order that has an entry price, or None.
    Rank 1 = the most held last quarter; rank > 1 means the ones before it had no entry price.
    """
    ordered = sorted(
        candidates,
        key=lambda c: (-c["holders_prev"],
                       c.get("value_usd_prev") is None,
                       -(c.get("value_usd_prev") or 0),
                       c["cusip"]),
    )
    for rank, c in enumerate(ordered, start=1):
        if c["has_entry_price"]:
            return c["cusip"], rank
    return None


def chain_linked_return(closes) -> float:
    """11_backtest.sql section 6: the return from the first close (the entry) to the last.

    closes: (ticker, close) in date order, entry first. Day-to-day returns are multiplied within one
    ticker; the step where the ticker changes counts as 0, because two tickers' adjusted closes are on
    different bases (each is back-adjusted only for its own later splits). FB -> META has no split
    between them, so linking loses only that one day; MURF -> CDT (a later reverse split) would read
    as +196,220,929x if the two closes were divided.
    """
    growth = 1.0
    for (t0, p0), (t1, p1) in zip(closes, closes[1:]):
        if t0 == t1:
            growth *= p1 / p0
    return growth - 1.0


def _bool(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.lower().isin(["true", "1", "t", "yes"])


def check_events(events: pd.DataFrame, growth_percentile: float, tol: float = 1e-9) -> pd.DataFrame:
    """Rows of BACKTEST_EVENT whose cutoff, fund-buying flag or cell disagree with the rules."""
    ev = events.copy()
    ev.columns = [c.lower() for c in ev.columns]
    ev["in_universe"] = _bool(ev["in_universe"])
    ev["is_insider_selling"] = _bool(ev["is_insider_selling"])
    u = ev[ev.in_universe].copy()
    cutoffs = u.groupby("quarter")["holder_growth_pct"].apply(lambda s: percentile_cont(s.tolist(), growth_percentile))
    u["expected_cutoff"] = u["quarter"].map(cutoffs)
    u["expected_buying"] = u["holder_growth_pct"] > u["expected_cutoff"]
    u["expected_cell"] = [cell(s, b) for s, b in zip(u.is_insider_selling, u.expected_buying)]
    bad = (
        ((u["growth_cutoff"] - u["expected_cutoff"]).abs() > tol)
        | (_bool(u["is_fund_buying"]) != u["expected_buying"])
        | (u["cell"] != u["expected_cell"])
    )
    out_of_universe_with_cell = ev[~ev.in_universe & ev["cell"].notna()]
    return pd.concat([u[bad], out_of_universe_with_cell], ignore_index=True)


def summarize_returns(returns: pd.DataFrame, min_cell_n: int) -> pd.DataFrame:
    """12_backtest_report.sql statement 3, from the EVENT_RETURN rows."""
    r = returns.copy()
    r.columns = [c.lower() for c in r.columns]
    r = r[r["return_status"] != "window_not_available"]
    r["is_truncated"] = _bool(r["is_truncated"])
    g = r.groupby(["cell", "window_trading_days"])
    out = pd.DataFrame({
        "n": g.size(),
        "n_with_return": g["excess_return"].count(),
        "n_quarters": g["quarter"].nunique(),
        "mean_excess": g["excess_return"].mean(),
        "median_excess": g["excess_return"].median(),
        "hit_rate": g["excess_return"].apply(lambda s: (s.dropna() > 0).mean() if s.notna().any() else float("nan")),
        "sd_excess": g["excess_return"].std(),
        "truncated_share": g["is_truncated"].mean(),
    }).reset_index()
    enough = out["n_with_return"] >= min_cell_n
    t = out["mean_excess"] / (out["sd_excess"] / out["n_with_return"].pow(0.5))
    out["t_simple"] = t.where(enough)
    order = {c: i for i, c in enumerate(CELL_ORDER)}
    return out.sort_values(["cell", "window_trading_days"],
                           key=lambda s: s.map(order) if s.name == "cell" else s).reset_index(drop=True)


def load_config(path: Path = ROOT / "config" / "signals.yaml") -> dict:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--events", required=True, help="CSV export of MART.BACKTEST_EVENT")
    ap.add_argument("--returns", help="CSV export of MART.EVENT_RETURN")
    ap.add_argument("--config", default=str(ROOT / "config" / "signals.yaml"))
    args = ap.parse_args(argv)

    cfg = load_config(Path(args.config))
    events = pd.read_csv(args.events)
    events.columns = [c.lower() for c in events.columns]
    bad = check_events(events, cfg["fund_buying"]["growth_percentile"])
    print(f"events: {len(events):,} rows · {events['quarter'].nunique()} quarters · "
          f"rows that disagree with the rules: {len(bad)}")
    if len(bad):
        print(bad.head(20).to_string(index=False))
    if args.returns:
        summary = summarize_returns(pd.read_csv(args.returns), cfg["reporting"]["min_cell_n"])
        print(summary.to_string(index=False))
    return 1 if len(bad) else 0


if __name__ == "__main__":
    sys.exit(main())
