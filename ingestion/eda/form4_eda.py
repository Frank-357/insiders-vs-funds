"""CLO-75 · P10-1: exploratory analysis of Form 4 (SEC Form 3/4/5 data sets, 2006Q1 onwards).

    # data: every quarterly zip, from the team bucket (about 0.9 GB)
    gcloud storage cp -r "gs://$GCS_BUCKET/raw/form345/*" "$DATA_DIR/form345_all/"

    python -m ingestion.eda.form4_eda aggregate   # reads the zips, writes small CSVs to DATA_DIR/eda/form4/
    python -m ingestion.eda.form4_eda charts      # reads those CSVs, writes docs/eda/form4/*.png and form4_eda.md

Only Form 4 and 4/A are analysed, and only Table I (non-derivative) lines, which is where open-market
buys (P) and sells (S) are. Numbers come from the SEC data sets, not from our parser, so they are the
"official" reading of the filings. What a number counts is spelled out in the "口径" section of the
generated form4_eda.md.
"""
from __future__ import annotations

import argparse
import os
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
ZIP_DIR_DEFAULT = DATA_DIR / "form345_all"
AGG_DIR_DEFAULT = DATA_DIR / "eda" / "form4"
FIG_DIR_DEFAULT = ROOT / "docs" / "eda" / "form4"

SUB_COLS = ["ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE", "ISSUERCIK", "ISSUERNAME",
            "ISSUERTRADINGSYMBOL", "AFF10B5ONE"]
TR_COLS = ["ACCESSION_NUMBER", "TRANS_DATE", "TRANS_CODE", "TRANS_SHARES", "TRANS_PRICEPERSHARE",
           "TRANS_PRICEPERSHARE_FN", "TRANS_ACQUIRED_DISP_CD"]
