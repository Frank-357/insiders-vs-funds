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
bootstrap), <out>_robustness.csv (every robustness variant x window x comparison, with the same
bootstrap columns; bench_universe_ew also has the four cell means), <out>_insider_sweep.csv (the
exploratory insider-threshold sweep, see INSIDER_SWEEP) and <out>.md (the slide tables and what each
row means). Run it only on the frozen tables: --config-version must be
the version 11 was built with, and config/signals.yaml must be that same version, because the
thresholds of the robustness variants (and the self-check of the stored cells) come from it.

What is tested (spec section 6, docs/signal_spec.md): the mean excess return (stock - SPY, same
days) of the four cells, and the comparisons A - C, A - B and (A - B) - (C - D), in every window of
returns.windows_trading_days. Rows are those 12_backtest_report.sql uses: every in-universe event,
truncated ones included, window_not_available left out; no_price_after_entry rows have no return
(except in the two delisting variants, which give them the delisting return, spec 5.2).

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
the variants are listed in VARIANTS below with where each one was decided. Every variant row gets the
same CR1 + t(G - 1) test and the same block bootstrap (same block lengths and seed) as the main table.
bench_universe_ew also reports the four cell means (LEVEL_VARIANTS): the point of a second benchmark
is whether every cell lagging SPY is only a size effect, and in the differences the benchmark cancels.
log_excess is a difference of log points: its mean is pulled down by the variance (about mean - var / 2),
so it is read for direction and p only, not as an effect size.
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
# The descriptions go into the .md under docs/, so they are in Chinese (repo convention).
VARIANTS = {
    "main": ("主结果：按这个 config 版本的规则，超额收益 = 股票 − SPY，截断的事件照算", "spec 6、8"),
    "insiders_2": ("高管在卖 = 至少 2 人（主结果用 `insider_selling.min_distinct_people`）",
                   "CLO-73；CLO-24 11/7 第 4 条"),
    "insiders_4": ("高管在卖 = 至少 4 人", "CLO-73；CLO-24 11/7 第 4 条"),
    "pctile_70": ("基金在买 = 持有机构增长率高于 70 分位（主结果用 `fund_buying.growth_percentile`）",
                  "CLO-73；CLO-24 11/7 第 4 条"),
    "pctile_90": ("基金在买 = 持有机构增长率高于 90 分位", "CLO-73；CLO-24 11/7 第 4 条"),
    "nosell_zero": ("高管没卖 = 只算 0 人卖的；1 到（门槛 − 1）人卖的去掉", "spec 3.1"),
    "delist_30": ("截断的事件（`is_truncated`，包括 `truncated` 和 `no_price_after_entry`）再加 −30% 退市收益："
                  "`truncated` 的股票收益再复利一步 (1 + R)(1 − 30%) − 1，SPY 照存的不变；"
                  "`no_price_after_entry`（入场后就没价）的事件也算进来，超额收益记 −30%（股票 −30%，SPY 记 0）",
                  "spec 5.2；CLO-73 survivorship"),
    "delist_100": ("同 `delist_30`，退市收益换成 −100%（`no_price_after_entry` 的事件同样算进来，记 −100%）",
                   "spec 5.2；CLO-73 survivorship"),
    "survivors_only": ("去掉截断的事件，只留 `ok` 的（只看幸存者，故意有偏，用来看方向）",
                       "CLO-73 survivorship；data_model.md event_return"),
    "winsor_1_99": ("超额收益在每个窗口的 1% / 99% 分位处截尾（winsorize，四组和所有季度合在一起算分位）", "spec 8"),
    "log_excess": ("log 超额收益：log(1 + 股票) − log(1 + SPY)。是 log 点差，只看方向和 p，不当效应大小（见上）",
                   "spec 5.1"),
    "bench_universe_ew": ("基准换成同一季度 universe 的等权平均收益（不是 SPY）；"
                          "另外单独报 A、B、C、D 各组在这个基准下的水平（上面最后一张表）",
                          "spec 6；signals.yaml benchmark.robustness"),
}
# Variants whose table also has the four cell means, not only the comparisons.
LEVEL_VARIANTS = ("bench_universe_ew",)
# Exploratory sweep of the insider-selling threshold (min distinct people), everything else as in the
# main result. 2 and 4 are the pre-specified robustness values (insiders_2 / insiders_4, CLO-73,
# CLO-24 11/7 item 4); 1, 5 and 6 were added after the results had been seen (Frank 12/6: "加，标探索性"),
# so the table is labelled exploratory and is not a robustness check or a result.
INSIDER_SWEEP = (1, 2, 3, 4, 5, 6)
INSIDER_SWEEP_PRESPECIFIED = (2, 4)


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


