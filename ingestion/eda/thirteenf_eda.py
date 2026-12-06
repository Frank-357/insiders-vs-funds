"""CLO-76 · P10-2: exploratory analysis of Form 13F (SEC Form 13F data sets, 2013Q2 onwards).

    python -m ingestion.eda.thirteenf_eda fetch       # copy raw/13f/*.zip from the team bucket into DATA_DIR/13f_all (2.8 GiB)
    python -m ingestion.eda.thirteenf_eda aggregate   # read the zips, write small CSVs to DATA_DIR/eda/13f/
    python -m ingestion.eda.thirteenf_eda charts      # read those CSVs, write docs/eda/13f/*.png and thirteenf_eda.md

``fetch`` uses the google-cloud-storage client (application-default credentials), not ``gcloud storage
cp``: the gcloud user credential needs an interactive re-auth on a laptop that has been idle, while ADC
keeps working, and this step has to be re-runnable unattended.

Everything is grouped by ``PERIODOFREPORT`` (the quarter the holdings are as of), never by the file it came
from: one 13F data set file covers a filing-date window and mixes several quarter ends, and late or amended
filings for an older quarter land in a later file. The holder counts follow docs/signal_spec.md section 3.2
(CLO-70): only filings public by the rolled quarter end + 45 day deadline count, only SSHPRNAMTTYPE = 'SH'
lines with no PUTCALL, holders are de-duplicated by filer CIK, and a RESTATEMENT replaces what it restates. What each number
counts is spelled out in the "口径" section of the generated thirteenf_eda.md.
"""
from __future__ import annotations

import argparse
import os
import shutil
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

from ingestion.id_map.sources import cusip_check_digit_ok, fix_stripped_zero

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
ZIP_DIR_DEFAULT = DATA_DIR / "13f_all"
AGG_DIR_DEFAULT = DATA_DIR / "eda" / "13f"
FIG_DIR_DEFAULT = ROOT / "docs" / "eda" / "13f"

SUB_COLS = ["ACCESSION_NUMBER", "FILING_DATE", "SUBMISSIONTYPE", "CIK", "PERIODOFREPORT"]
COVER_COLS = ["ACCESSION_NUMBER", "ISAMENDMENT", "AMENDMENTTYPE", "REPORTTYPE", "FILINGMANAGER_NAME"]
INFO_COLS = ["ACCESSION_NUMBER", "NAMEOFISSUER", "CUSIP", "FIGI", "VALUE", "SSHPRNAMT", "SSHPRNAMTTYPE", "PUTCALL"]

DEADLINE_DAYS = 45              # 13F is due 45 days after the quarter end (spec D2/D4; event day = quarter end + 45)
DATA_START = pd.Timestamp("2013-06-30")    # first quarter the 13F data sets cover; earlier quarters only appear as amendments
# A deadline landing on a weekend or holiday rolls to the next trading day, which the spec requires for the
# event day too (section 4). This deducts weekends and US federal holidays rather than reading the NYSE
# calendar, and for 13F deadlines the two agree exactly: checked every quarter from 2013Q2 to 2026Q2 against
# a calendar that drops Columbus and Veterans Day (NYSE trades) and adds Good Friday (NYSE closes), and no
# deadline moved. The four deadline dates (Feb 14, May 15, Aug 14, Nov 14) never roll into a day where the
# two calendars differ. The rolled dates also match the seven quarters spec section 4 lists for 2017Q4-2025Q3.
DEADLINE_ROLL = pd.offsets.CustomBusinessDay(calendar=USFederalHolidayCalendar())
UNIT_SWITCH = pd.Timestamp("2023-01-03")   # filings from this date report VALUE in dollars, before it in $1,000s
HIST_STEPS_PER_DECADE = 20      # implied prices bucketed by round(log10(price) * 20): a pooled median within ~6%
PLAUSIBLE_PRICE = (0.5, 10_000.0)          # an implied share price a human would believe, in dollars
TOP_PER_PERIOD = 10             # largest implied-price outliers kept per quarter
CHUNK_ROWS = 1_000_000          # INFOTABLE is 3.3M+ rows per file; read it in chunks to keep memory flat
READ_KW = dict(sep="\t", dtype=str, low_memory=False, quoting=3)   # quoting=3 (QUOTE_NONE): issuer names contain bare quotes


def read_member(z: zipfile.ZipFile, name: str, cols: list[str], chunksize: int | None = None):
    """Read one TSV out of a data set zip, keeping only `cols` (missing ones come back as None).

    Form 4's EDA has a read_member too; this one adds chunked reads, which INFOTABLE needs.
    """
    # Some 13F zips hold the TSVs at the root, others nest them in a folder named after the period
    # (01JUN2025-31AUG2025_form13f/SUBMISSION.tsv), so match on the file name, not the whole path.
    member = next(n for n in z.namelist() if Path(n).name.upper() == name.upper())
    with z.open(member) as f:
        head = pd.read_csv(f, nrows=0, **READ_KW).columns
    use = [c for c in cols if c in head]

    def shape(df: pd.DataFrame) -> pd.DataFrame:
        for c in cols:
            if c not in df:
                df[c] = None
        return df[cols]

    if chunksize is None:
        with z.open(member) as f:
            return shape(pd.read_csv(f, usecols=use, **READ_KW))

    def chunks():
        with z.open(member) as f:
            for part in pd.read_csv(f, usecols=use, chunksize=chunksize, **READ_KW):
                yield shape(part)

    return chunks()


