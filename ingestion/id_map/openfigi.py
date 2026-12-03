"""Cached OpenFIGI mapping client for CUSIPs.

Two passes per CUSIP (lessons from the CLO-48 spike):
  1. plain mapping. Letter-first CUSIPs are CINS (foreign issuers) -> idType ID_CINS.
  2. only if pass 1 has no US-composite listing (exchCode "US"): ask again with
     exchCode=US. The free tier truncates the listing set, so the US line can be
     missing from pass 1 (Exxon, AvalonBay, Teva).
Responses are cached in DATA_DIR/openfigi/{plain,us}.jsonl, so reruns and later
quarters only query CUSIPs not seen before.

Limits: no key = 25 requests/min x 10 jobs; free key (OPENFIGI_API_KEY in .env) =
25 requests/6 s x 100 jobs.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import requests

from ingestion.sec_http import DATA_DIR

URL = "https://api.openfigi.com/v3/mapping"
CACHE = DATA_DIR / "openfigi"


def id_type(cusip: str) -> str:
    return "ID_CINS" if cusip[:1].isalpha() else "ID_CUSIP"


def _load(path: Path) -> dict:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                out[r["cusip"]] = r["resp"]
    return out


def load_cache() -> tuple[dict, dict]:
    return _load(CACHE / "plain.jsonl"), _load(CACHE / "us.jsonl")


def valid_response(resp) -> bool:
    """A real answer is a dict with listings (`data`) or OpenFIGI's "No identifier found" `warning`."""
    return isinstance(resp, dict) and ("data" in resp or "warning" in resp) and "error" not in resp


def definite_not_found(resp):
    """OpenFIGI's "Invalid idValue format" is deterministic (it never accepts that string, e.g. a CUSIP with a bad
    check digit), so it is a definite "not found" and may be cached, unlike a transient per-job error. Without
    this, build() would wait on such a CUSIP forever (CLO-50: 427 of them over 2024Q4-2025Q3)."""
    if isinstance(resp, dict) and "Invalid idValue" in str(resp.get("error", "")):
        return {"warning": f"No identifier found (OpenFIGI: {resp['error']})"}
    return resp


def _post(jobs, headers):
    for attempt in range(8):
        try:
            r = requests.post(URL, headers=headers, json=jobs, timeout=60)
        except requests.RequestException:
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code == 429:
            time.sleep(15 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("OpenFIGI: too many retries")


def _run(cusips, path: Path, exch: str | None, log_every=500):
    key = os.environ.get("OPENFIGI_API_KEY")
    batch, gap = (100, 0.25) if key else (10, 2.5)
    headers = {"Content-Type": "application/json", **({"X-OPENFIGI-APIKEY": key} if key else {})}
    path.parent.mkdir(parents=True, exist_ok=True)
    done = 0
    with path.open("a", encoding="utf-8") as out:
        for i in range(0, len(cusips), batch):
            chunk = cusips[i:i + batch]
            jobs = [{"idType": id_type(c), "idValue": c, **({"exchCode": exch} if exch else {})}
                    for c in chunk]
            for c, resp in zip(chunk, _post(jobs, headers), strict=True):
                resp = definite_not_found(resp)
                if not valid_response(resp):   # a per-job error must not be cached as "not found"
                    print(f"  openfigi: no usable answer for {c}: {str(resp)[:120]}", flush=True)
                    continue
                out.write(json.dumps({"cusip": c, "resp": resp}) + "\n")
            out.flush()
            done += len(chunk)
            if done % log_every < batch:
                print(f"  openfigi[{exch or 'plain'}] {done}/{len(cusips)}", flush=True)
            time.sleep(gap)


def fetch(cusips) -> tuple[dict, dict]:
    """Make sure every CUSIP is in both caches (as needed); return (plain, us)."""
    plain, us = load_cache()
    todo = sorted({c for c in cusips if c not in plain})
    print(f"OpenFIGI pass 1: {len(todo)} new CUSIPs (cached {len(plain)})", flush=True)
    if todo:
        _run(todo, CACHE / "plain.jsonl", None)
        plain, us = load_cache()
    todo = sorted({c for c in cusips if c not in us and not any(
        d.get("exchCode") == "US" for d in plain.get(c, {}).get("data", []))})
    print(f"OpenFIGI pass 2 (exchCode=US): {len(todo)} CUSIPs", flush=True)
    if todo:
        _run(todo, CACHE / "us.jsonl", "US")
        plain, us = load_cache()
    return plain, us


def seed_from_spike(spike_dir: Path):
    """Reuse CLO-48 spike responses. Only pass-2 entries are safe to copy as-is;
    pass-1 spike queries used ID_CUSIP for CINS too, so copy those only for numeric CUSIPs."""
    CACHE.mkdir(parents=True, exist_ok=True)
    plain, us = load_cache()
    n = 0
    for src, dst, have, cins_ok in [("openfigi_raw.jsonl", "plain.jsonl", plain, False),
                                     ("openfigi_us.jsonl", "us.jsonl", us, True)]:
        p = spike_dir / src
        if not p.exists():
            continue
        with (CACHE / dst).open("a", encoding="utf-8") as out:
            for line in p.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                c = r["cusip"]
                if c in have or (c[:1].isalpha() and not cins_ok) or not valid_response(r.get("resp")):
                    continue
                out.write(json.dumps(r) + "\n")
                have[c] = r["resp"]
                n += 1
    return n