def robustness_table(rows, events, cfg, variants=VARIANTS, bootstrap_reps: int = 0, seed: int = 0) -> pd.DataFrame:
    """Every variant x window x comparison, with the same tests (and bootstrap) as the main table.

    The bootstrap uses the same seed in every variant, so for the same window the same quarters are
    drawn: the main variant reproduces the bootstrap columns of the main table exactly.
    """
    windows = cfg["returns"]["windows_trading_days"]
    min_n = cfg["reporting"]["min_cell_n"]
    parts = []
    for name in variants:
        d = variant_rows(name, rows, events, cfg)
        contrasts = {**CONTRASTS, **CELL_MEANS} if name in LEVEL_VARIANTS else CONTRASTS
        t = comparison_table(d, "y", min_n, windows, contrasts, bootstrap_reps, seed)
        t.insert(0, "variant", name)
        t["n_A_rows"] = [int(((d["window_trading_days"] == w) & (d["cell"] == "sell_buy") & d["y"].notna()).sum())
                         for w in t["window_trading_days"]]
        parts.append(t)
    return pd.concat(parts, ignore_index=True)


def insider_sweep_table(rows, events, cfg, people=INSIDER_SWEEP, bootstrap_reps: int = 0,
                        seed: int = 0) -> pd.DataFrame:
    """Exploratory: the three comparisons with the insider-selling threshold at each value of people.

    Only the cells change (assign_cells with that many people, the config growth percentile); y is
    the main excess return, and the tests and bootstrap (same seed) are those of the main table, so
    the row of the config threshold equals the main table. role: main / prespecified / post_hoc.
    """
    windows = cfg["returns"]["windows_trading_days"]
    min_n = cfg["reporting"]["min_cell_n"]
    main_people = int(cfg["insider_selling"]["min_distinct_people"])
    pctile = cfg["fund_buying"]["growth_percentile"]
    key = pd.MultiIndex.from_arrays([rows["issuer_cik"], rows["quarter"]])
    parts = []
    for k in people:
        d = rows.copy()
        d["cell"] = assign_cells(events, int(k), pctile).reindex(key).to_numpy()
        t = comparison_table(d, "excess_return", min_n, windows, CONTRASTS, bootstrap_reps, seed)
        role = "main" if k == main_people else ("prespecified" if k in INSIDER_SWEEP_PRESPECIFIED else "post_hoc")
        t.insert(0, "role", role)
        t.insert(0, "min_people", int(k))
        parts.append(t)
    return pd.concat(parts, ignore_index=True)


