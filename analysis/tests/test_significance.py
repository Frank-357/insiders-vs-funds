"""CLO-73: the clustered tests, the bootstrap and the robustness variants, on synthetic backtests."""
import math
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("yaml")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import significance as sig  # noqa: E402

CFG = {
    "version": 6,
    "insider_selling": {"min_distinct_people": 3},
    "fund_buying": {"growth_percentile": 0.80},
    "returns": {"windows_trading_days": [30, 90, 180], "delisting_return_sensitivity": [-0.30, -1.00]},
    "reporting": {"min_cell_n": 30},
}
LOADING = {"sell_buy": 1.5, "sell_nobuy": 1.0, "nosell_buy": 0.5, "nosell_nobuy": 1.0}


def _quarters(G):
    return [f"{2018 + i // 4}Q{i % 4 + 1}" for i in range(G)]


def _cutoff(xs, p):  # PERCENTILE_CONT, written out again so the test does not reuse the module
    xs = sorted(xs)
    pos = p * (len(xs) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (pos - lo) * (xs[hi] - xs[lo])


def make_backtest(G=31, firms=300, effect=0.0, shock_sd=0.10, noise_sd=0.30, seed=0):
    """BACKTEST_EVENT and EVENT_RETURN exports with a known A effect and quarter shocks.

    The quarter shock loads differently on each cell (A 1.5, C 0.5), so A - C carries a common
    quarter component: the returns of one quarter are correlated and a naive SE is too small.
    """
    rng = np.random.default_rng(seed)
    ev, rt = [], []
    for q in _quarters(G):
        sellers = rng.choice([0, 0, 0, 1, 2, 3, 4, 5], size=firms)
        growth = np.round(rng.normal(0.05, 0.10, size=firms), 3)
        in_u = rng.random(firms) > 0.1
        cut = _cutoff([g for g, u in zip(growth, in_u) if u], 0.80)
        shocks = {w: rng.normal(0, shock_sd) for w in (30, 90, 180)}
        for i in range(firms):
            cik = f"{i:010d}"
            cell = None
            if in_u[i]:
                cell = ("sell" if sellers[i] >= 3 else "nosell") + "_" + ("buy" if growth[i] > cut else "nobuy")
            ev.append({"ISSUER_CIK": cik, "QUARTER": q, "IN_UNIVERSE": bool(in_u[i]),
                       "N_INSIDER_SELLERS": int(sellers[i]), "HOLDER_GROWTH_PCT": growth[i],
                       "IS_INSIDER_SELLING": bool(sellers[i] >= 3),
                       "IS_FUND_BUYING": bool(growth[i] > cut) if in_u[i] else None,
                       "GROWTH_CUTOFF": cut if in_u[i] else None, "CELL": cell, "CONFIG_VERSION": 6})
            if not in_u[i]:
                continue
            u = rng.random()
            for w in (30, 90, 180):
                status = "ok" if u > 0.06 else ("truncated" if u > 0.01 else "no_price_after_entry")
                if q == _quarters(G)[-1] and w == 180 and i % 50 == 0:
                    status = "window_not_available"
                spy = 0.01 * w / 30
                ex = LOADING[cell] * shocks[w] + rng.normal(0, noise_sd) + (effect if cell == "sell_buy" else 0)
                stock = None if status in ("no_price_after_entry", "window_not_available") else spy + ex
                rt.append({"ISSUER_CIK": cik, "QUARTER": q, "WINDOW_TRADING_DAYS": w, "CELL": cell,
                           "RETURN_STATUS": status, "IS_TRUNCATED": status in ("truncated", "no_price_after_entry"),
                           "STOCK_RETURN": stock, "SPY_RETURN": None if stock is None else spy,
                           "EXCESS_RETURN": None if stock is None else ex, "CONFIG_VERSION": 6})
    return sig._lower(pd.DataFrame(ev)), sig._lower(pd.DataFrame(rt))


# ---------------------------------------------------------------- Student t

@pytest.mark.parametrize("q,df,expected", [
    (0.975, 30, 2.042272456301238),   # textbook t tables / scipy.stats.t.ppf
    (0.975, 10, 2.228138851986274),
    (0.975, 1, 12.706204736174698),
    (0.975, 1e6, 1.959966),
])
def test_t_quantile_matches_tables(q, df, expected):
    assert sig.t_quantile(q, df) == pytest.approx(expected, rel=1e-6)


def test_t_two_sided_p():
    assert sig.t_two_sided_p(1.0, 1) == pytest.approx(0.5, abs=1e-12)   # Cauchy
    assert sig.t_two_sided_p(2.042272456301238, 30) == pytest.approx(0.05, abs=1e-9)
    assert sig.t_two_sided_p(0.0, 30) == pytest.approx(1.0)
    assert sig.t_two_sided_p(-3.0, 30) == sig.t_two_sided_p(3.0, 30)


def test_t_against_scipy_if_installed():
    stats = pytest.importorskip("scipy.stats")
    for t, df in [(0.3, 30), (1.7, 30), (2.5, 7), (4.0, 30), (-1.1, 12)]:
        assert sig.t_two_sided_p(t, df) == pytest.approx(2 * stats.t.sf(abs(t), df), rel=1e-8)


# ---------------------------------------------------------------- clustered covariance

def _sandwich(y, cells, quarters):
    """CR1 written the textbook way with matrices, to check the per-quarter-sums shortcut."""
    X = np.column_stack([(np.asarray(cells) == c).astype(float) for c in sig.CELLS])
    y = np.asarray(y, float)
    XtX_inv = np.linalg.inv(X.T @ X)
    beta = XtX_inv @ X.T @ y
    u = y - X @ beta
    meat = np.zeros((4, 4))
    qs = np.asarray(quarters)
    for g in np.unique(qs):
        s = X[qs == g].T @ u[qs == g]
        meat += np.outer(s, s)
    G, N, K = len(np.unique(qs)), len(y), 4
    return beta, G / (G - 1) * (N - 1) / (N - K) * XtX_inv @ meat @ XtX_inv


def test_cluster_means_equal_textbook_sandwich():
    _, rt = make_backtest(G=12, firms=80, seed=1)
    d = rt[(rt.window_trading_days == 90) & rt.excess_return.notna()]
    means, V, n, G = sig.cluster_means(d.excess_return, d.cell, d.quarter)
    beta, V2 = _sandwich(d.excess_return, d.cell, d.quarter)
    assert G == 12 and n.sum() == len(d)
    np.testing.assert_allclose(means, beta, rtol=1e-12)
    np.testing.assert_allclose(V, V2, rtol=1e-10)
    for c, cell in enumerate(sig.CELLS):
        assert means[c] == pytest.approx(d[d.cell == cell].excess_return.mean())


def test_cluster_se_against_statsmodels_if_installed():
    sm = pytest.importorskip("statsmodels.api")
    _, rt = make_backtest(G=31, firms=60, seed=2)
    d = rt[(rt.window_trading_days == 180) & rt.excess_return.notna()].reset_index(drop=True)
    X = pd.DataFrame({c: (d.cell == c).astype(float) for c in sig.CELLS})
    fit = sm.OLS(d.excess_return.to_numpy(), X).fit(
        cov_type="cluster", cov_kwds={"groups": pd.factorize(d.quarter)[0]}, use_t=True)
    means, V, _, _ = sig.cluster_means(d.excess_return, d.cell, d.quarter)
    np.testing.assert_allclose(means, fit.params.to_numpy(), rtol=1e-10)
    np.testing.assert_allclose(V, fit.cov_params().to_numpy(), rtol=1e-8)
    c = np.array(sig.CONTRASTS["A-C"], float)
    tt = fit.t_test(c)
    t = sig.comparison_table(d, "excess_return", 30, [180], {"A-C": sig.CONTRASTS["A-C"]}).iloc[0]
    assert t.t == pytest.approx(float(np.squeeze(tt.tvalue)), rel=1e-8)
    assert t.p == pytest.approx(float(np.squeeze(tt.pvalue)), rel=1e-6)  # statsmodels also uses t(G - 1)


def test_known_effect_is_recovered_and_naive_se_is_too_small():
    _, rt = make_backtest(G=31, firms=300, effect=-0.05, shock_sd=0.30, seed=3)
    rows = rt[rt.window_trading_days == 30]
    t = sig.comparison_table(rows, "excess_return", 30, [30], sig.CONTRASTS).set_index("comparison")
    ac = t.loc["A-C"]
    assert abs(ac.estimate - (-0.05)) < 3 * ac.se_cluster
    assert ac.df == 30 and ac.n_quarters == 31
    assert ac.ci95_low < ac.estimate < ac.ci95_high
    d = rows[rows.excess_return.notna()]
    a, c = d[d.cell == "sell_buy"].excess_return, d[d.cell == "nosell_buy"].excess_return
    naive = math.sqrt(a.var() / len(a) + c.var() / len(c))
    assert ac.se_cluster > 2 * naive  # the shock loads 1.5 on A and 0.5 on C


def test_cluster_test_has_close_to_nominal_size_when_there_is_no_effect():
    rejections_cluster, rejections_naive, sims = 0, 0, 150
    for s in range(sims):
        _, rt = make_backtest(G=31, firms=150, effect=0.0, shock_sd=0.30, seed=100 + s)
        rows = rt[(rt.window_trading_days == 30) & rt.excess_return.notna()]
        r = sig.comparison_table(rows, "excess_return", 5, [30], {"A-C": sig.CONTRASTS["A-C"]}).iloc[0]
        rejections_cluster += r.p < 0.05
        a, c = rows[rows.cell == "sell_buy"].excess_return, rows[rows.cell == "nosell_buy"].excess_return
        z = (a.mean() - c.mean()) / math.sqrt(a.var() / len(a) + c.var() / len(c))
        rejections_naive += abs(z) > 1.96
    assert 0.0 <= rejections_cluster / sims <= 0.12
    assert rejections_naive / sims > 0.25


def test_small_cells_get_n_only():
    _, rt = make_backtest(G=8, firms=30, seed=4)
    t = sig.comparison_table(rt, "excess_return", 10_000, [30], sig.CONTRASTS)
    assert t.t.isna().all() and (t.note == "small sample: n only").all()
    assert t.estimate.notna().all()


# ---------------------------------------------------------------- block bootstrap

def test_one_block_of_every_quarter_reproduces_the_estimate():
    _, rt = make_backtest(G=10, firms=60, seed=5)
    d = rt[(rt.window_trading_days == 90) & rt.excess_return.notna()]
    means, _, _, _ = sig.cluster_means(d.excess_return, d.cell, d.quarter)
    est = float(np.dot(sig.CONTRASTS["A-C"], means))
    out = sig.block_bootstrap(d.excess_return, d.cell, d.quarter, {"A-C": sig.CONTRASTS["A-C"]},
                              block_len=10, reps=50, seed=0)
    draws, bad = out["A-C"]
    assert bad == 0 and len(draws) == 50
    np.testing.assert_allclose(draws, est, rtol=1e-12)  # a circular block of length G = every quarter once


def test_bootstrap_se_close_to_cluster_se_with_one_quarter_blocks():
    _, rt = make_backtest(G=31, firms=200, effect=-0.05, seed=6)
    rows = rt[rt.window_trading_days == 30]
    t = sig.comparison_table(rows, "excess_return", 30, [30], {"A-C": sig.CONTRASTS["A-C"]},
                             bootstrap_reps=4000, seed=1).iloc[0]
    assert t.boot_block_quarters == 1
    assert t.boot_se == pytest.approx(t.se_cluster, rel=0.25)
    assert t.boot_ci95_low < t.estimate < t.boot_ci95_high
    again = sig.comparison_table(rows, "excess_return", 30, [30], {"A-C": sig.CONTRASTS["A-C"]},
                                 bootstrap_reps=4000, seed=1).iloc[0]
    assert again.boot_p == t.boot_p  # same seed, same draws


def test_block_length_follows_the_window():
    _, rt = make_backtest(G=12, firms=40, seed=7)
    t = sig.comparison_table(rt, "excess_return", 5, [30, 90, 180], {"A-C": sig.CONTRASTS["A-C"]},
                             bootstrap_reps=50, seed=0)
    assert t.boot_block_quarters.tolist() == [1, 2, 3]


# ---------------------------------------------------------------- cells, versions, variants

def _events_one_quarter():
    return pd.DataFrame({
        "issuer_cik": [f"{i:010d}" for i in range(6)],
        "quarter": ["2020Q1"] * 6,
        "in_universe": [True, True, True, True, True, False],
        "n_insider_sellers": [0, 1, 2, 3, 4, 9],
        "holder_growth_pct": [0.0, 0.1, 0.2, 0.3, 0.4, 9.0],
    })


def test_assign_cells_cutoff_and_thresholds():
    ev = _events_one_quarter()
    # universe growth 0, .1, .2, .3, .4 -> PERCENTILE_CONT(0.8) = 0.32; strictly above -> only 0.4
    c = sig.assign_cells(ev, 3, 0.80)
    assert len(c) == 5  # out-of-universe row has no cell
    assert c.tolist() == ["nosell_nobuy", "nosell_nobuy", "nosell_nobuy", "sell_nobuy", "sell_buy"]
    assert sig.assign_cells(ev, 2, 0.80).tolist()[2] == "sell_nobuy"
    assert sig.assign_cells(ev, 4, 0.80).tolist()[3] == "nosell_nobuy"
    # 0.75 -> cutoff 0.3 exactly; 0.3 is not strictly above it
    assert sig.assign_cells(ev, 3, 0.75).tolist()[3:] == ["sell_nobuy", "sell_buy"]
    zero = sig.assign_cells(ev, 3, 0.80, nosell_max_people=0).tolist()
    assert zero[0] == "nosell_nobuy" and pd.isna(zero[1]) and pd.isna(zero[2]) and zero[3] == "sell_nobuy"


def test_check_versions():
    ev, rt = make_backtest(G=3, firms=10, seed=8)
    assert sig.check_versions(ev, rt, CFG, 6) == 6
    with pytest.raises(ValueError, match="not --config-version"):
        sig.check_versions(ev, rt, CFG, 5)
    with pytest.raises(ValueError, match="signals.yaml is version 5"):
        sig.check_versions(ev, rt, {**CFG, "version": 5}, None)
    mixed = rt.copy()
    mixed.loc[mixed.index[0], "config_version"] = 5
    with pytest.raises(ValueError, match="mix config versions"):
        sig.check_versions(ev, mixed, CFG, 6)


def test_prepare_drops_unfinished_windows_and_checks_cells():
    ev, rt = make_backtest(G=4, firms=60, seed=9)
    rows = sig.prepare(ev, rt, CFG)
    assert (rows.return_status != "window_not_available").all()
    assert len(rows) == (rt.return_status != "window_not_available").sum()
    broken = rt.copy()
    broken.loc[broken.index[0], "cell"] = "sell_buy" if broken.cell.iloc[0] != "sell_buy" else "nosell_nobuy"
    with pytest.raises(ValueError, match="cell that the config thresholds do not give"):
        sig.prepare(ev, broken, CFG)


def test_delisting_adjusted_and_winsorized():
    rows = pd.DataFrame({
        "return_status": ["ok", "truncated", "no_price_after_entry"],
        "stock_return": [0.10, 0.20, np.nan], "spy_return": [0.05, 0.02, np.nan],
        "excess_return": [0.05, 0.18, np.nan], "window_trading_days": [30, 30, 30]})
    y = sig.delisting_adjusted(rows, -0.30)
    assert y.tolist()[0] == pytest.approx(0.05)
    assert y.tolist()[1] == pytest.approx(1.2 * 0.7 - 1 - 0.02)
    assert y.tolist()[2] == pytest.approx(-0.30)
    assert sig.delisting_adjusted(rows, -1.0).tolist()[1] == pytest.approx(-1.0 - 0.02)
    w = pd.DataFrame({"excess_return": np.arange(101, dtype=float), "window_trading_days": 90})
    out = sig.winsorized(w)
    assert out.min() == pytest.approx(1.0) and out.max() == pytest.approx(99.0)


def test_every_variant_runs_and_main_variant_equals_main_table():
    ev, rt = make_backtest(G=8, firms=150, effect=-0.03, seed=10)
    rows = sig.prepare(ev, rt, CFG)
    robust = sig.robustness_table(rows, ev, CFG)
    assert set(robust.variant) == set(sig.VARIANTS)
    main = sig.comparison_table(rows, "excess_return", 30, [30, 90, 180], sig.CONTRASTS)
    m = robust[robust.variant == "main"].reset_index(drop=True)
    np.testing.assert_allclose(m.estimate, main.estimate)
    np.testing.assert_allclose(m.se_cluster, main.se_cluster)
    by = robust.set_index(["variant", "window_trading_days", "comparison"])
    # more people needed -> fewer A events; a higher percentile -> fewer A events
    assert by.loc[("insiders_4", 30, "A-C"), "n_A"] < by.loc[("main", 30, "A-C"), "n_A"]
    assert by.loc[("insiders_2", 30, "A-C"), "n_A"] > by.loc[("main", 30, "A-C"), "n_A"]
    assert by.loc[("pctile_90", 30, "A-C"), "n_A"] < by.loc[("pctile_70", 30, "A-C"), "n_A"]
    # survivors only drops truncated rows; -100% adds the no_price_after_entry rows back
    assert by.loc[("survivors_only", 30, "A-C"), "n_rows"] < by.loc[("main", 30, "A-C"), "n_rows"]
    assert by.loc[("delist_100", 30, "A-C"), "n_rows"] > by.loc[("main", 30, "A-C"), "n_rows"]


def test_main_writes_the_three_files(tmp_path):
    ev, rt = make_backtest(G=6, firms=120, seed=11)
    ev.columns = [c.upper() for c in ev.columns]  # Snowflake exports are upper case
    rt.columns = [c.upper() for c in rt.columns]
    ev.to_csv(tmp_path / "be.csv", index=False)
    rt.to_csv(tmp_path / "er.csv", index=False)
    cfg = tmp_path / "signals.yaml"
    import yaml

    cfg.write_text(yaml.safe_dump(CFG))
    out = tmp_path / "res" / "sig"
    assert sig.main(["--events", str(tmp_path / "be.csv"), "--returns", str(tmp_path / "er.csv"),
                     "--config", str(cfg), "--config-version", "6", "--out", str(out),
                     "--bootstrap-reps", "200"]) == 0
    main = pd.read_csv(f"{out}_main.csv")
    assert set(main.comparison) == set(sig.CONTRASTS) | set(sig.CELL_MEANS)
    assert (main.config_version == 6).all() and main.boot_p.notna().any()
    assert set(pd.read_csv(f"{out}_robustness.csv").variant) == set(sig.VARIANTS)
    md = Path(f"{out}.md").read_text(encoding="utf-8")
    assert "| A-C | 180d |" in md and "口径" in md and "v6" in md
    # the CIK column stayed a string with its leading zeros
    assert sig.read_export(tmp_path / "be.csv").issuer_cik.str.len().eq(10).all()


def test_cells_agree_with_backtest_check():
    """assign_cells and analysis/backtest_check.py (CLO-72) give the same cutoffs and cells."""
    import backtest_check as bc

    ev, _ = make_backtest(G=5, firms=200, seed=12)
    assert len(bc.check_events(ev, 0.80)) == 0  # the synthetic events follow the rules
    for p in (0.70, 0.80, 0.90):
        ours = sig.assign_cells(ev, 3, p)
        u = ev[sig._bool(ev.in_universe)]
        for q, g in u.groupby("quarter"):
            cut = bc.percentile_cont(g.holder_growth_pct.tolist(), p)
            expected = [bc.cell(s >= 3, x > cut) for s, x in zip(g.n_insider_sellers, g.holder_growth_pct)]
            got = ours.reindex(pd.MultiIndex.from_arrays([g.issuer_cik, g.quarter])).tolist()
            assert got == expected, q
