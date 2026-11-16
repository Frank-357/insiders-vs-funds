"""CLO-43 · P3-4: live Form 4 poller, one run = one pass (Cloud Run Job, Cloud Scheduler every 5 minutes).

    python -m ingestion.form4.poll                      # feed pass: new Form 4 / 4/A from the Atom feed
    python -m ingestion.form4.poll --backfill 20261116  # daily-index pass: whatever the feed missed that day
    python -m ingestion.form4.poll --backfill yesterday

Feed (CLO-40): `browse-edgar?action=getcurrent&type=4&owner=only&count=100&output=atom`. `type=4` is a prefix
match, so forms are filtered to 4 / 4/A here; each filing is listed twice (Issuer + Reporting rows), so rows
are deduped by accession. 100 entries cover about 6 hours, so a 5-minute schedule never overflows in normal
operation; if a page has nothing we already have, the run logs `overflow` and the next backfill catches up.

Per filing: index.json -> the raw .xml (not the rendered one under xslF345X06/, which index.json lists as a
directory) -> parser.parse_form4 -> load.load_filing(source="live"). The feed's <updated> is the SEC
acceptance time (US Eastern, with offset) and becomes accepted_at_utc; the backfill pass knows only the
filing date. Accessions already in `filing` are skipped before any download, so a pass costs one feed
request when nothing is new, and rerunning is safe (load_filing is idempotent anyway).

State is the database itself: no local files, so the job is stateless. One bad filing does not stop the
run; it is logged and the run exits 1 at the end, which marks the Cloud Run execution failed and fires the
alert (deploy/cloudrun/README.md). Logs are one JSON object per line (Cloud Logging reads `severity`).

Connection: CLOUDSQL_SOCKET (Cloud Run: /cloudsql/<connection name>) or CLOUDSQL_HOST / CLOUDSQL_PORT (Auth
Proxy locally); CLOUDSQL_USER (default app), CLOUDSQL_DB (default ops). CLOUDSQL_PASSWORD comes from Secret
Manager: Cloud Run injects it (--set-secrets); locally it is read the same way as cloudsql/check_connection.py.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

FEED_URL = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&owner=only&count=100&output=atom"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data"
FORMS = {"4", "4/A"}
NY = ZoneInfo("America/New_York")
_NS = {"a": "http://www.w3.org/2005/Atom"}
_ACC = re.compile(r"accession-number=(\d{10}-\d{2}-\d{6})")
_TITLE = re.compile(r"^(?P<form>\S+) - (?P<name>.*) \((?P<cik>\d+)\) \((?P<role>[^)]+)\)$")
_IDX = re.compile(r"^(\S+(?: \S+)*)\s{2,}(.+?)\s{2,}(\d+)\s+(\d{8})\s+(\S+)$")


def log(severity: str, msg: str, **kw):
    print(json.dumps({"severity": severity, "message": msg, **kw}, default=str), flush=True)


# ---------------------------------------------------------------- what is new

def parse_feed(xml_text: str) -> list[dict]:
    """Atom feed -> one dict per Form 4 / 4/A accession (Issuer row preferred): accession, form, cik, accepted."""
    out: dict[str, dict] = {}
    for e in ET.fromstring(xml_text).findall("a:entry", _NS):
        m = _ACC.search(e.findtext("a:id", default="", namespaces=_NS))
        t = _TITLE.match((e.findtext("a:title", default="", namespaces=_NS) or "").strip())
        if not m or not t or t.group("form") not in FORMS:
            continue
        row = {"accession": m.group(1), "form": t.group("form"), "cik": t.group("cik").zfill(10),
               "role": t.group("role"), "accepted": e.findtext("a:updated", default=None, namespaces=_NS)}
        if row["accession"] not in out or row["role"] == "Issuer":
            out[row["accession"]] = row
    return list(out.values())


def daily_index_url(day: date) -> str:
    return (f"https://www.sec.gov/Archives/edgar/daily-index/{day.year}/QTR{(day.month - 1) // 3 + 1}/"
            f"form.{day:%Y%m%d}.idx")


def parse_daily_index(text: str) -> list[dict]:
    """form.YYYYMMDD.idx -> Form 4 / 4/A accessions. Lines are padded with trailing spaces (CLO-40)."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        m = _IDX.match(line.strip())
        if m and m.group(1) in FORMS:
            acc = m.group(5).rsplit("/", 1)[-1].removesuffix(".txt")
            out.setdefault(acc, {"accession": acc, "form": m.group(1), "cik": m.group(3).zfill(10),
                                 "filing_date": datetime.strptime(m.group(4), "%Y%m%d").date()})
    return list(out.values())


def already_loaded(conn, accessions: list[str]) -> set[str]:
    if not accessions:
        return set()
    with conn.cursor() as cur:
        cur.execute(f"SELECT accession FROM filing WHERE accession IN ({','.join(['%s'] * len(accessions))})",
                    accessions)
        found = {r[0] for r in cur.fetchall()}
    conn.commit()        # end the read snapshot so the next pass sees other writers
    return found