def sweep_markdown(sweep: pd.DataFrame, windows) -> list:
    """The exploratory section of the .md; the sentences about p are written from the numbers."""
    roles = {"main": "主结果", "prespecified": "事先定", "post_hoc": "事后加"}
    wmax = max(windows)
    lines = ["", "### 探索性（exploratory）：高管在卖的门槛扫描，不是事先定的稳健性检验", "",
             "只改\"高管在卖\"的门槛（`insider_selling.min_distinct_people`，主结果 3 人），其他和主结果一样。"
             "每格 = 估计（p = CR1 + t(G−1)；boot = block bootstrap p）。"]
    for name in CONTRASTS:
        other = "B" if name == "A-B" else "C"  # the cell A is compared with (C for the interaction)
        lines += ["", f"#### {name}（探索性）", "",
                  "| 门槛 | " + " | ".join(f"{w}d" for w in windows) + f" | n_A ({wmax}d) | n_{other} ({wmax}d) |",
                  "|---|" + "--:|" * (len(windows) + 2)]
        for k in sweep["min_people"].unique():
            sel = sweep[(sweep.min_people == k) & (sweep.comparison == name)]
            cells = []
            for w in windows:
                r = sel[sel.window_trading_days == w]
                cells.append("–" if r.empty else
                             f"{_pct(r.iloc[0].estimate)} (p {_p(r.iloc[0].p)}; boot {_p(r.iloc[0].get('boot_p', np.nan))})")
            full = sweep[(sweep.min_people == k) & (sweep.comparison == "(A-B)-(C-D)")
                         & (sweep.window_trading_days == wmax)]
            nA, nC = (int(full.iloc[0].n_A), int(full.iloc[0][f"n_{other}"])) if len(full) else (0, 0)
            role = roles.get(sel.iloc[0].role, sel.iloc[0].role) if len(sel) else ""
            lines.append(f"| {k} 人（{role}） | " + " | ".join(cells) + f" | {nA:,} | {nC:,} |")
    na = sweep[(sweep.comparison == "A-C") & (sweep.window_trading_days == wmax)].set_index("min_people")["n_A"]
    sig = sweep[sweep.p < 0.05]
    ac_ab = sweep[sweep.comparison.isin(["A-C", "A-B"])]
    ac = sweep[(sweep.comparison == "A-C") & sweep.p.notna()]
    ac_min = ac.loc[ac.p.idxmin()]
    sig_rows = "；".join(
        f"门槛 {int(r.min_people)} 人 {int(r.window_trading_days)} 天 {r.comparison} {_pct(r.estimate)}，"
        f"p {_p(r.p)}（bootstrap {_p(r.get('boot_p', np.nan))}）" for _, r in sig.iterrows())
    n_tests = len(sweep)
    lines += ["", "口径和怎么读：", "",
              ("- 只改 cell：每个门槛按 `assign_cells` 重新分组（基金在买的分位和主结果一样），y 是主结果的超额收益"
               "（股票 − SPY，截断照算）；CR1 + t(G−1) 和 block bootstrap（块长、次数、种子）都和主表一样，"
               "所以主结果门槛那一行和主表逐位一致。完整的 SE、CI、bootstrap 在 `_insider_sweep.csv`。"),
              ("- 为什么是探索性：2、4 人是事先定的稳健性取值（CLO-73；CLO-24 11/7 第 4 条，就是上面稳健性表的 "
               "`insiders_2` / `insiders_4`）；1、5、6 人是看过结果以后（12/6）才加的，不是事先定的稳健性检验。"),
              (f"- 门槛越严，A 组越小（{wmax} 天 n_A 从 {int(na.iloc[0]):,} 到 {int(na.iloc[-1]):,}），"
               "估计的噪音越大。"),
              ("- A − C、A − B " + ("没有一行在主检验下显著（p < 0.05）" if not (ac_ab.p < 0.05).any()
                                   else "有 p < 0.05 的行，见下一条")
               + (f"，A − C 最小的 p 是 {_p(ac_min.p)}（门槛 {int(ac_min.min_people)} 人、"
                  f"{int(ac_min.window_trading_days)} 天，bootstrap {_p(ac_min.get('boot_p', np.nan))}）。")),
              ("- 主检验下 p < 0.05 的行：" + (sig_rows if len(sig) else "没有") +
               f"。这是事后看到的，未校正多重比较（这张表一共 {n_tests} 个检验），不作为证据。"),
              "- 这张表不当成结论，只用来说明门槛变了结果怎么动。", ""]
    return lines


# ---------------------------------------------------------------- output

def _pct(x) -> str:
    return "–" if x is None or not np.isfinite(x) else f"{x:+.2%}"


def _p(x) -> str:
    return "–" if x is None or not np.isfinite(x) else ("<0.001" if x < 0.001 else f"{x:.3f}")