TOP_PER_QUARTER = 20            # largest normal sell lines kept per quarter
TOP_TYPO_PER_QUARTER = 10       # largest suspect (typo) lines kept per quarter, so they never crowd out real ones
# One insider sale line above this is almost always a typo, not a trade (see the largest lines in the report):
# the SEC data sets contain prices like $525,600,000 per share. Totals leave these lines out and count them
# separately. Issuers without a ticker (shell companies, private issuers) are left out too: no ticker, no price.
SUSPECT_LINE_USD = 2e9
DELAY_CLIP = (-1, 120)          # days between trade and filing, clipped so the table stays small
HIST_STEPS_PER_DECADE = 20      # sell values are bucketed by round(log10(value) * 20): a pooled median within ~6%
BOX_START = "2023Q2"            # the Rule 10b5-1 check box exists on Form 4 since April 2023
LEGAL_DEADLINE_BD = 2           # Section 16: a Form 4 is due within 2 business days of the trade
# (label, issuer CIK, trade date): sells to cross-check against an outside source. Issue text: "Bezos 8/3 sold ~$346M".
LOOKUPS = [("Amazon", "0001018724", "2026-08-03")]
CODE_LABELS = {"S": "S · open-market sale", "A": "A · grant / award", "M": "M · option exercise",
               "P": "P · open-market purchase", "F": "F · tax withholding", "J": "J · other",
               "G": "G · gift", "D": "D · sale back to issuer", "C": "C · conversion", "other": "other"}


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
    sub = sub.drop_duplicates("ACCESSION_NUMBER")
    sub["box_rep"] = sub.AFF10B5ONE.notna()                                  # None = the filing has no such field
    sub["box"] = sub.AFF10B5ONE.isin(["1", "true", "True", "TRUE"])
    tr_acc = tr.loc[tr.TRANS_CODE == "S", "ACCESSION_NUMBER"]
    sub["has_sale"] = sub.ACCESSION_NUMBER.isin(set(tr_acc))                 # at least one S line in Table I

    out = {}
    out["filings"] = (sub.groupby(["year", "quarter", "DOCUMENT_TYPE"]).agg(
        filings=("ACCESSION_NUMBER", "size"), box_reported=("box_rep", "sum"), box_ticked=("box", "sum"),
        sale_filings=("has_sale", "sum"),
        sale_reported=("box_rep", lambda s: (s & sub.loc[s.index, "has_sale"]).sum()),
        sale_ticked=("box", lambda s: (s & sub.loc[s.index, "has_sale"]).sum())).reset_index())
    daily = sub.groupby(["filed", "DOCUMENT_TYPE"]).size().unstack(fill_value=0)
    daily = daily.reindex(columns=["4", "4/A"], fill_value=0).rename(columns={"4": "form4", "4/A": "form4a"})
    out["daily"] = daily.reset_index()

    tr = tr.merge(sub[["ACCESSION_NUMBER", "filed", "year", "quarter", "DOCUMENT_TYPE", "ISSUERCIK", "ISSUERNAME",
                       "ISSUERTRADINGSYMBOL"]], on="ACCESSION_NUMBER", how="inner")
    tr["shares"] = pd.to_numeric(tr.TRANS_SHARES, errors="coerce")
    tr["price"] = pd.to_numeric(tr.TRANS_PRICEPERSHARE, errors="coerce")
    tr["traded"] = pd.to_datetime(tr.TRANS_DATE, format="%d-%b-%Y", errors="coerce")
    tr["code"] = tr.TRANS_CODE.fillna("(none)")
    out["codes"] = (tr.groupby(["year", "code"]).agg(
        lines=("code", "size"), no_shares=("shares", lambda s: s.isna().sum()),
        no_price=("price", lambda s: s.isna().sum()),
        no_price_but_footnote=("price", lambda s: (s.isna() & tr.loc[s.index, "TRANS_PRICEPERSHARE_FN"].notna()).sum()),
        zero_price=("price", lambda s: (s == 0).sum())).reset_index())

    # delay between trade and filing: calendar days and business days (weekends only; holidays are ignored)
    d = tr[tr.traded.notna() & tr.filed.notna()].copy()
    d["cal"] = (d.filed - d.traded).dt.days.clip(*DELAY_CLIP).astype(int)
    d["bd"] = np.busday_count(d.traded.values.astype("datetime64[D]"), d.filed.values.astype("datetime64[D]"))
    d["bd"] = d.bd.clip(*DELAY_CLIP).astype(int)
    d["group"] = d.code.where(d.code.isin(["S", "P"]), "other")
    out["delay"] = d.groupby(["year", "quarter", "group", "cal", "bd"]).size().rename("lines").reset_index()

    s = tr[(tr.code == "S") & (tr.TRANS_ACQUIRED_DISP_CD == "D")].copy()
    s["value_usd"] = s.shares * s.price
    s["suspect"] = s.value_usd > SUSPECT_LINE_USD
    s["no_ticker"] = s.ISSUERTRADINGSYMBOL.isna() | s.ISSUERTRADINGSYMBOL.str.upper().isin(["NONE", "N/A", "NA", "-"])
    s["ok"] = ~s.suspect & ~s.no_ticker & s.value_usd.notna()
    s["v_ok"] = s.value_usd.where(s.ok)
    out["sells_year"] = s.groupby(["year", "DOCUMENT_TYPE"]).agg(
        lines=("code", "size"), ok_lines=("ok", "sum"), value_usd=("v_ok", "sum"),
        suspect_lines=("suspect", "sum"), no_ticker_lines=("no_ticker", "sum")).reset_index()
    pos = s[s.ok & (s.value_usd > 0)].copy()
    pos["bucket"] = np.round(np.log10(pos.value_usd) * HIST_STEPS_PER_DECADE).astype(int)
    out["sells_hist"] = pos.groupby(["year", "bucket"]).size().rename("lines").reset_index()
    cols = ["ACCESSION_NUMBER", "DOCUMENT_TYPE", "ISSUERCIK", "ISSUERNAME", "ISSUERTRADINGSYMBOL", "traded", "filed",
            "shares", "price", "value_usd"]
    normal = s[s.ok].nlargest(TOP_PER_QUARTER, "value_usd")[cols].assign(kind="normal")
    typo = s[s.suspect & ~s.no_ticker].nlargest(TOP_TYPO_PER_QUARTER, "value_usd")[cols].assign(kind="typo")
    out["sells_top"] = pd.concat([normal, typo], ignore_index=True)
    look = []
    for label, cik, day in LOOKUPS:
        hit = s[(s.ISSUERCIK == cik) & (s.traded == pd.Timestamp(day))]
        look.append(hit[cols].assign(lookup=label))
    out["lookup"] = pd.concat(look, ignore_index=True) if look else pd.DataFrame(columns=cols + ["lookup"])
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
        df = pd.concat([x for x in v if len(x)], ignore_index=True) if any(len(x) for x in v) else v[0]
        if k == "sells_top":
            df = pd.concat([g.nlargest(2000, "value_usd") for _, g in df.groupby("kind")], ignore_index=True)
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


