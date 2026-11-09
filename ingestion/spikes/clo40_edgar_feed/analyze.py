"""CLO-40 spike analysis.

  python analyze.py xml               # Q4: find Form 4 XML URL pattern from 3 recent filings
  python analyze.py report 20261105   # Q1-3: compare poller output with that day's daily index

The daily index for day D is published after EDGAR closes (22:00 ET), so run
`report` the next morning.
"""
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import DATA_DIR, SecSession  # noqa: E402

D = DATA_DIR / "clo40"
FORMS = {"4", "4/A"}


def load(name):
    p = D / f"filings_{name}.jsonl"
    return pd.DataFrame([json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]) if p.exists() else pd.DataFrame()


def xml_pattern(sec):
    f = load("only")
    for url in f.index_url.head(3):
        html = sec.get(url).text
        xmls = sorted(set(re.findall(r'href="(/Archives/edgar/data/[^"]+\.xml)"', html)))
        print(url, "\n   xml:", xmls)


def daily_index(sec, day):
    q = (int(day[4:6]) - 1) // 3 + 1
    url = f"https://www.sec.gov/Archives/edgar/daily-index/{day[:4]}/QTR{q}/form.{day}.idx"
    rows = []
    for line in sec.get(url).text.splitlines():
        line = line.strip()  # index lines are padded with trailing spaces
        m = re.match(r"^(\S+(?: \S+)*)\s{2,}(.+?)\s{2,}(\d+)\s+(\d{8})\s+(\S+)$", line)
        if m and m.group(1) in FORMS:
            acc = m.group(5).rsplit("/", 1)[-1].replace(".txt", "")
            rows.append({"form": m.group(1), "name": m.group(2), "cik": m.group(3).zfill(10), "accession": acc,
                         "path": m.group(5)})
    return url, pd.DataFrame(rows).drop_duplicates("accession")


def accepted_time(sec, path):
    """Acceptance datetime from the filing's -index-headers page."""
    cik, acc = path.split("/")[2], path.rsplit("/", 1)[-1].replace(".txt", "")
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{acc}-index-headers.html"
    m = re.search(r"&lt;ACCEPTANCE-DATETIME&gt;(\d{14})", sec.get(url).text)
    # EDGAR acceptance times are US Eastern
    return pd.Timestamp(datetime.strptime(m.group(1), "%Y%m%d%H%M%S")).tz_localize("America/New_York") if m else None


def report(sec, day):
    url, idx = daily_index(sec, day)
    print(f"daily index {url}\n  Form 4 + 4/A filings that day: {len(idx)} "
          f"(4: {(idx.form == '4').sum()}, 4/A: {(idx.form == '4/A').sum()})")
    polls = pd.read_json(D / "polls_include.jsonl", lines=True)
    start = pd.Timestamp(polls.poll_at.min())
    end = pd.Timestamp(polls.poll_at.max())
    print(f"  poller window: {start} .. {end} (UTC)")
    for name in ["include", "only"]:
        f = load(name)
        f = f[f.form.isin(FORMS)].copy()
        f["accepted_ts"] = pd.to_datetime(f.accepted, utc=True)
        f["seen_ts"] = pd.to_datetime(f.seen_at, utc=True)
        f = f[f.accepted_ts.dt.tz_convert("America/New_York").dt.strftime("%Y%m%d") == day]
        lat = (f.seen_ts - f.accepted_ts).dt.total_seconds() / 60
        live = f[f.accepted_ts >= start]  # accepted while we were polling (not backlog from 1st poll)
        llat = (live.seen_ts - live.accepted_ts).dt.total_seconds() / 60
        missed = idx[~idx.accession.isin(f.accession)]
        # Of the missed ones, which were accepted during our window? (= true misses)
        missed_in_window = []
        for p in missed.path:
            t = accepted_time(sec, p)
            if t is not None and start <= t.tz_convert("UTC") <= end:
                missed_in_window.append(p)
        in_window = len(live) + len(missed_in_window)
        print(f"\n[{name}] Form 4 seen for {day}: {len(f)}; accepted during window: {len(live)}")
        print(f"  latency (live) minutes: median {llat.median():.1f}, p90 {llat.quantile(.9):.1f}, max {llat.max():.1f}")
        print(f"  index filings accepted during window: {in_window}; missed by this feed: {len(missed_in_window)} "
              f"({len(missed_in_window) / max(in_window, 1):.1%})")
        pf = pd.read_json(D / f"polls_{name}.jsonl", lines=True)
        print(f"  polls {len(pf)}, overflow polls {int(pf.get('overflow', pd.Series([])).sum())}, "
              f"max new per poll {int(pf.new.max())}")


USAGE = "usage: python analyze.py xml | python analyze.py report YYYYMMDD"


def main():
    args = sys.argv[1:]
    if args == ["xml"]:
        xml_pattern(SecSession())
    elif len(args) == 2 and args[0] == "report" and re.fullmatch(r"\d{8}", args[1]):
        report(SecSession(), args[1])
    else:
        sys.exit(USAGE)


if __name__ == "__main__":
    main()
