"""CLO-64 · P7-7 Slide table and chart of the clustering experiment in snowflake/16_perf_clustering.sql.

Input: the output of the SQL file as JSON, one list per statement:

    snow sql -c <connection_name> -f snowflake/16_perf_clustering.sql \
      -D "CIK=0001018724" -D "QUARTER=2025Q3" --format json > perf_runs.json
    python analysis/perf_clustering.py perf_runs.json --out docs/results/perf_clustering

The rows used are those of the "every run" statement (one row per query x layout x run). Writes
<out>_summary.md (the slide table) and <out>.png (partitions and MB the fact-table scan read, and
the median execution time). The medians are recomputed here from the runs, so they can be checked
against the SQL's own summary statement: the two must match.

Partitions and MB come from the query profile (GET_QUERY_OPERATOR_STATS, TableScan) and do not change
from run to run; times do (warehouse cache, other queries), so the chart shows medians.
"""
import argparse
import json
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

RUN_COLUMNS = {"query_name", "layout", "run", "start_time", "warehouse_size", "elapsed_ms", "execution_ms",
               "compilation_ms", "queued_ms", "partitions_scanned", "partitions_total", "scan_bytes"}
QUERIES = [  # order and labels used on the slide
    ("company", "One company's Form 4 lines (MCP txn_summary_sql, issuer_cik = ...)"),
    ("quarter", "One quarter's insider-selling lines (06, quarter = ...)"),
]
LAYOUTS = [
    ("mart", "MART table as loaded"),
    ("by_cik", "copy sorted by issuer_cik"),
    ("by_quarter", "copy sorted by quarter"),
]
COLORS = {"mart": "#8A94A0", "by_cik": "#2A78D6", "by_quarter": "#E8A33D"}


def runs_from_json(statements) -> pd.DataFrame:
    """The rows of the one statement whose columns are those of the per-run statement."""
    found = [rows for rows in statements
             if isinstance(rows, list) and rows and RUN_COLUMNS <= {k.lower() for k in rows[0]}]
    if len(found) != 1:
        raise ValueError(f"expected one per-run result set in the JSON, found {len(found)}")
    runs = pd.DataFrame(found[0])
    runs.columns = [c.lower() for c in runs.columns]
    return runs


def summarize(runs: pd.DataFrame) -> pd.DataFrame:
    g = runs.groupby(["query_name", "layout"])
    out = pd.DataFrame({
        "n_runs": g.size(),
        "partitions_scanned": g["partitions_scanned"].first(),
        "partitions_total": g["partitions_total"].first(),
        "scan_mb": g["scan_bytes"].first() / 1e6,
        "median_execution_ms": g["execution_ms"].median(),
        "median_elapsed_ms": g["elapsed_ms"].median(),
        "median_compilation_ms": g["compilation_ms"].median(),
        "max_queued_ms": g["queued_ms"].max(),
    }).reset_index()
    q_order = {q: i for i, (q, _) in enumerate(QUERIES)}
    l_order = {k: i for i, (k, _) in enumerate(LAYOUTS)}
    return out.sort_values(["query_name", "layout"],
                           key=lambda s: s.map(q_order if s.name == "query_name" else l_order)).reset_index(drop=True)


def to_markdown(summary: pd.DataFrame) -> str:
    lines = ["| Query | Table layout | Partitions scanned | MB scanned | Execution, median ms | Elapsed, median ms |",
             "|---|---|--:|--:|--:|--:|"]
    for q, q_label in QUERIES:
        for layout, l_label in LAYOUTS:
            r = summary[(summary.query_name == q) & (summary.layout == layout)]
            if r.empty:
                continue
            r = r.iloc[0]
            lines.append(f"| {q_label} | {l_label} | {int(r.partitions_scanned)} / {int(r.partitions_total)} | "
                         f"{r.scan_mb:.1f} | {r.median_execution_ms:.0f} | {r.median_elapsed_ms:.0f} |")
    return "\n".join(lines)


def plot(summary: pd.DataFrame, path: str, n_runs: int, warehouse: str) -> None:
    plt.rcParams.update({"font.family": "Helvetica", "font.size": 11})
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5.2))
    width = 0.26
    for ax, column, ylabel, title, fmt in [
        (ax1, "scan_mb", "MB read by the fact-table scan", "Data scanned (query profile, TableScan)", "{:.1f}"),
        (ax2, "median_execution_ms", f"Execution time, median of {n_runs} runs (ms)",
         f"Execution time · {warehouse} warehouse", "{:.0f}"),
    ]:
        for i, (layout, l_label) in enumerate(LAYOUTS):
            s = summary[summary.layout == layout].set_index("query_name").reindex([q for q, _ in QUERIES])
            xs = [j + (i - 1) * width for j in range(len(QUERIES))]
            ax.bar(xs, s[column], width * 0.92, color=COLORS[layout], label=l_label)
            for x, v, p, t in zip(xs, s[column], s.partitions_scanned, s.partitions_total):
                if pd.notna(v):
                    note = fmt.format(v) + (f"\n{int(p)}/{int(t)} part." if column == "scan_mb" else "")
                    ax.text(x, v, note, ha="center", va="bottom", fontsize=8.5, color="#1D2B3A")
        ax.set_xticks(range(len(QUERIES)), [label.split(" (")[0] for _, label in QUERIES])
        ax.set_ylabel(ylabel)
        ax.set_title(title, loc="left", fontsize=12)
        ax.spines[["top", "right"]].set_visible(False)
        ax.margins(y=0.18)
    ax1.legend(frameon=False, fontsize=9, loc="upper right")
    fig.text(0.01, 0.005, "MART.FACT_INSIDER_TXN and two sorted TEMPORARY copies with the same rows; result cache off; "
             "warm warehouse cache. Elapsed time (in the table) is mostly compilation at this size.",
             fontsize=9, color="#4F5F72")
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(path, dpi=200)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("runs_json", help="output of snow sql -f snowflake/16_perf_clustering.sql --format json")
    p.add_argument("--out", required=True, help="path prefix for the outputs")
    args = p.parse_args(argv)

    with open(args.runs_json, encoding="utf-8") as f:
        runs = runs_from_json(json.load(f))
    dupes = runs.duplicated(["query_name", "layout", "run"]).sum()
    if dupes:
        print(f"error: {dupes} duplicate (query_name, layout, run) rows; one row per run expected", file=sys.stderr)
        return 1
    summary = summarize(runs)
    md = to_markdown(summary)
    with open(f"{args.out}_summary.md", "w", encoding="utf-8") as f:
        f.write(md + "\n")
    warehouse = ", ".join(sorted(runs["warehouse_size"].astype(str).unique()))
    plot(summary, f"{args.out}.png", int(summary.n_runs.max()), warehouse)
    print(md)
    start = pd.to_datetime(runs.start_time, utc=True)
    print(f"\nruns: {len(runs)} · runs per query x layout: {sorted(int(n) for n in summary.n_runs.unique())} · "
          f"max queued ms: {int(summary.max_queued_ms.max())} · runs from {start.min():%Y-%m-%d %H:%M:%S} "
          f"to {start.max():%H:%M:%S} UTC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