def to_markdown(main: pd.DataFrame, robust: pd.DataFrame, version: int, windows, sweep=None) -> str:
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
    def robust_cell(r) -> str:
        if r.empty:
            return "–"
        r = r.iloc[0]
        return f"{_pct(r.estimate)} (p {_p(r.p)}; boot {_p(r.get('boot_p', np.nan))})"

    for name in CONTRASTS:
        lines += ["", f"### Robustness: {name} (estimate, p, block-bootstrap p)", "",
                  "| Variant | " + " | ".join(f"{w}d" for w in windows) + " | n in A (180d) |",
                  "|---|" + "--:|" * (len(windows) + 1)]
        for v in robust["variant"].unique():
            cells = [robust_cell(robust[(robust.variant == v) & (robust.comparison == name)
                                        & (robust.window_trading_days == w)]) for w in windows]
            nA = robust[(robust.variant == v) & (robust.window_trading_days == max(windows))]["n_A_rows"]
            label = f"`{v}`" + ("（log 点差，只看方向和 p）" if v == "log_excess" else "")
            lines.append(f"| {label} | " + " | ".join(cells) + f" | {int(nA.iloc[0]) if len(nA) else 0:,} |")
    for v in LEVEL_VARIANTS:
        if not robust["comparison"].isin(list(CELL_MEANS)).any() or v not in set(robust["variant"]):
            continue
        lines += ["", f"### Robustness: 各组水平，`{v}`（estimate, p, block-bootstrap p）", "",
                  "| 组 | " + " | ".join(f"{w}d" for w in windows) + f" | n ({max(windows)}d) |",
                  "|---|" + "--:|" * (len(windows) + 1)]
        for name in CELL_MEANS:
            sel = robust[(robust.variant == v) & (robust.comparison == name)]
            cells = [robust_cell(sel[sel.window_trading_days == w]) for w in windows]
            n = sel[sel.window_trading_days == max(windows)]["n_rows"]
            lines.append(f"| {name} | " + " | ".join(cells) + f" | {int(n.iloc[0]) if len(n) else 0:,} |")
    lines += ["", "### 口径（每一行是什么）", "",
              "- 一行 = 一个窗口 × 一个比较。A = 高管在卖 + 基金在买，B = 只有高管卖，C = 只有基金买，D = 都没有（spec 6）。",
              ("- Estimate = 组内平均超额收益（股票 − SPY，同一入场日和出场日）的差；A、B、C、D 四行是各组平均本身和 0 比。"
               "每个公司季度权重相同。样本和 `12_backtest_report.sql` 第 3、4 节一样：universe 内全部事件，截断的照算，"
               "`window_not_available` 不算，`no_price_after_entry` 没有收益（退市敏感性 `delist_30` / `delist_100` 除外："
               "按 spec 5.2，`is_truncated` 包括这类事件，记退市收益）。"),
              ("- 95% CI、t、p（主结果）：按信号季度聚类的标准误（cluster-robust，CR1），t 分布自由度 = 季度数 − 1。"
               "只有 31 个季度，聚类数偏少，所以用 t(G−1) 而不是正态。"),
              ("- Block-bootstrap p（补充）：按连续季度重抽（circular moving block），块长 = ceil(窗口 / 63 个交易日)，"
               "即 30 天 1 季、90 天 2 季、180 天 3 季。180 天的窗口和后两个季度的窗口重叠，按季度聚类管不到这一点，"
               "bootstrap 把相邻季度放在一起抽。和主结果并列如实报告。"),
              "- 某组少于 `reporting.min_cell_n` 个收益：只列 n，不报 t（spec 8）。",
              ("- 稳健性表每格 = 估计（p = 主结果的 CR1 + t(G−1)；boot = block bootstrap p，块长、重抽次数、"
               "种子都和主表一样，所以 `main` 那一行和主表一致）。bootstrap 的 SE 和 95% CI 在 `_robustness.csv`。"),
              ("- `log_excess` 不当效应大小，只看方向和 p：log 超额收益的均值约等于简单均值减去方差的一半，"
               "组内越分散，log 均值越低；C 组两头的尾巴都比 A 厚，所以 log 下 A − C 的差主要反映 C 更分散，"
               "不是 A 多赚了这么多百分点。"),
              ("- 各组水平那张表：`bench_universe_ew` 下 A、B、C、D 各组本身的平均超额收益（股票 − 同季度 universe "
               "等权平均）。第二种基准是为了看\"各组都跑输 SPY\"是不是只是大小盘的差别，差值里基准抵消了，要看各组水平。"),
              "- 稳健性每一行只改一处，其他和主结果一样：",
              ]
    for v, (what, basis) in VARIANTS.items():
        lines.append(f"  - `{v}`：{what}（依据：{basis}）")
    lines += [("- 没做的稳健性检验（因为时间不做，列为局限）：按持仓股数加权的\"基金在买\"（CLO-73 12/4）、"
               "D10 v3 旧规则 `most_held_cusip`（CLO-24 11/23）、2023-04 以前不排除 10b5-1（spec 3.1）、"
               "股价 ≥ $5（spec 2）。前两项是 Frank 12/4 定的，12/6 改成不做。这几项都要改 11 或 Gold 才能做。"), ""]
    if sweep is not None and len(sweep):
        lines = lines[:-1] + sweep_markdown(sweep, windows)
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
    robust = robustness_table(rows, events, cfg, bootstrap_reps=args.bootstrap_reps, seed=args.seed)
    sweep = insider_sweep_table(rows, events, cfg, bootstrap_reps=args.bootstrap_reps, seed=args.seed)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    main_t.insert(0, "config_version", version)
    robust.insert(0, "config_version", version)
    sweep.insert(0, "config_version", version)
    main_t.to_csv(f"{out}_main.csv", index=False)
    robust.to_csv(f"{out}_robustness.csv", index=False)
    sweep.to_csv(f"{out}_insider_sweep.csv", index=False)
    Path(f"{out}.md").write_text(to_markdown(main_t, robust, version, windows, sweep), encoding="utf-8")
    print(f"config v{version} · {len(rows):,} rows · {rows['quarter'].nunique()} quarters · "
          f"wrote {out}_main.csv, {out}_robustness.csv, {out}_insider_sweep.csv, {out}.md")
    print(main_t[main_t.comparison.isin(list(CONTRASTS))][
        ["window_trading_days", "comparison", "estimate", "se_cluster", "t", "p", "ci95_low", "ci95_high"]
        + (["boot_p"] if "boot_p" in main_t else [])].to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
