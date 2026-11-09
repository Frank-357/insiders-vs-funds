"""Locate, download and read the SEC inputs for one holdings quarter.

13F data sets are published per *filing* window. Older files are named `2017q1_form13f.zip`
(calendar quarter of filing); newer ones `01jun2026-31aug2026_form13f.zip`. A quarter's
13F-HRs are due 45 days after quarter end, so we take the file whose window contains
quarter_end + 40 days, then keep only 13F-HR rows whose PERIODOFREPORT is that quarter end.
"""
from __future__ import annotations

import json
import re
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from ingestion.sec_http import DATA_DIR, SecSession

RAW = DATA_DIR / "sec_raw"
P13F = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
P345 = "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets"
TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
MON = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}


def parse_quarter(q: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{4})\s*[Qq]([1-4])", q.strip())
    if not m:
        raise ValueError(f"quarter like 2026Q2, got {q!r}")
    return int(m.group(1)), int(m.group(2))


def quarter_end(q: str) -> date:
    y, n = parse_quarter(q)
    return {1: date(y, 3, 31), 2: date(y, 6, 30), 3: date(y, 9, 30), 4: date(y, 12, 31)}[n]


def shift_quarter(q: str, k: int) -> str:
    y, n = parse_quarter(q)
    i = y * 4 + (n - 1) + k
    return f"{i // 4}Q{i % 4 + 1}"


def window_of(link: str) -> tuple[date, date] | None:
    """Filing window covered by a data-set file name."""
    m = re.search(r"(\d{2})([a-z]{3})(\d{4})-(\d{2})([a-z]{3})(\d{4})_form", link)
    if m:
        return (date(int(m[3]), MON[m[2]], int(m[1])), date(int(m[6]), MON[m[5]], int(m[4])))
    m = re.search(r"(\d{4})q([1-4])_form", link)
    if m:
        y, n = int(m[1]), int(m[2])
        start = date(y, 3 * n - 2, 1)
        end = (date(y + (n == 4), (3 * n) % 12 + 1, 1) - timedelta(days=1))
        return start, end
    return None


def _links(sec: SecSession, page: str, suffix: str) -> list[str]:
    html = sec.get(page).text
    out = sorted(set(re.findall(rf'href="([^"]+{suffix})"', html)))
    return [l if l.startswith("http") else "https://www.sec.gov" + l for l in out]


def _file_for(sec, page, suffix, when: date) -> str:
    for l in _links(sec, page, suffix):
        w = window_of(l)
        if w and w[0] <= when <= w[1]:
            return l
    raise FileNotFoundError(f"no {suffix} file covering {when} on {page}")


def download_13f(sec: SecSession, q: str) -> Path:
    url = _file_for(sec, P13F, r"_form13f\.zip", quarter_end(q) + timedelta(days=40))
    return sec.download(url, RAW / "13f" / url.rsplit("/", 1)[-1])


def download_form345(sec: SecSession, q: str) -> Path:
    """Form 3/4/5 data set for filings made in calendar quarter q."""
    y, n = parse_quarter(q)
    url = _file_for(sec, P345, r"_form345\.zip", date(y, 3 * n - 1, 15))
    return sec.download(url, RAW / "form345" / url.rsplit("/", 1)[-1])


def download_tickers(sec: SecSession) -> Path:
    dest = RAW / "company_tickers_exchange.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(sec.get(TICKERS).content)  # always refresh: it is a current snapshot
    return dest


def _read(z: zipfile.ZipFile, name: str, cols=None) -> pd.DataFrame:
    member = next(n for n in z.namelist() if n.upper().endswith(name))
    with z.open(member) as f:
        return pd.read_csv(f, sep="\t", dtype=str, usecols=cols, low_memory=False)