def pooled_median(hist: pd.DataFrame) -> float:
    """Median sell value from the log10 bucket counts (accurate to the bucket width, about 6%)."""
    h = hist.groupby("bucket").lines.sum().sort_index()
    cum = h.cumsum() / h.sum()
    return float(10 ** (cum[cum >= 0.5].index[0] / HIST_STEPS_PER_DECADE))


def _within(df: pd.DataFrame, col: str, upper: int) -> float:
    """Share of lines with 0 <= delay <= upper (negative delays are reported separately)."""
    ok = df[df[col] >= 0]
    return ok.loc[ok[col] <= upper, "lines"].sum() / ok.lines.sum()


def cmd_charts(agg_dir: Path, fig_dir: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MultipleLocator

    fig_dir.mkdir(parents=True, exist_ok=True)
    filings = pd.read_csv(agg_dir / "filings.csv")
    codes = pd.read_csv(agg_dir / "codes.csv")
    delay = pd.read_csv(agg_dir / "delay.csv")
    sells_year = pd.read_csv(agg_dir / "sells_year.csv")
    hist = pd.read_csv(agg_dir / "sells_hist.csv")
    tops = pd.read_csv(agg_dir / "sells_top.csv").drop_duplicates(["ACCESSION_NUMBER", "traded", "shares", "price"])
    lookup = pd.read_csv(agg_dir / "lookup.csv")
    daily = pd.read_csv(agg_dir / "daily.csv", parse_dates=["filed"])

    nq = filings.groupby("year").quarter.nunique()
    full_years = [y for y in nq.index if nq[y] == 4]
    last_year = int(filings.year.max())
    latest_q = filings.quarter.max()
    first_year = int(filings.year.min())
    md: list[str] = []

    # 1. filings per year -------------------------------------------------------------
    yr = filings.groupby(["year", "DOCUMENT_TYPE"]).filings.sum().unstack(fill_value=0)
    fig, ax = plt.subplots(figsize=(9, 4.4))
    bars = ax.bar(yr.index, yr["4"], color=[BLUE if y in full_years else MUTED for y in yr.index], width=0.7)
    _style(ax, "Form 4 filings per year",
           f"Form 4 only (4/A not shown). Grey = not a full year ({', '.join(str(y) for y in yr.index if y not in full_years)})")
    ax.set_xticks(yr.index[::2])
    ax.yaxis.set_major_formatter(lambda v, _: "0" if v == 0 else f"{v / 1000:.0f}k")
    fy = yr.loc[full_years, "4"]
    for x in {int(fy.idxmax()), int(fy.idxmin()), int(yr.index[-1])}:
        ax.text(x, yr.loc[x, "4"], f"{yr.loc[x, '4'] / 1000:.0f}k", ha="center", va="bottom", fontsize=9, color=INK)
    _save(fig, fig_dir / "1_filings_per_year.png")
    plt.close(fig)

    # busy-day volume: median filings per business day in the latest quarter (data_sources.md quotes 464 for 2026Q3)
    daily["quarter"] = daily.filed.dt.to_period("Q").astype(str)
    daily["total"] = daily.form4 + daily.form4a
    dq = daily[(daily.quarter == latest_q) & (daily.filed.dt.day_of_week < 5) & (daily.total > 0)]
    per_day_med, per_day_med4 = dq.total.median(), dq.form4.median()

    md += ["# Form 4 EDA（CLO-75）", "",
           f"数据：SEC Form 3/4/5 data sets，{filings.quarter.min()} 到 {latest_q} 共 {filings.quarter.nunique()} 个季度，"
           "只看 Form 4 和 4/A 的 Table I（non-derivative）行。图在 `docs/eda/form4/*.png`，"
           "重跑方法见 `ingestion/eda/form4_eda.py`。", "",
           "## 口径（每个数字数的是什么）", "",
           "- **filings** = 不重复的 accession（每个 zip 内去重；跨 zip 没有再去重）；**lines** = `NONDERIV_TRANS` 的一行。",
           "- **年 / 季度** = 申报日（`FILING_DATE`）所在的年 / 季度，不是交易日。"
           f"{last_year} 年只有到 {latest_q} 的数据，不是整年，图里用灰色，也不进\"每个完整年份\"的统计。",
           "- 图 1 只算 Form 4；图 2、图 3、缺失值和金额把 4/A 也算进去（**没有用 4/A 去掉原件**，所以金额是上限，见第 5 节）。",
           "- SEC data set 里 shares 只保留 2 位小数；**联合申报（joint filing）在 data set 里只出现一次**，"
           "而我们的 parser 是每个 owner 一行。以后和 Cloud SQL 对账要按 `n_owners` 去重，不然会对不上。",
           "- 卖出金额 = `TRANS_SHARES × TRANS_PRICEPERSHARE`，只算 `S` 且 `TRANS_ACQUIRED_DISP_CD = D` 的行；"
           f"单行超过 ${SUSPECT_LINE_USD / 1e9:,.0f}B 的当作 typo，没有 ticker 的发行公司也不算（没有 ticker 就查不到价格）。",
           "- 延迟 = 申报日 − 交易日；**工作日**只扣周末，没有扣美国法定假日。", ""]
    last_full = full_years[-1]
    md += ["## 1. 每年申报量", "", "![Form 4 filings per year](1_filings_per_year.png)", "",
           f"- 完整年份里 Form 4 最多 {int(fy.max()):,} 份（{int(fy.idxmax())}），最少 {int(fy.min()):,} 份（{int(fy.idxmin())}）；"
           f"{last_full} 年 {int(yr.loc[last_full, '4']):,} 份。{last_year} 年到 {latest_q} 是 {int(yr.loc[last_year, '4']):,} 份。",
           f"- 4/A（更正版）占 Form 4 份数的 {yr['4/A'].sum() / yr['4'].sum():.1%}，{last_full} 年是 "
           f"{yr.loc[last_full, '4/A'] / yr.loc[last_full, '4']:.1%}。",
           f"- {latest_q} 每个工作日申报份数的中位数：Form 4 + 4/A 共 {per_day_med:,.0f} 份（只算 Form 4 是 {per_day_med4:,.0f}）。"
           f"CLO-40 用 daily index 数的是 464 份（2026Q3，只算 Form 4）；`docs/data_sources.md` 现在用这里的 474 份，并注明只算 Form 4 是 464；"
           f"只算 Form 4 时这里是 {per_day_med4:,.0f}，口径一致时两个数对得上。"
           f"这里的口径是 data set 里 `FILING_DATE` 落在这一天的 accession 数，只数有申报的工作日。", ""]

    # 2. transaction codes ------------------------------------------------------------
    c = codes.groupby("code").lines.sum().sort_values(ascending=False)
    share = c / c.sum()
    top = share.head(9)
    top["other"] = share.iloc[9:].sum()
    top = top.iloc[::-1]
    fig, ax = plt.subplots(figsize=(9, 4.8))
    ax.barh([CODE_LABELS.get(k, k) for k in top.index], top.values, height=0.65,
            color=[BLUE if k in ("S", "P") else MUTED for k in top.index])
    _style(ax, "What Form 4 lines are",
           f"Share of all Table I lines, {first_year}-{last_year}. Blue = open-market sale (S) and purchase (P)")
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.xaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    for y, v in enumerate(top.values):
        ax.text(v + 0.004, y, f"{v:.1%}", va="center", fontsize=9, color=INK)
    _save(fig, fig_dir / "2_transaction_codes.png")
    plt.close(fig)
    miss = codes.groupby("code")[["lines", "no_price", "no_price_but_footnote", "no_shares", "zero_price"]].sum()
    md += ["## 2. 交易代码和缺失值", "",
           "![What Form 4 lines are: share of Table I lines by transaction code](2_transaction_codes.png)", "",
           "各代码占 Table I 行数的比例：" + "、".join(f"{k} {v:.1%}" for k, v in share.head(6).items()) + "。"
           "S = 公开市场卖出，A = 授予（grant / award），M = 行权，P = 公开市场买入，F = 交税扣股，G = 赠送。", "",
           "| code | lines | 没有价格 | 其中价格写在 footnote 里 | 真的缺价格 | 没有 shares | price = 0 |",
           "|---|---|---|---|---|---|---|"]
    for k in [k for k in ["S", "P", "F", "M", "A", "G"] if k in miss.index]:
        r = miss.loc[k]
        md.append(f"| {k} | {int(r.lines):,} | {r.no_price / r.lines:.1%} | {r.no_price_but_footnote / r.lines:.1%} | "
                  f"{(r.no_price - r.no_price_but_footnote) / r.lines:.1%} | {r.no_shares / r.lines:.1%} | "
                  f"{r.zero_price / r.lines:.1%} |")
    md.append("")

    # 3. filing delay -----------------------------------------------------------------
    ds = delay[delay.group == "S"]
    d_bd = ds.groupby("bd").lines.sum()
    edges = [("0", 0, 0), ("1", 1, 1), ("2", 2, 2), ("3", 3, 3), ("4-5", 4, 5), ("6-10", 6, 10), ("11-30", 11, 30)]
    vals = {k: d_bd[(d_bd.index >= lo) & (d_bd.index <= hi)].sum() for k, lo, hi in edges}
    vals["31+"] = d_bd[d_bd.index > 30].sum()
    tot = d_bd[d_bd.index >= 0].sum()
    sh = pd.Series(vals) / tot
    on_time = _within(ds.groupby("bd").lines.sum().rename("lines").reset_index(), "bd", LEGAL_DEADLINE_BD)
    ds_recent = ds[ds.year >= 2023]
    on_time_recent = _within(ds_recent.groupby("bd").lines.sum().rename("lines").reset_index(), "bd", LEGAL_DEADLINE_BD)
    fig, ax = plt.subplots(figsize=(9, 4.4))
    ax.bar(sh.index, sh.values, color=[BLUE] * 3 + [MUTED] * (len(sh) - 3), width=0.65)
    _style(ax, "How fast insiders report a sale",
           f"Open-market sales (S): business days from trade to filing. {on_time:.0%} are filed within the "
           f"{LEGAL_DEADLINE_BD}-business-day deadline (blue)")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.set_xlabel("business days between trade and filing (weekends excluded, holidays not)", color=INK2)
    for x, v in sh.items():
        ax.text(x, v, f"{v:.1%}", ha="center", va="bottom", fontsize=9, color=INK)
    _save(fig, fig_dir / "3_filing_delay.png")
    plt.close(fig)
    cal_s = ds.groupby("cal").lines.sum().rename("lines").reset_index()
    cal_s_all = _within(cal_s, "cal", 2)
    al = delay[delay.quarter == latest_q].groupby("cal").lines.sum().rename("lines").reset_index()
    cal_all_latest = _within(al, "cal", 2)
    neg = int(d_bd[d_bd.index < 0].sum())
    md += ["## 3. 申报延迟（申报日 − 交易日），公开市场卖出（S）", "",
           "![How fast insiders report a sale: business days from trade to filing](3_filing_delay.png)", "",
           f"- 法定期限是交易后 **2 个工作日**。S 行里按工作日算，{on_time:.1%} 在期限内（{ds_recent.year.min() if len(ds_recent) else 2023} "
           f"年起这个数是 {on_time_recent:.1%}），{sh['31+']:.1%} 晚了 30 个工作日以上；另有 {neg:,} 行申报日早于交易日。",
           f"- 按**日历日**算，S 行 {cal_s_all:.1%} 在 2 天内。这个数比较低，是因为周四交易、下周一申报是合规的（2 个工作日），"
           f"但日历日是 4 天。所以第一版图里 \"3-4 天\" 的 22% 大部分是周末，不是迟报，现在图和数字都改成工作日。",
           f"- 和提案（10/26）估计的 69% 对比（原来写在 `docs/data_sources.md`，现在那里列了全部口径）："
           f"同样用日历日 ≤ 2、{latest_q}、**全部交易代码**的行来算，"
           f"得到 {cal_all_latest:.1%}。{cal_s_all:.1%} 是另一个口径（只有 S 行、全部年份），两个数不能直接比。", ""]

    # 4. 10b5-1 box -------------------------------------------------------------------
    f4 = filings[(filings.DOCUMENT_TYPE == "4") & (filings.quarter >= BOX_START)]
    q = f4.groupby("quarter")[["filings", "box_reported", "box_ticked", "sale_filings", "sale_reported", "sale_ticked"]].sum()
    q["share"] = q.sale_ticked / q.sale_reported
    q["old_share"] = q.box_ticked / q.filings
    q["fill_rate"] = q.sale_reported / q.sale_filings
    fig, ax = plt.subplots(figsize=(9, 4.2))
    ax.plot(q.index, q.share, color=BLUE, linewidth=2, marker="o", markersize=5)
    _style(ax, "Form 4 sales with the 10b5-1 box ticked",
           "Share of Form 4 filings that have at least one sale (S) line and report the box, per quarter")
    ax.yaxis.set_major_locator(MultipleLocator(0.05))
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.set_ylim(0, max(0.1, q.share.max() * 1.25))
    ax.set_xticks(range(0, len(q), 2))
    ax.set_xticklabels(q.index[::2], fontsize=8)
    ax.text(len(q) - 1, q.share.iloc[-1], f"  {q.share.iloc[-1]:.1%}", va="center", fontsize=9, color=INK)
    _save(fig, fig_dir / "4_10b5-1_share.png")
    plt.close(fig)
    md += ["## 4. 10b5-1 勾选框", "", "![Form 4 sales with the 10b5-1 box ticked, per quarter](4_10b5-1_share.png)", "",
           f"- 口径：分母只算 `AFF10B5ONE` 不为空、并且至少有一行 S 的 Form 4（没有这一栏的旧版申报不算\"没勾\"，"
           f"只有 A / M / F / G 的申报也不该勾，不算进分母）。",
           f"- 勾选占比从 {q.index[0]} 的 {q.share.iloc[0]:.1%} 变到 {q.index[-1]} 的 {q.share.iloc[-1]:.1%}"
           f"（最高 {q.share.max():.1%}，{q.share.idxmax()}；最低 {q.share.min():.1%}，{q.share.idxmin()}）。",
           f"- 有 S 行的 Form 4 里，这一栏的填报率（`reported / filings`）最低 {q.fill_rate.min():.1%}（{q.fill_rate.idxmin()}）、"
           f"最高 {q.fill_rate.max():.1%}；{BOX_START} 之后的 Form 4 基本都带这一栏，所以这个占比主要由\"勾没勾\"决定。"
           f"{BOX_START} 之前的申报没有这一栏，不在图里。",
           f"- 更正：第一版用 \"勾选数 / 全部 Form 4\" 当占比（{q.index[-1]} 是 {q.old_share.iloc[-1]:.1%}），"
           f"分母混进了只有授予 / 行权的申报，每年 Q1 被压低。新口径下 {q.index[-1]} 是 {q.share.iloc[-1]:.1%}。", ""]

    # 5. sell amounts and outliers ----------------------------------------------------
    ann = sells_year.groupby("year")[["lines", "ok_lines", "value_usd", "suspect_lines", "no_ticker_lines"]].sum()
    ann_full = ann.loc[[y for y in full_years if y in ann.index]]
    four_a = sells_year[sells_year.DOCUMENT_TYPE == "4/A"].value_usd.sum() / sells_year.value_usd.sum()
    med_all = pooled_median(hist[hist.year.isin(full_years)])
    typos = tops[tops.kind == "typo"].nlargest(5, "value_usd")
    normal = tops[tops.kind == "normal"].nlargest(10, "value_usd")
    md += ["## 5. 卖出金额和异常值", "",
           f"- 公开市场卖出（S，disposed，有价格、有 ticker、单行 ≤ ${SUSPECT_LINE_USD / 1e9:,.0f}B）每个**完整年份**的总额："
           f"最低 ${ann_full.value_usd.min() / 1e9:,.0f}B（{int(ann_full.value_usd.idxmin())}），"
           f"最高 ${ann_full.value_usd.max() / 1e9:,.0f}B（{int(ann_full.value_usd.idxmax())}）。"
           f"这是先按年份把各季度加总之后再取最小 / 最大；第一版取的是单个季度的总额，那个数字（$6B–$106B）作废。",
           f"- 所有完整年份的 S 行，中位数约 ${med_all:,.0f}（用 log10 分桶计数合并后算，精度约 6%；"
           f"第一版是\"各季度中位数的中位数\"，口径不对，作废）。",
           f"- **总额是上限，只能当量级看**：4/A 往往把整份申报重报一遍，原件和 4/A 的卖出行都在里面，没有去重"
           f"（4/A 的行占总额的 {four_a:.1%}）；多个申报人各自申报同一笔交易时，同一笔会出现在几个 accession 里（例如 HLT）；"
           f"typo 的阈值也是我定的。",
           f"- **data set 里有 typo**：{int(ann.suspect_lines.sum())} 行单行超过 ${SUSPECT_LINE_USD / 1e9:,.0f}B（例如价格写成 "
           f"$525,600,000/股），{int(ann.no_ticker_lines.sum()):,} 行属于没有 ticker 的发行公司。总额里都去掉了；"
           "把 typo 加进去，总额会到 quadrillion 级。", "",
           "疑似 typo 里最大的几行（不在总额里；每个季度另外各留 top 10，不会挤掉正常的大额卖出）：", "",
           "| trade date | issuer | ticker | shares | price | value (USD) | accession |", "|---|---|---|---|---|---|---|"]
    for _, r in typos.iterrows():
        md.append(f"| {str(r.traded)[:10]} | {r.ISSUERNAME} | {r.ISSUERTRADINGSYMBOL} | {r.shares:,.0f} | "
                  f"{r.price:,.2f} | {r.value_usd:,.0f} | {r.ACCESSION_NUMBER} |")
    md += ["", "正常行里最大的 10 行（仍要人工看一遍，里面也可能有 typo 或重复）：", "",
           "| trade date | issuer | ticker | shares | price | value (USD) | accession |", "|---|---|---|---|---|---|---|"]
    for _, r in normal.iterrows():
        md.append(f"| {str(r.traded)[:10]} | {r.ISSUERNAME} | {r.ISSUERTRADINGSYMBOL} | {r.shares:,.0f} | "
                  f"{r.price:,.2f} | {r.value_usd:,.0f} | {r.ACCESSION_NUMBER} |")
    md.append("")
    for label in lookup.lookup.dropna().unique() if len(lookup) else []:
        hit = lookup[lookup.lookup == label]
        total = hit.value_usd.sum()
        md += [f"**和外部来源对账：{label}**。issue 里提到 Bezos 在 8/3 卖了约 3.46 亿美元。data set 里 {label} 在 "
               f"{str(hit.traded.iloc[0])[:10]} 有 {len(hit)} 行 S，合计 ${total:,.0f}"
               f"（{', '.join(sorted(hit.ACCESSION_NUMBER.unique()))}）。", ""]
    if not len(lookup):
        md += [f"和外部来源对账：data set 里没有找到 {', '.join(f'{a} {c} {d}' for a, c, d in LOOKUPS)} 的 S 行"
               "（可能这个季度的 data set 还没发布，或者交易日不同）。", ""]

    # 6. findings that shaped the design ----------------------------------------------
    f4q = filings[(filings.DOCUMENT_TYPE == "4") & filings.year.isin(full_years)].copy()
    f4q["qn"] = f4q.quarter.str[-1].astype(int)
    qshare = f4q.groupby("qn").filings.sum() / f4q.filings.sum()
    no_price_s = (miss.loc["S", "no_price"] - miss.loc["S", "no_price_but_footnote"]) / miss.loc["S", "lines"]
    md += ["## Findings that shaped the design", "",
           f"1. **信号日期用申报日，不用交易日。** S 行里只有 {on_time:.0%} 在 2 个工作日内申报，晚申报的交易在交易日那天市场上"
           f"根本看不到；用交易日算事件日会有 look-ahead。回测和信号一律用 filing date（或 `accepted_at_utc`）。",
           f"2. **只有 S 和 P 有可用的价格，信号只用 S / P。** S 行真的缺价格的只有 {no_price_s:.1%}；A（授予）{miss.loc['A', 'zero_price'] / miss.loc['A', 'lines']:.0%} 的价格是 0，"
           f"M（行权）{miss.loc['M', 'no_price'] / miss.loc['M', 'lines']:.0%} 没有价格，金额没有意义。",
           "3. **信号只数人头、不用金额；仓库要去重、连 4/A。** data set 里有价格 typo（$525,600,000/股）、没有 ticker 的壳公司、"
           "同一笔交易出现在多个 accession（联合申报、4/A + 原件）。仓库里**没有**加单行金额上限的检查：信号只数不同的卖出人"
           "（`config/signals.yaml` 的 `insider_selling.min_distinct_people: 3`），不用金额，金额 typo 进不了信号；"
           f"要展示卖出金额的地方，按这里的做法先去掉单行超过 ${SUSPECT_LINE_USD / 1e9:,.0f}B 的行。"
           "重复和更正版在仓库里处理：`FACT_INSIDER_TXN` 按 (accession, table_kind, is_holding, line_no) 唯一"
           "（`snowflake/05_mart.sql` 第 9 节检查重复键），4/A 按申报家族连到原件（`amends_accession`，CLO-42 / CLO-47），"
           "信号用事件日当时最新的那一版（`signals.yaml` 的 `amendments_as_of: event_date`）。",
           f"4. **10b5-1 勾选框只从 {BOX_START} 才有。** 更早的申报没有这一栏，只能靠 footnote 里的文字线索；"
           f"有这一栏的 S 申报里勾选占比大约 {q.share.min():.0%}–{q.share.max():.0%}，不能当作\"全部\"，也不能把 None 当成没勾。",
           f"5. **申报量在季度之间不均匀。** 完整年份里，Q1 / Q2 / Q3 / Q4 分别占全年 Form 4 的 "
           f"{' / '.join(f'{v:.0%}' for v in qshare.values)}，做季度对比时要同季对比，不能拿 Q1 和 Q3 直接比。", ""]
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
