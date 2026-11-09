"""CLO-75 · P10-1: exploratory analysis of Form 4 (SEC Form 3/4/5 data sets, 2006Q1 onwards).

    # data: every quarterly zip, from the team bucket (about 0.9 GB)
    gcloud storage cp -r "gs://$GCS_BUCKET/raw/form345/*" "$DATA_DIR/form345_all/"

    python -m ingestion.eda.form4_eda aggregate   # reads the zips, writes small CSVs to DATA_DIR/eda/form4/
    python -m ingestion.eda.form4_eda charts      # reads those CSVs, writes docs/eda/form4/*.png and form4_eda.md

Only Form 4 and 4/A are analysed, and only Table I (non-derivative) lines, which is where open-market
buys (P) and sells (S) are. Numbers come from the SEC data sets, not from our parser, so they are the
"official" reading of the filings.
"""
from __future__ import annotations

import argparse
import os
import zipfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
ZIP_DIR_DEFAULT = DATA_DIR / "form345_all"
AGG_DIR_DEFAULT = DATA_DIR / "eda" / "form4"
FIG_DIR_DEFAULT = ROOT / "docs" / "eda" / "form4"

SUB_COLS = ["ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE", "ISSUERCIK", "ISSUERNAME",
            "ISSUERTRADINGSYMBOL", "AFF10B5ONE"]
TR_COLS = ["ACCESSION_NUMBER", "TRANS_DATE", "TRANS_CODE", "TRANS_SHARES", "TRANS_PRICEPERSHARE",
           "TRANS_ACQUIRED_DISP_CD"]
TOP_SELLS_PER_QUARTER = 20
# One insider sale line above this is almost always a typo, not a trade (see the largest lines in the report):
# the SEC data sets contain prices like $525,600,000 per share. Totals leave these lines out and count them
# separately. Issuers without a ticker (shell companies, private issuers) are left out too: no ticker, no price.
SUSPECT_LINE_USD = 2e9
DELAY_CLIP = (-1, 120)          # days between trade and filing, clipped so the table stays small


def read_member(z: zipfile.ZipFile, name: str, cols: list[str]) -> pd.DataFrame:
    member = next(n for n in z.namelist() if n.upper() == name.upper())
    with z.open(member) as f:
        head = pd.read_csv(f, sep="\t", nrows=0).columns
    use = [c for c in cols if c in head]
    with z.open(member) as f:
        df = pd.read_csv(f, sep="\t", dtype=str, usecols=use, low_memory=False)
    for c in cols:
        if c not in df:
            df[c] = None
    return df[cols]


def aggregate_quarter(zip_path: Path) -> dict[str, pd.DataFrame]:
    with zipfile.ZipFile(zip_path) as z:
        sub = read_member(z, "SUBMISSION.tsv", SUB_COLS)
        tr = read_member(z, "NONDERIV_TRANS.tsv", TR_COLS)
    sub = sub[sub.DOCUMENT_TYPE.isin(["4", "4/A"])].copy()
    sub["filed"] = pd.to_datetime(sub.FILING_DATE, format="%d-%b-%Y", errors="coerce")
    sub["year"] = sub.filed.dt.year
    sub["quarter"] = sub.filed.dt.to_period("Q").astype(str)
    sub["box"] = sub.AFF10B5ONE.isin(["1", "true", "True", "TRUE"])
    sub = sub.drop_duplicates("ACCESSION_NUMBER")

    out = {}
    out["filings"] = (sub.groupby(["year", "quarter", "DOCUMENT_TYPE"]).agg(
        filings=("ACCESSION_NUMBER", "size"), box_ticked=("box", "sum"),
        box_reported=("AFF10B5ONE", lambda s: s.notna().sum())).reset_index())

    tr = tr.merge(sub[["ACCESSION_NUMBER", "filed", "year", "ISSUERCIK", "ISSUERNAME", "ISSUERTRADINGSYMBOL"]],
                  on="ACCESSION_NUMBER", how="inner")
    tr["shares"] = pd.to_numeric(tr.TRANS_SHARES, errors="coerce")
    tr["price"] = pd.to_numeric(tr.TRANS_PRICEPERSHARE, errors="coerce")
    tr["traded"] = pd.to_datetime(tr.TRANS_DATE, format="%d-%b-%Y", errors="coerce")
    tr["code"] = tr.TRANS_CODE.fillna("(none)")
    out["codes"] = (tr.groupby(["year", "code"]).agg(
        lines=("code", "size"), no_shares=("shares", lambda s: s.isna().sum()),
        no_price=("price", lambda s: s.isna().sum()),
        zero_price=("price", lambda s: (s == 0).sum())).reset_index())

    tr["delay"] = (tr.filed - tr.traded).dt.days
    d = tr[tr.delay.notna() & tr.code.isin(["S", "P"])].copy()
    d["delay"] = d.delay.clip(*DELAY_CLIP).astype(int)
    out["delay"] = d.groupby(["year", "code", "delay"]).size().rename("lines").reset_index()

    s = tr[(tr.code == "S") & (tr.TRANS_ACQUIRED_DISP_CD == "D")].copy()
    s["value_usd"] = s.shares * s.price
    s["suspect"] = s.value_usd > SUSPECT_LINE_USD
    s["no_ticker"] = s.ISSUERTRADINGSYMBOL.isna() | s.ISSUERTRADINGSYMBOL.str.upper().isin(["NONE", "N/A", "NA", "-"])
    ok = s[~s.suspect & ~s.no_ticker]
    out["sells_year"] = (ok.groupby("year").agg(
        lines=("code", "size"), with_value=("value_usd", "count"), value_usd=("value_usd", "sum"),
        median_usd=("value_usd", "median")).reset_index()
        .merge(s.groupby("year").agg(suspect_lines=("suspect", "sum"), no_ticker_lines=("no_ticker", "sum"))
               .reset_index(), on="year", how="outer").fillna(0))
    top = s[~s.no_ticker].nlargest(TOP_SELLS_PER_QUARTER, "value_usd")
    out["sells_top"] = top[["ACCESSION_NUMBER", "ISSUERCIK", "ISSUERNAME", "ISSUERTRADINGSYMBOL", "traded", "filed",
                            "shares", "price", "value_usd"]]
    return out


