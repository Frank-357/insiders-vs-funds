"""CLO-42: ingestion.form4.load against a real MySQL 8 (scratch database, never `ops`).

Skipped unless CLOUDSQL_TEST_DB is set to a database whose name ends in _ci or _test (the tables are
dropped and recreated, so nothing else is accepted; the default host 127.0.0.1:3306 is the Auth Proxy to
the real instance). Example with a throw-away local MySQL 8 on port 3307:

    CLOUDSQL_TEST_DB=ops_schema_ci CLOUDSQL_USER=root CLOUDSQL_PASSWORD= CLOUDSQL_PORT=3307 \
        pytest ingestion/tests/test_load_filing.py -q

The database's tables are dropped and recreated from cloudsql/sql/001_schema.sql.
"""
import copy
import importlib.util
import os
from datetime import datetime
from pathlib import Path

import pytest

pymysql = pytest.importorskip("pymysql")     # skip, not a collection error, when pymysql is missing

from ingestion.form4.load import load_filing, relink_all  # noqa: E402
from ingestion.form4.parser import parse_form4  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "ingestion" / "tests" / "fixtures" / "form4"
DB = os.environ.get("CLOUDSQL_TEST_DB")
pytestmark = pytest.mark.skipif(
    not DB or not DB.endswith(("_ci", "_test")),
    reason="set CLOUDSQL_TEST_DB to a scratch database whose name ends in _ci or _test")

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
    assert orig.relinked == 1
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


ORIGINAL2 = "0000320193-22-000071"   # another original of the same family, one day later
AMENDMENT2 = "0000320193-22-000079"  # a second 4/A of the same original


def doc(accession, original=True):
    xml = original_xml() if original else (FIXTURES / f"{AMENDMENT}.xml").read_bytes()
    return parse_form4(xml, accession=accession)


def amends(conn, acc):
    cur = conn.cursor()
    cur.execute("SELECT amends_accession FROM filing WHERE accession=%s", (acc,))
    r = cur.fetchone()
    conn.commit()
    return r[0]


def current(conn):
    cur = conn.cursor()
    cur.execute("SELECT accession FROM filing_current ORDER BY accession")
    r = [x[0] for x in cur.fetchall()]
    conn.commit()
    return r


def stamp(conn, acc):
    cur = conn.cursor()
    cur.execute("SELECT updated_at_utc FROM filing WHERE accession=%s", (acc,))
    r = cur.fetchone()[0]
    conn.commit()
    return r


def test_amendment_links_the_original_of_the_named_day_not_the_latest(conn):
    load_filing(conn, doc(ORIGINAL), source="dataset", filing_date="2022-08-19")
    load_filing(conn, doc(ORIGINAL2), source="dataset", filing_date="2022-08-20")      # adjacent, unrelated
    load_filing(conn, doc(AMENDMENT, original=False), source="dataset", filing_date="2022-08-25")
    assert amends(conn, AMENDMENT) == ORIGINAL                                          # 4/A says 2022-08-19
    assert current(conn) == sorted([ORIGINAL2, AMENDMENT])


def test_adjacent_day_tolerance_only_for_live_rows(conn):
    # a live original accepted 2022-08-20 01:30 UTC = 2022-08-19 evening Eastern: +-1 day is allowed
    load_filing(conn, doc(ORIGINAL), source="live", accepted_at_utc=datetime(2022, 8, 20, 1, 30))
    load_filing(conn, doc(AMENDMENT, original=False), source="dataset", filing_date="2022-08-25")
    assert amends(conn, AMENDMENT) == ORIGINAL


@pytest.mark.parametrize("order", [["o", "a1", "a2"], ["a2", "a1", "o"], ["a1", "o", "a2"], ["a2", "o", "a1"]])
def test_two_amendments_form_a_chain_in_any_arrival_order(conn, order):
    docs = {"o": (doc(ORIGINAL), "2022-08-19"), "a1": (doc(AMENDMENT, original=False), "2022-08-25"),
            "a2": (doc(AMENDMENT2, original=False), "2022-08-30")}
    for k in order:
        load_filing(conn, docs[k][0], source="dataset", filing_date=docs[k][1])
    assert amends(conn, ORIGINAL) is None
    assert amends(conn, AMENDMENT) == ORIGINAL
    assert amends(conn, AMENDMENT2) == AMENDMENT
    assert current(conn) == [AMENDMENT2]                 # only the newest version counts


def test_timezone_aware_accepted_time_is_stored_as_utc(conn):
    from datetime import timedelta, timezone
    p = FIXTURES / "0001437749-26-035218.xml"
    eastern = timezone(timedelta(hours=-5))
    load_fixture(conn, p, accepted_at_utc=datetime(2026, 4, 1, 16, 30, tzinfo=eastern), filing_date=None)
    cur = conn.cursor()
    cur.execute("SELECT accepted_at_utc FROM filing WHERE accession=%s", (p.stem,))
    assert cur.fetchone()[0] == datetime(2026, 4, 1, 21, 30)