def submission_meta(z: zipfile.ZipFile) -> pd.DataFrame:
    """One row per filing: who filed, for which quarter, when, and whether it amends an earlier one."""
    sub = read_member(z, "SUBMISSION.tsv", SUB_COLS)
    cover = read_member(z, "COVERPAGE.tsv", COVER_COLS)
    meta = sub.merge(cover, on="ACCESSION_NUMBER", how="left")
    meta["filed"] = pd.to_datetime(meta.FILING_DATE, format="%d-%b-%Y", errors="coerce")
    meta["period"] = pd.to_datetime(meta.PERIODOFREPORT, format="%d-%b-%Y", errors="coerce")
    meta["cik"] = meta.CIK.str.zfill(10)
    # Same test as MART.fact_fund_holding (snowflake/05_mart.sql): the submission type, or ISAMENDMENT,
    # which is blank on most originals but is set on a couple of filings per file that the type misses.
    meta["is_amend"] = (meta.SUBMISSIONTYPE.str.endswith("/A").fillna(False)
                        | meta.ISAMENDMENT.fillna("").str.strip().str.upper().isin(["Y", "TRUE", "1"])
                        ).astype(bool)
    meta["amend_type"] = meta.AMENDMENTTYPE.fillna("").str.upper().str.strip()
    meta["is_restatement"] = meta.is_amend & meta.amend_type.str.contains("RESTATE")
    meta["holdings_report"] = meta.SUBMISSIONTYPE.str.startswith("13F-HR").fillna(False).astype(bool)
    # Same REPORTTYPE whitelist as the SQL. Measured as a no-op across all 54 files (every 13F-HR* is
    # already a holdings or combination report), but the column is read anyway, so agreeing with the
    # warehouse costs nothing and removes a claim nobody can re-check (PR #29 review).
    meta["holdings_report_type"] = (meta.REPORTTYPE.fillna("").str.upper().str.strip()
                                    .isin(["13F HOLDINGS REPORT", "13F COMBINATION REPORT"]))
    due = meta.period + pd.Timedelta(days=DEADLINE_DAYS)
    rolled = {d: DEADLINE_ROLL.rollforward(pd.Timestamp(d)) for d in due.dropna().unique()}
    meta["deadline"] = due.map(rolled)
    meta["by_deadline"] = meta.filed <= meta.deadline
    return meta.dropna(subset=["period", "filed"])


def effective_accessions(meta: pd.DataFrame) -> pd.Series:
    """The filings a holder count should read, per spec section 3.2.

    This mirrors MART.fact_fund_holding (snowflake/05_mart.sql, CLO-60) line for line, because the two have
    to produce the same holder counts or CLO-67's reconciliation turns a rule difference into what looks
    like a data problem:

    - **base** = the latest RESTATEMENT for that (filer, quarter); when there is none, the latest original.
      A restatement re-files the whole report, so it replaces everything filed before it.
    - **additive** = amendments whose AMENDMENTTYPE is exactly `NEW HOLDINGS`, filed after the base.
      FILING_DATE has day granularity, so when one carries the base's own filing date the accession
      number breaks the tie - the higher one is treated as later. Most real cases are same-day (19 of
      the 24 filer quarters this rule touches), so that tie-break decides the bulk of it.
    - **a filer-quarter whose only filings are NEW HOLDINGS** keeps the earliest of them as its base
      (spec 3.2, 11/13). Those are originals with the wrong box ticked: two filers, 16 filer-quarters,
      7,766 stock lines in all 54 files, each the only filing that filer made that quarter. Dropping
      them loses a whole fund for the quarter, and with no other filing there is nothing to double count.
    - Filings after the deadline are not public yet on the event day and never count.
    """
    m = meta[meta.holdings_report & meta.by_deadline & meta.holdings_report_type].copy()
    base = (m[~m.is_amend | m.is_restatement]
            .sort_values(["is_restatement", "filed", "ACCESSION_NUMBER"])
            .groupby(["cik", "period"], as_index=False).tail(1)
            .set_index(["cik", "period"]))
    new_holdings = m[m.is_amend & (m.amend_type == "NEW HOLDINGS")]

    # Nothing to amend: the earliest NEW HOLDINGS stands in as the base.
    orphans = new_holdings[~pd.MultiIndex.from_frame(new_holdings[["cik", "period"]]).isin(base.index)]
    if len(orphans):
        orphan_base = (orphans.sort_values(["filed", "ACCESSION_NUMBER"])
                       .groupby(["cik", "period"], as_index=False).head(1)
                       .set_index(["cik", "period"]))
        base = pd.concat([base, orphan_base])

    additive = new_holdings.join(
        base[["ACCESSION_NUMBER", "filed"]].rename(
            columns={"ACCESSION_NUMBER": "base_acc", "filed": "base_filed"}),
        on=["cik", "period"], how="inner")
    # An orphan base joins to itself here and fails both tests, so it is never counted twice.
    keep_additive = additive[(additive.filed > additive.base_filed)
                             | ((additive.filed == additive.base_filed)
                                & (additive.ACCESSION_NUMBER > additive.base_acc))]
    return pd.concat([base.ACCESSION_NUMBER, keep_additive.ACCESSION_NUMBER], ignore_index=True)


def _implied_price(value: pd.Series, shares: pd.Series, filed: pd.Series) -> pd.Series:
    """VALUE / SSHPRNAMT in dollars per share, as filed (no unit fix): this is what shows the unit break."""
    raw = pd.to_numeric(value, errors="coerce") / pd.to_numeric(shares, errors="coerce").replace(0, np.nan)
    return raw.where(filed >= UNIT_SWITCH, raw * 1000)


