"""Step 1: download inputs for a quarter and fill the OpenFIGI cache.

    python -m ingestion.id_map.fetch --quarter 2026Q2 [--min-holders 2]

Slow part is OpenFIGI without a key (~250 CUSIPs/min); set OPENFIGI_API_KEY to speed up.
"""
import argparse
from pathlib import Path

from ingestion.id_map import openfigi, sources
from ingestion.sec_http import DATA_DIR, SecSession


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quarter", required=True)
    ap.add_argument("--min-holders", type=int, default=2)
    ap.add_argument("--sample", type=int, default=None, help="map a random sample (historical checks)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--seed-spike", default=str(DATA_DIR / "clo48"),
                    help="reuse cached OpenFIGI answers from the CLO-48 spike")
    a = ap.parse_args()

    sec = SecSession()
    z = sources.download_13f(sec, a.quarter)
    print("13F file:", z.name)
    for k in range(-4, 2):  # Form 4s filed one year before .. one quarter after
        try:
            print("Form 3/4/5:", sources.download_form345(sec, sources.shift_quarter(a.quarter, k)).name)
        except FileNotFoundError as e:
            print("  (skip)", e)
    sources.download_tickers(sec)

    if Path(a.seed_spike).exists():
        print("seeded from spike:", openfigi.seed_from_spike(Path(a.seed_spike)))
    from ingestion.id_map.build import select_cusips

    uni = sources.cusip_universe(sources.read_13f_holdings(z, a.quarter))
    todo = select_cusips(uni, a.min_holders, a.sample, a.seed).cusip.tolist()
    print(f"{a.quarter}: {len(uni)} CUSIPs, {len(todo)} with >= {a.min_holders} holders -> OpenFIGI")
    openfigi.fetch(todo)
    print("done")


if __name__ == "__main__":
    main()