def read_13f_holdings(zip_path: Path, q: str) -> pd.DataFrame:
    """Share holdings (no options) from original 13F-HR filings for quarter q.

    Amendments (13F-HR/A) are left out in v1: they can restate or add to a report
    and need their own handling (P6-3).
    """
    z = zipfile.ZipFile(zip_path)
    sub = _read(z, "SUBMISSION.TSV", ["ACCESSION_NUMBER", "SUBMISSIONTYPE", "PERIODOFREPORT"])
    period = quarter_end(q).strftime("%d-%b-%Y").upper()
    acc = set(sub.ACCESSION_NUMBER[(sub.SUBMISSIONTYPE == "13F-HR") & (sub.PERIODOFREPORT == period)])
    if not acc:
        raise ValueError(f"no 13F-HR for period {period} in {zip_path.name}")
    info = _read(z, "INFOTABLE.TSV", ["ACCESSION_NUMBER", "NAMEOFISSUER", "TITLEOFCLASS", "CUSIP",
                                      "VALUE", "SSHPRNAMT", "SSHPRNAMTTYPE", "PUTCALL"])
    info = info[info.ACCESSION_NUMBER.isin(acc) & info.PUTCALL.isna()].copy()
    info["CUSIP"] = info.CUSIP.str.strip().str.upper().map(fix_stripped_zero)
    info["VALUE"] = pd.to_numeric(info.VALUE, errors="coerce")
    return info.drop(columns="PUTCALL")


def cusip_check_digit_ok(c) -> bool:
    """CUSIP / CINS check digit (the 9th character), so typos and truncated codes are not sent to OpenFIGI."""
    if not isinstance(c, str) or not re.fullmatch(r"[0-9A-Z*@#]{9}", c):
        return False
    total = 0
    for i, ch in enumerate(c[:8]):
        v = int(ch) if ch.isdigit() else ord(ch) - 55 if ch.isalpha() else {"*": 36, "@": 37, "#": 38}[ch]
        if i % 2:
            v *= 2
        total += v // 10 + v % 10
    return int(c[8]) == (10 - total % 10) % 10 if c[8].isdigit() else False


def fix_stripped_zero(c):
    """Excel strips the leading zero of an all-digit CUSIP (037833100 -> 37833100). Put it back, but only
    when that makes the check digit come out right."""
    if isinstance(c, str) and re.fullmatch(r"\d{8}", c) and cusip_check_digit_ok("0" + c):
        return "0" + c
    return c


def cusip_universe(holdings: pd.DataFrame) -> pd.DataFrame:
    def mode(s):
        m = s.dropna().mode()
        return m.iat[0] if len(m) else None
    g = (holdings.groupby("CUSIP")
         .agg(holders=("ACCESSION_NUMBER", "nunique"), rows=("CUSIP", "size"), value=("VALUE", "sum"),
              name_13f=("NAMEOFISSUER", mode), title_13f=("TITLEOFCLASS", mode),
              prn_share=("SSHPRNAMTTYPE", lambda s: (s == "PRN").mean()))
         .reset_index().rename(columns={"CUSIP": "cusip"}))
    g["valid_cusip"] = g.cusip.str.fullmatch(r"[0-9A-Z]{9}")
    g["check_digit_ok"] = g.cusip.map(cusip_check_digit_ok)
    return g


def read_form345_submissions(zip_paths: list[Path]) -> pd.DataFrame:
    frames = []
    for p in zip_paths:
        with zipfile.ZipFile(p) as z:
            df = _read(z, "SUBMISSION.TSV", ["ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE",
                                             "ISSUERCIK", "ISSUERNAME", "ISSUERTRADINGSYMBOL"])
        df["source_file"] = p.name
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    df["FILING_DATE"] = pd.to_datetime(df.FILING_DATE, format="%d-%b-%Y", errors="coerce")
    df["ISSUERCIK"] = df.ISSUERCIK.str.zfill(10)
    return df


def read_sec_tickers(path: Path) -> pd.DataFrame:
    j = json.loads(path.read_text(encoding="utf-8"))
    df = pd.DataFrame(j["data"], columns=j["fields"])
    df["cik"] = df.cik.astype(str).str.zfill(10)
    return df