def cmd_aggregate(zip_dir: Path, agg_dir: Path) -> None:
    zips = sorted(zip_dir.glob("*/*_form345.zip"))
    if not zips:
        raise SystemExit(f"no *_form345.zip under {zip_dir}")
    parts: dict[str, list[pd.DataFrame]] = {}
    for i, p in enumerate(zips, 1):
        print(f"[{i}/{len(zips)}] {p.name}", flush=True)
        for k, v in aggregate_quarter(p).items():
            parts.setdefault(k, []).append(v)
    agg_dir.mkdir(parents=True, exist_ok=True)
    for k, v in parts.items():
        df = pd.concat(v, ignore_index=True)
        if k == "sells_top":
            df = df.nlargest(2000, "value_usd")
        df.to_csv(agg_dir / f"{k}.csv", index=False)
    print("wrote", ", ".join(sorted(f"{k}.csv" for k in parts)), "->", agg_dir)


# ----------------------------------------------------------------------------------- charts

SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e6e5e1"
BLUE, ORANGE, MUTED = "#2a78d6", "#eb6834", "#b9b8b2"


def _style(ax, title: str, subtitle: str):
    ax.set_facecolor(SURFACE)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=INK2, length=0)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_title(title, loc="left", fontsize=13, fontweight="bold", color=INK, pad=26)
    ax.text(0, 1.03, subtitle, transform=ax.transAxes, fontsize=9.5, color=INK2, va="bottom")


def _save(fig, path: Path):
    fig.patch.set_facecolor(SURFACE)
    fig.savefig(path, dpi=150, bbox_inches="tight", facecolor=SURFACE)


