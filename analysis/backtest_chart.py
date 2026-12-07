"""CLO-74 · P9-5 Findings chart of the full-history backtest (2018Q1-2025Q3), from the main significance table.

Input: docs/results/backtest_significance_main.csv, written by analysis/significance.py (CLO-73). No
warehouse access: the chart is redrawn from that file alone.

    python analysis/backtest_chart.py docs/results/backtest_significance_main.csv \
      --out docs/results/backtest_findings.png

Draws the mean excess return over SPY of the four cells (A, B, C, D) in every window, the same twelve
bars as the Findings slide, with the 95% confidence interval of each mean as an error bar (standard
errors clustered by signal quarter, t with G - 1 degrees of freedom: the main test of significance.py),
and the A - C difference with its interval and p above each window. Prints the twelve means and the
A - C rows, so they can be checked against the README table and the slide.

n is the number of company-quarters with a return (the rows behind the mean and its interval). The
README table counts every company-quarter in the cell, so B, C and D there are a few higher: those
company-quarters have no price after the entry day (no_price_after_entry) and so no return.
"""
import argparse
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

CELLS = [  # order, labels and colors of the Findings slide (cell A is the one accent)
    ("A", "A · insiders sell, funds buy", "#1E5AA8"),
    ("B", "B · insiders sell only", "#9A9A9A"),
    ("C", "C · funds buy only", "#4D4D4D"),
    ("D", "D · neither", "#C8C8C8"),
]
CONTRASTS = ["A-C", "A-B", "(A-B)-(C-D)"]  # the comparisons significance.py tests (spec section 6)
INK, INK2 = "#1D2B3A", "#4F5F72"
REQUIRED = {"config_version", "window_trading_days", "comparison", "estimate", "n_rows", "n_quarters",
            "df", "p", "ci95_low", "ci95_high"}


def load(path) -> pd.DataFrame:
    """The main table, one config version, with every cell and A-C in every window."""
    main = pd.read_csv(path)
    missing = REQUIRED - set(main.columns)
    if missing:
        raise ValueError(f"{path}: missing columns {sorted(missing)}")
    versions = main.config_version.unique()
    if len(versions) != 1:
        raise ValueError(f"{path}: expected one config version, found {sorted(versions)}")
    need = [c for c, _, _ in CELLS] + ["A-C"]
    for w, g in main.groupby("window_trading_days"):
        absent = sorted(set(need) - set(g.comparison))
        if absent:
            raise ValueError(f"{path}: window {w} has no row for {absent}")
    return main


def bars(main: pd.DataFrame) -> pd.DataFrame:
    """Cell x window: mean, interval and n, in percent, in slide order."""
    cells = [c for c, _, _ in CELLS]
    b = main[main.comparison.isin(cells)].copy()
    for col in ("estimate", "ci95_low", "ci95_high"):
        b[col] = b[col] * 100
    b["order"] = b.comparison.map({c: i for i, c in enumerate(cells)})
    return b.sort_values(["window_trading_days", "order"]).reset_index(drop=True)


def significance_note(main: pd.DataFrame, alpha: float = 0.05) -> str:
    """One line for the subtitle, read from the p values, not written by hand."""
    tested = main[main.comparison.isin(CONTRASTS)]
    sig = tested[tested.p < alpha]
    if sig.empty:
        return ("None of the tested differences (A \u2212 C, A \u2212 B, (A \u2212 B) \u2212 (C \u2212 D)) "
                f"is significant in the main test (all p \u2265 {alpha:g}).")
    minus = " \u2212 "
    which = ", ".join(f"{c.replace('-', minus)} at {w} days" for c, w in zip(sig.comparison, sig.window_trading_days))
    return f"Significant at p < {alpha:g} in the main test: {which}."


def _pp(x: float) -> str:
    return f"{x:+.2f}".replace("-", "\u2212")