def test_live_row_gets_filing_date_when_the_dataset_arrives(conn):
    p = FIXTURES / "0001437749-26-035218.xml"
    load_fixture(conn, p, source="live", accepted_at_utc=datetime(2026, 4, 1, 21, 30), filing_date=None)
    first = stamp(conn, p.stem)
    again = load_fixture(conn, p, source="live", accepted_at_utc=datetime(2026, 4, 1, 21, 30), filing_date=None)
    assert again.status == "skipped" and not again.filled_dates and stamp(conn, p.stem) == first   # plain re-run
    r = load_fixture(conn, p, source="dataset", filing_date="2026-04-01")
    assert r.status == "skipped" and r.filled_dates
    cur = conn.cursor()
    cur.execute("SELECT filing_date FROM filing WHERE accession=%s", (p.stem,))
    assert str(cur.fetchone()[0]) == "2026-04-01" and stamp(conn, p.stem) > first


def test_rerun_leaves_updated_at_alone_but_a_late_original_moves_the_amendment(conn):
    load_filing(conn, doc(AMENDMENT, original=False), source="dataset", filing_date="2022-08-25")
    before = stamp(conn, AMENDMENT)
    load_filing(conn, doc(AMENDMENT, original=False), source="dataset", filing_date="2022-08-25")
    assert stamp(conn, AMENDMENT) == before
    load_filing(conn, doc(ORIGINAL), source="dataset", filing_date="2022-08-19")
    assert amends(conn, AMENDMENT) == ORIGINAL and stamp(conn, AMENDMENT) > before     # sync will see it


def test_relink_all_sweeps_orphans(conn):
    load_filing(conn, doc(AMENDMENT, original=False), source="dataset", filing_date="2022-08-25")
    cur = conn.cursor()
    # simulate a concurrent backfill that inserted the original without relinking
    load_filing(conn, doc(ORIGINAL), source="dataset", filing_date="2022-08-19")
    cur.execute("UPDATE filing SET amends_accession=NULL WHERE accession=%s", (AMENDMENT,))
    conn.commit()
    res = relink_all(conn)
    assert res == {"relinked": 1, "orphan_chains": 0, "orphans_left": 0, "forks": 0}
    assert amends(conn, AMENDMENT) == ORIGINAL
    cur.execute("UPDATE filing SET amends_accession=NULL WHERE accession=%s", (AMENDMENT,))
    cur.execute("DELETE FROM filing WHERE accession=%s", (ORIGINAL,))     # the original is gone again
    conn.commit()
    assert relink_all(conn) == {"relinked": 0, "orphan_chains": 1, "orphans_left": 1, "forks": 0}


def test_live_placeholder_name_does_not_overwrite_a_real_name(conn):
    p = FIXTURES / "0001437749-26-035218.xml"
    d = parse_form4(p.read_bytes(), accession=p.stem)
    load_filing(conn, d, source="live", filing_date="2026-04-01")
    d2 = parse_form4(p.read_bytes(), accession="0001437749-26-035221")
    d2.issuer_name = None                                   # stored as "?"
    d2.owners[0].name = None
    load_filing(conn, d2, source="live", filing_date="2026-04-02")
    cur = conn.cursor()
    cur.execute("SELECT name FROM company WHERE cik=%s", (d.issuer_cik,))
    assert cur.fetchone()[0] == d.issuer_name
    cur.execute("SELECT name FROM reporting_owner WHERE owner_cik=%s", (d.owners[0].cik,))
    assert cur.fetchone()[0] == d.owners[0].name


# ------------------------------------------------------------ PR #13 round 2 (Frank, 11/9)

OWNER_A = ("0001513362", "Maestri Luca")          # the real owner on the fixture
OWNER_B = ("0009999901", "Other Director")


def doc_owned(accession, original=True, owners=(OWNER_A,), orig_date=None):
    """Fixture filing with a chosen owner set (and, for a 4/A, a chosen original date)."""
    d = doc(accession, original)
    template = d.owners[0]
    d.owners = []
    for cik, name in owners:
        o = copy.copy(template)
        o.cik, o.name = cik, name
        d.owners.append(o)
    if orig_date and not original:
        d.date_of_original_submission = orig_date
    return d


def test_amendments_do_not_link_across_owners_or_joint_filings(conn):
    # A and B each have an original and a 4/A of it; J is a joint filing by A+B (same issuer, period).
    a0, a1 = "0000320193-22-000100", "0000320193-22-000101"
    b0, b1 = "0000320193-22-000102", "0000320193-22-000103"
    j0 = "0000320193-22-000104"
    load_filing(conn, doc_owned(a0), source="dataset", filing_date="2022-08-19")
    load_filing(conn, doc_owned(b0, owners=(OWNER_B,)), source="dataset", filing_date="2022-08-19")
    load_filing(conn, doc_owned(a1, original=False), source="dataset", filing_date="2022-08-25")
    load_filing(conn, doc_owned(b1, original=False, owners=(OWNER_B,)), source="dataset", filing_date="2022-08-26")
    load_filing(conn, doc_owned(j0, owners=(OWNER_A, OWNER_B)), source="dataset", filing_date="2022-08-19")
    assert amends(conn, a1) == a0 and amends(conn, b1) == b0       # not A1->J, B1->A1
    assert amends(conn, j0) is None
    assert current(conn) == sorted([a1, b1, j0])


