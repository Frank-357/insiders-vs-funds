"""CLO-48 step 5: combine sources, measure coverage / gaps / accuracy proxy.

Cumulative methods (each only fills rows still missing a CIK):
  M1  OpenFIGI CUSIP->candidate tickers (all listings), keep those in SEC
      company_tickers_exchange, pick best name match -> CIK                   (sources 1+2)
  M2  + Form 3/4/5 history ticker->issuer CIK (last 8 quarters)               (source 3)
  M3  + CUSIP first-6 (issuer code) propagation from mapped CUSIPs            (trick)
  M4  + exact normalized-name match 13F NAMEOFISSUER vs SEC / Form 4 names    (source 6)
Outputs: id_map_sample.csv, spot_check.csv, prints summary tables (markdown).
"""
import difflib
import json
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import DATA_DIR  # noqa: E402

D = DATA_DIR / "clo48"
SUFFIX = re.compile(r"\b(INC|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|PLC|LLC|LP|L P|HLDGS?|"
                    r"HOLDINGS?|GROUP|GRP|SA|NV|AG|SE|THE|NEW|DEL|CL [A-Z]|CLASS [A-Z]|COM)\b")


def norm_ticker(t):
    return None if pd.isna(t) else re.sub(r"[./ ]", "-", str(t).upper().strip())


def norm_name(n):
    if pd.isna(n):
        return ""
    n = re.sub(r"[^A-Z0-9 ]", " ", str(n).upper())
    n = SUFFIX.sub(" ", n)
    return re.sub(r"\s+", " ", n).strip()


def sim(a, b):
    return difflib.SequenceMatcher(None, norm_name(a), norm_name(b)).ratio()


def pick_figi(resp):
    data = resp.get("data") or []
    if not data:
        return {}
    us = [d for d in data if d.get("exchCode") == "US"]
    return (us or data)[0]


def category(row):
    st, st2, ms = (row.figi_sectype or ""), (row.figi_sectype2 or ""), (row.figi_sector or "")
    if not row.figi_found:
        return "not in OpenFIGI"
    if ms in ("Corp", "Govt", "Muni", "Mtge", "M-Mkt") or row.prn_share > 0.5:
        return "bond / debt"
    if st in ("ETP", "ETF") or "ETF" in st or st2 in ("Mutual Fund",) or st in ("Open-End Fund", "Closed-End Fund", "Unit"):
        return "ETF / fund"
    if "ADR" in st or "Depositary" in st2:
        return "ADR"
    if "Pfd" in st2 or "Preferred" in st:
        return "preferred"
    if "Warrant" in st or "Right" in st:
        return "warrant / right"
    return "common stock"


