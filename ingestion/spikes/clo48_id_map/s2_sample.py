"""CLO-48 step 2: pick CUSIP sample from 13F INFOTABLE.

Top 1,000 CUSIPs by number of distinct filers (13F-HR, share rows, no options)
+ 200 random CUSIPs from the rest (seed 42). Output: sample.csv
"""
import sys
import zipfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import DATA_DIR  # noqa: E402

D = DATA_DIR / "clo48"


def read(z, name, cols):
    member = next(n for n in z.namelist() if n.upper().endswith(name))
    with z.open(member) as f:
        return pd.read_csv(f, sep="\t", usecols=cols, dtype=str, low_memory=False)


def main():
    zpath = sorted(D.glob("*_form13f.zip"))[-1]
    z = zipfile.ZipFile(zpath)
    print("zip members:", z.namelist())
    sub = read(z, "SUBMISSION.TSV", ["ACCESSION_NUMBER", "SUBMISSIONTYPE", "PERIODOFREPORT"])
    print(sub.SUBMISSIONTYPE.value_counts().to_dict())
    print("top periods:", sub.PERIODOFREPORT.value_counts().head(3).to_dict())
    hr = sub[sub.SUBMISSIONTYPE == "13F-HR"]
    period = hr.PERIODOFREPORT.value_counts().idxmax()
    hr = hr[hr.PERIODOFREPORT == period]

    info = read(z, "INFOTABLE.TSV", ["ACCESSION_NUMBER", "NAMEOFISSUER", "TITLEOFCLASS",
                                      "CUSIP", "FIGI", "PUTCALL", "SSHPRNAMTTYPE"])
    print("INFOTABLE rows:", len(info))
    info = info[info.ACCESSION_NUMBER.isin(hr.ACCESSION_NUMBER)]
    info = info[info.PUTCALL.isna()]
    info["CUSIP"] = info.CUSIP.str.strip().str.upper()
    print(f"period {period}: filers {hr.ACCESSION_NUMBER.nunique()}, rows {len(info)}, "
          f"distinct CUSIP {info.CUSIP.nunique()}, FIGI filled {info.FIGI.notna().mean():.1%}")
    bad = ~info.CUSIP.str.fullmatch(r"[0-9A-Z]{9}")
    print(f"malformed CUSIP rows: {bad.sum()} ({bad.mean():.2%})")

    def mode(s):
        m = s.dropna().mode()
        return m.iat[0] if len(m) else None

    g = (info.groupby("CUSIP")
         .agg(holders=("ACCESSION_NUMBER", "nunique"),
              name=("NAMEOFISSUER", mode),
              title=("TITLEOFCLASS", mode),
              prn_share=("SSHPRNAMTTYPE", lambda s: (s == "PRN").mean()),
              figi=("FIGI", mode))
         .reset_index().sort_values("holders", ascending=False))
    g = g[g.CUSIP.str.fullmatch(r"[0-9A-Z]{9}")]
    top = g.head(1000).assign(bucket="top1000")
    rnd = g.iloc[1000:].sample(200, random_state=42).assign(bucket="random200")
    s = pd.concat([top, rnd])
    s.to_csv(D / "sample.csv", index=False)
    print("sample:", len(s), "| holders of #1000:", int(top.holders.iloc[-1]),
          "| random median holders:", rnd.holders.median())
    print(s.head(5).to_string(index=False))


if __name__ == "__main__":
    main()