def cmd_charts(agg_dir: Path, fig_dir: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig_dir.mkdir(parents=True, exist_ok=True)
    filings = pd.read_csv(agg_dir / "filings.csv")
    codes = pd.read_csv(agg_dir / "codes.csv")
    delay = pd.read_csv(agg_dir / "delay.csv")
    sells_year = pd.read_csv(agg_dir / "sells_year.csv")
    all_top = pd.read_csv(agg_dir / "sells_top.csv").drop_duplicates(["ACCESSION_NUMBER", "traded", "shares", "price"])
    suspect = all_top[all_top.value_usd > SUSPECT_LINE_USD].nlargest(5, "value_usd")
    sells_top = all_top[all_top.value_usd <= SUSPECT_LINE_USD].nlargest(10, "value_usd")
    md: list[str] = ["# Form 4 EDA (CLO-75)", "",
                     "Source: SEC Form 3/4/5 data sets 2006Q1-2026Q3, Form 4 and 4/A, Table I lines. "
                     "Charts: `docs/eda/form4/*.png`. Re-run: see `ingestion/eda/form4_eda.py`.", ""]

    # 1. filings per year -------------------------------------------------------------
    yr = filings.groupby(["year", "DOCUMENT_TYPE"]).filings.sum().unstack(fill_value=0)
    yr = yr[(yr.index >= 2006) & (yr.index <= 2026)]
    fig, ax = plt.subplots(figsize=(9, 4.4))
    bars = ax.bar(yr.index, yr["4"], color=BLUE, width=0.7)
    bars[-1].set_color(MUTED)
    _style(ax, "Form 4 filings per year", "Form 4 only (4/A not shown); 2026 is Jan-Sep, so it is not a full year")
    ax.set_xticks(yr.index[::2])
    ax.yaxis.set_major_formatter(lambda v, _: "0" if v == 0 else f"{v / 1000:.0f}k")
    for x in (yr["4"].iloc[:-1].idxmax(), yr.index[-2], yr.index[-1]):
        ax.text(x, yr.loc[x, "4"], f"{yr.loc[x, '4'] / 1000:.0f}k", ha="center", va="bottom", fontsize=9, color=INK)
    _save(fig, fig_dir / "1_filings_per_year.png")
    plt.close(fig)
    full = yr.loc[2007:2025]
    md += ["## 1. Filings per year", "",
           f"- Form 4 per full year: min {int(full['4'].min()):,} ({int(full['4'].idxmin())}), max "
           f"{int(full['4'].max()):,} ({int(full['4'].idxmax())}); 2025: {int(yr.loc[2025, '4']):,}; "
           f"2026 Jan-Sep: {int(yr.loc[2026, '4']):,}.",
           f"- 4/A (amendments) are {yr['4/A'].sum() / yr['4'].sum():.1%} of Form 4 count overall; "
           f"{yr.loc[2025, '4/A'] / yr.loc[2025, '4']:.1%} in 2025.", ""]

    # 2. transaction codes ------------------------------------------------------------
    c = codes.groupby("code").lines.sum().sort_values(ascending=False)
    share = (c / c.sum())
    top = share.head(9)
    top["other"] = share.iloc[9:].sum()
    top = top.iloc[::-1]
    fig, ax = plt.subplots(figsize=(9, 4.8))
    colors = [BLUE if k in ("S", "P") else MUTED for k in top.index]
    ax.barh(top.index, top.values, color=colors, height=0.65)
    _style(ax, "What Form 4 lines are", "Share of all Table I lines, 2006-2026. Blue = open-market sell (S) / buy (P), "
           "the lines our signal uses")
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.xaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    for y, v in enumerate(top.values):
        ax.text(v + 0.004, y, f"{v:.1%}", va="center", fontsize=9, color=INK)
    _save(fig, fig_dir / "2_transaction_codes.png")
    plt.close(fig)
    miss = codes.groupby("code")[["lines", "no_price", "no_shares", "zero_price"]].sum()
    key = miss.loc[[k for k in ["S", "P", "F", "M", "A", "G"] if k in miss.index]]
    md += ["## 2. Transaction codes and missing values", "",
           "Top codes by share of lines: " + ", ".join(f"{k} {v:.1%}" for k, v in share.head(6).items()) + ".", "",
           "| code | lines | no price | no shares | price = 0 |", "|---|---|---|---|---|"]
    for k, r in key.iterrows():
        md.append(f"| {k} | {int(r.lines):,} | {r.no_price / r.lines:.1%} | {r.no_shares / r.lines:.1%} | "
                  f"{r.zero_price / r.lines:.1%} |")
    md.append("")

    # 3. filing delay -----------------------------------------------------------------
    d = delay[delay.code == "S"].groupby("delay").lines.sum()
    buckets = {"0": d.get(0, 0), "1": d.get(1, 0), "2": d.get(2, 0), "3-4": d.reindex([3, 4]).sum(),
               "5-10": d.reindex(range(5, 11)).sum(), "11-30": d.reindex(range(11, 31)).sum(),
               "31+": d[d.index > 30].sum()}
    tot = d[d.index >= 0].sum()
    s = pd.Series(buckets) / tot
    recent = delay[(delay.code == "S") & (delay.year >= 2023)].groupby("delay").lines.sum()
    within2 = d[(d.index >= 0) & (d.index <= 2)].sum() / tot
    within2_recent = recent[(recent.index >= 0) & (recent.index <= 2)].sum() / recent[recent.index >= 0].sum()
    fig, ax = plt.subplots(figsize=(9, 4.4))
    ax.bar(s.index, s.values, color=[BLUE] * 3 + [MUTED] * 4, width=0.65)
    _style(ax, "How fast insiders report a sale",
           f"Open-market sells (S): days from trade to filing. {within2:.0%} are filed within 2 days (blue)")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.set_xlabel("days between trade and filing", color=INK2)
    for x, v in s.items():
        ax.text(x, v, f"{v:.1%}", ha="center", va="bottom", fontsize=9, color=INK)
    _save(fig, fig_dir / "3_filing_delay.png")
    plt.close(fig)
    md += ["## 3. Filing delay (filing date - trade date), open-market sells", "",
           f"- Filed within 2 days of the trade: {within2:.1%} of all S lines, {within2_recent:.1%} since 2023.",
           f"- Filed after 30 days: {s['31+']:.1%}. Negative delays (filing before the trade date) are excluded "
           f"from the shares above ({d[d.index < 0].sum():,} lines).", ""]

    # 4. 10b5-1 box -------------------------------------------------------------------
    f4 = filings[(filings.DOCUMENT_TYPE == "4") & (filings.quarter >= "2023Q2")]
    q = f4.groupby("quarter").agg(n=("filings", "sum"), box=("box_ticked", "sum"), rep=("box_reported", "sum"))
    q["share"] = q.box / q.n
    fig, ax = plt.subplots(figsize=(9, 4.2))
    ax.plot(q.index, q.share, color=BLUE, linewidth=2, marker="o", markersize=5)
    _style(ax, "Form 4 filings with the 10b5-1 box ticked",
           "Share of Form 4 filings per quarter; the box exists since April 2023")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.set_ylim(0, max(0.05, q.share.max() * 1.25))
    ax.set_xticks(range(0, len(q), 2))
    ax.set_xticklabels(q.index[::2], fontsize=8)
    ax.text(len(q) - 1, q.share.iloc[-1], f"  {q.share.iloc[-1]:.1%}", va="center", fontsize=9, color=INK)
    _save(fig, fig_dir / "4_10b5-1_share.png")
    plt.close(fig)
    md += ["## 4. 10b5-1 checkbox", "",
           f"- Share of Form 4 filings with the box ticked: {q.share.iloc[0]:.1%} in {q.index[0]} -> "
           f"{q.share.iloc[-1]:.1%} in {q.index[-1]} (peak {q.share.max():.1%} in {q.share.idxmax()}).", ""]

    # 5. big sells and outliers (table only) ------------------------------------------
    sy = sells_year[(sells_year.year >= 2007) & (sells_year.year <= 2025)]
    md += ["## 5. Sell amounts and outliers", "",
           f"- Open-market sells (S, disposed) with a price: total value per full year ranges "
           f"${sy.value_usd.min() / 1e9:,.0f}B ({int(sy.loc[sy.value_usd.idxmin(), 'year'])}) to "
           f"${sy.value_usd.max() / 1e9:,.0f}B ({int(sy.loc[sy.value_usd.idxmax(), 'year'])}); "
           f"median line ${sy.median_usd.median():,.0f}.",
           f"- **The data sets contain typos.** {int(sells_year.suspect_lines.sum())} sell lines are worth more than "
           f"${SUSPECT_LINE_USD / 1e9:,.0f}B each (a price of $525,600,000 per share, a share count with extra "
           f"zeros ...), and {int(sells_year.no_ticker_lines.sum()):,} lines belong to issuers without a ticker. "
           f"The totals above leave both out; summing the typos in would give quadrillions.", "",
           "Largest lines that look like typos (excluded from totals):", "",
           "| trade date | issuer | ticker | shares | price | value (USD) | accession |", "|---|---|---|---|---|---|---|"]
    for _, r in suspect.iterrows():
        md.append(f"| {str(r.traded)[:10]} | {r.ISSUERNAME} | {r.ISSUERTRADINGSYMBOL} | {r.shares:,.0f} | "
                  f"{r.price:,.2f} | {r.value_usd:,.0f} | {r.ACCESSION_NUMBER} |")
    md += ["", "Largest remaining lines, issuers with a ticker (still check them by hand before trusting a total; "
           "one trade can also appear in two filings):", "",
           "| trade date | issuer | ticker | shares | price | value (USD) | accession |", "|---|---|---|---|---|---|---|"]
    for _, r in sells_top.iterrows():
        md.append(f"| {str(r.traded)[:10]} | {r.ISSUERNAME} | {r.ISSUERTRADINGSYMBOL} | {r.shares:,.0f} | "
                  f"{r.price:,.2f} | {r.value_usd:,.0f} | {r.ACCESSION_NUMBER} |")
    md.append("")
    (fig_dir / "form4_eda.md").write_text("\n".join(md), encoding="utf-8")
    print("wrote", len(list(fig_dir.glob("*.png"))), "charts and form4_eda.md ->", fig_dir)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["aggregate", "charts"])
    ap.add_argument("--zip-dir", type=Path, default=ZIP_DIR_DEFAULT)
    ap.add_argument("--agg-dir", type=Path, default=AGG_DIR_DEFAULT)
    ap.add_argument("--fig-dir", type=Path, default=FIG_DIR_DEFAULT)
    a = ap.parse_args()
    if a.step == "aggregate":
        cmd_aggregate(a.zip_dir, a.agg_dir)
    else:
        cmd_charts(a.agg_dir, a.fig_dir)


if __name__ == "__main__":
    main()
