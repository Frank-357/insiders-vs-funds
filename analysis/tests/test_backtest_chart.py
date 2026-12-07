"""CLO-74: the Findings chart reads the main significance table correctly and draws from it alone."""
import sys
from pathlib import Path

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("matplotlib")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backtest_chart as bc  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MAIN_CSV = ROOT / "docs" / "results" / "backtest_significance_main.csv"


def _table(p_ac=0.45):
    rows = []
    for w in (30, 90, 180):
        for comp, est, n in [("A", -0.02, 30), ("B", -0.01, 90), ("C", -0.03, 190), ("D", -0.02, 800),
                             ("A-C", 0.01, 220), ("A-B", -0.01, 120), ("(A-B)-(C-D)", 0.0, 1110)]:
            rows.append({"config_version": 6, "window_trading_days": w, "comparison": comp, "estimate": est,
                         "n_rows": n, "n_quarters": 31, "df": 30, "p": p_ac if comp == "A-C" else 0.6,
                         "ci95_low": est - 0.02, "ci95_high": est + 0.02})
    return pd.DataFrame(rows)


def test_bars_are_percent_in_slide_order(tmp_path):
    path = tmp_path / "main.csv"
    _table().to_csv(path, index=False)
    b = bc.bars(bc.load(path))
    assert list(b.comparison[:4]) == ["A", "B", "C", "D"]
    assert list(b.window_trading_days.unique()) == [30, 90, 180]
    assert b.estimate.iloc[0] == pytest.approx(-2.0)
    assert b.ci95_low.iloc[0] == pytest.approx(-4.0)


def test_missing_row_or_two_versions_are_refused(tmp_path):
    t = _table()
    path = tmp_path / "main.csv"
    t[~((t.comparison == "C") & (t.window_trading_days == 90))].to_csv(path, index=False)
    with pytest.raises(ValueError, match="window 90"):
        bc.load(path)
    t2 = t.copy()
    t2.loc[0, "config_version"] = 5
    t2.to_csv(path, index=False)
    with pytest.raises(ValueError, match="one config version"):
        bc.load(path)


def test_subtitle_follows_the_p_values():
    assert bc.significance_note(_table()).startswith("None of the tested differences")
    note = bc.significance_note(_table(p_ac=0.01))
    assert note.startswith("Significant") and "A − C at 30 days" in note


def test_committed_table_gives_the_readme_numbers(tmp_path):
    """The twelve bars and A - C of README Findings and the Findings slide, from the committed CSV."""
    main = bc.load(MAIN_CSV)
    b = bc.bars(main).pivot(index="comparison", columns="window_trading_days", values="estimate").round(2)
    assert b.loc["A"].tolist() == [-0.93, -1.85, -2.41]
    assert b.loc["B"].tolist() == [-0.79, -2.12, -1.91]
    assert b.loc["C"].tolist() == [-0.72, -2.88, -3.81]
    assert b.loc["D"].tolist() == [-0.65, -2.17, -2.21]
    ac = main[main.comparison == "A-C"].set_index("window_trading_days")
    assert (ac.estimate * 100).round(2).tolist() == [-0.21, 1.03, 1.40]
    assert round(ac.loc[180, "p"], 2) == 0.45
    out = tmp_path / "chart.png"
    assert bc.main([str(MAIN_CSV), "--out", str(out)]) == 0
    assert out.stat().st_size > 10_000