# ---------------------------------------------------------------- one filing

def raw_xml_url(sec, cik: str, accession: str) -> str:
    base = f"{ARCHIVE}/{int(cik)}/{accession.replace('-', '')}"
    items = sec.get(base + "/index.json").json()["directory"]["item"]
    xmls = [i["name"] for i in items if i.get("type") != "dir" and i["name"].lower().endswith(".xml")]
    if not xmls:
        raise ValueError(f"{accession}: no .xml in {base}/index.json")
    return f"{base}/{xmls[0]}"


def ingest(conn, sec, item: dict) -> str:
    """Download, parse and load one filing. Returns the load status."""
    from ingestion.form4.load import load_filing
    from ingestion.form4.parser import parse_form4

    url = raw_xml_url(sec, item["cik"], item["accession"])
    d = parse_form4(sec.get(url).content, accession=item["accession"])
    accepted = datetime.fromisoformat(item["accepted"]) if item.get("accepted") else None
    res = load_filing(conn, d, source="live", accepted_at_utc=accepted, filing_date=item.get("filing_date"),
                      source_file=url)
    return res.status


def run(conn, sec, items: list[dict], *, pass_name: str) -> dict:
    t0 = time.time()
    have = already_loaded(conn, [i["accession"] for i in items])
    todo = [i for i in items if i["accession"] not in have]
    stats = {"pass": pass_name, "listed": len(items), "already_loaded": len(have), "inserted": 0, "skipped": 0,
             "failed": 0, "overflow": False}
    # A feed page with nothing we already have may mean filings slid off between two runs (the page covers
    # ~6 hours and the job runs every 5 minutes, so normally it overlaps the last run). Also true on the very
    # first run, which is harmless: the warning just says to backfill.
    stats["overflow"] = pass_name == "feed" and bool(items) and not have
    for item in todo:
        try:
            stats[ingest(conn, sec, item)] += 1
        except Exception as e:            # one bad filing must not stop the pass
            stats["failed"] += 1
            log("ERROR", "filing failed", accession=item["accession"], error=f"{type(e).__name__}: {e}"[:500])
    if stats["overflow"]:
        log("WARNING", "feed page had no known accession; run --backfill for today", **stats)
    stats["seconds"] = round(time.time() - t0, 1)
    if pass_name == "feed" and items:
        newest = max(datetime.fromisoformat(i["accepted"]) for i in items if i.get("accepted"))
        stats["feed_newest_accepted"] = newest.isoformat()
        stats["lag_seconds_newest"] = round((datetime.now(timezone.utc) - newest).total_seconds())
    return stats


# ---------------------------------------------------------------- connection / main

def connect():
    import pymysql

    pw = os.environ.get("CLOUDSQL_PASSWORD")
    if not pw:
        import importlib.util
        from pathlib import Path
        p = Path(__file__).resolve().parents[2] / "cloudsql" / "check_connection.py"
        spec = importlib.util.spec_from_file_location("check_connection", p)
        cc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cc)
        pw = cc.password()
    kw = dict(user=os.environ.get("CLOUDSQL_USER", "app"), password=pw.strip(),
              database=os.environ.get("CLOUDSQL_DB", "ops"), charset="utf8mb4", connect_timeout=15, autocommit=False)
    if os.environ.get("CLOUDSQL_SOCKET"):
        return pymysql.connect(unix_socket=os.environ["CLOUDSQL_SOCKET"], **kw)
    return pymysql.connect(host=os.environ.get("CLOUDSQL_HOST", "127.0.0.1"),
                           port=int(os.environ.get("CLOUDSQL_PORT", "3306")), **kw)


def _day(s: str) -> date:
    today = datetime.now(NY).date()
    if s == "yesterday":
        return today - timedelta(days=1)
    return datetime.strptime(s, "%Y%m%d").date()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", metavar="YYYYMMDD|yesterday", help="load what the daily index lists for that day")
    a = ap.parse_args(argv)

    from ingestion.sec_http import SecSession
    sec = SecSession(max_per_sec=5)
    conn = connect()
    try:
        if a.backfill:
            day = _day(a.backfill)
            try:
                text = sec.get(daily_index_url(day)).text
            except Exception as e:         # 403/404 on weekends / holidays, or not published yet
                log("WARNING", "no daily index", day=str(day), error=str(e))
                return 0
            stats = run(conn, sec, parse_daily_index(text), pass_name="backfill")
            stats["day"] = str(day)
            if stats["inserted"] or stats["failed"]:
                from ingestion.form4.load import relink_all
                stats["relink"] = relink_all(conn)
        else:
            stats = run(conn, sec, parse_feed(sec.get(FEED_URL).text), pass_name="feed")
    finally:
        conn.close()
    log("ERROR" if stats["failed"] else "INFO", "poll pass done", **stats)
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