def main():
    s = pd.read_csv(D / "sample.csv", dtype={"CUSIP": str})
    def load(name):
        out = {}
        p = D / name
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                out[r["cusip"]] = r["resp"]
        return out

    raw, us = load("openfigi_raw.jsonl"), load("openfigi_us.jsonl")

    def best(c):
        d = pick_figi(raw.get(c, {}))
        if d.get("exchCode") != "US" and us.get(c, {}).get("data"):
            d = pick_figi(us[c])  # US-filtered (and ID_CINS) re-query wins
        return d

    def candidates(c):
        """{ticker: is_us_listing} for all OpenFIGI listings of this CUSIP.

        Bloomberg US exchange codes start with 'U' (US composite, UN NYSE, UW/UQ Nasdaq,
        UA, UP, UV OTC, ...). Foreign-listing tickers can collide with unrelated US
        tickers (AVBC on Vienna = AvalonBay, AVBC on NYSE = Avidia Bancorp), so they
        are only accepted later if the issuer names also agree.
        """
        out = {}
        for d in raw.get(c, {}).get("data", []) + us.get(c, {}).get("data", []):
            t = norm_ticker(d.get("ticker"))
            if not t:
                continue
            is_us = str(d.get("exchCode") or "").startswith("U")
            t = t.rstrip("*")
            if t:
                out[t] = out.get(t, False) or is_us
        return out

    s["cands"] = s.CUSIP.map(candidates)
    f = s.CUSIP.map(best)
    s["figi_found"] = f.map(bool)
    s["figi_ticker"] = f.map(lambda d: norm_ticker(d.get("ticker")))
    s["figi_name"] = f.map(lambda d: d.get("name"))
    s["figi_exch"] = f.map(lambda d: d.get("exchCode"))
    s["figi_sectype"] = f.map(lambda d: d.get("securityType"))
    s["figi_sectype2"] = f.map(lambda d: d.get("securityType2"))
    s["figi_sector"] = f.map(lambda d: d.get("marketSector"))
    s["category"] = s.apply(category, axis=1)

    j = json.loads((D / "company_tickers_exchange.json").read_text(encoding="utf-8"))
    sec = pd.DataFrame(j["data"], columns=j["fields"])
    sec["ticker"] = sec.ticker.map(norm_ticker)
    sec["cik"] = sec.cik.astype(str).str.zfill(10)
    sec_t = sec.drop_duplicates("ticker").set_index("ticker")

    f4 = pd.read_csv(D / "form4_ticker_cik.csv", dtype=str)
    f4 = f4.sort_values("last_filed").drop_duplicates("ticker", keep="last").set_index("ticker")

    s["cik"], s["cik_name"], s["method"], s["sec_ticker"] = None, None, None, None

    def choose(i, table, name_col):
        """Primary US-composite ticker wins if present (else 'GE AEROSPACE' name-matches
        GE Vernova better than GENERAL ELECTRIC CO). Otherwise: US-listed candidates
        qualify; foreign ones need name sim >= 0.6; best name match wins."""
        nm = s.at[i, "name"]
        if s.at[i, "figi_exch"] == "US" and s.at[i, "figi_ticker"] in table.index:
            return s.at[i, "figi_ticker"]
        ok = [t for t, is_us in s.at[i, "cands"].items() if t in table.index
              and (is_us or sim(nm, table.at[t, name_col]) >= 0.6)]
        return max(ok, key=lambda t: (sim(nm, table.at[t, name_col]), s.at[i, "cands"][t])) if ok else None

    # M1: among candidate tickers present in SEC file, take best name match to 13F issuer
    for i in s.index:
        t = choose(i, sec_t, "name")
        if not t:
            continue
        s.at[i, "sec_ticker"] = t
        s.at[i, "cik"] = sec_t.at[t, "cik"]
        s.at[i, "cik_name"] = sec_t.at[t, "name"]
        s.at[i, "method"] = "M1 SEC tickers"
    # M2
    for i in s.index[s.cik.isna()]:
        t = choose(i, f4, "issuer_name")
        if not t:
            continue
        s.at[i, "sec_ticker"] = t
        s.at[i, "cik"] = f4.at[t, "issuer_cik"]
        s.at[i, "cik_name"] = f4.at[t, "issuer_name"]
        s.at[i, "method"] = "M2 Form 4 history"
    # M3: issuer code = first 6 chars
    s["cusip6"] = s.CUSIP.str[:6]
    known6 = s[s.cik.notna()].drop_duplicates("cusip6").set_index("cusip6")
    m = s.cik.isna() & s.cusip6.isin(known6.index)
    s.loc[m, "cik"] = s.loc[m, "cusip6"].map(known6.cik)
    s.loc[m, "cik_name"] = s.loc[m, "cusip6"].map(known6.cik_name)
    s.loc[m, "method"] = "M3 CUSIP6"
    # M4: fuzzy name (exact normalized match, or ratio >= 0.93)
    names = pd.concat([sec[["cik", "name"]].rename(columns={"name": "nm"}),
                       f4.reset_index()[["issuer_cik", "issuer_name"]]
                       .rename(columns={"issuer_cik": "cik", "issuer_name": "nm"})])
    names["key"] = names.nm.map(norm_name)
    names = names[names.key != ""].drop_duplicates("key")
    by_key = names.set_index("key")
    keys = list(by_key.index)
    for i in s.index[s.cik.isna() & ~s.category.isin(["bond / debt"])]:
        k = norm_name(s.at[i, "name"])
        if not k:
            continue
        # Exact normalized name only: in testing, 0.94 similarity already gave a wrong
        # match (EXCO TECHNOLOGIES -> ESCO TECHNOLOGIES).
        if k not in by_key.index:
            continue
        hit, score = k, 1.0
        s.at[i, "cik"] = by_key.at[hit, "cik"]
        s.at[i, "cik_name"] = by_key.at[hit, "nm"]
        s.at[i, "method"] = f"M4 name ({score:.2f})"

    s["name_sim"] = [sim(a, b) if pd.notna(b) else None for a, b in zip(s.name, s.cik_name)]
    s.to_csv(D / "id_map_sample.csv", index=False)

    # ---- Coverage table (cumulative) ----
    order = ["M1", "M2", "M3", "M4"]
    labels = {"M1": "1+2  OpenFIGI + SEC tickers", "M2": "+3  Form 4 history",
              "M3": "+   CUSIP6 propagation", "M4": "+6  fuzzy name"}
    print("\n## Coverage (cumulative)\n")
    print("| methods | top1000 ticker | top1000 CIK | top1000 CIK (holder-weighted) | random200 ticker | random200 CIK |")
    print("|---|---|---|---|---|---|")
    top, rnd = s.bucket == "top1000", s.bucket == "random200"
    for k in order:
        got = s.method.fillna("").str[:2].isin(order[:order.index(k) + 1])
        w = (s.holders * (got & top)).sum() / s.holders[top].sum()
        print(f"| {labels[k]} | {s.figi_ticker[top].notna().mean():.1%} | {got[top].mean():.1%} | "
              f"{w:.1%} | {s.figi_ticker[rnd].notna().mean():.1%} | {got[rnd].mean():.1%} |")

    # In-scope = operating-company equity (what Form 4 issuers are): not ETF/fund, not debt.
    scope = ~s.category.isin(["ETF / fund", "bond / debt"])
    print("\n## Coverage, in-scope only (excl. ETF/fund and debt)\n")
    print("| methods | top1000 n | top1000 CIK | top1000 CIK (holder-weighted) | random200 n | random200 CIK |")
    print("|---|---|---|---|---|---|")
    for k in order:
        got = s.method.fillna("").str[:2].isin(order[:order.index(k) + 1])
        t, r = top & scope, rnd & scope
        w = (s.holders * (got & t)).sum() / s.holders[t].sum()
        print(f"| {labels[k]} | {t.sum()} | {got[t].mean():.1%} | {w:.1%} | {r.sum()} | {got[r].mean():.1%} |")
    print("\nshare of all 13F holding rows (top1000 by holders) that are ETF/fund:",
          f"{s.holders[top & (s.category == 'ETF / fund')].sum() / s.holders[top].sum():.1%}")

    print("\n## Method breakdown\n")
    print(s.groupby("bucket").method.value_counts(dropna=False).unstack(0).fillna(0).astype(int).to_markdown())

    print("\n## Unmatched (no CIK) by category\n")
    um = s[s.cik.isna()]
    print(um.groupby(["category", "bucket"]).size().unstack(fill_value=0).to_markdown())
    print("\nexamples:")
    print(um.sort_values("holders", ascending=False)
          .groupby("category").head(3)[["CUSIP", "name", "title", "holders", "category", "figi_ticker", "figi_sectype"]]
          .to_markdown(index=False))

    print("\n## All rows by category (matched / total)\n")
    print(s.assign(ok=s.cik.notna()).groupby("category").ok.agg(["sum", "count"]).to_markdown())

    # ---- Accuracy proxy ----
    mm = s[s.cik.notna()]
    low = mm[mm.name_sim < 0.6].sort_values("holders", ascending=False)
    print(f"\n## Name-similarity check: {len(low)} of {len(mm)} matched have sim < 0.6\n")
    print(low[["CUSIP", "name", "figi_ticker", "cik", "cik_name", "method", "name_sim", "holders"]]
          .head(40).to_markdown(index=False))

    m4 = mm[mm.method.str.startswith("M4") & scope]
    print(f"\n## M4 fuzzy-name matches in scope ({len(m4)})\n")
    print(m4[["CUSIP", "name", "cik", "cik_name", "method", "category", "holders"]]
          .sort_values("holders", ascending=False).head(25).to_markdown(index=False))

    spot = mm.sample(20, random_state=7)[["CUSIP", "name", "title", "figi_ticker", "cik", "cik_name",
                                          "method", "name_sim", "bucket"]]
    spot.to_csv(D / "spot_check.csv", index=False)
    print("\n## Spot check (20 random matched)\n")
    print(spot.to_markdown(index=False))


if __name__ == "__main__":
    main()
