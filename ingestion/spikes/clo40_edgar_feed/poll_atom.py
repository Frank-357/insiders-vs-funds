"""CLO-40 spike: poll EDGAR 'latest filings' Atom feeds for Form 4 every N minutes.

Polls two variants side by side (see FEEDS). For each variant writes:
  filings_<name>.jsonl  one line per newly seen accession (form, issuer, accepted, seen_at)
  polls_<name>.jsonl    one line per poll (counts, overflow flag, window span)

Note: `type=4` is a PREFIX match (also returns 424B2, 485BXT, ...), so forms are
recorded as-is and filtered to 4 / 4/A at analysis time.

Usage: python poll_atom.py [--interval 300] [--hours 10]
"""
import argparse
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import DATA_DIR, SecSession  # noqa: E402

BASE = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&count=100&output=atom&"
FEEDS = {
    "include": BASE + "type=4&owner=include",
    "only": BASE + "type=4&owner=only",
}
NS = {"a": "http://www.w3.org/2005/Atom"}
ACC_RE = re.compile(r"accession-number=([\d-]+)")
TITLE_RE = re.compile(r"^(?P<form>\S+) - (?P<name>.*) \((?P<cik>\d+)\) \((?P<role>[^)]+)\)$")

OUT_DIR = DATA_DIR / "clo40"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def parse(xml_text):
    root = ET.fromstring(xml_text)
    rows = []
    for e in root.findall("a:entry", NS):
        m = ACC_RE.search(e.findtext("a:id", default="", namespaces=NS))
        if not m:
            continue
        title = (e.findtext("a:title", default="", namespaces=NS) or "").strip()
        tm = TITLE_RE.match(title)
        link = e.find("a:link", NS)
        rows.append({
            "accession": m.group(1),
            "form": tm.group("form") if tm else None,
            "name": tm.group("name") if tm else title,
            "cik": tm.group("cik").zfill(10) if tm else None,
            "role": tm.group("role") if tm else None,
            "accepted": e.findtext("a:updated", default=None, namespaces=NS),
            "index_url": link.get("href") if link is not None else None,
        })
    return rows


def dedupe(rows):
    """One row per accession, preferring the Issuer entry."""
    out = {}
    for r in rows:
        if r["accession"] not in out or r["role"] == "Issuer":
            out[r["accession"]] = r
    return out


def poll_once(sec, name, url, seen):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    polls_f = OUT_DIR / f"polls_{name}.jsonl"
    try:
        rows = parse(sec.get(url).text)
    except Exception as exc:
        with polls_f.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"poll_at": now, "error": str(exc)}) + "\n")
        return
    by_acc = dedupe(rows)
    new = [a for a in by_acc if a not in seen]
    # overflow = the feed returned a full page with nothing from the previous poll, so filings may be
    # missing in between. An empty feed is not an overflow.
    overflow = bool(seen) and bool(by_acc) and len(new) == len(by_acc)
    with (OUT_DIR / f"filings_{name}.jsonl").open("a", encoding="utf-8") as f:
        for a in new:
            f.write(json.dumps({**by_acc[a], "seen_at": now}) + "\n")
    seen.update(new)
    accepted = [r["accepted"] for r in rows if r["accepted"]]
    with polls_f.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "poll_at": now, "entries": len(rows), "unique": len(by_acc), "new": len(new),
            "new_form4": sum(by_acc[a]["form"] in ("4", "4/A") for a in new),
            "overflow": overflow,
            "window_oldest": min(accepted, default=None),
            "window_newest": max(accepted, default=None),
        }) + "\n")
    print(now, name, "unique", len(by_acc), "new", len(new), "overflow", overflow, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=300)
    ap.add_argument("--hours", type=float, default=10)
    args = ap.parse_args()

    sec = SecSession(max_per_sec=2)
    seen = {}
    for name in FEEDS:  # resume support
        seen[name] = set()
        p = OUT_DIR / f"filings_{name}.jsonl"
        if p.exists():
            seen[name] = {json.loads(l)["accession"] for l in p.read_text(encoding="utf-8").splitlines()}

    end = time.time() + args.hours * 3600
    while time.time() < end:
        for name, url in FEEDS.items():
            poll_once(sec, name, url, seen[name])
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
