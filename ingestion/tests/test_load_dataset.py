"""CLO-47: ingestion.form4.load_dataset maps SEC data set rows to Form4 objects (no database)."""
import io
import zipfile
from decimal import Decimal

import pytest

from ingestion.form4 import load_dataset as L


def _tsv(cols, rows):
    return "\t".join(cols) + "\n" + "".join("\t".join(r) + "\n" for r in rows)


def _zip() -> zipfile.ZipFile:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("SUBMISSION.tsv", _tsv(
            ["ACCESSION_NUMBER", "FILING_DATE", "PERIOD_OF_REPORT", "DATE_OF_ORIG_SUB", "NOT_SUBJECT_SEC16",
             "DOCUMENT_TYPE", "ISSUERCIK", "ISSUERNAME", "ISSUERTRADINGSYMBOL", "REMARKS", "AFF10B5ONE"],
            [["0000320193-25-000071", "31-JUL-2025", "29-JUL-2025", "", "0", "4", "320193", "Apple Inc.", "aapl",
              "", "1"]]))
        z.writestr("REPORTINGOWNER.tsv", _tsv(
            ["ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNERNAME", "RPTOWNER_RELATIONSHIP", "RPTOWNER_TITLE",
             "RPTOWNER_TXT"],
            [["0000320193-25-000071", "1214128", "Cook Timothy D", "Director,Officer", "CEO", ""]]))
        z.writestr("OWNER_SIGNATURE.tsv", _tsv(["ACCESSION_NUMBER", "OWNERSIGNATURENAME", "OWNERSIGNATUREDATE"],
                                               [["0000320193-25-000071", "By: X", "31-JUL-2025"]]))
        z.writestr("NONDERIV_TRANS.tsv", _tsv(
            ["ACCESSION_NUMBER", "NONDERIV_TRANS_SK", "SECURITY_TITLE", "TRANS_DATE", "TRANS_CODE", "TRANS_SHARES",
             "TRANS_PRICEPERSHARE", "TRANS_PRICEPERSHARE_FN", "TRANS_SHARES_FN", "TRANS_ACQUIRED_DISP_CD",
             "SHRS_OWND_FOLWNG_TRANS", "DIRECT_INDIRECT_OWNERSHIP"],
            [["0000320193-25-000071", "11", "Common Stock", "29-JUL-2025", "S", "200", "210.5", "F1", "F1,F9", "D",
              "1000", "D"],
             ["0000320193-25-000071", "2", "Common Stock", "29-JUL-2025", "S", "100", "", "", "", "D", "1200",
              "D"]]))
        z.writestr("DERIV_HOLDING.tsv", _tsv(
            ["ACCESSION_NUMBER", "DERIV_HOLDING_SK", "SECURITY_TITLE", "CONV_EXERCISE_PRICE", "EXERCISE_DATE",
             "EXPIRATION_DATE", "UNDLYNG_SEC_TITLE", "UNDLYNG_SEC_SHARES", "SHRS_OWND_FOLWNG_TRANS",
             "DIRECT_INDIRECT_OWNERSHIP"],
            [["0000320193-25-000071", "5", "RSU", "0", "01-JAN-2026", "01-JAN-2027", "Common Stock", "50", "50",
              "D"]]))
        z.writestr("FOOTNOTES.tsv", _tsv(["ACCESSION_NUMBER", "FOOTNOTE_ID", "FOOTNOTE_TXT"],
                                         [["0000320193-25-000071", "F1", "Weighted average price."]]))
    return zipfile.ZipFile(io.BytesIO(b.getvalue()))


def test_dataset_rows_become_one_form4():
    (d, filing_date), = list(L.filings(L.read_zip(_zip())))
    assert filing_date == "2025-07-31"
    assert (d.accession, d.document_type, d.issuer_cik, d.issuer_ticker) == (
        "0000320193-25-000071", "4", "0000320193", "AAPL")
    assert d.period_of_report == "2025-07-29" and d.aff10b5_one is True and d.not_subject_to_section16 is False
    assert d.signature_name == "By: X" and d.signature_date == "2025-07-31"
    o, = d.owners
    assert (o.cik, o.is_director, o.is_officer, o.is_ten_percent_owner, o.officer_title) == (
        "0001214128", True, True, False, "CEO")
    # lines follow the surrogate key (2 before 11), like STAGING
    assert [t.shares for t in d.transactions] == [Decimal("100"), Decimal("200")]
    t = d.transactions[1]
    assert t.price == Decimal("210.5") and t.footnote_ids == ["F1"] and t.price_footnote_ids == ["F1"]  # F9 dropped
    h, = d.holdings
    assert (h.table, h.is_holding, h.exercise_date, h.underlying_shares) == (
        "derivative", True, "2026-01-01", Decimal("50"))
    assert d.footnotes == {"F1": "Weighted average price."}


