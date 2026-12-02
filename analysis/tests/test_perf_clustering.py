"""CLO-64: the slide table is recomputed correctly from the per-run rows of 16_perf_clustering.sql."""
import json
import sys
from pathlib import Path

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("matplotlib")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import perf_clustering as pc  # noqa: E402


def _run(query, layout, run, execution_ms, elapsed_ms, scanned, total, scan_bytes):
    # Column names as snow sql --format json prints them (upper case).
    return {"QUERY_NAME": query, "LAYOUT": layout, "RUN": run, "START_TIME": f"2026-12-01T22:56:{run:02d}-08:00",
            "WAREHOUSE_SIZE": "X-Small", "ELAPSED_MS": elapsed_ms, "COMPILATION_MS": elapsed_ms - execution_ms,
            "QUEUED_MS": 0, "EXECUTION_MS": execution_ms, "PARTITIONS_SCANNED": scanned, "PARTITIONS_TOTAL": total,
            "SCAN_BYTES": scan_bytes, "QUERY_ID": f"q-{query}-{layout}-{run}"}


def _statements():
    runs = [_run("company", "mart", r, e, e + 50, 11, 12, 54_283_264) for r, e in enumerate([337, 67, 60, 63, 67], 1)]
    runs += [_run("company", "by_cik", r, e, e + 100, 1, 8, 1_900_544) for r, e in enumerate([29, 25, 39, 25, 23], 1)]
    # The other statements of the file: a status line, a context table, the SQL's own summary.
    return [[{"status": "Statement executed successfully."}],
            [{"TABLE_NAME": "FACT_INSIDER_TXN", "AVERAGE_DEPTH": 12.0}],
            runs,
            [{"QUERY_NAME": "company", "LAYOUT": "mart", "N_RUNS": 5, "MEDIAN_EXECUTION_MS": "67.000"}]]


def test_picks_the_per_run_statement():
    runs = pc.runs_from_json(_statements())
    assert len(runs) == 10 and "partitions_scanned" in runs.columns


def test_no_or_two_per_run_statements_are_refused():
    s = _statements()
    with pytest.raises(ValueError):
        pc.runs_from_json(s[:2])
    with pytest.raises(ValueError):
        pc.runs_from_json(s + [s[2]])


def test_median_is_robust_to_one_slow_first_run():
    summary = pc.summarize(pc.runs_from_json(_statements())).set_index("layout")
    assert summary.loc["mart", "median_execution_ms"] == 67
    assert summary.loc["mart", "median_elapsed_ms"] == 117
    assert summary.loc["by_cik", "median_execution_ms"] == 25
    assert summary.loc["by_cik", "n_runs"] == 5
    assert summary.loc["by_cik", "scan_mb"] == pytest.approx(1.900544)


def test_markdown_rows_in_slide_order():
    md = pc.to_markdown(pc.summarize(pc.runs_from_json(_statements())))
    rows = md.splitlines()[2:]
    assert rows[0].endswith("| MART table as loaded | 11 / 12 | 54.3 | 67 | 117 |")
    assert rows[1].endswith("| copy sorted by issuer_cik | 1 / 8 | 1.9 | 25 | 125 |")


def test_duplicate_runs_are_refused(tmp_path):
    s = _statements()
    s[2] = s[2] + [s[2][0]]
    path = tmp_path / "runs.json"
    path.write_text(json.dumps(s), encoding="utf-8")
    assert pc.main([str(path), "--out", str(tmp_path / "out")]) == 1


def test_writes_table_and_chart(tmp_path):
    path = tmp_path / "runs.json"
    path.write_text(json.dumps(_statements()), encoding="utf-8")
    assert pc.main([str(path), "--out", str(tmp_path / "out")]) == 0
    assert (tmp_path / "out_summary.md").read_text(encoding="utf-8").startswith("| Query |")
    assert (tmp_path / "out.png").stat().st_size > 0