def aggregate_file(zip_path: Path, pairs_dir: Path | None = None) -> dict[str, pd.DataFrame]:
    """Reduce one data set file to small per-quarter frames plus the (quarter, cusip, filer) pairs.

    One quarter has about 2 million (cusip, filer) pairs and there are 50-odd quarters, so holding every
    file's pairs in memory at once costs several GB. With `pairs_dir` set, each file's pairs are written
    out partitioned by quarter instead, and cmd_aggregate reduces one quarter at a time; the returned
    "pairs" frame is then empty. Tests call this without a pairs_dir and read the frame directly.
    """
    with zipfile.ZipFile(zip_path) as z:
        meta = submission_meta(z)
        # The amendment rules are resolved within one data set file. That holds because a quarter's
        # on-time filings all fall inside one filing-date window, so a base and its amendments ship
        # together; what lands in a later file is late, and late filings are excluded anyway. If SEC
        # ever changed the windows, this would have to resolve across files (PR #29 review).
        keep = set(effective_accessions(meta))
        by_acc = meta.set_index("ACCESSION_NUMBER")

        filings = (meta.groupby("period").agg(
            filings=("ACCESSION_NUMBER", "size"),
            filers=("cik", "nunique"),
            holdings_reports=("holdings_report", "sum"),
            notice_reports=("holdings_report", lambda s: (~s).sum()),
            amendments=("is_amend", "sum"),
            restatements=("amend_type", lambda s: s.str.contains("RESTATE").sum()),
            late=("by_deadline", lambda s: (~s).sum())).reset_index())
        filings["file"] = zip_path.name
        # Counting filers per file and adding up would count a fund twice when its filings for one quarter
        # sit in two files, so the (quarter, filer) pairs are de-duplicated globally instead (cmd_aggregate).
        filer_pairs = (meta.loc[meta.by_deadline & meta.holdings_report, ["period", "cik"]]
                       .drop_duplicates())

        rows, cov, unit, tops, pairs, holder_pairs = [], [], [], [], [], []
        for part in read_member(z, "INFOTABLE.tsv", INFO_COLS, chunksize=CHUNK_ROWS):
            part = part.join(by_acc[["period", "filed", "cik"]], on="ACCESSION_NUMBER", how="inner")
            part["value"] = pd.to_numeric(part.VALUE, errors="coerce")
            part["shares"] = pd.to_numeric(part.SSHPRNAMT, errors="coerce")
            part["is_option"] = part.PUTCALL.notna() & (part.PUTCALL.str.strip() != "")
            amt_type = part.SSHPRNAMTTYPE.fillna("").str.upper().str.strip()
            part["is_prn"] = amt_type == "PRN"
            # SSHPRNAMTTYPE = 'SH' exactly, as in spec 3.2, signals.yaml and 05_mart.sql:306. "not an
            # option and not PRN" also let through blanks and other codes (PR #29 review).
            part["stock"] = (amt_type == "SH") & ~part.is_option
            part["other_amt_type"] = ~part.stock & ~part.is_option & ~part.is_prn
            part["cusip"] = part.CUSIP.fillna("").str.strip().str.upper().map(fix_stripped_zero)
            part["price"] = _implied_price(part.VALUE, part.SSHPRNAMT, part.filed)
            part["value_usd"] = part.value.where(part.filed >= UNIT_SWITCH, part.value * 1000)

            rows.append(part.groupby("period").agg(
                rows=("CUSIP", "size"), stock_rows=("stock", "sum"), option_rows=("is_option", "sum"),
                prn_rows=("is_prn", "sum"), other_rows=("other_amt_type", "sum"),
                value_usd=("value_usd", "sum"), shares=("shares", "sum")).reset_index())

            st = part[part.stock]
            cov.append(st.groupby("period").agg(
                stock_rows=("cusip", "size"),
                cusip_blank=("cusip", lambda s: (s == "").sum()),
                cusip_9=("cusip", lambda s: s.str.fullmatch(r"[0-9A-Z*@#]{9}").sum()),
                check_ok=("cusip", lambda s: s.map(cusip_check_digit_ok).sum()),
                figi=("FIGI", lambda s: s.fillna("").str.strip().ne("").sum())).reset_index())

            priced = st[st.price.notna() & (st.price > 0)]
            if len(priced):
                h = priced.assign(month=priced.filed.dt.to_period("M").astype(str),
                                  bucket=np.round(np.log10(priced.price) * HIST_STEPS_PER_DECADE).astype(int))
                unit.append(h.groupby(["month", "bucket"]).size().rename("rows").reset_index())
                tops.append(priced.nlargest(TOP_PER_PERIOD * 4, "price")[
                    ["period", "ACCESSION_NUMBER", "NAMEOFISSUER", "cusip", "value_usd", "shares", "price"]])

            eff = st[st.ACCESSION_NUMBER.isin(keep)]
            # Funds with at least one effective stock line: the same population MART.fact_fund_holding
            # holds, so CLO-67 can reconcile against it. Counted before the blank-CUSIP filter below,
            # because a blank CUSIP is still a row over there (PR #29 review).
            holder_pairs.append(eff[["period", "cik"]].drop_duplicates())
            pairs.append(eff.loc[eff.cusip != "", ["period", "cusip", "cik"]].drop_duplicates())

    def cat(frames, keys):
        if not frames:
            return pd.DataFrame(columns=keys)
        df = pd.concat(frames, ignore_index=True)
        num = [c for c in df.columns if c not in keys]
        return df.groupby(keys, as_index=False)[num].sum() if num else df

    out = {"filings": filings,
           "filer_pairs": filer_pairs,
           "holder_pairs": (pd.concat(holder_pairs, ignore_index=True).drop_duplicates()
                            if holder_pairs else pd.DataFrame(columns=["period", "cik"])),
           "rows": cat(rows, ["period"]),
           "coverage": cat(cov, ["period"]),
           "unit_hist": cat(unit, ["month", "bucket"])}
    out["outliers"] = (pd.concat(tops, ignore_index=True) if tops else
                       pd.DataFrame(columns=["period", "ACCESSION_NUMBER", "NAMEOFISSUER", "cusip",
                                             "value_usd", "shares", "price"]))
    all_pairs = (pd.concat(pairs, ignore_index=True).drop_duplicates() if pairs else
                 pd.DataFrame(columns=["period", "cusip", "cik"]))
    if pairs_dir is None:
        out["pairs"] = all_pairs
        return out

    for period, part in all_pairs.groupby("period"):
        target = pairs_dir / f"{pd.Timestamp(period):%Y-%m-%d}"
        target.mkdir(parents=True, exist_ok=True)
        part[["cusip", "cik"]].to_csv(target / f"{zip_path.stem}.csv", index=False)
    out["pairs"] = all_pairs.iloc[:0]
    return out