# ---- CLO-114: --quarters mode (quarter range, task share, counters, exit code). No database, no GCS.


def test_quarter_range_includes_both_ends():
    qs = L.quarter_range("2017q1:2025q3")
    assert len(qs) == 35 and qs[0] == "2017q1" and qs[-1] == "2025q3"
    assert qs[3:5] == ["2017q4", "2018q1"]
    assert L.quarter_range("2025Q3") == ["2025q3"] and L.quarter_range("2017q1:") == ["2017q1"]


@pytest.mark.parametrize("spec", ["2017q5", "2017-q1", "2025q3:2017q1", ""])
def test_quarter_range_rejects_bad_specs(spec):
    with pytest.raises(ValueError):
        L.quarter_range(spec)


def test_35_quarters_over_7_tasks_each_exactly_once():
    qs = L.quarter_range("2017q1:2025q3")
    shares = [L.task_share(qs, i, 7) for i in range(7)]
    assert [len(s) for s in shares] == [5] * 7
    flat = [q for s in shares for q in s]
    assert sorted(flat) == sorted(qs) and len(set(flat)) == len(qs)


@pytest.mark.parametrize("count", [1, 2, 3, 6, 7, 8, 35, 40])
def test_every_task_count_covers_every_quarter_once(count):
    qs = L.quarter_range("2017q1:2025q3")
    flat = [q for i in range(count) for q in L.task_share(qs, i, count)]
    assert sorted(flat) == sorted(qs) and len(flat) == len(qs)


@pytest.mark.parametrize("index,count", [(7, 7), (-1, 7), (0, 0)])
def test_task_share_rejects_an_index_outside_the_count(index, count):
    with pytest.raises(ValueError):
        L.task_share(["2025q3"], index, count)


def test_task_env_defaults_to_one_task():
    assert L.task_env({}) == (0, 1)
    assert L.task_env({"CLOUD_RUN_TASK_INDEX": "3", "CLOUD_RUN_TASK_COUNT": "7"}) == (3, 7)


def test_dataset_uri_has_the_quarter_folder():
    assert L.dataset_uri("b", "2017q1") == "gs://b/raw/form345/2017q1/2017q1_form345.zip"


def test_read_zip_unquotes_sec_csv_quoting():
    # 2017q4: a 254-char signature with ("HH") in it. SEC writes it wrapped in quotes with the inner quotes
    # doubled; read with quoting=3 it came back as 258 chars and overflowed signature_name VARCHAR(255).
    # Padded here to 255, the column's limit.
    sig = '/s/ Laurie D. Medley on behalf of Hamlet Holdings LLC ("HH") '
    sig += "x" * (255 - len(sig))
    on_file = '"' + sig.replace('"', '""') + '"'
    b = io.BytesIO()
    src = _zip()
    with zipfile.ZipFile(b, "w") as z:
        for n in src.namelist():
            if n != "OWNER_SIGNATURE.tsv":
                z.writestr(n, src.read(n))
        z.writestr("OWNER_SIGNATURE.tsv", _tsv(["ACCESSION_NUMBER", "OWNERSIGNATURENAME", "OWNERSIGNATUREDATE"],
                                               [["0000320193-25-000071", on_file, "31-JUL-2025"]]))
    got = L.read_zip(zipfile.ZipFile(io.BytesIO(b.getvalue())))["OWNER_SIGNATURE"]
    assert len(got) == 1
    assert got.OWNERSIGNATURENAME[0] == sig and len(got.OWNERSIGNATURENAME[0]) == 255
    assert got.OWNERSIGNATUREDATE[0] == "31-JUL-2025"


def _two_filings_zip():
    """_zip() with a second accession, so one load can have two outcomes."""
    t = L.read_zip(_zip())
    for name in ("SUBMISSION", "REPORTINGOWNER"):
        extra = t[name].copy()
        extra["ACCESSION_NUMBER"] = "0000320193-25-000072"
        t[name] = L.pd.concat([t[name], extra], ignore_index=True)
    return t


