"""Step 2: build id_map v1 for one quarter + coverage report.

    python -m ingestion.id_map.fetch --quarter 2026Q2      # inputs + OpenFIGI cache (slow once)
    python -m ingestion.id_map.build --quarter 2026Q2      # minutes, offline except file lists

Outputs (DATA_DIR/id_map/):
  id_map_v1_<Q>.csv    one row per CUSIP: cik, ticker, category, method, review flag ...
  coverage_<Q>.md      the two check-in numbers + breakdowns
  review_<Q>.csv       mapped rows whose names disagree (sim < 0.5), for a human look

Methods, in order (each only fills rows still missing a CIK):
  pit_form4      candidate ticker -> issuer CIK from Form 3/4/5 filings near the quarter
  sec_current    candidate ticker -> CIK from SEC company_tickers_exchange.json (today)
  cusip6         same issuer code (first 6 chars) as a CUSIP mapped above
  exact_name     normalized 13F issuer name == SEC / Form 4 issuer name (abbreviations expanded)
  name_prefix    13F name cut at 28 chars: unique prefix of an issuer active at the quarter
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from ingestion.id_map import openfigi, rules, sources
from ingestion.sec_http import DATA_DIR, SecSession

OUT = DATA_DIR / "id_map"


def select_cusips(uni: pd.DataFrame, min_holders: int, sample: int | None, seed: int) -> pd.DataFrame:
    s = uni[(uni.holders >= min_holders) & uni.valid_cusip]
    if sample and sample < len(s):
        s = s.sample(sample, random_state=seed)
    return s


def build(q: str, min_holders: int = 2, sample: int | None = None, seed: int = 42):
    sec = SecSession()
    z = sources.download_13f(sec, q)
    hold = sources.read_13f_holdings(z, q)
    uni = sources.cusip_universe(hold)
    sel = select_cusips(uni, min_holders, sample, seed).copy()
    plain, us = openfigi.load_cache()
    missing = [c for c in sel.cusip if c not in plain]
    if missing:
        raise SystemExit(f"{len(missing)} CUSIPs not in OpenFIGI cache; run ingestion.id_map.fetch first")

    asof = pd.Timestamp(sources.quarter_end(q))
    zips = []
    for k in range(-4, 2):
        try:
            zips.append(sources.download_form345(sec, sources.shift_quarter(q, k)))
        except FileNotFoundError:
            pass
    f345 = sources.read_form345_submissions(zips)
    pit = rules.pit_ticker_table(f345, asof)
    sect = sources.read_sec_tickers(sources.RAW / "company_tickers_exchange.json")
    sect["ticker"] = sect.ticker.map(rules.norm_ticker)
    sect = sect.dropna(subset=["ticker"]).drop_duplicates("ticker").set_index("ticker")

    figis = {c: rules.figi_info(plain.get(c), us.get(c)) for c in sel.cusip}
    sel["figi_found"] = sel.cusip.map(lambda c: figis[c].found)
    sel["figi_ticker"] = sel.cusip.map(lambda c: figis[c].primary)
    sel["figi_name"] = sel.cusip.map(lambda c: figis[c].name)
    sel["security_type"] = sel.cusip.map(lambda c: figis[c].security_type)
    sel["composite_figi"] = sel.cusip.map(lambda c: figis[c].composite_figi)
    sel["category"] = [rules.category(figis[c], p, t) for c, p, t in zip(sel.cusip, sel.prn_share, sel.title_13f)]
    for col in ["cik", "ticker", "cik_name", "method"]:
        sel[col] = None

    for i, c, nm in zip(sel.index, sel.cusip, sel.name_13f):
        f = figis[c]
        t = rules.choose_ticker(f, nm, pit, "issuer_name")
        if t:
            sel.loc[i, ["cik", "ticker", "cik_name", "method"]] = [pit.at[t, "cik"], t, pit.at[t, "issuer_name"], "pit_form4"]
            continue
        t = rules.choose_ticker(f, nm, sect, "name", allow_low_sim=sel.at[i, "category"] == "adr")
        if t:
            sel.loc[i, ["cik", "ticker", "cik_name", "method"]] = [sect.at[t, "cik"], t, sect.at[t, "name"], "sec_current"]

    sel["cusip6"] = sel.cusip.str[:6]
    # Same issuer code -> same CIK, but only when every already-mapped CUSIP with that code agrees.
    known_rows = sel[sel.cik.notna() & sel.category.isin(rules.EQUITY)]
    cik6, conflict6 = rules.unique_map(known_rows, "cusip6", "cik")
    known = known_rows.drop_duplicates("cusip6").set_index("cusip6")
    blocked6 = int((sel.cik.isna() & sel.cusip6.isin(conflict6)).sum())
    m = sel.cik.isna() & sel.cusip6.isin(cik6.index)
    sel.loc[m, "cik"] = sel.loc[m, "cusip6"].map(cik6)
    sel.loc[m, "cik_name"] = sel.loc[m, "cusip6"].map(known.cik_name)
    sel.loc[m, "method"] = "cusip6"

    names = pd.concat([sect.reset_index()[["cik", "name"]],
                       pit.reset_index()[["cik", "issuer_name"]].rename(columns={"issuer_name": "name"})])
    names["key"] = names.name.map(rules.norm_name)
    names = names[names.key != ""]
    # A normalized name that belongs to several CIKs (NEWS CORP NEW -> NEWS, FOX CORP -> FOX ...) is
    # ambiguous: do not use it, count it.
    cik_by_key, conflict_keys = rules.unique_map(names, "key", "cik")
    names = names.drop_duplicates("key").set_index("key")
    m = sel.cik.isna() & (sel.category != "debt")
    keys = sel.loc[m, "name_13f"].map(rules.norm_name)
    blocked_name = int(keys.isin(conflict_keys).sum())
    hit = keys[keys.isin(cik_by_key.index)]
    sel.loc[hit.index, "cik"] = hit.map(cik_by_key)
    sel.loc[hit.index, "cik_name"] = hit.map(names["name"])
    sel.loc[hit.index, "method"] = "exact_name"

    # 13F names are truncated: unique prefix match against issuers active in Form 4s
    # around the quarter (dist_days == 0), equity only.
    act = pit[pit.dist_days == 0].reset_index()
    act["key"] = act.issuer_name.map(rules.norm_name)
    act = act[act.key != ""].drop_duplicates("cik")
    m = sel.cik.isna() & sel.category.isin(rules.EQUITY)
    for i, nm in zip(sel.index[m], sel.name_13f[m]):
        k = rules.prefix_name_key(nm)
        if not k:
            continue
        hits = act[act.key.str.startswith(k)]
        if len(hits) == 1:
            sel.loc[i, ["cik", "ticker", "cik_name", "method"]] = [
                hits.cik.iat[0], hits.ticker.iat[0], hits.issuer_name.iat[0], "name_prefix"]

    # Market ticker of each CUSIP (price join key), see rules.resolve_tickers for the order.
    cik_sec = sect.reset_index().drop_duplicates("cik").set_index("cik")["ticker"]
    sel = rules.resolve_tickers(sel, rules.cik_ticker_from_pit(pit), cik_sec)
    # Hand-checked corrections last (CLO-50): ingestion/id_map/overrides.csv
    ov_path = Path(__file__).with_name("overrides.csv")
    overrides = pd.read_csv(ov_path, dtype=str) if ov_path.exists() else None
    sel = rules.apply_overrides(sel, overrides, q)
    clash = rules.ticker_cik_conflicts(sel)
    if len(clash):
        raise SystemExit(f"{q}: a ticker maps to more than one CIK; fix it in overrides.csv:\n"
                         + clash[["ticker", "cusip", "cik", "name_13f", "method"]].to_string(index=False))

    sel["name_sim"] = [round(rules.name_sim(a, b), 3) if pd.notna(b) else None
                       for a, b in zip(sel.name_13f, sel.cik_name)]
    sel["needs_review"] = sel.cik.notna() & (sel.name_sim < rules.REVIEW_BELOW_SIM) & (sel.method != "override")
    sel.insert(0, "quarter", q)
    sel.attrs["ambiguous"] = {"cusip6_groups": len(conflict6), "cusip6_blocked": blocked6,
                              "name_keys": len(conflict_keys), "name_blocked": blocked_name}

    OUT.mkdir(parents=True, exist_ok=True)
    tag = q + (f"_sample{sample}" if sample else "")
    cols = ["quarter", "cusip", "cusip6", "cik", "ticker", "category", "method", "name_13f", "title_13f",
            "cik_name", "name_sim", "needs_review", "check_digit_ok", "figi_name", "security_type",
            "composite_figi", "holders", "rows", "value", "ticker_source"]
    sel[cols].to_csv(OUT / f"id_map_v1_{tag}.csv", index=False)
    sel[sel.needs_review].sort_values("holders", ascending=False)[cols].to_csv(OUT / f"review_{tag}.csv", index=False)
    report = coverage(q, uni, sel, f345, min_holders, sample)
    (OUT / f"coverage_{tag}.md").write_text(report, encoding="utf-8")
    print(report)
    return sel


def _pct(a, b):
    return f"{a / b:.1%}" if b else "n/a"


def coverage(q, uni, sel, f345, min_holders, sample) -> str:
    L = [f"# id_map v1 coverage · {q}" + (f" (random sample of {sample})" if sample else ""), ""]
    L.append(f"13F universe: {len(uni):,} CUSIPs, {int(uni.rows.sum()):,} holding rows. "
             f"Mapped set: CUSIPs held by >= {min_holders} filers ({len(sel):,}).")
    L.append("")
    L.append("## 1. 13F holdings with a CIK")
    L.append("")
    L.append("| slice | CUSIPs | CUSIPs with CIK | holding rows with CIK | value with CIK |")
    L.append("|---|---|---|---|---|")
    eq = sel.category.isin(rules.EQUITY)
    unk = sel.category == "unknown"   # OpenFIGI had no answer (often securities that no longer trade)
    slices = [("all mapped CUSIPs", sel.index == sel.index), ("equity (common + ADR)", eq),
              ("equity held by >= 10 filers (signal universe)", eq & (sel.holders >= 10)),
              ("equity + `unknown` held by >= 10 filers (what the signal universe would be if OpenFIGI knew them all)",
               (eq | unk) & (sel.holders >= 10))]
    for label, msk in slices:
        s = sel[msk]
        ok = s.cik.notna()
        L.append(f"| {label} | {len(s):,} | {_pct(ok.sum(), len(s))} | {_pct(s.rows[ok].sum(), s.rows.sum())} | "
                 f"{_pct(s.value[ok].sum(), s.value.sum())} |")
    if not sample:
        tot_rows = uni.rows.sum()
        L.append(f"| all 13F holding rows (unmapped CUSIPs count as missing) | {len(uni):,} | "
                 f"{_pct(sel.cik.notna().sum(), len(uni))} | {_pct(sel.rows[sel.cik.notna()].sum(), tot_rows)} | "
                 f"{_pct(sel.value[sel.cik.notna()].sum(), uni.value.sum())} |")
    L.append("")
    u10 = sel[unk & (sel.holders >= 10)]
    e10 = sel[(eq | unk) & (sel.holders >= 10)]
    L.append(f"Not in the signal universe: {len(u10):,} CUSIPs with category `unknown` held by >= 10 filers "
             f"({int(u10.rows.sum()):,} holding rows, {_pct(u10.rows.sum(), e10.rows.sum())} of the rows in the last "
             f"slice above). OpenFIGI has no answer for them; count them when talking about survivorship bias.")
    L.append("")
    L.append("By category (CUSIPs mapped / total):")
    L.append("")
    L.append(sel.assign(ok=sel.cik.notna()).groupby("category").ok.agg(["sum", "count"])
             .rename(columns={"sum": "with_cik", "count": "cusips"}).to_markdown())
    L.append("")
    L.append("By method:")
    L.append("")
    L.append(sel.method.fillna("(none)").value_counts().to_frame("cusips").to_markdown())
    L.append("")
    L.append(f"Needs review (name similarity < {rules.REVIEW_BELOW_SIM}): {int(sel.needs_review.sum())} CUSIPs "
             f"-> review_{q}.csv")
    L.append("")
    bad_cd = sel[~sel.check_digit_ok]
    L.append(f"CUSIPs in the mapped set whose check digit is wrong: {len(bad_cd):,} ({int(bad_cd.rows.sum()):,} holding "
             f"rows; `check_digit_ok` column). Mostly option-style codes such as 594918904 (Microsoft with a 9 in "
             f"the 7th position) or typos. They are still sent to OpenFIGI and mapped; filtering them out is a "
             f"decision for the signal universe.")
    L.append("")
    amb = sel.attrs.get("ambiguous")
    if amb:
        L.append(f"Ambiguous matches left unmapped: {amb['cusip6_groups']} issuer codes (cusip6) map to more than one "
                 f"CIK ({amb['cusip6_blocked']} CUSIPs not filled from them); {amb['name_keys']} normalized names "
                 f"belong to more than one CIK ({amb['name_blocked']} CUSIPs not matched by name).")
        L.append("")

    # ---- Form 4 side
    y, n = sources.parse_quarter(q)
    start, end = pd.Timestamp(y, 3 * n - 2, 1), pd.Timestamp(sources.quarter_end(q))
    f4 = f345[f345.DOCUMENT_TYPE.isin(["4", "4/A"]) & f345.FILING_DATE.between(start, end)]
    iss = f4.groupby("ISSUERCIK").agg(filings=("ACCESSION_NUMBER", "nunique"),
                                      ticker=("ISSUERTRADINGSYMBOL", "last")).reset_index()
    iss["ticker_n"] = iss.ticker.map(rules.norm_ticker)
    has_ticker = iss.ticker_n.notna() & ~iss.ticker_n.isin({"NONE", "N-A", "NA", "-"})
    eq_ciks = set(sel.cik[eq & sel.cik.notna()])
    eq10 = set(sel.cik[eq & sel.cik.notna() & (sel.holders >= 10)])
    in13f = iss.ISSUERCIK.isin(eq_ciks)
    in13f10 = iss.ISSUERCIK.isin(eq10)
    L.append(f"## 2. Form 4 issuers ({q} filings, Form 4 + 4/A)")
    L.append("")
    L.append("| measure | issuers | weighted by # Form 4 filings |")
    L.append("|---|---|---|")
    L.append(f"| issuers with Form 4 in the quarter | {len(iss):,} | {int(iss.filings.sum()):,} filings |")
    L.append(f"| ... with a ticker on the Form 4 (needed for price lookup) | {_pct(has_ticker.sum(), len(iss))} | "
             f"{_pct(iss.filings[has_ticker].sum(), iss.filings.sum())} |")
    L.append(f"| ... whose CIK is in id_map as 13F-held equity (joinable to funds) | {_pct(in13f.sum(), len(iss))} | "
             f"{_pct(iss.filings[in13f].sum(), iss.filings.sum())} |")
    L.append(f"| ... and held by >= 10 filers (signal universe) | {_pct(in13f10.sum(), len(iss))} | "
             f"{_pct(iss.filings[in13f10].sum(), iss.filings.sum())} |")
    L.append("")
    L.append("Price coverage (Form 4 issuers with Snowflake Marketplace prices) needs CLO-63; "
             "`ticker` in id_map is the join key for it.")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quarter", required=True)
    ap.add_argument("--min-holders", type=int, default=2)
    ap.add_argument("--sample", type=int, default=None, help="map a random sample (historical checks)")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    build(a.quarter, a.min_holders, a.sample, a.seed)


if __name__ == "__main__":
    main()
