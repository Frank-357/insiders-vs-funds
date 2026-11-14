"""CLO-71: the summary the slide shows is recomputed correctly from the company rows."""
import sys
from pathlib import Path

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("matplotlib")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checkin_result as cr  # noqa: E402


def _rows():
    return pd.DataFrame({
        "issuer_cik": ["1", "2", "3", "1", "2", "3"],
        "quarter": ["2025Q3"] * 6,
        "cell": ["sell_buy"] * 6,
        "n_days": [30, 30, 30, 90, 90, 90],
        "is_truncated": [False, False, True, False, False, False],
        "excess": [0.10, -0.20, 3.00, 0.0, 0.05, -0.05],
    })


def test_median_is_robust_to_one_big_winner():
    s = cr.summarize(_rows()).set_index("n_days")
    assert s.loc[30, "n"] == 3
    assert s.loc[30, "median_excess"] == pytest.approx(0.10)
    assert s.loc[30, "mean_excess"] == pytest.approx(2.90 / 3)
    assert s.loc[30, "hit_rate"] == pytest.approx(2 / 3)
    assert s.loc[30, "truncated_share"] == pytest.approx(1 / 3)


def test_markdown_puts_median_first():
    md = cr.to_markdown(cr.summarize(_rows()), [30, 90])
    assert "30d median (mean)" in md
    assert "+10.0% (+96.7%)" in md


def test_duplicate_company_window_rows_are_refused(tmp_path):
    rows = pd.concat([_rows(), _rows().iloc[[0]]])
    path = tmp_path / "rows.csv"
    rows.to_csv(path, index=False)
    assert cr.main([str(path), "--out", str(tmp_path / "out")]) == 1
