"""CLO-42: ingestion.form4.load against a real MySQL 8 (scratch database, never `ops`).

Skipped unless CLOUDSQL_TEST_DB is set. Example (local MySQL on 3307):

    CLOUDSQL_TEST_DB=ops_schema_ci CLOUDSQL_USER=root CLOUDSQL_PASSWORD= CLOUDSQL_PORT=3307 \
        pytest ingestion/tests/test_load_filing.py -q

The database's tables are dropped and recreated from cloudsql/sql/001_schema.sql.
"""
import importlib.util
import os
from datetime import datetime
from pathlib import Path

import pymysql
import pytest

from ingestion.form4.load import load_filing
from ingestion.form4.parser import parse_form4

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "ingestion" / "tests" / "fixtures" / "form4"
DB = os.environ.get("CLOUDSQL_TEST_DB")
pytestmark = pytest.mark.skipif(not DB or DB == "ops", reason="set CLOUDSQL_TEST_DB to a scratch database")

AMENDMENT = "0000320193-22-000078"   # a real 4/A (original submitted 2022-08-19)
ORIGINAL = "0000320193-22-000070"    # made from it below


def _schema_module():
    spec = importlib.util.spec_from_file_location("check_schema", ROOT / "cloudsql" / "check_schema.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def conn():
    cs = _schema_module()
    c = pymysql.connect(host=os.environ.get("CLOUDSQL_HOST", "127.0.0.1"),
                        port=int(os.environ.get("CLOUDSQL_PORT", "3306")),
                        user=os.environ["CLOUDSQL_USER"], password=os.environ.get("CLOUDSQL_PASSWORD", ""),
                        database=DB, autocommit=True, charset="utf8mb4")
    cur = c.cursor()
    for v in cs.VIEWS:
        cur.execute(f"DROP VIEW IF EXISTS {v}")
    cur.execute("SET FOREIGN_KEY_CHECKS=0")
    for t in cs.TABLES:
        cur.execute(f"DROP TABLE IF EXISTS {t}")
    cur.execute("SET FOREIGN_KEY_CHECKS=1")
    for s in cs.statements(cs.DDL.read_text(encoding="utf-8")):
        cur.execute(s)
    c.autocommit(False)
    yield c
    c.close()


def counts(conn):
    cur = conn.cursor()
    out = {}
    for t in ["company", "reporting_owner", "filing", "filing_owner", "transaction_line", "footnote",
              "transaction_line_footnote"]:
        cur.execute(f"SELECT COUNT(*) FROM {t}")
        out[t] = cur.fetchone()[0]
    conn.commit()
    return out


def load_fixture(conn, path: Path, **kw):
    kw.setdefault("source", "live")
    kw.setdefault("filing_date", "2026-01-02")
    return load_filing(conn, parse_form4(path.read_bytes(), accession=path.stem), **kw)


def original_xml() -> bytes:
    """The real 4/A, turned into the original 4 it amends."""
    xml = (FIXTURES / f"{AMENDMENT}.xml").read_text(encoding="utf-8")
    xml = xml.replace("<documentType>4/A</documentType>", "<documentType>4</documentType>")
    xml = "\n".join(l for l in xml.splitlines() if "dateOfOriginalSubmission" not in l)
    return xml.encode("utf-8")


def load_pair(conn, order):
    docs = {"orig": (parse_form4(original_xml(), accession=ORIGINAL), "2022-08-19"),
            "amend": (parse_form4((FIXTURES / f"{AMENDMENT}.xml").read_bytes(), accession=AMENDMENT), "2022-08-25")}
    return [load_filing(conn, docs[k][0], source="dataset", filing_date=docs[k][1]) for k in order]


def test_22_fixtures_load_and_rerun_adds_nothing(conn):
    files = sorted(FIXTURES.glob("*.xml"))
    first = [load_fixture(conn, p) for p in files]
    assert {r.status for r in first} == {"inserted"}
    before = counts(conn)
    assert before["filing"] == len(files)
    second = [load_fixture(conn, p) for p in files]
    assert {r.status for r in second} == {"skipped"}
    assert counts(conn) == before


def test_same_filing_from_feed_and_dataset_is_one_row(conn):
    p = FIXTURES / "0001437749-26-035218.xml"
    load_fixture(conn, p, source="live", accepted_at_utc=datetime(2026, 4, 1, 21, 30, 5), filing_date=None)
    n = counts(conn)
    r = load_fixture(conn, p, source="dataset", filing_date="2026-04-01")
    assert r.status == "skipped" and counts(conn) == n


def test_amendment_after_original(conn):
    orig, amend = load_pair(conn, ["orig", "amend"])
    assert orig.status == amend.status == "inserted" and amend.amends_accession == ORIGINAL
    cur = conn.cursor()
    cur.execute("SELECT amends_accession FROM filing WHERE accession=%s", (ORIGINAL,))
    assert cur.fetchone()[0] is None                               # the original row is not touched
    cur.execute("SELECT accession FROM filing_current ORDER BY accession")
    assert [r[0] for r in cur.fetchall()] == [AMENDMENT]            # only the 4/A is current
    n = counts(conn)
    assert [r.status for r in load_pair(conn, ["orig", "amend"])] == ["skipped", "skipped"]
    assert counts(conn) == n


def test_amendment_before_original_is_linked_when_original_arrives(conn):
    amend, orig = load_pair(conn, ["amend", "orig"])
    assert amend.amends_accession is None                           # original unknown yet: stays NULL
    assert orig.linked_amendments == 1
    cur = conn.cursor()
    cur.execute("SELECT amends_accession FROM filing WHERE accession=%s", (AMENDMENT,))
    assert cur.fetchone()[0] == ORIGINAL
    cur.execute("SELECT accession FROM filing_current")
    assert [r[0] for r in cur.fetchall()] == [AMENDMENT]


def test_amendment_of_a_different_period_is_not_linked(conn):
    d_orig = parse_form4(original_xml(), accession=ORIGINAL)
    d_orig.period_of_report = "2022-07-01"
    load_filing(conn, d_orig, source="dataset", filing_date="2022-08-19")
    amend = load_filing(conn, parse_form4((FIXTURES / f"{AMENDMENT}.xml").read_bytes(), accession=AMENDMENT),
                        source="dataset", filing_date="2022-08-25")
    assert amend.amends_accession is None


def test_failure_rolls_back_the_whole_filing(conn):
    d = parse_form4((FIXTURES / "0001437749-26-035218.xml").read_bytes(), accession="0001437749-26-035218")
    d.transactions[-1].acquired_disposed = "X"                     # violates ck_tl_ad on the last line
    with pytest.raises(pymysql.err.MySQLError):
        load_filing(conn, d, source="live", filing_date="2026-01-02")
    assert counts(conn)["filing"] == 0 and counts(conn)["company"] == 0


def test_needs_a_public_date_and_owner_ciks(conn):
    d = parse_form4((FIXTURES / "0001437749-26-035218.xml").read_bytes(), accession="0001437749-26-035218")
    with pytest.raises(ValueError, match="public date"):
        load_filing(conn, d, source="live")
    d.owners[0].cik = None
    with pytest.raises(ValueError, match="CIK"):
        load_filing(conn, d, source="live", filing_date="2026-01-02")


def test_live_updates_company_name_but_dataset_does_not(conn):
    p = FIXTURES / "0001437749-26-035218.xml"
    d = parse_form4(p.read_bytes(), accession=p.stem)
    load_filing(conn, d, source="live", filing_date="2026-04-01")
    cur = conn.cursor()
    d2 = parse_form4(p.read_bytes(), accession="0001437749-26-035219")
    d2.issuer_name = "RENAMED BY LIVE"
    load_filing(conn, d2, source="live", filing_date="2026-04-02")
    cur.execute("SELECT name FROM company WHERE cik=%s", (d.issuer_cik,))
    assert cur.fetchone()[0] == "RENAMED BY LIVE"
    d3 = parse_form4(p.read_bytes(), accession="0001437749-26-035220")
    d3.issuer_name = "OLD NAME FROM DATASET"
    load_filing(conn, d3, source="dataset", filing_date="2020-01-02")
    cur.execute("SELECT name FROM company WHERE cik=%s", (d.issuer_cik,))
    assert cur.fetchone()[0] == "RENAMED BY LIVE"
