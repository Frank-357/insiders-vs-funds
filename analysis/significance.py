"""CLO-73 · P9-4 Significance and robustness of the full-history backtest (2018Q1-2025Q3).

Input: CSV exports of MART.BACKTEST_EVENT and MART.EVENT_RETURN (snowflake/11_backtest.sql), one
config version. Read-only: the two SELECTs below are the only thing that touches Snowflake.

    snow sql -c <connection_name> --format csv \
      -q "SELECT * FROM INSIDERS.MART.BACKTEST_EVENT" > backtest_event.csv
    snow sql -c <connection_name> --format csv \
      -q "SELECT * FROM INSIDERS.MART.EVENT_RETURN" > event_return.csv
    python analysis/significance.py --events backtest_event.csv --returns event_return.csv \
      --config-version 6 --out docs/results/backtest_significance

Writes <out>_main.csv (every window x comparison: estimate, clustered SE, t, p, 95% CI, block
bootstrap), <out>_robustness.csv (every robustness variant x window x comparison) and <out>.md (the
slide tables and what each row means). Run it only on the frozen tables: --config-version must be
the version 11 was built with, and config/signals.yaml must be that same version, because the
thresholds of the robustness variants (and the self-check of the stored cells) come from it.

What is tested (spec section 6, docs/signal_spec.md): the mean excess return (stock - SPY, same
days) of the four cells, and the comparisons A - C, A - B and (A - B) - (C - D), in every window of
returns.windows_trading_days. Rows are those 12_backtest_report.sql uses: every in-universe event,
truncated ones included, window_not_available left out; no_price_after_entry rows have no return.

Method (spec section 6 "样本不独立", section 8, section 9 item 9):
* Main test: OLS of the return on four cell dummies (so the coefficients are the cell means), with
  a cluster-robust covariance by signal quarter (CR1, the Stata / statsmodels default factor
  G/(G-1) * (N-1)/(N-K)). Every event of a quarter has the same entry day, so their returns share
  the same market path; clustering by quarter lets them be correlated in any way.
* Few clusters: the backtest has G = 31 quarters, which is near the low end where CR1 is reliable.
  Two corrections: t and the 95% interval use Student t with G - 1 degrees of freedom (not the
  normal); a quarter block bootstrap is reported next to it as a supplement.
* Block bootstrap (spec 8 "按季度 block bootstrap"): circular moving blocks of consecutive quarters,
  block length ceil(window / 63 trading days). A 180-day window starts 63 trading days apart from
  the next quarter's, so it overlaps the next two quarters' windows: one-quarter clusters are not
  independent of their neighbours, and blocks of 3 quarters (90 days: 2, 30 days: 1) keep those
  neighbours together. Reported: two-sided p of the centred bootstrap distribution, percentile 95%
  interval. Clustered SEs by quarter alone do not account for that overlap, which is why the
  bootstrap is shown too. Both are reported as they come out: the main result is CR1 + t(G - 1),
  the bootstrap columns are a supplement (Frank, 12/6).
* Cells with fewer than reporting.min_cell_n returns: n only, no t (spec 8, D7).

Robustness (each changes one thing; the main result stays the v-current rules, CLO-24 11/7 item 4):
the variants are listed in VARIANTS below with where each one was decided.
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CELLS = ["sell_buy", "sell_nobuy", "nosell_buy", "nosell_nobuy"]  # A, B, C, D (spec 6)
LETTERS = dict(zip(CELLS, "ABCD"))
CONTRASTS = {  # weights on the means of (A, B, C, D)
    "A-C": (1, 0, -1, 0),            # funds buying: does insider selling carry bad news?
    "A-B": (1, -1, 0, 0),            # insiders selling: does fund buying help?
    "(A-B)-(C-D)": (1, -1, -1, 1),   # interaction
}
CELL_MEANS = {"A": (1, 0, 0, 0), "B": (0, 1, 0, 0), "C": (0, 0, 1, 0), "D": (0, 0, 0, 1)}
TRADING_DAYS_PER_QUARTER = 63  # ~252 / 4; sets the block length of the bootstrap

# id -> (what changes, where it was decided). The main row is the rules 11 was built with.
VARIANTS = {
    "main": ("Main result: rules of the config version, excess = stock - SPY, truncated included",
             "spec 6, 8"),
    "insiders_2": ("Insider selling = at least 2 people (main: insider_selling.min_distinct_people)",
                   "CLO-73; CLO-24 11/7 item 4"),
    "insiders_4": ("Insider selling = at least 4 people", "CLO-73; CLO-24 11/7 item 4"),
    "pctile_70": ("Fund buying = growth above the 70th percentile (main: fund_buying.growth_percentile)",
                  "CLO-73; CLO-24 11/7 item 4"),
    "pctile_90": ("Fund buying = growth above the 90th percentile", "CLO-73; CLO-24 11/7 item 4"),
    "nosell_zero": ("Insiders not selling = 0 sellers only; 1 to (threshold - 1) sellers dropped",
                    "spec 3.1"),
    "delist_30": ("Truncated events get a further -30% delisting return", "spec 5.2; CLO-73 survivorship"),
    "delist_100": ("Truncated events get a -100% delisting return", "spec 5.2; CLO-73 survivorship"),
    "survivors_only": ("Truncated events dropped (survivors only; biased on purpose, shows the direction)",
                       "CLO-73 survivorship; data_model.md event_return"),
    "winsor_1_99": ("Excess return winsorized at the 1st / 99th percentile of each window", "spec 8"),
    "log_excess": ("Log excess return: log(1 + stock) - log(1 + SPY)", "spec 5.1"),
    "bench_universe_ew": ("Benchmark = equal-weight mean of the quarter's universe, not SPY",
                          "spec 6; signals.yaml benchmark.robustness"),
}


# ---------------------------------------------------------------- Student t (no scipy in the repo)

def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction of the incomplete beta function (modified Lentz)."""
    tiny, eps = 1e-300, 3e-16
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 1000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_two_sided_p(t: float, df: float) -> float:
    """P(|T| >= |t|) for Student t with df degrees of freedom."""
    if not math.isfinite(t):
        return 0.0 if not math.isnan(t) else float("nan")
    return betainc(df / 2.0, 0.5, df / (df + t * t))