def test_load_tables_counts_retries_races_and_refusals(monkeypatch):
    pymysql = pytest.importorskip("pymysql")
    import ingestion.form4.load as load
    from ingestion.form4.load import LoadResult

    outcomes = iter([LoadResult("a", "inserted", retries=2), LoadResult("b", "skipped", lost_race=True)])
    monkeypatch.setattr(load, "load_filing", lambda *a, **k: next(outcomes))
    stats, refused, failed = L.load_tables(None, _two_filings_zip(), "x.zip")
    assert (stats["submissions"], stats["inserted"], stats["skipped"], stats["skipped_race_1062"],
            stats["deadlock_retries"], stats["refused"], stats["deadlock_failed"]) == (2, 1, 1, 1, 2, 0, 0)

    def refuse_then_deadlock(conn, d, **k):
        if d.accession.endswith("71"):
            raise ValueError("no owner CIK")
        raise pymysql.err.OperationalError(1213, "Deadlock found")
    monkeypatch.setattr(load, "load_filing", refuse_then_deadlock)
    with pytest.raises(pymysql.err.OperationalError):          # --zip: stops, as before CLO-114
        L.load_tables(None, _two_filings_zip(), "x.zip")
    stats, refused, failed = L.load_tables(None, _two_filings_zip(), "x.zip", keep_going=True)
    assert (stats["refused"], stats["deadlock_failed"], stats["deadlock_retries"]) == (1, 1, load.ATTEMPTS - 1)
    assert refused[0].startswith("0000320193-25-000071") and failed[0].startswith("0000320193-25-000072")

    monkeypatch.setattr(load, "load_filing", lambda *a, **k: (_ for _ in ()).throw(
        pymysql.err.OperationalError(2013, "Lost connection")))
    with pytest.raises(pymysql.err.OperationalError):          # not a deadlock: never kept going
        L.load_tables(None, _two_filings_zip(), "x.zip", keep_going=True)


def test_load_filing_reports_its_retries_and_a_lost_race(monkeypatch):
    pymysql = pytest.importorskip("pymysql")
    import ingestion.form4.load as load
    from ingestion.form4.load import LoadResult

    d = L.filings(L.read_zip(_zip())).__next__()[0]
    monkeypatch.setattr(load.time, "sleep", lambda s: None)
    calls = iter([pymysql.err.OperationalError(1213, "Deadlock found"), LoadResult(d.accession, "inserted")])

    def once(*a, **k):
        x = next(calls)
        if isinstance(x, Exception):
            raise x
        return x
    monkeypatch.setattr(load, "_load_once", once)
    res = load.load_filing(None, d, source="dataset", filing_date="2025-07-31")
    assert (res.status, res.retries, res.lost_race) == ("inserted", 1, False)

    monkeypatch.setattr(load, "_load_once", lambda *a, **k: (_ for _ in ()).throw(pymysql.err.IntegrityError(
        1062, "Duplicate entry '0000320193-25-000071' for key 'filing.PRIMARY'")))
    res = load.load_filing(None, d, source="dataset", filing_date="2025-07-31")
    assert (res.status, res.retries, res.lost_race) == ("skipped", 0, True)


def test_run_quarters_loads_only_its_share_and_fails_when_one_quarter_fails(monkeypatch, capsys):
    seen = []

    def fake(q, bucket, *, limit=None, task=(0, 1)):
        seen.append(q)
        return "failed" if q == "2018q4" else "ok"
    monkeypatch.setattr(L, "load_quarter", fake)
    env = {"CLOUD_RUN_TASK_INDEX": "0", "CLOUD_RUN_TASK_COUNT": "7"}
    assert L.run_quarters("2017q1:2025q3", "b", environ=env) == 1
    assert seen == ["2017q1", "2018q4", "2020q3", "2022q2", "2024q1"]      # a failure does not stop the task
    done = [line for line in capsys.readouterr().out.splitlines() if '"task done"' in line][0]
    assert '"not_ok": {"2018q4": "failed"}' in done and '"severity": "ERROR"' in done

    seen.clear()
    monkeypatch.setattr(L, "load_quarter", lambda q, b, **k: seen.append(q) or "ok")
    assert L.run_quarters("2025q3", "b", environ={}) == 0 and seen == ["2025q3"]


