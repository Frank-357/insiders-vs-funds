"""Pure mapping rules for CUSIP -> ticker -> CIK (no I/O; unit-tested).

Rules come from the CLO-48 spike (see ingestion/spikes/clo48_id_map/README.md):
  1. Collect candidate tickers from *all* OpenFIGI listings (free tier truncates them).
  2. Tickers from US listings (Bloomberg exchCode starting with 'U') are trusted; tickers
     from foreign listings only if the issuer names agree (sim >= FOREIGN_MIN_SIM), since
     they collide with unrelated US tickers (AVBC Vienna = AvalonBay, AVBC NYSE = Avidia).
  3. The primary US-composite ticker (exchCode 'US') wins when it resolves; otherwise the
     candidate with the best name match. (Name-ranking alone picks GE Vernova for
     'GE AEROSPACE'.)
  4. Ticker -> CIK point-in-time: use the issuer CIK whose Form 4 filings used that ticker
     nearest the quarter date (tickers get reused: BNY; companies re-domicile: XOM).
  5. Name matching is exact-after-normalization only (0.94 similarity gave EXCO -> ESCO).
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

import pandas as pd

FOREIGN_MIN_SIM = 0.6
REVIEW_BELOW_SIM = 0.5

_SUFFIX = re.compile(
    r"\b(INC|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|PLC|LLC|LP|L P|HLDGS?|HOLDINGS?|GROUP|GRP|"
    r"SA|NV|AG|SE|THE|NEW|DEL|CL [A-Z]|CLASS [A-Z]|COM)\b")


def norm_ticker(t) -> str | None:
    if t is None or (isinstance(t, float) and pd.isna(t)):
        return None
    t = str(t).upper().strip()
    t = re.sub(r"^(NYSE|NASDAQ|NYSEAMERICAN|AMEX|OTC|OTCQX|OTCQB|CBOE)\s*:\s*", "", t)  # 'NYSE:FLG'
    t = re.sub(r"[./ ]", "-", t).rstrip("*")
    return t or None


# Abbreviations used in 13F NAMEOFISSUER (and old SEC conformed names). Expanding them on
# both sides lets 'DOW CHEM CO' == 'DOW CHEMICAL CO' and 'VARIAN MED SYS INC' ==
# 'VARIAN MEDICAL SYSTEMS INC', which matters most for delisted companies that OpenFIGI
# no longer resolves (survivorship bias in the backtest otherwise).
_ABBREV = {
    "CHEM": "CHEMICAL", "MED": "MEDICAL", "SYS": "SYSTEMS", "SYSTEM": "SYSTEMS", "RES": "RESOURCES",
    "FINL": "FINANCIAL", "FINCL": "FINANCIAL", "PPTYS": "PROPERTIES", "PPTY": "PROPERTY",
    "CMNTYS": "COMMUNITIES", "CMNTY": "COMMUNITY", "INVT": "INVESTMENT", "INVTS": "INVESTMENTS",
    "MGMT": "MANAGEMENT", "MGT": "MANAGEMENT", "PUB": "PUBLIC", "TR": "TRUST", "INTL": "INTERNATIONAL",
    "INTERNATL": "INTERNATIONAL", "TECH": "TECHNOLOGIES", "TECHNOLOGY": "TECHNOLOGIES",
    "TECHNOLOGIE": "TECHNOLOGIES", "COMMUNICATNS": "COMMUNICATIONS", "COMMUNICATION": "COMMUNICATIONS",
    "SVCS": "SERVICES", "SVC": "SERVICES", "SERVICE": "SERVICES", "PHARMACEUTICAL": "PHARMACEUTICALS",
    "PHARMA": "PHARMACEUTICALS", "PHARMACEUTICA": "PHARMACEUTICALS", "THERAPEUTIC": "THERAPEUTICS",
    "ENTMT": "ENTERTAINMENT", "ENTERPRISE": "ENTERPRISES", "INDS": "INDUSTRIES", "INDUSTRY": "INDUSTRIES",
    "BANCORPORATION": "BANCORP", "BK": "BANK", "NATL": "NATIONAL", "AMER": "AMERICA", "AMERN": "AMERICAN",
    "ENGR": "ENGINEERING", "EQUIP": "EQUIPMENT", "ELEC": "ELECTRIC", "ENERGY": "ENERGY",
    "LABS": "LABORATORIES", "LAB": "LABORATORIES", "PRODS": "PRODUCTS", "PRODUCT": "PRODUCTS",
    "MFG": "MANUFACTURING", "MTRS": "MOTORS", "HLTH": "HEALTH", "HEALTHCARE": "HEALTH CARE",
    "SOLUTION": "SOLUTIONS", "STORES": "STORES", "STR": "STREET", "MTN": "MOUNTAIN", "CTR": "CENTER",
    "CTRS": "CENTERS", "DEV": "DEVELOPMENT", "DIST": "DISTRIBUTION", "GEN": "GENERAL",
    "ACQUISITIO": "ACQUISITION", "ACQ": "ACQUISITION",
}
_ABBREV_RE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _ABBREV), key=len, reverse=True)) + r")\b")


def norm_name(n) -> str:
    if n is None or (isinstance(n, float) and pd.isna(n)):
        return ""
    n = re.sub(r"[^A-Z0-9 ]", " ", str(n).upper())
    n = _ABBREV_RE.sub(lambda m: _ABBREV[m.group(1)], n)
    n = _SUFFIX.sub(" ", n)
    return re.sub(r"\s+", " ", n).strip()


def name_sim(a, b) -> float:
    a, b = norm_name(a), norm_name(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


# ------------------------------------------------------------------ OpenFIGI


@dataclass
class Figi:
    found: bool
    primary: str | None            # ticker on the US composite listing, if any
    cands: dict                    # ticker -> True if seen on a US listing
    name: str | None = None
    security_type: str | None = None
    security_type2: str | None = None
    market_sector: str | None = None
    composite_figi: str | None = None


def figi_info(plain: dict | None, us: dict | None) -> Figi:
    data = list((plain or {}).get("data") or []) + list((us or {}).get("data") or [])
    if not data:
        return Figi(False, None, {})
    cands, primary = {}, None
    for d in data:
        t = norm_ticker(d.get("ticker"))
        if not t:
            continue
        exch = str(d.get("exchCode") or "")
        is_us = exch.startswith("U")
        cands[t] = cands.get(t, False) or is_us
        if exch == "US" and primary is None:
            primary = t
    best = next((d for d in data if d.get("exchCode") == "US"), None) or \
        next((d for d in data if str(d.get("exchCode") or "").startswith("U")), None) or data[0]
    return Figi(True, primary, cands, best.get("name"), best.get("securityType"),
                best.get("securityType2"), best.get("marketSector"), best.get("compositeFIGI"))


def category(f: Figi, prn_share: float = 0.0, title_13f: str | None = None) -> str:
    """Coarse security class. 'equity' classes are in scope for linking to Form 4 issuers."""
    title = (title_13f or "").upper()
    if not f.found:
        if prn_share > 0.5 or re.search(r"\b(NOTE|BOND|DEBT|DUE \d)", title):
            return "debt"
        if re.search(r"\bETF\b|\bFUND\b|\bTRUST UNIT", title):
            return "etf_fund"
        return "unknown"
    st, st2, ms = f.security_type or "", f.security_type2 or "", f.market_sector or ""
    if ms in ("Corp", "Govt", "Muni", "Mtge", "M-Mkt") or prn_share > 0.5:
        return "debt"
    if st in ("ETP", "ETF", "Open-End Fund", "Closed-End Fund", "Unit") or "ETF" in st or st2 == "Mutual Fund":
        return "etf_fund"
    if "ADR" in st or "Depositary" in st2:
        return "adr"
    if "Pfd" in st2 or "Preferred" in st:
        return "preferred"
    # OpenFIGI calls warrants 'Equity WRT' (securityType2 'Warrant'); CLO-116 found 27 in 2025Q3 as common.
    if "Warrant" in st or "Right" in st or "WRT" in st or st2 in ("Warrant", "Right"):
        return "warrant_right"
    return "common"


EQUITY = {"common", "adr"}


# ------------------------------------------------------------------ ticker -> CIK


def pit_ticker_table(f345: pd.DataFrame, asof: pd.Timestamp) -> pd.DataFrame:
    """ticker -> (cik, issuer_name) from Form 3/4/5 filings, point-in-time.

    For each ticker, keep the issuer whose filings with that ticker are closest to `asof`
    (0 days if asof lies within its first..last filing dates), ties -> more filings.
    """
    df = f345.dropna(subset=["ISSUERTRADINGSYMBOL", "FILING_DATE"]).copy()
    df["ticker"] = df.ISSUERTRADINGSYMBOL.map(norm_ticker)
    df = df[df.ticker.notna() & ~df.ticker.isin({"NONE", "N-A", "NA", "-"})]
    g = (df.groupby(["ticker", "ISSUERCIK"])
         .agg(issuer_name=("ISSUERNAME", "last"), first=("FILING_DATE", "min"),
              last=("FILING_DATE", "max"), n=("ACCESSION_NUMBER", "count"))
         .reset_index())
    dist = (g["first"] - asof).dt.days.clip(lower=0) + (asof - g["last"]).dt.days.clip(lower=0)
    g["dist_days"] = dist
    g = g.sort_values(["ticker", "dist_days", "n"], ascending=[True, True, False])
    out = g.drop_duplicates("ticker").set_index("ticker")
    out = out.rename(columns={"ISSUERCIK": "cik"})
    return out[["cik", "issuer_name", "dist_days", "n"]]


PIT_ACTIVE_MIN_FILINGS = 3
NAME_OK_SIM = 0.5


def choose_ticker(f: Figi, name_13f: str, table: pd.DataFrame, name_col: str,
                  allow_low_sim: bool = False) -> str | None:
    """Pick the candidate ticker that resolves in `table` (index = ticker).

    OpenFIGI tickers are *current*; `table` may be point-in-time (has `dist_days`, `n`).
    A ticker that changed hands after the quarter points at the wrong issuer
    (Helix -> HOS = Hornbeck in 2026Q2; MGP -> CASK = Heritage Distilling), so a hit is
    accepted only if the names agree (sim >= NAME_OK_SIM), or the table says the ticker
    was actively used by that issuer at the quarter (dist_days == 0 and >= 3 filings),
    or `allow_low_sim` (ADRs: names are translated, e.g. ERICSSON LM TELEPHONE CO).
    Foreign-listing tickers always need sim >= FOREIGN_MIN_SIM. Among accepted
    candidates the primary US-composite ticker wins (GE AEROSPACE -> GE, not GE Vernova),
    then the best name match.
    """
    pit = "dist_days" in table.columns
    cands = f.cands
    if not pit and f.primary in table.index:
        # No point-in-time signal in the current SEC list: if the primary ticker is there,
        # it is the only candidate (otherwise a sibling like GEV could win on name).
        cands = {f.primary: True}
    ok = []
    for t, is_us in cands.items():
        if t not in table.index:
            continue
        s = name_sim(name_13f, table.at[t, name_col])
        if not is_us and s < FOREIGN_MIN_SIM:
            continue
        active = bool(pit and table.at[t, "dist_days"] == 0 and table.at[t, "n"] >= PIT_ACTIVE_MIN_FILINGS)
        # "active" vouches for the primary ticker (renames like WABTEC); a secondary
        # listing ticker also needs some name link (CNQ's CUSIP lists CRC = California Res.)
        active = active and (t == f.primary or shares_lead_word(name_13f, table.at[t, name_col]))
        # name evidence needs the same first word too: 'CANADIAN NAT RES' vs
        # 'California Resources' clears 0.5 similarity but is another company
        name_ok = s >= NAME_OK_SIM and shares_lead_word(name_13f, table.at[t, name_col])
        if name_ok or active or allow_low_sim:
            ok.append((t == f.primary, s, t))
    return max(ok)[2] if ok else None


def shares_lead_word(a, b) -> bool:
    """Leading word of either name occurs in the other (spaces removed), so word order
    and spacing may differ: WILEY JOHN & SONS ~ John Wiley & Sons, SIRIUSXM ~ Sirius XM,
    STATE STR SPDR ~ SPDR ..., but CANADIAN NAT RES !~ California Resources."""
    ka, kb = norm_name(a), norm_name(b)
    if not ka or not kb:
        return False
    fa, fb = ka.split(" ", 1)[0], kb.split(" ", 1)[0]
    return fa in kb.replace(" ", "") or fb in ka.replace(" ", "")


def prefix_name_key(name_13f) -> str | None:
    """13F issuer names are cut at ~28 characters ('HELIX ENERGY SOLUTIONS GRP I');
    the normalized text works as a prefix key when it is long enough to be specific."""
    raw = "" if name_13f is None or (isinstance(name_13f, float) and pd.isna(name_13f)) else str(name_13f).strip()
    # Many filers' software cuts NAMEOFISSUER at 28 characters (2026Q2: 1,718 names of
    # length 28 vs ~600 at 27 or 29). Only those are treated as truncated; others must
    # match exactly ('SECURITY NATIONAL CORPORATION' != SECURITY NATIONAL FINANCIAL).
    if len(raw) != TRUNCATED_LEN:
        return None
    raw = raw.rsplit(" ", 1)[0]  # the last word is probably cut ('GRP I')
    k = norm_name(raw)
    return k if len(k) >= 12 else None


TRUNCATED_LEN = 28


def unique_map(df, key: str, value: str):
    """key -> value for keys that have exactly one distinct value, plus the keys that have several.

    Used for the "propagate" steps (same cusip6 / same normalized name -> same CIK): when a key
    points at more than one CIK we must not pick one at random, so those keys are returned
    separately and left unmapped."""
    g = df.dropna(subset=[key, value]).groupby(key)[value].agg(n="nunique", first="first")
    return g.loc[g.n == 1, "first"], sorted(g.index[g.n > 1])


# ------------------------------------------------------------------ market ticker per CUSIP

TICKER_FILL_CATEGORIES = {"common", "adr", "unknown"}


def resolve_tickers(sel: pd.DataFrame, cik_ticker_pit: pd.Series, cik_ticker_sec: pd.Series) -> pd.DataFrame:
    """Set `ticker` = the market ticker of *this* security (the price join key) and `ticker_source`.

    `sel` needs: cusip, cik, ticker (the one the CIK was resolved with, may be empty), figi_ticker
    (OpenFIGI's US-composite ticker, normalized), category; optional check_digit_ok, title_13f.

    1. resolved    the ticker that resolved the CIK (pit_form4 / sec_current / name_prefix) is kept: it is
                   the ticker *as of the quarter* (OpenFIGI's is today's: BNY Mellon was BK in 2025).
                   If OpenFIGI has the same symbol with a class separator (`BRKB` vs `BRK-B`), its
                   form is used (source `figi_format`), since price tables write class shares that way.
                   Exception: a CIK resolved via SEC's *current* list (method sec_current) carries today's
                   ticker; a single-class issuer gets its as-of Form 4 ticker instead (`cik_form4_asof`,
                   e.g. Facebook in 2019 -> FB, not META).
    2. cik_form4   no resolved ticker, common / adr / unknown only (CIK found by cusip6 or exact_name,
                   e.g. ONEOK): the ticker the issuer used on its Form 4s around the quarter (as-of).
    3. figi        still none: OpenFIGI's US ticker for this CUSIP (today's symbol; later renames such
                   as Skillz -> FIRY are why it comes after the as-of Form 4 ticker). Funds are left
                   alone: OpenFIGI's US line for a closed-end fund is the NAV symbol (XAGDX for AGD).
    4. cik_sec     still none: the issuer's ticker in SEC's current list.
    Steps 2 and 4 use the issuer's ticker, so they are skipped when the issuer has more than one stock
    CUSIP this quarter (share classes: which one has the ticker is unknown) or the ticker already belongs
    to another CUSIP. Option-style rows (check digit wrong, title PUT / CALL) and warrant / right / unit
    rows (13F title `*W EXP ...`, `WT`, `RIGHT`, a dated `UNIT 06/01/2027` or a bare `UNITS`) are never
    filled and do not count as a class. MLP / trust units (`COM UNIT REP LTD`, `UNIT LTD PARTN`) are stock.
    Step 3 also skips a ticker another CUSIP already has.
    """
    out = sel.copy()
    out["ticker_source"] = None
    has_cik = out.cik.notna()
    stock = out.category.isin(TICKER_FILL_CATEGORIES)
    if "check_digit_ok" in out:
        stock &= out.check_digit_ok.astype(str).str.lower().isin(["true", "1"])
    if "title_13f" in out:
        title = out.title_13f.fillna("").str.upper().str.strip()
        stock &= ~title.isin(["PUT", "CALL"])
        stock &= ~title.str.contains(r"\*W\b|\bWTS?\b|WARRANT|\bRIGHTS?\b|\bUNITS?\s+\d{2}/\d{2}/\d{2,4}|^UNITS?$", regex=True)

    def bare(s):
        return s.fillna("").str.replace("-", "", regex=False)

    resolved = has_cik & out.ticker.notna()
    fmt = (resolved & out.figi_ticker.notna() & (bare(out.ticker) == bare(out.figi_ticker))
           & (out.ticker != out.figi_ticker))
    out.loc[resolved, "ticker_source"] = "resolved"
    out.loc[fmt, "ticker"] = out.loc[fmt, "figi_ticker"]
    out.loc[fmt, "ticker_source"] = "figi_format"

    eligible = has_cik & stock
    single = out[eligible].groupby("cik").cusip.transform("size").reindex(out.index) == 1

    # A CIK resolved through SEC's *current* ticker list carries today's ticker. For an old quarter
    # that can be another security's ticker at the time (Facebook's CUSIP in 2019 -> META, which was
    # an ETF in 2021; the price table keeps historical tickers: FB until 2022-06-08). Prefer the
    # ticker the issuer used on its Form 4s at the quarter (as-of), single-class issuers only.
    if "method" in out:
        today = eligible & single & (out.method == "sec_current") & (out.ticker_source == "resolved")
        used = set(out.ticker[~today].dropna())
        for i in out.index[today]:
            t = cik_ticker_pit.get(out.at[i, "cik"])
            if isinstance(t, str) and t and t != out.at[i, "ticker"] and t not in used:
                out.at[i, "ticker"], out.at[i, "ticker_source"] = t, "cik_form4_asof"
                used.add(t)

    taken = set(out.ticker.dropna())

    def fill_from_cik(source, table):
        for i in out.index[eligible & single & out.ticker.isna()]:
            t = table.get(out.at[i, "cik"])
            if isinstance(t, str) and t and t not in taken:
                out.at[i, "ticker"], out.at[i, "ticker_source"] = t, source
                taken.add(t)

    fill_from_cik("cik_form4", cik_ticker_pit)
    for i in out.index[eligible & out.ticker.isna() & out.figi_ticker.notna()]:
        t = out.at[i, "figi_ticker"]
        if t not in taken:            # two CUSIPs must not share one price series (PR #44 review)
            out.at[i, "ticker"], out.at[i, "ticker_source"] = t, "figi"
            taken.add(t)
    fill_from_cik("cik_sec", cik_ticker_sec)
    return out


def cik_ticker_from_pit(pit: pd.DataFrame) -> pd.Series:
    """cik -> the ticker its Form 4s used at the quarter (dist_days == 0), most filings first."""
    p = pit.reset_index()
    p = p[p.dist_days == 0].sort_values("n", ascending=False).drop_duplicates("cik")
    return p.set_index("cik")["ticker"]


# ------------------------------------------------------------------ manual corrections (CLO-50)

OVERRIDE_COLUMNS = ["cusip", "quarter_from", "quarter_to", "cik", "ticker", "reason", "author"]


def _qkey(q: str) -> int:
    return int(q[:4]) * 4 + int(q[-1])


def apply_overrides(sel: pd.DataFrame, overrides: pd.DataFrame, quarter: str) -> pd.DataFrame:
    """Apply hand-checked corrections (ingestion/id_map/overrides.csv) to one quarter.

    A row applies to `cusip` for quarters quarter_from..quarter_to (inclusive; empty quarter_to = open).
    `cik` / `ticker` replace the computed values; the literal NONE clears one (a wrong match is better
    unmapped). Every override needs a `reason`. Applied last, so method / ticker_source = "override".
    """
    out = sel.copy()
    if overrides is None or overrides.empty:
        return out
    missing = [c for c in OVERRIDE_COLUMNS if c not in overrides.columns]
    if missing:
        raise ValueError(f"overrides.csv is missing columns {missing}")
    if overrides.reason.fillna("").str.strip().eq("").any():
        raise ValueError("every override needs a reason")
    qk = _qkey(quarter)
    for _, o in overrides.iterrows():
        lo = _qkey(o.quarter_from)
        hi = _qkey(o.quarter_to) if isinstance(o.quarter_to, str) and o.quarter_to.strip() else 10 ** 9
        if not lo <= qk <= hi:
            continue
        hit = out.index[out.cusip == o.cusip]
        for col in ("cik", "ticker"):
            v = o[col]
            if isinstance(v, str) and v.strip():
                out.loc[hit, col] = None if v.strip().upper() == "NONE" else v.strip()
                if col == "cik" and "cik_name" in out.columns:
                    out.loc[hit, "cik_name"] = None   # the computed name belonged to the CIK it replaced
        out.loc[hit, "method"] = "override"
        out.loc[hit, "ticker_source"] = "override"
    return out


def ticker_cik_conflicts(sel: pd.DataFrame) -> pd.DataFrame:
    """Rows whose ticker is used by more than one CIK in the same quarter (one quarter per call).

    Several CUSIPs of the same CIK may share a ticker (old and new CUSIP after a redomicile or reverse
    split are both held in that quarter): that is fine for prices. Two different CIKs on one ticker
    means one of them is wrong (e.g. TEN = Tenneco until 2022, Tsakos after), and override tickers do
    not go through resolve_tickers' taken-check, so build.py stops on this."""
    t = sel[sel.ticker.notna() & sel.cik.notna()]
    n = t.groupby("ticker").cik.transform("nunique")
    return t[n > 1].sort_values(["ticker", "cusip"])