def plot(main: pd.DataFrame, path: str) -> None:
    b = bars(main)
    windows = sorted(b.window_trading_days.unique())
    version = int(main.config_version.iloc[0])
    n_quarters = int(main.n_quarters.max())
    df = int(main.df.max())

    plt.rcParams.update({"font.family": ["Helvetica", "Arial", "DejaVu Sans"], "font.size": 11})
    fig, ax = plt.subplots(figsize=(11, 6.4))
    fig.patch.set_facecolor("white")
    width = 0.2
    lo, hi = b.ci95_low.min(), b.ci95_high.max()
    for i, (cell, label, color) in enumerate(CELLS):
        s = b[b.comparison == cell].set_index("window_trading_days").reindex(windows)
        xs = [j + (i - 1.5) * width for j in range(len(windows))]
        ax.bar(xs, s.estimate, width * 0.9, color=color, edgecolor=INK2, linewidth=0.5, zorder=2,
               label=f"{label} (n = {int(s.n_rows.max()):,})")
        ax.errorbar(xs, s.estimate, yerr=[s.estimate - s.ci95_low, s.ci95_high - s.estimate],
                    fmt="none", ecolor=INK, elinewidth=1, capsize=3, zorder=3)
        for x, v in zip(xs, s.estimate):  # the bar's value, in a row below the lowest error bar
            ax.text(x, lo - 0.45, f"{v:.2f}%".replace("-", "\u2212"), ha="center", va="top", fontsize=9.5,
                    color=INK, fontweight="bold" if cell == "A" else "normal")

    top = max(hi, 0) + 3.2
    for j, w in enumerate(windows):  # A - C above each window: estimate, interval, p
        r = main[(main.comparison == "A-C") & (main.window_trading_days == w)].iloc[0]
        ax.text(j, top - 0.3, f"A \u2212 C {_pp(r.estimate * 100)} pp\n"
                f"95% CI {_pp(r.ci95_low * 100)} to {_pp(r.ci95_high * 100)}, p = {r.p:.2f}",
                ha="center", va="top", fontsize=9.5, color=INK, linespacing=1.4)
    ax.axhline(0, color=INK, lw=0.8, zorder=1)
    ax.set_ylim(lo - 1.5, top)
    ax.set_xlim(-0.55, len(windows) - 0.45)
    ax.set_xticks(range(len(windows)), [f"{w} trading days" for w in windows])
    ax.tick_params(axis="x", length=0, labelsize=11)
    ax.set_ylabel("Mean excess return vs SPY (%)")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0f}%".replace("-", "\u2212"))
    ax.grid(axis="y", color="#E6E9ED", lw=0.6, zorder=0)
    ax.spines[["top", "right", "bottom"]].set_visible(False)
    ax.set_title(f"Mean excess return over SPY by cell, 2018Q1–2025Q3 ({n_quarters} quarters, config v{version})",
                 loc="left", fontsize=13, pad=26)
    ax.text(0, 1.02, f"Error bars: 95% CI of each mean. {significance_note(main)}",
            transform=ax.transAxes, fontsize=10, color=INK2)
    ax.legend(frameon=False, fontsize=9.5, loc="upper center", bbox_to_anchor=(0.5, -0.07), ncol=2)
    fig.text(0.01, 0.008, f"Source: docs/results/backtest_significance_main.csv (analysis/significance.py, CLO-73). "
             f"Mean of simple excess returns, truncated events included; SE clustered by signal quarter, t({df}). "
             f"n = company-quarters with a return.", fontsize=8, color=INK2)
    fig.tight_layout(rect=(0, 0.025, 1, 1))
    fig.savefig(path, dpi=200, facecolor="white")
    plt.close(fig)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("main_csv", help="docs/results/backtest_significance_main.csv (analysis/significance.py)")
    p.add_argument("--out", required=True, help="PNG to write, e.g. docs/results/backtest_findings.png")
    args = p.parse_args(argv)

    try:
        main_table = load(args.main_csv)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    plot(main_table, args.out)
    b = bars(main_table)
    print(b.pivot(index="comparison", columns="window_trading_days", values="estimate").round(2).to_string())
    ac = main_table[main_table.comparison == "A-C"].set_index("window_trading_days")
    for w, r in ac.iterrows():
        print(f"A-C {w}d: {r.estimate * 100:+.2f} pp, 95% CI [{r.ci95_low * 100:+.2f}, {r.ci95_high * 100:+.2f}], "
              f"p {r.p:.3f}")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