def t_quantile(q: float, df: float) -> float:
    """The q quantile of Student t (q in (0.5, 1)), by bisection on t_two_sided_p."""
    target = 2.0 * (1.0 - q)
    lo, hi = 0.0, 1.0
    while t_two_sided_p(hi, df) > target:
        hi *= 2.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if t_two_sided_p(mid, df) > target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


# ---------------------------------------------------------------- inputs

def _bool(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.lower().isin(["true", "1", "t", "yes"])


def _lower(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out.columns = [c.lower() for c in out.columns]
    return out


def read_export(path) -> pd.DataFrame:
    """A CSV export of a MART table; CIKs stay strings (leading zeros)."""
    df = pd.read_csv(path, dtype={"issuer_cik": str, "ISSUER_CIK": str})
    return _lower(df)


def check_versions(events: pd.DataFrame, returns: pd.DataFrame, cfg: dict, config_version=None) -> int:
    """The one config version both tables were built with; stop on anything else.

    The tables are rebuilt whole by 11 (CREATE OR REPLACE), so one version is expected, but this
    does not assume it: mixed versions, a version other than --config-version, or a signals.yaml of
    another version (its thresholds would not be the ones 11 used) all stop the script.
    """
    versions = set(pd.concat([events["config_version"], returns["config_version"]]).dropna().astype(int))
    if len(versions) != 1:
        raise ValueError(f"the exports mix config versions {sorted(versions)}; re-export after 11 has finished")
    (v,) = versions
    if config_version is not None and v != int(config_version):
        raise ValueError(f"the tables were built with config version {v}, not --config-version {config_version}")
    if int(cfg["version"]) != v:
        raise ValueError(f"signals.yaml is version {cfg['version']} but the tables are version {v}; "
                         "pass --config with the signals.yaml of that version")
    return v


def assign_cells(events: pd.DataFrame, min_people: int, growth_percentile: float,
                 nosell_max_people=None) -> pd.Series:
    """The 2x2 cell of every in-universe event under other thresholds (spec 3.1, 3.2, 6).

    Same rules as 11 and analysis/backtest_check.py: the cutoff of each quarter is
    PERCENTILE_CONT(growth_percentile) over that quarter's universe, buying = growth strictly above
    it; selling = n_insider_sellers >= min_people. With nosell_max_people set, an event that is not
    selling counts as "not selling" only with at most that many sellers; the others get no cell.
    Returns the cell indexed by (issuer_cik, quarter).
    """
    u = events[_bool(events["in_universe"])].copy()
    growth = pd.to_numeric(u["holder_growth_pct"], errors="coerce")
    cutoff = growth.groupby(u["quarter"]).transform(
        lambda s: float(np.quantile(s.dropna(), growth_percentile)) if s.notna().any() else np.nan)
    buying = growth > cutoff
    sellers = pd.to_numeric(u["n_insider_sellers"], errors="coerce").fillna(0)
    selling = sellers >= min_people
    cell = np.char.add(np.where(selling, "sell_", "nosell_"), np.where(buying, "buy", "nobuy"))
    cell = pd.Series(cell, index=u.index, dtype=object)
    if nosell_max_people is not None:
        cell[~selling & (sellers > nosell_max_people)] = None
    return pd.Series(cell.values, index=pd.MultiIndex.from_arrays([u["issuer_cik"], u["quarter"]]), name="cell")


def prepare(events: pd.DataFrame, returns: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """EVENT_RETURN rows used by 12 (window_not_available left out), with the event columns joined.

    Self-check: the cells recomputed from the config thresholds must equal the stored cells, so the
    robustness variants start from exactly the rows and rules of the main result.
    """
    r = returns[returns["return_status"] != "window_not_available"].copy()
    for c in ["stock_return", "spy_return", "excess_return"]:
        r[c] = pd.to_numeric(r[c], errors="coerce")
    r["window_trading_days"] = r["window_trading_days"].astype(int)
    ev = events[["issuer_cik", "quarter", "n_insider_sellers", "holder_growth_pct", "in_universe"]]
    r = r.merge(ev, on=["issuer_cik", "quarter"], how="left", validate="many_to_one")
    if r["in_universe"].isna().any() or not _bool(r["in_universe"]).all():
        raise ValueError("EVENT_RETURN has rows with no in-universe BACKTEST_EVENT row; exports out of sync")
    base = assign_cells(events, cfg["insider_selling"]["min_distinct_people"],
                        cfg["fund_buying"]["growth_percentile"])
    recomputed = base.reindex(pd.MultiIndex.from_arrays([r["issuer_cik"], r["quarter"]])).to_numpy()
    bad = recomputed != r["cell"].to_numpy()
    if bad.any():
        raise ValueError(f"{int(bad.sum())} EVENT_RETURN rows have a cell that the config thresholds do not "
                         "give; run analysis/backtest_check.py first")
    return r


# ---------------------------------------------------------------- the tests

def _cell_codes(cells: pd.Series) -> np.ndarray:
    return cells.map({c: i for i, c in enumerate(CELLS)}).to_numpy()


def _sums(y: np.ndarray, code: np.ndarray, qcode: np.ndarray, G: int):
    """Per quarter x cell: sum of y and count (G x 4)."""
    S = np.zeros((G, 4))
    N = np.zeros((G, 4))
    np.add.at(S, (qcode, code), y)
    np.add.at(N, (qcode, code), 1.0)
    return S, N


def cluster_means(y, cells, quarters):
    """Cell means and their CR1 cluster-robust covariance (cluster = quarter).

    OLS of y on the four cell dummies, no intercept: beta = cell means, bread = diag(1 / n_cell),
    meat = sum over quarters of s_g s_g' with s_g = per-cell sum of residuals in quarter g.
    V = G/(G-1) * (N-1)/(N-K) * bread meat bread (K = cells with data). Returns
    (means[4], V[4x4], n[4], G); empty cells have NaN means.
    """
    y = np.asarray(y, dtype=float)
    code = _cell_codes(pd.Series(cells).reset_index(drop=True))
    q = pd.Series(quarters).reset_index(drop=True)
    qcats = sorted(q.unique())
    qcode = q.map({k: i for i, k in enumerate(qcats)}).to_numpy()
    G = len(qcats)
    S, N = _sums(y, code, qcode, G)
    n = N.sum(axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        means = S.sum(axis=0) / n
    u = y - np.nan_to_num(means)[code]
    U = np.zeros((G, 4))
    np.add.at(U, (qcode, code), u)
    K = int((n > 0).sum())
    Ntot = len(y)
    with np.errstate(invalid="ignore", divide="ignore"):
        inv_n = np.where(n > 0, 1.0 / n, np.nan)
    factor = (G / (G - 1)) * ((Ntot - 1) / (Ntot - K)) if G > 1 and Ntot > K else np.nan
    V = factor * (inv_n[:, None] * (U.T @ U) * inv_n[None, :])
    return means, V, n, G


def block_bootstrap(y, cells, quarters, weights: dict, block_len: int, reps: int, seed: int) -> dict:
    """Circular moving-block bootstrap over consecutive quarters; returns per contrast (draws, n_bad).

    Each draw takes ceil(G / L) blocks of L consecutive quarters (wrapping from the last quarter to
    the first), keeps the first G quarters, and recomputes the cell means from every event of the
    drawn quarters (a quarter drawn twice counts twice). Done on per-quarter sums, so it is fast.
    """
    y = np.asarray(y, dtype=float)
    code = _cell_codes(pd.Series(cells).reset_index(drop=True))
    q = pd.Series(quarters).reset_index(drop=True)
    qcats = sorted(q.unique())  # "2018Q1" < "2018Q2" < ... sorts in time order
    G = len(qcats)
    qcode = q.map({k: i for i, k in enumerate(qcats)}).to_numpy()
    S, N = _sums(y, code, qcode, G)
    rng = np.random.default_rng(seed)
    L = max(1, min(block_len, G))
    nblocks = math.ceil(G / L)
    starts = rng.integers(0, G, size=(reps, nblocks))
    idx = ((starts[:, :, None] + np.arange(L)[None, None, :]) % G).reshape(reps, nblocks * L)[:, :G]
    W = np.zeros((reps, G))
    np.add.at(W, (np.repeat(np.arange(reps), G), idx.ravel()), 1.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        means = (W @ S) / (W @ N)
    out = {}
    for name, w in weights.items():
        draws = means @ np.asarray(w, dtype=float)
        ok = np.isfinite(draws)
        out[name] = (draws[ok], int((~ok).sum()))
    return out


def comparison_table(rows: pd.DataFrame, y_col: str, min_cell_n: int, windows, contrasts: dict,
               bootstrap_reps: int = 0, seed: int = 0) -> pd.DataFrame:
    """Every window x comparison: estimate, CR1 SE by quarter, t(G-1), p, 95% CI, optional bootstrap."""
    out = []
    for w in windows:
        d = rows[(rows["window_trading_days"] == w) & rows["cell"].notna()]
        d = d[np.isfinite(d[y_col].to_numpy(dtype=float))]
        if d.empty:
            continue
        means, V, n, G = cluster_means(d[y_col], d["cell"], d["quarter"])
        L = math.ceil(w / TRADING_DAYS_PER_QUARTER)
        boot = (block_bootstrap(d[y_col], d["cell"], d["quarter"], contrasts, L, bootstrap_reps, seed)
                if bootstrap_reps else {})
        crit = t_quantile(0.975, G - 1) if G > 1 else float("nan")
        for name, wts in contrasts.items():
            c = np.asarray(wts, dtype=float)
            used = c != 0
            est = float(np.nansum(c * means)) if np.all(n[used] > 0) else float("nan")
            se = float(math.sqrt(c @ np.nan_to_num(V) @ c)) if np.all(n[used] > 0) else float("nan")
            small = bool(np.any(n[used] < min_cell_n))
            rec = {"window_trading_days": w, "comparison": name, "estimate": est,
                   "n_rows": int(n[used].sum()), "n_quarters": G,
                   **{f"n_{LETTERS[cl]}": int(n[i]) for i, cl in enumerate(CELLS) if used[i]}}
            if small or not math.isfinite(se) or se == 0:
                rec.update({"se_cluster": se, "t": np.nan, "df": G - 1, "p": np.nan,
                            "ci95_low": np.nan, "ci95_high": np.nan,
                            "note": "small sample: n only" if small else "no variance"})
            else:
                t = est / se
                rec.update({"se_cluster": se, "t": t, "df": G - 1, "p": t_two_sided_p(t, G - 1),
                            "ci95_low": est - crit * se, "ci95_high": est + crit * se, "note": ""})
            if boot and not small:
                draws, n_bad = boot[name]
                if len(draws):
                    rec.update({
                        "boot_block_quarters": L, "boot_reps": len(draws), "boot_se": float(draws.std(ddof=1)),
                        "boot_p": float((1 + np.sum(np.abs(draws - est) >= abs(est))) / (len(draws) + 1)),
                        "boot_ci95_low": float(np.quantile(draws, 0.025)),
                        "boot_ci95_high": float(np.quantile(draws, 0.975)),
                        "boot_dropped": n_bad})
            out.append(rec)
    return pd.DataFrame(out)


# ---------------------------------------------------------------- robustness variants

def delisting_adjusted(rows: pd.DataFrame, delisting_return: float) -> pd.Series:
    """Excess return with a delisting return added to the truncated events (spec 5.2).

    truncated: the stock return compounds one more step, (1 + R) (1 + d) - 1, SPY as stored (up to
    the truncation day). no_price_after_entry: the stock return is d and SPY 0 (entry = truncation
    day), so excess = d. Other rows: unchanged.
    """
    y = rows["excess_return"].copy()
    tr = rows["return_status"] == "truncated"
    y[tr] = (1 + rows.loc[tr, "stock_return"]) * (1 + delisting_return) - 1 - rows.loc[tr, "spy_return"]
    y[rows["return_status"] == "no_price_after_entry"] = delisting_return
    return y


def winsorized(rows: pd.DataFrame, lo: float = 0.01, hi: float = 0.99) -> pd.Series:
    """Excess return clipped to the [lo, hi] quantiles of its window (all cells and quarters pooled)."""
    y = rows["excess_return"].copy()
    for idx in rows.groupby("window_trading_days").groups.values():
        s = y.loc[idx]
        a, b = np.nanquantile(s, [lo, hi])
        y.loc[idx] = s.clip(a, b)
    return y


def variant_rows(name: str, rows: pd.DataFrame, events: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """rows with the cell and y of one robustness variant (y NaN = not used)."""
    d = rows.copy()
    d["y"] = d["excess_return"]
    people = cfg["insider_selling"]["min_distinct_people"]
    pctile = cfg["fund_buying"]["growth_percentile"]
    sens = cfg["returns"]["delisting_return_sensitivity"]
    key = pd.MultiIndex.from_arrays([d["issuer_cik"], d["quarter"]])

    def recell(**kw):
        return assign_cells(events, kw.get("people", people), kw.get("pctile", pctile),
                            kw.get("nosell_max")).reindex(key).to_numpy()

    if name == "main":
        pass
    elif name in ("insiders_2", "insiders_4"):
        d["cell"] = recell(people=int(name[-1]))
    elif name in ("pctile_70", "pctile_90"):
        d["cell"] = recell(pctile=int(name[-2:]) / 100)
    elif name == "nosell_zero":
        d["cell"] = recell(nosell_max=0)
    elif name in ("delist_30", "delist_100"):
        dr = -int(name.split("_")[1]) / 100
        if not any(abs(x - dr) < 1e-9 for x in sens):
            raise ValueError(f"returns.delisting_return_sensitivity {sens} has no {dr}")
        d["y"] = delisting_adjusted(d, dr)
    elif name == "survivors_only":
        d.loc[d["return_status"] != "ok", "y"] = np.nan
    elif name == "winsor_1_99":
        d["y"] = winsorized(d)
    elif name == "log_excess":
        with np.errstate(invalid="ignore", divide="ignore"):
            d["y"] = np.log1p(d["stock_return"]) - np.log1p(d["spy_return"])
        d.loc[d["excess_return"].isna(), "y"] = np.nan
    elif name == "bench_universe_ew":
        has = d["excess_return"].notna()
        bench = d[has].groupby(["quarter", "window_trading_days"])["stock_return"].mean()
        b = bench.reindex(pd.MultiIndex.from_arrays([d["quarter"], d["window_trading_days"]])).to_numpy()
        d["y"] = (d["stock_return"] - b).where(has)
    else:
        raise KeyError(name)
    return d


def robustness_table(rows, events, cfg, variants=VARIANTS) -> pd.DataFrame:
    windows = cfg["returns"]["windows_trading_days"]
    min_n = cfg["reporting"]["min_cell_n"]
    parts = []
    for name in variants:
        d = variant_rows(name, rows, events, cfg)
        t = comparison_table(d, "y", min_n, windows, CONTRASTS)
        t.insert(0, "variant", name)
        t["n_A_rows"] = [int(((d["window_trading_days"] == w) & (d["cell"] == "sell_buy") & d["y"].notna()).sum())
                         for w in t["window_trading_days"]]
        parts.append(t)
    return pd.concat(parts, ignore_index=True)


# ---------------------------------------------------------------- output

def _pct(x) -> str:
    return "–" if x is None or not np.isfinite(x) else f"{x:+.2%}"


def _p(x) -> str:
    return "–" if x is None or not np.isfinite(x) else ("<0.001" if x < 0.001 else f"{x:.3f}")


def to_markdown(main: pd.DataFrame, robust: pd.DataFrame, version: int, windows) -> str:
    lines = [f"<!-- generated by analysis/significance.py from signals.yaml v{version}; do not edit -->", "",
             f"### Mean excess return and comparisons (config v{version}, 2018Q1-2025Q3)", "",
             "| Comparison | Window | Estimate | 95% CI | t (df) | p | Block-bootstrap p (supplement) | n |",
             "|---|--:|--:|--:|--:|--:|--:|--:|"]
    order = list(CONTRASTS) + list(CELL_MEANS)
    for name in order:
        for w in windows:
            r = main[(main.comparison == name) & (main.window_trading_days == w)]
            if r.empty:
                continue
            r = r.iloc[0]
            ci = "–" if not np.isfinite(r.ci95_low) else f"[{_pct(r.ci95_low)}, {_pct(r.ci95_high)}]"
            t = "–" if not np.isfinite(r.t) else f"{r.t:.2f} ({int(r.df)})"
            lines.append(f"| {name} | {w}d | {_pct(r.estimate)} | {ci} | {t} | {_p(r.p)} | "
                         f"{_p(r.get('boot_p', np.nan))} | {int(r.n_rows):,} |")
    for name in CONTRASTS:
        lines += ["", f"### Robustness: {name} (estimate, p)", "",
                  "| Variant | " + " | ".join(f"{w}d" for w in windows) + " | n in A (180d) |",
                  "|---|" + "--:|" * (len(windows) + 1)]
        for v in robust["variant"].unique():
            cells = []
            for w in windows:
                r = robust[(robust.variant == v) & (robust.comparison == name) & (robust.window_trading_days == w)]
                cells.append("–" if r.empty else f"{_pct(r.iloc[0].estimate)} (p {_p(r.iloc[0].p)})")
            nA = robust[(robust.variant == v) & (robust.window_trading_days == max(windows))]["n_A_rows"]
            lines.append(f"| `{v}` | " + " | ".join(cells) + f" | {int(nA.iloc[0]) if len(nA) else 0:,} |")
    lines += ["", "### 口径（每一行是什么）", "",
              "- 一行 = 一个窗口 × 一个比较。A = 高管在卖 + 基金在买，B = 只有高管卖，C = 只有基金买，D = 都没有（spec 6）。",
              ("- Estimate = 组内平均超额收益（股票 − SPY，同一入场日和出场日）的差；A、B、C、D 四行是各组平均本身和 0 比。"
               "每个公司季度权重相同。样本和 `12_backtest_report.sql` 第 3、4 节一样：universe 内全部事件，截断的照算，"
               "`window_not_available` 不算，`no_price_after_entry` 没有收益。"),
              ("- 95% CI、t、p（主结果）：按信号季度聚类的标准误（cluster-robust，CR1），t 分布自由度 = 季度数 − 1。"
               "只有 31 个季度，聚类数偏少，所以用 t(G−1) 而不是正态。"),
              ("- Block-bootstrap p（补充）：按连续季度重抽（circular moving block），块长 = ceil(窗口 / 63 个交易日)，"
               "即 30 天 1 季、90 天 2 季、180 天 3 季。180 天的窗口和后两个季度的窗口重叠，按季度聚类管不到这一点，"
               "bootstrap 把相邻季度放在一起抽。和主结果并列如实报告。"),
              "- 某组少于 `reporting.min_cell_n` 个收益：只列 n，不报 t（spec 8）。",
              "- 稳健性每一行只改一处，其他和主结果一样：",
              ]
    for v, (what, basis) in VARIANTS.items():
        lines.append(f"  - `{v}`：{what}（依据：{basis}）")
    lines += [("- 没做的稳健性检验（因为时间不做，列为局限）：按持仓股数加权的\"基金在买\"（CLO-73 12/4）、"
               "D10 v3 旧规则 `most_held_cusip`（CLO-24 11/23）、2023-04 以前不排除 10b5-1（spec 3.1）、"
               "股价 ≥ $5（spec 2）。前两项是 Frank 12/4 定的，12/6 改成不做。这几项都要改 11 或 Gold 才能做。"), ""]
    return "\n".join(lines)


def load_config(path: Path) -> dict:
    import yaml

    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--events", required=True, help="CSV export of MART.BACKTEST_EVENT")
    ap.add_argument("--returns", required=True, help="CSV export of MART.EVENT_RETURN")
    ap.add_argument("--config", default=str(ROOT / "config" / "signals.yaml"))
    ap.add_argument("--config-version", type=int, required=True,
                    help="the OPS.SIGNAL_CONFIG version 11 was built with (the frozen one)")
    ap.add_argument("--out", required=True, help="output prefix, e.g. docs/results/backtest_significance")
    ap.add_argument("--bootstrap-reps", type=int, default=9999)
    ap.add_argument("--seed", type=int, default=20261207)
    args = ap.parse_args(argv)

    cfg = load_config(Path(args.config))
    events, returns = read_export(args.events), read_export(args.returns)
    version = check_versions(events, returns, cfg, args.config_version)
    rows = prepare(events, returns, cfg)
    windows = cfg["returns"]["windows_trading_days"]
    min_n = cfg["reporting"]["min_cell_n"]

    main_t = comparison_table(rows, "excess_return", min_n, windows, {**CONTRASTS, **CELL_MEANS},
                        args.bootstrap_reps, args.seed)
    robust = robustness_table(rows, events, cfg)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    main_t.insert(0, "config_version", version)
    robust.insert(0, "config_version", version)
    main_t.to_csv(f"{out}_main.csv", index=False)
    robust.to_csv(f"{out}_robustness.csv", index=False)
    Path(f"{out}.md").write_text(to_markdown(main_t, robust, version, windows), encoding="utf-8")
    print(f"config v{version} · {len(rows):,} rows · {rows['quarter'].nunique()} quarters · "
          f"wrote {out}_main.csv, {out}_robustness.csv, {out}.md")
    print(main_t[main_t.comparison.isin(list(CONTRASTS))][
        ["window_trading_days", "comparison", "estimate", "se_cluster", "t", "p", "ci95_low", "ci95_high"]
        + (["boot_p"] if "boot_p" in main_t else [])].to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