def test_orphan_amendments_of_different_originals_or_owners_stay_separate(conn):
    # No originals in the database. Two directors' 4/As, and one director's 4/As of two different originals.
    x819, x903 = "0000320193-22-000110", "0000320193-22-000111"     # A, originals of 8/19 and 9/03
    y819 = "0000320193-22-000112"                                   # B, original of 8/19
    load_filing(conn, doc_owned(x819, original=False, orig_date="2022-08-19"), source="dataset", filing_date="2022-08-25")
    load_filing(conn, doc_owned(x903, original=False, orig_date="2022-09-03"), source="dataset", filing_date="2022-09-05")
    load_filing(conn, doc_owned(y819, original=False, owners=(OWNER_B,), orig_date="2022-08-19"),
                source="dataset", filing_date="2022-08-26")
    assert amends(conn, x819) is None and amends(conn, x903) is None and amends(conn, y819) is None
    assert current(conn) == sorted([x819, x903, y819])
    res = relink_all(conn)                                          # the sweep must not chain them either
    assert res == {"relinked": 0, "orphan_chains": 3, "orphans_left": 3, "forks": 0}
    assert current(conn) == sorted([x819, x903, y819])


def test_exact_date_wins_over_a_later_live_candidate(conn):
    # dataset original filed 8/19 + live original accepted 8/20 14:00 UTC; the 4/A names 8/19
    o819, o820, a = "0000320193-22-000120", "0000320193-22-000121", "0000320193-22-000122"
    load_filing(conn, doc_owned(o819), source="dataset", filing_date="2022-08-19")
    load_filing(conn, doc_owned(o820), source="live", accepted_at_utc=datetime(2022, 8, 20, 14, 0))
    load_filing(conn, doc_owned(a, original=False, orig_date="2022-08-19"), source="dataset", filing_date="2022-08-25")
    assert amends(conn, a) == o819
    assert current(conn) == sorted([o820, a])


def test_two_live_originals_on_adjacent_days(conn):
    # both live: 8/19 18:00 UTC (= 8/19 Eastern) and 8/20 14:00 UTC (= 8/20 Eastern); the 4/A names 8/19
    o819, o820, a = "0000320193-22-000130", "0000320193-22-000131", "0000320193-22-000132"
    load_filing(conn, doc_owned(o819), source="live", accepted_at_utc=datetime(2022, 8, 19, 18, 0))
    load_filing(conn, doc_owned(o820), source="live", accepted_at_utc=datetime(2022, 8, 20, 14, 0))
    load_filing(conn, doc_owned(a, original=False, orig_date="2022-08-19"), source="live",
                accepted_at_utc=datetime(2022, 8, 25, 15, 0))
    assert amends(conn, a) == o819


def test_late_evening_live_original_uses_new_york_date(conn):
    # accepted 8/20 01:30 UTC = 8/19 21:30 Eastern -> it is the 8/19 original
    o, a = "0000320193-22-000140", "0000320193-22-000141"
    load_filing(conn, doc_owned(o), source="live", accepted_at_utc=datetime(2022, 8, 20, 1, 30))
    load_filing(conn, doc_owned(a, original=False, orig_date="2022-08-19"), source="dataset", filing_date="2022-08-25")
    assert amends(conn, a) == o


def test_no_minus_one_day_tolerance(conn):
    # a live original on 8/18 (Eastern) must not match a 4/A that names 8/19
    o, a = "0000320193-22-000150", "0000320193-22-000151"
    load_filing(conn, doc_owned(o), source="live", accepted_at_utc=datetime(2022, 8, 18, 15, 0))
    load_filing(conn, doc_owned(a, original=False, orig_date="2022-08-19"), source="dataset", filing_date="2022-08-25")
    assert amends(conn, a) is None


def test_chain_health_counts_every_orphan_in_a_chain(conn):
    # two 4/As of the same missing original form one orphan chain of length 2
    a1, a2 = "0000320193-22-000160", "0000320193-22-000161"
    load_filing(conn, doc_owned(a1, original=False, orig_date="2022-08-19"), source="dataset", filing_date="2022-08-25")
    load_filing(conn, doc_owned(a2, original=False, orig_date="2022-08-19"), source="dataset", filing_date="2022-08-30")
    assert amends(conn, a2) == a1 and current(conn) == [a2]
    assert relink_all(conn) == {"relinked": 0, "orphan_chains": 1, "orphans_left": 2, "forks": 0}
