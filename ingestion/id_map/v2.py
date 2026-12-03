"""CLO-50 · P5-3: id_map v2 = every quarter's id_map stitched into validity ranges, plus coverage by year.

    python -m ingestion.id_map.fetch --quarter <Q>     # once per quarter (inputs + OpenFIGI cache)
    python -m ingestion.id_map.build --quarter <Q>     # once per quarter -> DATA_DIR/id_map/id_map_v1_<Q>.csv
    python -m ingestion.id_map.v2 --from 2017Q4 --to 2025Q3

Outputs:
  DATA_DIR/id_map/id_map_v2_by_quarter.csv   all quarters stacked (one row per CUSIP x quarter); the join
                                             table for the backtest: match on (cusip, quarter)
  DATA_DIR/id_map/id_map_v2_ranges.csv       one row per CUSIP x run of consecutive quarters with the same
                                             cik + ticker: valid_from / valid_to (quarter-end dates, BOTH
                                             inclusive: a range seen only in 2018Q1 is 2018-03-31 .. 2018-03-31,
                                             so join with valid_from <= d AND d <= valid_to, not d < valid_to)
  docs/id_map_coverage.md                    coverage by year and by quarter (CLO-50 done criterion)

Why ranges are per quarter: a CUSIP's ticker can change (FB -> META in 2022) and a ticker can later belong
to someone else (META was an ETF in 2021). Each quarter's ticker is the one in use *at that quarter*
(rules.resolve_tickers), so a range ends when either the CIK or the ticker changes, or when the CUSIP is
missing from a quarter's 13F (held by < 2 filers): a gap starts a new range rather than being bridged.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from ingestion.id_map import sources
from ingestion.sec_http import DATA_DIR

OUT = DATA_DIR / "id_map"
DOC = Path(__file__).resolve().parents[2] / "docs" / "id_map_coverage.md"

# Signal universe, docs/signal_spec.md section 2 [D1, D9]: common, or unknown with a CIK whose 13F title is
# not a preferred / bond / warrant / fund; no ADR; check digit OK. Held by >= 10 filers.
NOT_EQUITY_TITLE = r"PFD|PREF|NOTE|BOND|DEBT|\bWTS?\b|WARRANT|RIGHT|UNIT|ETF|FUND"
MIN_HOLDERS = 10


def quarters(first: str, last: str) -> list[str]:
    out, q = [], first
    while sources.parse_quarter(q) <= sources.parse_quarter(last):
        out.append(q)
        q = sources.shift_quarter(q, 1)
    return out


def load_quarters(qs: list[str]) -> pd.DataFrame:
    frames, missing = [], []
    for q in qs:
        p = OUT / f"id_map_v1_{q}.csv"
        if not p.exists():
            missing.append(q)
            continue
        frames.append(pd.read_csv(p, dtype=str))
    if missing:
        raise SystemExit(f"no id_map for {missing}: run fetch + build for those quarters first")
    df = pd.concat(frames, ignore_index=True)
    for c in ("holders", "rows"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)
    df["value"] = pd.to_numeric(df["value"], errors="coerce").fillna(0.0)
    df["check_digit_ok"] = df["check_digit_ok"].astype(str).str.lower().isin(["true", "1"])
    return df


def in_universe(df: pd.DataFrame) -> pd.Series:
    title = df.title_13f.fillna("").str.upper()
    unknown_ok = (df.category == "unknown") & df.cik.notna() & ~title.str.contains(NOT_EQUITY_TITLE, regex=True)
    return ((df.category == "common") | unknown_ok) & df.check_digit_ok & (df.holders >= MIN_HOLDERS)


def ranges(by_q: pd.DataFrame) -> pd.DataFrame:
    """Consecutive quarters of one CUSIP with the same (cik, ticker) -> one row with valid_from / valid_to."""
    d = by_q[["cusip", "quarter", "cik", "ticker", "category", "method", "ticker_source"]].copy()
    d["qi"] = d.quarter.map(lambda q: (lambda y, n: y * 4 + n - 1)(*sources.parse_quarter(q)))
    d = d.sort_values(["cusip", "qi"])
    key = d.cik.fillna("") + "|" + d.ticker.fillna("")
    new = (d.cusip != d.cusip.shift()) | (key != key.shift()) | (d.qi != d.qi.shift() + 1)
    d["run"] = new.cumsum()
    g = d.groupby("run").agg(cusip=("cusip", "first"), cik=("cik", "first"), ticker=("ticker", "first"),
                             category=("category", "last"), quarter_from=("quarter", "first"),
                             quarter_to=("quarter", "last"), n_quarters=("quarter", "size"),
                             methods=("method", lambda s: ",".join(sorted(set(s.dropna())))),
                             ticker_sources=("ticker_source", lambda s: ",".join(sorted(set(s.dropna())))))
    g["valid_from"] = g.quarter_from.map(lambda q: str(sources.quarter_end(q)))   # holdings date of 1st quarter
    g["valid_to"] = g.quarter_to.map(lambda q: str(sources.quarter_end(q)))
    return g.reset_index(drop=True)


def _pct(a, b):
    return f"{a / b:.1%}" if b else "n/a"


def coverage_doc(by_q: pd.DataFrame, rng: pd.DataFrame, qs: list[str]) -> str:
    u = by_q[in_universe(by_q)].copy()
    u["year"] = u.quarter.str[:4]
    u["has_cik"] = u.cik.notna()
    u["has_ticker"] = u.cik.notna() & u.ticker.notna()

    def table(groups, label):
        rows = [f"| {label} | stock CUSIPs (>= {MIN_HOLDERS} holders) | with CIK | with CIK + ticker | holding rows with CIK"
                f" | value with CIK | via `unknown` |", "|---|---|---|---|---|---|---|"]
        for k, g in groups:
            rows.append(f"| {k} | {len(g):,} | {_pct(g.has_cik.sum(), len(g))} | {_pct(g.has_ticker.sum(), len(g))} | "
                        f"{_pct(g.rows[g.has_cik].sum(), g.rows.sum())} | {_pct(g.value[g.has_cik].sum(), g.value.sum())} | "
                        f"{int((g.category == 'unknown').sum()):,} |")
        return "\n".join(rows)

    unmapped = u[~u.has_cik].sort_values("holders", ascending=False)
    L = [
        "# id_map v2 coverage by year (CLO-50)",
        "",
        f"Generated by `python -m ingestion.id_map.v2 --from {qs[0]} --to {qs[-1]}` ({len(qs)} quarters). One CUSIP-quarter",
        "per row of the 13F data. The universe is the one the backtest uses (`docs/signal_spec.md` section 2: common, or",
        "`unknown` with a CIK and an equity-like title; no ADR; check digit OK), held by at least 10 filers.",
        "A CUSIP that is never mapped cannot enter the universe through `unknown`, so the CIK columns are an upper",
        "bound for `unknown` and exact for `common`.",
        "",
        "## By year",
        "",
        table(sorted(u.groupby("year")), "year"),
        "",
        "## By quarter",
        "",
        table(sorted(u.groupby("quarter")), "quarter"),
        "",
        "## Validity ranges",
        "",
        f"- `id_map_v2_ranges.csv`: {len(rng):,} ranges for {rng.cusip.nunique():,} CUSIPs. A range ends when the CIK or the",
        "  ticker changes or the CUSIP is missing from a quarter.",
        f"- CUSIPs whose ticker changed at least once while the CIK stayed the same: "
        f"{int(rng[rng.cik.notna()].groupby(['cusip', 'cik']).ticker.nunique().gt(1).sum()):,}.",
        f"- CUSIPs that mapped to more than one CIK over time: {int(rng[rng.cik.notna()].groupby('cusip').cik.nunique().gt(1).sum()):,}"
        " (review these first; the manual table is `ingestion/id_map/overrides.csv`).",
        "",
        "## Biggest unmapped stock CUSIPs (most holders)",
        "",
        "| quarter | cusip | 13F name | title | holders |",
        "|---|---|---|---|---|",
    ]
    for _, r in unmapped.head(20).iterrows():
        L.append(f"| {r.quarter} | {r.cusip} | {r.name_13f} | {r.title_13f} | {r.holders:,} |")
    L += ["", "Unmapped rows are reported, not guessed: the older the quarter, the more of them are delisted companies"
          " that OpenFIGI no longer resolves (survivorship bias, see `docs/signal_spec.md` limits)."]
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="first", default="2017Q4")
    ap.add_argument("--to", dest="last", default="2025Q3")
    a = ap.parse_args()
    qs = quarters(a.first, a.last)
    by_q = load_quarters(qs)
    rng = ranges(by_q)
    by_q.to_csv(OUT / "id_map_v2_by_quarter.csv", index=False)
    rng.to_csv(OUT / "id_map_v2_ranges.csv", index=False)
    DOC.write_text(coverage_doc(by_q, rng, qs), encoding="utf-8")
    print(f"{len(by_q):,} CUSIP-quarters, {len(rng):,} ranges -> {OUT}; coverage -> {DOC}")


if __name__ == "__main__":
    main()
