"""CLO-48 step 3b: re-query CUSIPs whose first pass had no US-composite listing.

Two fixes found during the spike:
  * Free OpenFIGI returns a truncated listing set; ask for exchCode=US explicitly.
  * CUSIPs starting with a letter are CINS (foreign issuers) -> idType ID_CINS.
Results cached in openfigi_us.jsonl.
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


def load(name):
    out = {}
    p = D / name
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            out[r["cusip"]] = r["resp"]
    return out


def main():
    key = os.environ.get("OPENFIGI_API_KEY")
    batch, gap = (100, 0.3) if key else (10, 2.6)
    headers = {"Content-Type": "application/json", **({"X-OPENFIGI-APIKEY": key} if key else {})}
    first, done = load("openfigi_raw.jsonl"), load("openfigi_us.jsonl")
    todo = [c for c in pd.read_csv(D / "sample.csv", dtype=str).CUSIP
            if c not in done and not any(d.get("exchCode") == "US" for d in first.get(c, {}).get("data", []))]
    print("re-query:", len(todo), "| CINS:", sum(c[0].isalpha() for c in todo))
    with (D / "openfigi_us.jsonl").open("a", encoding="utf-8") as out:
        for i in range(0, len(todo), batch):
            chunk = todo[i:i + batch]
            jobs = [{"idType": "ID_CINS" if c[0].isalpha() else "ID_CUSIP", "idValue": c,
                     "exchCode": "US"} for c in chunk]
            for attempt in range(6):
                r = requests.post(URL, headers=headers, json=jobs, timeout=60)
                if r.status_code == 429:
                    time.sleep(15 * (attempt + 1))
                    continue
                r.raise_for_status()
                break
            for c, resp in zip(chunk, r.json()):
                out.write(json.dumps({"cusip": c, "resp": resp}) + "\n")
            print(f"{i + len(chunk)}/{len(todo)}", flush=True)
            time.sleep(gap)


if __name__ == "__main__":
    main()
