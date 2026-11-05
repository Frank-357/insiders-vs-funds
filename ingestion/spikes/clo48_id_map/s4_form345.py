"""CLO-48 step 4 (source 3): ticker -> issuer CIK history from Form 3/4/5 data sets.

Downloads the last N quarterly *_form345.zip files and writes form4_ticker_cik.csv:
ticker, issuer_cik, issuer_name, first_filed, last_filed, n_filings.
"""
import re
import sys
import zipfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import DATA_DIR, SecSession  # noqa: E402

D = DATA_DIR / "clo48"
PAGE = "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets"
N = int(sys.argv[1]) if len(sys.argv) > 1 else 8


def main():
    sec = SecSession()
    links = sorted(set(re.findall(r'href="([^"]+_form345\.zip)"', sec.get(PAGE).text)),
                   key=lambda l: re.search(r"(\d{4}q\d)", l).group(1))
    frames = []
    for l in links[-N:]:
        url = l if l.startswith("http") else "https://www.sec.gov" + l
        dest = D / url.rsplit("/", 1)[-1]
        if not dest.exists():
            print("downloading", url, flush=True)
            dest.write_bytes(sec.get(url).content)
        with zipfile.ZipFile(dest) as z:
            m = next(n for n in z.namelist() if n.upper().endswith("SUBMISSION.TSV"))
            with z.open(m) as f:
                df = pd.read_csv(f, sep="\t", dtype=str, usecols=[
                    "ACCESSION_NUMBER", "FILING_DATE", "ISSUERCIK", "ISSUERNAME",
                    "ISSUERTRADINGSYMBOL"])
        df["q"] = dest.name[:6]
        frames.append(df)
        print(dest.name, len(df), "filings")
    df = pd.concat(frames)
    df["ticker"] = (df.ISSUERTRADINGSYMBOL.str.upper().str.strip()
                    .str.replace(r"[./ ]", "-", regex=True))
    df = df[df.ticker.notna() & ~df.ticker.isin(["NONE", "N-A", "NA", ""])]
    df["FILING_DATE"] = pd.to_datetime(df.FILING_DATE, format="%d-%b-%Y", errors="coerce")
    out = (df.groupby(["ticker", "ISSUERCIK"])
           .agg(issuer_name=("ISSUERNAME", "last"), first_filed=("FILING_DATE", "min"),
                last_filed=("FILING_DATE", "max"), n_filings=("ACCESSION_NUMBER", "count"))
           .reset_index().rename(columns={"ISSUERCIK": "issuer_cik"}))
    out["issuer_cik"] = out.issuer_cik.str.zfill(10)
    out.to_csv(D / "form4_ticker_cik.csv", index=False)
    amb = out.groupby("ticker").issuer_cik.nunique()
    print(f"pairs {len(out)}, tickers {out.ticker.nunique()}, "
          f"tickers with >1 CIK {int((amb > 1).sum())}, quarters {links[-N][-18:]}..{links[-1][-18:]}")


if __name__ == "__main__":
    main()