def holder_stats_partitioned(pairs_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Count holders one quarter at a time, so only one quarter of pairs is in memory."""
    counts = []
    for period_dir in sorted(p for p in pairs_dir.iterdir() if p.is_dir()):
        part = pd.concat([pd.read_csv(f, dtype=str) for f in sorted(period_dir.glob("*.csv"))],
                         ignore_index=True)
        part["period"] = pd.Timestamp(period_dir.name)
        counts.append(part.drop_duplicates(["cusip", "cik"])
                      .groupby(["period", "cusip"], as_index=False).cik.size()
                      .rename(columns={"size": "holders"}))
    return holder_distribution(pd.concat(counts, ignore_index=True))


def holder_stats(pairs: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Per quarter: how many funds hold each CUSIP, and how that count grew from the quarter before.

    `pairs` must already be de-duplicated across every file that contributed to a quarter, or a fund that
    filed late would be counted twice.
    """
    holders = (pairs.drop_duplicates().groupby(["period", "cusip"], as_index=False).cik.size()
               .rename(columns={"size": "holders"}))
    return holder_distribution(holders)


def holder_distribution(holders: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Per-quarter percentiles of the holder count, and of its growth over the quarter before."""
    qs = [0.5, 0.8, 0.9, 0.99]
    dist = holders.groupby("period").holders.agg(
        cusips="size", holders_total="sum", max="max",
        **{f"p{int(q * 100)}": (lambda s, q=q: s.quantile(q)) for q in qs}).reset_index()
    dist["cusips_ge10"] = holders[holders.holders >= 10].groupby("period").size().reindex(dist.period).fillna(0).values

    # Growth is only defined where last quarter already had 10 holders, which is the D2 gate the signal uses.
    h = holders.rename(columns={"holders": "now"})
    prev_period = {p: q for p, q in zip(sorted(h.period.unique())[1:], sorted(h.period.unique())[:-1])}
    # astype keeps the column datetime even when nothing maps (a single quarter), so the merge below works
    h["prev_period"] = h.period.map(prev_period).astype("datetime64[ns]")
    prev = holders.rename(columns={"holders": "prev", "period": "prev_period"})
    g = h.merge(prev, on=["prev_period", "cusip"], how="inner")
    g = g[g.prev >= 10].copy()
    g["growth"] = g.now / g.prev - 1
    growth = g.groupby("period").growth.agg(
        cusips="size", **{f"g_p{int(q * 100)}": (lambda s, q=q: s.quantile(q)) for q in qs}).reset_index()
    return dist, growth


def cmd_aggregate(zip_dir: Path, agg_dir: Path) -> None:
    zips = sorted(zip_dir.glob("**/*_form13f.zip"), key=lambda p: p.name)
    if not zips:
        raise SystemExit(f"no *_form13f.zip under {zip_dir} — run the fetch step first")
    # Stale parts from an earlier run would be counted again, so start this directory empty.
    pairs_dir = agg_dir / "pairs"
    if pairs_dir.exists():
        shutil.rmtree(pairs_dir)
    pairs_dir.mkdir(parents=True)

    parts: dict[str, list[pd.DataFrame]] = {}
    for i, p in enumerate(zips, 1):
        print(f"[{i}/{len(zips)}] {p.name}", flush=True)
        for k, v in aggregate_file(p, pairs_dir).items():
            parts.setdefault(k, []).append(v)

    parts.pop("pairs")
    filer_pairs = pd.concat(parts.pop("filer_pairs"), ignore_index=True).drop_duplicates()
    holder_pairs = pd.concat(parts.pop("holder_pairs"), ignore_index=True).drop_duplicates()
    print("counting holders per quarter", flush=True)
    dist, growth = holder_stats_partitioned(pairs_dir)

    frames = {k: pd.concat(v, ignore_index=True) for k, v in parts.items()}
    # A quarter's filings can arrive in more than one file (late ones land in a later window), so sum first.
    quarters = (frames["filings"].groupby("period", as_index=False)
                .agg({c: "sum" for c in frames["filings"].columns if c not in ("period", "file")}))
    quarters["files"] = frames["filings"].groupby("period").file.nunique().reindex(quarters.period).values
    quarters["filers_dl"] = (filer_pairs.groupby("period").cik.nunique()
                             .reindex(quarters.period).fillna(0).astype(int).values)
    # Two different populations, both correct, and CLO-67 has to say which one it is comparing:
    #   filers_dl         - filed an eligible 13F-HR at all
    #   funds_holding     - and has at least one stock holding line left after the amendment rules.
    # The second is what MART.fact_fund_holding holds. The gap is filers whose only lines are options
    # or PRN (PR #29 review: this used to be written into the report by hand).
    quarters["funds_holding"] = (holder_pairs.groupby("period").cik.nunique()
                                 .reindex(quarters.period).fillna(0).astype(int).values)
    quarters["filers_without_stock"] = quarters.filers_dl - quarters.funds_holding
    quarters = quarters.merge(frames["rows"].groupby("period", as_index=False).sum(), on="period", how="left")
    out = {
        "quarters": quarters,
        "coverage": frames["coverage"].groupby("period", as_index=False).sum(),
        "unit_hist": frames["unit_hist"].groupby(["month", "bucket"], as_index=False)["rows"].sum(),
        "holders": dist,
        "growth": growth,
        "outliers": (frames["outliers"].sort_values("price", ascending=False)
                     .groupby("period").head(TOP_PER_PERIOD).reset_index(drop=True)),
    }
    agg_dir.mkdir(parents=True, exist_ok=True)
    for k, df in out.items():
        df.to_csv(agg_dir / f"{k}.csv", index=False)
    print("wrote", ", ".join(f"{k}.csv" for k in out), "->", agg_dir)


# ----------------------------------------------------------------------------------- charts

SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e6e5e1"
TICK_EVERY = 8          # one x label every two years: quarter labels collide at every fourth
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
    """Median implied price from the log10 bucket counts (accurate to the bucket width, about 6%)."""
    h = hist.groupby("bucket").rows.sum().sort_index()
    cum = h.cumsum() / h.sum()
    return float(10 ** (cum[cum >= 0.5].index[0] / HIST_STEPS_PER_DECADE))


def cmd_charts(agg_dir: Path, fig_dir: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig_dir.mkdir(parents=True, exist_ok=True)
    q = pd.read_csv(agg_dir / "quarters.csv", parse_dates=["period"]).sort_values("period")
    cov = pd.read_csv(agg_dir / "coverage.csv", parse_dates=["period"]).sort_values("period")
    holders = pd.read_csv(agg_dir / "holders.csv", parse_dates=["period"]).sort_values("period")
    growth = pd.read_csv(agg_dir / "growth.csv", parse_dates=["period"]).sort_values("period")
    unit = pd.read_csv(agg_dir / "unit_hist.csv")
    tops = pd.read_csv(agg_dir / "outliers.csv", parse_dates=["period"])

    # Quarters before the data sets start only show up as amendments filed years later (a fund correcting
    # its 2002Q3 report). They are real, but 48 near-empty quarters would swamp every chart, so the charts
    # and the headline numbers start where the data sets do and section 1 reports the old ones separately.
    old = q[q.period < DATA_START]
    q, cov = q[q.period >= DATA_START], cov[cov.period >= DATA_START]
    holders, growth = holders[holders.period >= DATA_START], growth[growth.period >= DATA_START]
    label = q.period.dt.to_period("Q").astype(str)

    # The quarters the check-in slice loads, so the report's reconciliation lines up with what CLO-59
    # and CLO-60 actually built. Falls back to the last two quarters when those are not in the data.
    wanted = [pd.Timestamp("2025-06-30"), pd.Timestamp("2025-09-30")]
    recon = q[q.period.isin(wanted)]
    if recon.empty:
        recon = q.tail(2)

    # 1 · how many funds and how many holding lines, per quarter
    fig, ax = plt.subplots(figsize=(9, 4.4))
    ax.bar(label, q.rows / 1e6, color=MUTED, label="holding lines (millions, left)")
    ax2 = ax.twinx()
    ax2.plot(label, q.filers_dl, color=BLUE, linewidth=2, label="funds filing within 45 days (right)")
    for s in ("top", "left", "right"):
        ax2.spines[s].set_visible(False)
    ax2.tick_params(colors=BLUE, length=0)
    _style(ax, "Funds and holding lines per quarter",
           "Grouped by PERIODOFREPORT. Funds are 13F-HR filers public by quarter end + 45 days.")
    ax.set_xticks(range(0, len(label), TICK_EVERY))
    ax.set_xticklabels(label[::TICK_EVERY], fontsize=8.5)
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, frameon=False, loc="upper left", fontsize=9, labelcolor=INK2)
    _save(fig, fig_dir / "1_funds_and_holdings.png")
    plt.close(fig)

    # 2 · the VALUE unit break on 2023-01-03
    monthly = (unit.groupby("month").apply(lambda g: pooled_median(g)).rename("median_price").reset_index())
    monthly["t"] = pd.PeriodIndex(monthly.month, freq="M").to_timestamp()
    monthly = monthly.sort_values("t")
    # unit_hist holds prices already converted to dollars. Dividing the pre-switch months back by 1,000
    # recovers the number as it sits in the file, which is the break this chart is about; the converted
    # series is drawn next to it to show that the fix lands both halves in the same place.
    monthly["as_filed"] = monthly.median_price.where(monthly.t >= UNIT_SWITCH, monthly.median_price / 1000)
    fig, ax = plt.subplots(figsize=(9, 4.6))
    ax.plot(monthly.t, monthly.as_filed, color=ORANGE, linewidth=1.8, label="as filed (VALUE / SSHPRNAMT)")
    ax.plot(monthly.t, monthly.median_price, color=BLUE, linewidth=1.8, linestyle="--",
            label="after scaling pre-2023 filings by 1,000")
    ax.axvline(UNIT_SWITCH, color=INK2, linewidth=1.2, linestyle=":")
    ax.text(UNIT_SWITCH, monthly.median_price.max() * 1.6, " 2023-01-03", color=INK2, fontsize=9, va="top")
    ax.set_yscale("log")
    ax.set_ylabel("implied price per share (USD, log)", color=INK2, fontsize=9)
    ax.legend(frameon=False, loc="center left", fontsize=9, labelcolor=INK2)
    _style(ax, "The VALUE unit changed on 2023-01-03",
           "Median implied price by filing month. Before the switch VALUE is in $1,000s, after it in dollars.")
    _save(fig, fig_dir / "2_value_unit_break.png")
    plt.close(fig)

    # 3 · how many funds hold one CUSIP, and how fast that grows
    fig, ax = plt.subplots(figsize=(9, 4.6))
    hl = holders.period.dt.to_period("Q").astype(str)
    for col, color, name in (("p50", MUTED, "median"), ("p80", BLUE, "80th percentile"),
                             ("p90", ORANGE, "90th percentile")):
        ax.plot(hl, holders[col], color=color, linewidth=2, label=f"funds holding one security · {name}")
    _style(ax, "How many funds hold one security, by quarter",
           "Percentiles across the CUSIPs reported that quarter. The 80th is the one the signal uses (spec D2).")
    ax.set_xticks(range(0, len(hl), TICK_EVERY))
    ax.set_xticklabels(hl[::TICK_EVERY], fontsize=8.5)
    ax.legend(frameon=False, loc="upper left", fontsize=9, labelcolor=INK2)
    _save(fig, fig_dir / "3_holders_per_cusip.png")
    plt.close(fig)

    # 4 · CUSIP coverage, the join key everything downstream depends on
    fig, ax = plt.subplots(figsize=(9, 4.2))
    cl = cov.period.dt.to_period("Q").astype(str)
    ax.plot(cl, cov.check_ok / cov.stock_rows * 100, color=BLUE, linewidth=2, label="check digit valid")
    ax.plot(cl, cov.cusip_9 / cov.stock_rows * 100, color=MUTED, linewidth=2, linestyle="--",
            label="9-character format")
    # hug the data: the rate never leaves the high 90s, and a 90-100 axis hides all of the variation
    ax.set_ylim((cov.check_ok / cov.stock_rows * 100).min() - 0.5, 100.2)
    _style(ax, "CUSIP coverage (stock holding lines)",
           "CUSIP is the only key joining 13F to Form 4 and to prices, so a bad one drops out of the Gold tables.")
    ax.set_xticks(range(0, len(cl), TICK_EVERY))
    ax.set_xticklabels(cl[::TICK_EVERY], fontsize=8.5)
    ax.legend(frameon=False, loc="lower left", fontsize=9, labelcolor=INK2)
    _save(fig, fig_dir / "4_cusip_coverage.png")
    plt.close(fig)

    # ------------------------------------------------------------------ the write-up
    first, last = q.period.min(), q.period.max()
    before = monthly[monthly.t < UNIT_SWITCH].median_price.median()
    after = monthly[monthly.t >= UNIT_SWITCH].median_price.median()
    cov_all = cov[["stock_rows", "cusip_blank", "cusip_9", "check_ok", "figi"]].sum()
    tops_show = tops.nlargest(10, "price")
    straddling = int((q.files > 1).sum())

    md = [f"# 13F EDA（CLO-76）", "",
          f"数据：SEC Form 13F data sets，{first:%Y}Q{first.quarter} 到 {last:%Y}Q{last.quarter} 共 {len(q)} 个季度，"
          f"{q.filings.sum():,} 份申报、{q.rows.sum():,} 行持仓。图在 `docs/eda/13f/*.png`，"
          f"重跑方法见 `ingestion/eda/thirteenf_eda.py`。", "",
          "## 口径（每个数字数的是什么）", "",
          "- **季度**一律是 `PERIODOFREPORT`（持仓截止的那个季度末），不是文件名里的申报窗口。一个数据集文件混了多个季度末，"
          "迟交和更正的申报会落在后面的文件里。",
          f"- **机构数（45 天内）**：`SUBMISSIONTYPE` 以 `13F-HR` 开头、`REPORTTYPE` 是持仓或 combination、"
          f"且申报日 ≤ **顺延后的**截止日（季度末 + {DEADLINE_DAYS} 天，遇周末或假日往后挪，下面单列一条）"
          "的申报里，不重复的申报人 CIK 数。超期申报在事件日那天还看不到，不算（spec D2/D4）。"
          f"这一列在 `quarters.csv` 里是 `filers_dl`；另有 `funds_holding` 是其中**至少有一行股票持仓**的机构数"
          "（`MART.fact_fund_holding` 的口径），两者的差是只报了期权或 PRN 的机构。",
          "- **持有机构数**：只算股票持仓行（`PUTCALL` 为空、`SSHPRNAMTTYPE` = SH），同一 CUSIP 按申报人 CIK 去重，"
          "RESTATEMENT 型更正替换被更正的那份、只留最新一份；NEW HOLDINGS 型更正是追加，但**比最晚那份 RESTATEMENT "
          "早交的不算**（RESTATEMENT 是整份重报，已经含了它，再合进来会重复 —— spec 3.2，11/12 收紧）。"
          "认更正版看 `SUBMISSIONTYPE = '13F-HR/A'` **或** `COVERPAGE.ISAMENDMENT = Y`，有一个说是更正就算"
          "（和 `MART.fact_fund_holding` 一致；spec 3.2 已于 11/13 改成同一条）。"
          "全部 54 个文件里「类型是 `13F-HR`、却勾了 `ISAMENDMENT`」的申报共 **41 份**，`AMENDMENTTYPE` 全部有值"
          "（25 份 RESTATEMENT、16 份 NEW HOLDINGS），没有空值。"
          "**追加只认 `AMENDMENTTYPE = 'NEW HOLDINGS'`**，和 `05_mart.sql` 一样；"
          "`AMENDMENTTYPE` 是空或别的值的更正版既不当 base、也不追加。",
          "- **只有 NEW HOLDINGS、没有原件时，最早那份当 base**（spec 3.2，11/13）。这种是勾错了框的整份原件，"
          "全历史 2 家机构、16 个（机构 × 季度）；不这样处理，这几家会整个从该季度消失。",
          "- **同一天交的 NEW HOLDINGS 按 accession 号判先后**：`FILING_DATE` 只有日粒度，而这正是多数情况"
          "（这条规则影响的 24 个机构 × 季度里，19 个是同一天交的）。accession 号更大的算成后交、照常追加 —— "
          "和 `MART.fact_fund_holding`（CLO-60，已合并）用的是同一条 tie-break，两边必须一致，"
          "否则 CLO-67 对账时会把口径差异看成数据问题。",
          f"- **截止日遇周末或假日顺延到下一个交易日**（spec 第 4 节）。这里扣的是周末 + 美国联邦假日；"
          "和 NYSE 日历（去掉哥伦布日、退伍军人节，加上耶稣受难日）**逐季度比过，2013Q2–2026Q2 每一个截止日都一样**，"
          "因为 2/14、5/15、8/14、11/14 这四个日子顺延时碰不到两种日历有分歧的那几天。"
          "算出来需要顺延的季度，和 spec 第 4 节列的 2017Q4–2025Q3 那 7 个完全吻合。",
          f"- **隐含价格** = `VALUE ÷ SSHPRNAMT`。2023-01-03 之前申报的 `VALUE` 单位是千美元，这里统一乘 1000 换成美元；"
          f"中位数用 log10 分桶（每十倍 {HIST_STEPS_PER_DECADE} 桶）合并后算，精度约 6%。",
          "- **CUSIP 覆盖率**的分母是股票持仓行；校验位用 `ingestion/id_map/sources.py` 的 `cusip_check_digit_ok`（CLO-49），"
          "被 Excel 吃掉首位 0 的先补回来再判。",
          "- **CUSIP 的清洗比仓库多一步**：这里做 `UPPER(TRIM())` 之后还会把 8 位的补回 9 位（`fix_stripped_zero`），"
          "并在数持有机构数时丢掉空 CUSIP；`snowflake/02_staging.sql` 只做 `UPPER(TRIM())`。"
          "所以极少数被 Excel 吃掉首位 0 的行，这里能并到正确的 CUSIP 上、仓库那边是另一个值。"
          "对账时按机构数比不受影响（`funds_holding` 不过滤 CUSIP），按（机构, CUSIP）对比要知道有这一步差异。",
          "- **0 股的行没有排除**：这份 EDA 的行数、机构数、持有机构数和分位数，都**含 `SSHPRNAMT = 0` 的行**（按 SH 行数，不看股数）。"
          "`config/signals.yaml` v5（CLO-119，PR #85）起，信号数持有机构时只数 shares > 0 的行；全部 54 期里 0 股行占 SH 持仓行（不含期权）的 0.58%，"
          "大头是一家券商（CIK 0000752798）2018Q3 起每季列 6,100–11,800 行 0 股（数字来自 Linear CLO-119 Frank 12/4 的评论，不是这个脚本算的）。"
          "这里的数没有按新口径重算。", "",
          f"## 1. 每季度的机构数和持仓行数", "",
          "![Funds and holding lines per quarter](1_funds_and_holdings.png)", "",
          f"- 申报机构数（45 天内）从 {first:%Y}Q{first.quarter} 的 {int(q.filers_dl.iloc[0]):,} 家增长到 "
          f"{last:%Y}Q{last.quarter} 的 {int(q.filers_dl.iloc[-1]):,} 家，最多 {int(q.filers_dl.max()):,} 家。",
          f"- 持仓行数共 {q.rows.sum():,} 行，单季最多 {int(q.rows.max()):,} 行；其中期权（`PUTCALL` 非空）"
          f"{q.option_rows.sum() / q.rows.sum():.1%}、PRN（债券面额）{q.prn_rows.sum() / q.rows.sum():.2%}、"
          f"`SSHPRNAMTTYPE` 既不是 SH 也不是 PRN 的 {q.other_rows.sum() / q.rows.sum():.3%}，"
          f"这几类都不进持有机构数，只有 **{q.stock_rows.sum() / q.rows.sum():.1%}** 的行是股票持仓。",
          f"- 超期申报占 {q.late.sum() / q.filings.sum():.1%}，更正（`/A`）占 {q.amendments.sum() / q.filings.sum():.1%}，"
          f"其中 RESTATEMENT 型 {q.restatements.sum():,} 份。",
          f"- **一个季度的申报确实会跨文件**：{straddling} 个季度的申报出现在不止一个数据集文件里，所以持有机构数是先把所有文件的"
          "（季度, CUSIP, 申报人）去重再数的，不是各文件分别数了再相加。",
          f"- 数据集里还有 {len(old)} 个更早的季度（最早 {old.period.min():%Y}Q{old.period.min().quarter}），"
          f"共 {int(old.filings.sum()):,} 份申报（占全部 {old.filings.sum() / (old.filings.sum() + q.filings.sum()):.2%}）。"
          "这些**全部是迟交或更正**（45 天内申报数为 0）：基金在很多年后为老季度补交 13F-HR/A。它们是真实数据，不是脏数据，"
          "但图和上面的数字都从数据集真正开始的那个季度算起。", "",
          "## 2. VALUE 的单位断点", "",
          "![The VALUE unit changed on 2023-01-03: median implied price by filing month](2_value_unit_break.png)", "",
          f"- **按原样读，断点是 1000 倍**：2023-01-03 之前申报的中位数隐含价格是 ${before / 1000:,.3f}/股，"
          f"之后是 ${after:,.2f}/股。前者显然不是真实股价，因为那时 `VALUE` 的单位是千美元。",
          f"- 把之前的乘 1000 以后，两边都落在 ${before:,.2f} 和 ${after:,.2f} 这个量级上，图里的虚线就是换算后的序列——"
          "断点消失说明换算整体上是对的，而不是把两段数据硬拼在一起。",
          "- 这个断点按**申报日**切，不是按季度末切：同一个季度末的持仓，早交的用旧单位、晚交的用新单位，"
          "所以换算一定要看 `FILING_DATE`（spec 和 CLO-58 的数据模型都这么定）。",
          "- **中位数对上了，不等于每份申报都对**（CLO-118，定为已知数据问题，不修）：有的机构没照规定的单位填，"
          "两个方向都有。按每份申报的隐含价格对季末收盘价看（报告期 2018Q2 起才有股价）："
          "2023-01-03 以后交的、明细仍按千美元填的约 9,278 份、1,561 家、约 402 万行，"
          "其中汇总页（`TABLEVALUETOTAL` = 明细合计 × 1000）能看出来的只有 329 份；"
          "2023-01-03 以前交的、明细已经按美元填、换算时又乘了 1000 的约 1,397 份、325 家、约 93 万行，"
          "会占 2018Q2–2022Q3 各季 13F 金额合计的 86%–94%。所以 `value_usd` 不能当准确金额用"
          "（合计、按金额加权都会被这些申报带偏）；持有机构数不看金额，不受影响。"
          "三种情况的数和使用规矩见 `docs/data_sources.md` 第 2 节。", "",
          "## 3. 持有机构数和增长的分布", "",
          "![How many funds hold one security, by quarter](3_holders_per_cusip.png)", "",
          f"- 最新一季（{last:%Y}Q{last.quarter}）：共 {int(holders.cusips.iloc[-1]):,} 个 CUSIP，中位数 "
          f"{holders.p50.iloc[-1]:.0f} 家持有，80 分位 {holders.p80.iloc[-1]:.0f} 家，90 分位 {holders.p90.iloc[-1]:.0f} 家，"
          f"最多 {int(holders['max'].iloc[-1]):,} 家。",
          f"- **「至少 10 家持有」这道门槛筛掉了一半以上**：满足的 CUSIP 有 {int(holders.cusips_ge10.iloc[-1]):,} 个，"
          f"占当季 CUSIP 的 {holders.cusips_ge10.iloc[-1] / holders.cusips.iloc[-1]:.1%}（spec D2 的 universe 门槛）。"
          "分布非常偏：中位数只有几家，但头部证券有几千家机构持有。",
          f"- 上季已有 10 家持有的 CUSIP，本季持有机构数增长的 80 分位最新是 {growth.g_p80.iloc[-1]:+.1%}，"
          f"中位数 {growth.g_p50.iloc[-1]:+.1%}；全样本里 80 分位的中位水平是 {growth.g_p80.median():+.1%}。",
          "  这就是「基金在买」那一侧的门槛要落在什么量级上。",
          "  **但这组数不能直接当信号的分位数用**：这里是按 CUSIP 配对、覆盖当季全部 CUSIP（含债券、ETF、ADR）；"
          "spec 3.2 的信号是按 **CIK** 配对（CUSIP 换了也接得上）、持有数把一家公司的各类合格普通股"
          "合起来按基金 CIK 去重（D10 v4，CLO-54）、而且只在第 2 节的 universe 里排。"
          "量级可以参考，门槛要用 CLO-54 在 universe 里重算。",
          "- **这一节的持有机构数含 0 股行**（见口径最后一条）。v5 的信号不数 0 股行；CLO-119 的评论说 2026 年 0 股行只占 SH 行的 0.15%，"
          "那家券商 2025Q3 起也不再交，所以 2026Q2 的分布推测变化不大，但没有重算。"
          "0 股行能把门槛挪多少，看 2025Q3：80 分位门槛 9.89% → 11.93%（CLO-119）。", "",
          "## 4. CUSIP 覆盖率", "",
          "![CUSIP coverage of stock holding lines](4_cusip_coverage.png)", "",
          f"- 股票持仓行 {int(cov_all.stock_rows):,} 行里，CUSIP 为空 {cov_all.cusip_blank / cov_all.stock_rows:.3%}，"
          f"9 位格式正确 {cov_all.cusip_9 / cov_all.stock_rows:.2%}，**校验位正确 {cov_all.check_ok / cov_all.stock_rows:.2%}**。",
          f"- `FIGI` 这一列有值的只有 {cov_all.figi / cov_all.stock_rows:.1%}（这一列是后来才加的），所以 CIK–CUSIP–ticker 的三方 join "
          "还是要靠 `id_map`（CLO-49），不能指望 13F 自带 FIGI。", "",
          "## 5. 异常值", "",
          "隐含价格最高的 10 行（已按申报日换算成美元，但个别申报按申报日换算也会差 1000 倍，见第 2 节最后一条；"
          "这些要么是单位填错，要么是份额类资产，不能直接当股价用）：", "",
          "| 季度 | 发行人 | CUSIP | 持仓金额 (USD) | 份额 | 隐含价格 (USD) | accession |",
          "|---|---|---|--:|--:|--:|---|"]
    for _, r in tops_show.iterrows():
        md.append(f"| {r.period:%Y}Q{r.period.quarter} | {str(r.NAMEOFISSUER)[:28]} | {r.cusip} | "
                  f"{r.value_usd:,.0f} | {r.shares:,.0f} | {r.price:,.0f} | {r.ACCESSION_NUMBER} |")
    worst_acc, worst_n = tops_show.ACCESSION_NUMBER.value_counts().index[0], tops_show.ACCESSION_NUMBER.value_counts().iloc[0]
    md += ["",
           f"- **这些极端值高度集中**：上面 10 行里有 {int(worst_n)} 行来自同一份申报（`{worst_acc}`），"
           f"而且 `SSHPRNAMT` 全是 {int(tops_show.shares.mode().iloc[0])}。看 CUSIP 尾号是字母，这些是债券，"
           "被按「1 份」申报、金额却填了整笔面额。所以异常值不是散落的噪声，排查时按申报人（accession）看比按行看更有效。",
           "- spec 5.4 要求用隐含价格和当天收盘价对一遍、差 50% 以上的人工看。那一步要股价（CLO-63），不在这条 EDA 里；"
           f"这里先把最极端的几行标出来，`aggregate` 产出的 `outliers.csv` 里每个季度各留 {TOP_PER_PERIOD} 行。", "",
           "## Findings that shaped the design", "",
           "1. **持有机构数必须按 `PERIODOFREPORT` 数，而且要跨文件去重。** 一个季度的申报会落在多个数据集文件里"
           f"（本数据里有 {straddling} 个季度这样），按文件分别数再相加会把同一家机构数两次。",
           "2. **单位换算看申报日，不看季度末。** 2023-01-03 的断点是按申报日切的，同一个季度末会同时存在两种单位。"
           "但按申报日换算以后，仍有一部分申报差 1000 倍（两个方向都有，见第 2 节最后一条，CLO-118），"
           "所以 `value_usd` 不能当准确金额用，信号只数持有机构。",
           "3. **股票持仓按 `SSHPRNAMTTYPE = 'SH'` 正着筛。** 期权和 PRN 占行数的 "
           f"{(q.option_rows.sum() + q.prn_rows.sum()) / q.rows.sum():.1%}，不去掉会把持有机构数和金额都抬高。"
           f"另外实测：既不是 SH、也不是 PRN、也不是期权的行有 **{q.other_rows.sum():,} 行**，"
           + ("所以「正着筛 SH」和「反着筛掉期权和 PRN」在这批数据上结果完全相同。"
              "仍然按 SH 正着写，是因为这是 `05_mart.sql`、spec 3.2 和 `signals.yaml` 的写法，"
              "将来 SEC 多出一种 `SSHPRNAMTTYPE` 时不会和仓库悄悄分叉。"
              if q.other_rows.sum() == 0 else
              "反着筛会把这些算成股票，和仓库对不上。"),
           f"4. **CUSIP 够干净，可以当连接键。** 校验位正确率 {cov_all.check_ok / cov_all.stock_rows:.2%}，"
           "剩下的坏行按 CLO-49 的规则（D9）直接排除即可，不影响 universe。",
           "5. **`FIGI` 列不能用。** 只有 "
           f"{cov_all.figi / cov_all.stock_rows:.1%} 的行有值，三方 join 仍然要靠 `id_map`。",
           "6. **和仓库对账要说清在比哪一个数**，两个都对但不一样，差的是交了合格 13F-HR、"
           "却一行股票持仓都没有（只有期权或 PRN）的机构："
           + "；".join(
               f"{p:%Y}Q{p.quarter} 申报机构 {int(a):,} 家、有股票持仓 **{int(b):,}** 家（差 {int(a - b)}）"
               for p, a, b in zip(recon.period, recon.filers_dl, recon.funds_holding))
           + "。`MART.fact_fund_holding` 里的是后者。这两列（`filers_dl` / `funds_holding`）"
           "在 `quarters.csv` 里，CLO-67 直接取，不要再手抄。",
           "7. **只有 `NEW HOLDINGS`、没有原件的申报，按 spec 3.2 用最早那份当 base**（11/13 Frank 定，本报告实测）。"
           "这种申报的 `SUBMISSIONTYPE` 是 `13F-HR`、勾了 `ISAMENDMENT`、`AMENDMENTTYPE` 是 `NEW HOLDINGS`，"
           "而且是该机构该季度唯一的一份——其实是勾错了框的原件。全部历史 2 家机构、16 个（机构 × 季度）、"
           "7,766 行股票持仓：Brave Asset Management（2014Q1–2016Q3）和 Nova Wealth Management（2025Q2–2026Q2）。"
           "早先按「追加必须挂在 base 上」处理时，这些整份被丢掉、机构从该季度消失；"
           "现在保留，2025Q2 和 2025Q3 各多 1 家（Nova）。`snowflake/05_mart.sql` 要同步改成同一条规则，"
           "否则 CLO-67 会看到两边差这几家。", ""]
    (fig_dir / "thirteenf_eda.md").write_text("\n".join(md), encoding="utf-8")
    print("wrote", len(list(fig_dir.glob("*.png"))), "charts and thirteenf_eda.md ->", fig_dir)


def fetch(zip_dir: Path) -> int:
    """Copy every raw 13F zip out of the team bucket, skipping the ones already here."""
    from ingestion.sec_http import load_env

    load_env()
    bucket_name = os.environ.get("GCS_BUCKET", "").strip()
    if not bucket_name:
        print("GCS_BUCKET is not set. Copy .env.example to .env and fill it in.")
        return 1

    from google.cloud import storage

    client = storage.Client()
    zip_dir.mkdir(parents=True, exist_ok=True)
    blobs = [b for b in client.list_blobs(bucket_name, prefix="raw/13f/") if b.name.endswith(".zip")]
    new = skipped = 0
    for i, blob in enumerate(sorted(blobs, key=lambda b: b.name), 1):
        target = zip_dir / Path(blob.name).name
        if target.exists() and target.stat().st_size == blob.size:
            skipped += 1
            continue
        print(f"[{i}/{len(blobs)}] {target.name} ({blob.size:,} bytes)", flush=True)
        blob.download_to_filename(target)
        new += 1
    print(f"{new} new file(s), {skipped} skipped, {len(blobs)} listed in gs://{bucket_name}/raw/13f/")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["fetch", "aggregate", "charts"])
    ap.add_argument("--zip-dir", type=Path, default=ZIP_DIR_DEFAULT)
    ap.add_argument("--agg-dir", type=Path, default=AGG_DIR_DEFAULT)
    ap.add_argument("--fig-dir", type=Path, default=FIG_DIR_DEFAULT)
    a = ap.parse_args()
    if a.step == "fetch":
        raise SystemExit(fetch(a.zip_dir))
    if a.step == "aggregate":
        cmd_aggregate(a.zip_dir, a.agg_dir)
    else:
        cmd_charts(a.agg_dir, a.fig_dir)


if __name__ == "__main__":
    main()
