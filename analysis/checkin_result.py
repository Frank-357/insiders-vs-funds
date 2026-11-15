"""CLO-71 · P9-2 Check-in result charts and table from snowflake/08_checkin_result.sql.

Input: statement 1 of 08_checkin_result.sql (one row per company x window), saved as CSV
(Snowsight "Download results" or `snow sql ... --format csv`). Column names any case.

    python analysis/checkin_result.py rows.csv --out docs/results/checkin_2025q3

Writes <out>_summary.csv (cell x window: n, mean, median, hit rate, sd, truncated share),
<out>_summary.md (the slide table: median, mean in brackets) and <out>.png (two panels: median
by cell, and every company in cell A). Medians lead because a few large winners pull the means up. The summary is recomputed here from the rows so it can be checked against
statement 2 of the SQL: the two must match.

Spec section 8: one quarter, small sample, no conclusion. No t-tests here (CLO-73).
"""
import argparse
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

CELLS = [  # order and labels used on the slide (spec section 6)
    ("sell_buy", "A · insiders sell, funds buy"),
    ("sell_nobuy", "B · insiders sell only"),
    ("nosell_buy", "C · funds buy only"),
    ("nosell_nobuy", "D · neither"),
]
COLORS = {"sell_buy": "#D6453D", "sell_nobuy": "#E8A33D", "nosell_buy": "#2A78D6", "nosell_nobuy": "#8A94A0"}


def summarize(rows: pd.DataFrame) -> pd.DataFrame:
    g = rows.groupby(["cell", "n_days"])
    out = pd.DataFrame({
        "n": g.size(),
        "n_with_return": g["excess"].count(),
        "mean_excess": g["excess"].mean(),
        "median_excess": g["excess"].median(),
        "hit_rate": g["excess"].apply(lambda s: (s.dropna() > 0).mean()),
        "sd_excess": g["excess"].std(),
        "truncated_share": g["is_truncated"].mean(),
    }).reset_index()
    order = {c: i for i, (c, _) in enumerate(CELLS)}
    return out.sort_values(["cell", "n_days"], key=lambda s: s.map(order) if s.name == "cell" else s)


def to_markdown(summary: pd.DataFrame, windows) -> str:
    head = "| Cell | n | " + " | ".join(f"{w}d median (mean)" for w in windows) + " |"
    sep = "|---|--:|" + "--:|" * len(windows)
    lines = [head, sep]
    for cell, label in CELLS:
        s = summary[summary.cell == cell]
        if s.empty:
            continue
        n = int(s.n.max())
        vals = []
        for w in windows:
            r = s[s.n_days == w]
            vals.append("–" if r.empty else f"{r.median_excess.iloc[0]:+.1%} ({r.mean_excess.iloc[0]:+.1%})")
        lines.append(f"| {label} | {n:,} | " + " | ".join(vals) + " |")
    return "\n".join(lines)


def plot(rows: pd.DataFrame, summary: pd.DataFrame, windows, path: str, quarter: str) -> None:
    plt.rcParams.update({"font.family": "Helvetica", "font.size": 11})
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5.2), gridspec_kw={"width_ratios": [1.15, 1]})

    # Panel 1: median excess return by cell and window (means are in the table).
    width = 0.2
    for i, (cell, label) in enumerate(CELLS):
        s = summary[summary.cell == cell].set_index("n_days").reindex(windows)
        xs = [j + (i - 1.5) * width for j in range(len(windows))]
        med = s.median_excess * 100
        ax1.bar(xs, med, width * 0.92, color=COLORS[cell],
                label=f"{label} (n={int(s.n.max()) if s.n.notna().any() else 0:,})")
        for x, v in zip(xs, med):
            if pd.notna(v):
                ax1.text(x, v + (0.35 if v >= 0 else -0.35), f"{v:+.1f}", ha="center",
                         va="bottom" if v >= 0 else "top", fontsize=8.5, color="#1D2B3A")
    ax1.axhline(0, color="#1D2B3A", lw=0.8)
    ax1.set_xticks(range(len(windows)), [f"{w} trading days" for w in windows])
    ax1.set_ylabel("Median excess return vs SPY (pp)")
    ax1.set_title(f"Median excess return by cell · {quarter}", loc="left", fontsize=12)
    ax1.legend(frameon=False, fontsize=9, loc="best")
    ax1.spines[["top", "right"]].set_visible(False)

    # Panel 2: every company in cell A, one dot per window.
    a = rows[rows.cell == "sell_buy"]
    for j, w in enumerate(windows):
        v = a[a.n_days == w]
        jitter = ((v.reset_index().index % 9) - 4) * 0.035
        ax2.scatter(j + jitter.values, v.excess * 100, s=16, alpha=0.6, color=COLORS["sell_buy"],
                    edgecolor="none")
        if not v.empty:
            ax2.hlines(v.excess.median() * 100, j - 0.28, j + 0.28, color="#1D2B3A", lw=2)
    ax2.axhline(0, color="#1D2B3A", lw=0.8)
    ax2.set_xticks(range(len(windows)), [f"{w}d" for w in windows])
    ax2.set_ylabel("Excess return vs SPY (pp)")
    n_a = a.issuer_cik.nunique()
    ax2.set_title(f"Cell A, every company (n={n_a:,}) · line = median", loc="left", fontsize=12)
    ax2.spines[["top", "right"]].set_visible(False)

    fig.text(0.01, 0.005, "One quarter, small sample: no conclusion yet (spec section 8). Medians, because a few "
             "large winners pull the means up. Entry = first close after the event date; buy-and-hold minus SPY.",
             fontsize=9, color="#4F5F72")
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(path, dpi=200)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("rows_csv")
    p.add_argument("--out", required=True, help="path prefix for the outputs")
    args = p.parse_args(argv)

    rows = pd.read_csv(args.rows_csv)
    rows.columns = [c.lower() for c in rows.columns]
    rows["is_truncated"] = rows["is_truncated"].astype(str).str.lower().isin(["true", "1"])
    dupes = rows.duplicated(["issuer_cik", "n_days"]).sum()
    if dupes:
        print(f"error: {dupes} duplicate (issuer_cik, n_days) rows; one row per company x window expected",
              file=sys.stderr)
        return 1
    windows = sorted(rows.n_days.unique())
    quarter = ", ".join(sorted(rows["quarter"].astype(str).unique()))

    summary = summarize(rows)
    summary.to_csv(f"{args.out}_summary.csv", index=False)
    md = to_markdown(summary, windows)
    with open(f"{args.out}_summary.md", "w", encoding="utf-8") as f:
        f.write(md + "\n")
    plot(rows, summary, windows, f"{args.out}.png", quarter)
    print(md)
    print(f"\nrows: {len(rows):,} · companies: {rows.issuer_cik.nunique():,} · "
          f"missing excess: {rows.excess.isna().sum()} · truncated: {rows.is_truncated.sum()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