def test_quarters_mode_needs_the_bucket(monkeypatch, capsys):
    pytest.importorskip("pymysql")
    monkeypatch.delenv("GCS_BUCKET", raising=False)
    assert L.main(["--quarters", "2025q3"]) == 2
    assert "GCS_BUCKET is not set" in capsys.readouterr().out
    with pytest.raises(SystemExit):                         # a bad range stops at argument parsing
        L.main(["--quarters", "2025q3:2017q1"])


def _full_zip():
    """A zip with every table the CLO-68 recon reads (file_values needs all seven)."""
    b = io.BytesIO()
    src = _zip()
    with zipfile.ZipFile(b, "w") as z:
        for n in src.namelist():
            z.writestr(n, src.read(n))
        z.writestr("DERIV_TRANS.tsv", _tsv(["ACCESSION_NUMBER", "DERIV_TRANS_SK", "TRANS_SHARES"],
                                           [["0000320193-25-000071", "1", "7.5"]]))
        z.writestr("NONDERIV_HOLDING.tsv", _tsv(["ACCESSION_NUMBER", "NONDERIV_HOLDING_SK"], []))
    return zipfile.ZipFile(io.BytesIO(b.getvalue()))


def test_recon_file_values_from_an_open_zip():
    from ingestion.recon.form4_three_way import file_values

    v = file_values(_full_zip())
    assert (v["SUBMISSION"], v["NONDERIV_TRANS"], v["NONDERIV_HOLDING"], v["FOOTNOTES"]) == (1, 2, 0, 1)
    assert v["NONDERIV_TRANS (shares)"] == Decimal("300") and v["DERIV_TRANS (shares)"] == Decimal("7.5")
    assert len(v) == 9                                         # the nine CLO-68 checks


def test_load_quarter_status_and_its_log_line(monkeypatch, capsys):
    pymysql = pytest.importorskip("pymysql")
    import json

    import ingestion.cloudsql_conn as cc
    import ingestion.form4.load as load
    from ingestion.form4.load import LoadResult

    class Conn:
        def close(self):
            pass
    monkeypatch.setattr(cc, "connect", lambda: Conn())
    monkeypatch.setattr(L, "open_zip", lambda uri: (_full_zip(), uri.rsplit("/", 1)[1]))
    monkeypatch.setattr(load, "load_filing", lambda *a, **k: LoadResult("a", "inserted"))

    def last_line():
        return json.loads(capsys.readouterr().out.strip().splitlines()[-1])

    monkeypatch.setattr(L, "quarter_recon", lambda conn, z, name: {"checks": 9, "diff": 0, "diff_items": []})
    assert L.load_quarter("2025q3", "b", task=(2, 7)) == "ok"
    line = last_line()
    assert (line["message"], line["severity"], line["quarter"], line["task_index"], line["zip"],
            line["inserted"], line["recon"]["checks"]) == ("quarter done", "INFO", "2025q3", 2,
                                                           "2025q3_form345.zip", 1, 9)

    monkeypatch.setattr(L, "quarter_recon", lambda *a: {"checks": 9, "diff": 1, "diff_items": [{"check": "x"}]})
    assert L.load_quarter("2025q3", "b") == "recon_diff" and last_line()["severity"] == "ERROR"

    monkeypatch.setattr(L, "quarter_recon", lambda *a: (_ for _ in ()).throw(KeyError("DERIV_TRANS.TSV")))
    assert L.load_quarter("2025q3", "b") == "recon_error" and "KeyError" in last_line()["recon"]["error"]

    monkeypatch.setattr(load, "load_filing", lambda *a, **k: (_ for _ in ()).throw(
        pymysql.err.OperationalError(1213, "Deadlock found")))
    assert L.load_quarter("2025q3", "b") == "failed" and last_line()["deadlock_failed"] == 1

    monkeypatch.setattr(L, "open_zip", lambda uri: (_ for _ in ()).throw(FileNotFoundError(uri)))
    assert L.load_quarter("2017q1", "b") == "failed"
    line = last_line()
    assert (line["message"], line["severity"], line["quarter"]) == ("quarter failed", "ERROR", "2017q1")
    assert "2017q1/2017q1_form345.zip" in line["error"]
