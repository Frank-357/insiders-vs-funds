"""CLO-48 step 3: map sample CUSIPs with OpenFIGI (no API key: 25 req/min, 10 jobs/req).

Set OPENFIGI_API_KEY in .env to go faster (100 jobs/req, 25 req/6s).
Raw responses cached in openfigi_raw.jsonl so reruns are free.
"""
import json
import os
import sys
import time
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import DATA_DIR  # noqa: E402

D = DATA_DIR / "clo48"
URL = "https://api.openfigi.com/v3/mapping"


def main():
    key = os.environ.get("OPENFIGI_API_KEY")
    batch, gap = (100, 0.3) if key else (10, 2.6)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["X-OPENFIGI-APIKEY"] = key

    cache_f = D / "openfigi_raw.jsonl"
    cache = {}
    if cache_f.exists():
        for line in cache_f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            cache[r["cusip"]] = r["resp"]

    cusips = [c for c in pd.read_csv(D / "sample.csv", dtype=str).CUSIP if c not in cache]
    print("to query:", len(cusips))
    with cache_f.open("a", encoding="utf-8") as out:
        for i in range(0, len(cusips), batch):
            chunk = cusips[i:i + batch]
            jobs = [{"idType": "ID_CUSIP", "idValue": c} for c in chunk]
            for attempt in range(6):
                r = requests.post(URL, headers=headers, json=jobs, timeout=60)
                if r.status_code == 429:
                    time.sleep(15 * (attempt + 1))
                    continue
                r.raise_for_status()
                break
            for c, resp in zip(chunk, r.json()):
                out.write(json.dumps({"cusip": c, "resp": resp}) + "\n")
            print(f"{i + len(chunk)}/{len(cusips)}", flush=True)
            time.sleep(gap)


if __name__ == "__main__":
    main()
