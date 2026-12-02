"""CLO-47: ingestion.sync.cloudsql_to_snowflake. SQL generation offline; extract() against a scratch MySQL 8.

The MySQL part is skipped unless CLOUDSQL_TEST_DB names a database ending in _ci or _test (same rule and
setup as test_load_filing.py; its tables are dropped and recreated).
"""
import importlib.util
import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ingestion.sync import cloudsql_to_snowflake as S

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "ingestion" / "tests" / "fixtures" / "form4"


def test_as_text():
    assert S.as_text(None) is None
    assert S.as_text(datetime(2026, 11, 16, 7, 1, 2, 345)) == "2026-11-16 07:01:02.000345"
    assert S.as_text(date(2026, 11, 16)) == "2026-11-16"
    assert S.as_text(Decimal("1E+2")) == "100"
    assert S.as_text(1) == "1" and S.as_text(b"x") == "x"


def test_merge_sql_casts_dedupes_and_stamps():
    sql = S.merge_sql("CLOUDSQL_FILING", "TMP_FILING", ["accession", "filing_date", "aff10b5_one"], ["accession"],
                      {"ACCESSION": "VARCHAR", "FILING_DATE": "DATE", "AFF10B5_ONE": "BOOLEAN"})
    assert "filing_date::DATE AS filing_date" in sql and "aff10b5_one::BOOLEAN" in sql
    assert "QUALIFY ROW_NUMBER() OVER (PARTITION BY accession" in sql
    assert "UPDATE SET filing_date = s.filing_date, aff10b5_one = s.aff10b5_one, _synced_at_utc" in sql
    assert "accession = s.accession," not in sql                       # the key is not updated


def test_replace_sql_deletes_batch_accessions_then_inserts():
    d, i = S.replace_sql("CLOUDSQL_FOOTNOTE", "TMP_FOOTNOTE", ["accession", "footnote_id", "footnote_text"],
                         {"ACCESSION": "VARCHAR", "FOOTNOTE_ID": "VARCHAR", "FOOTNOTE_TEXT": "VARCHAR"},
                         "TMP_ACCESSIONS")
    assert d == "DELETE FROM RAW.CLOUDSQL_FOOTNOTE WHERE accession IN (SELECT accession FROM TMP_ACCESSIONS)"
    assert i.startswith("INSERT INTO RAW.CLOUDSQL_FOOTNOTE (accession, footnote_id, footnote_text, _synced_at_utc)")


def test_every_snowflake_table_is_in_the_ddl():
    ddl = (ROOT / "snowflake" / "09_cloudsql_sync.sql").read_text(encoding="utf-8")
    for target, _, _ in S.TABLES.values():
        assert f"RAW.{target} (" in ddl
    assert "OPS.CLOUDSQL_SYNC_RUN" in ddl


DB = os.environ.get("CLOUDSQL_TEST_DB")
needs_mysql = pytest.mark.skipif(not DB or not DB.endswith(("_ci", "_test")),
                                 reason="set CLOUDSQL_TEST_DB to a scratch database whose name ends in _ci or _test")


@pytest.fixture()
def conn():
    pymysql = pytest.importorskip("pymysql")
    spec = importlib.util.spec_from_file_location("check_schema", ROOT / "cloudsql" / "check_schema.py")
    cs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cs)
    c = pymysql.connect(host=os.environ.get("CLOUDSQL_HOST", "127.0.0.1"),
                        port=int(os.environ.get("CLOUDSQL_PORT", "3306")), user=os.environ["CLOUDSQL_USER"],
                        password=os.environ.get("CLOUDSQL_PASSWORD", ""), database=DB, autocommit=True)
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


@needs_mysql
def test_extract_pages_children_and_overlap(conn):
    from ingestion.form4.load import load_filing
    from ingestion.form4.parser import parse_form4

    files = sorted(FIXTURES.glob("*-26-*.xml"))[:5]
    for f in files:
        load_filing(conn, parse_form4(f.read_bytes(), accession=f.stem), source="live",
                    accepted_at_utc=datetime(2026, 11, 16, 15, 0))
    pages = list(S.extract(conn, None, page=2))
    assert [len(b["filing"]) for b, _ in pages] == [2, 2, 1]
    accs = [f["accession"] for b, _ in pages for f in b["filing"]]
    assert sorted(accs) == sorted(f.stem for f in files)
    b0 = pages[0][0]
    assert {r["accession"] for r in b0["filing_owner"]} == {f["accession"] for f in b0["filing"]}
    assert b0["company"] and b0["reporting_owner"]

    newest = pages[-1][1]
    assert list(S.extract(conn, newest + S.OVERLAP + timedelta(seconds=1))) == []    # nothing newer
    again = [f["accession"] for b, _ in S.extract(conn, newest) for f in b["filing"]]
    assert set(again) == set(accs)            # all 5 were written within OVERLAP of the watermark: re-read

    with conn.cursor() as cur:                # a later relink / date fill bumps updated_at_utc
        cur.execute("UPDATE filing SET filing_date = '2026-11-16' WHERE accession = %s", (accs[0],))
    conn.commit()
    later = [f["accession"] for b, _ in S.extract(conn, newest + S.OVERLAP) for f in b["filing"]]
    assert later[-1] == accs[0]              # the updated one, now the newest
    assert set(later) <= {accs[0], accs[-1]}  # + the row stamped exactly at the old watermark (>=)


def test_no_ddl_inside_the_snowflake_transaction(monkeypatch):
    """Tianrun, PR #48: Snowflake commits the open transaction on DDL (CREATE TEMPORARY TABLE too), so
    everything between BEGIN and COMMIT must be DML; the batch's accession list is created before BEGIN."""
    seen = []

    class Cur:
        def execute(self, sql, args=None):
            seen.append(" ".join(sql.split()))

        def fetchone(self):
            return (None,)

    class SF:
        def cursor(self):
            return Cur()

    batch = {t: [] for t in S.TABLES}
    batch["filing"] = [{"accession": "0000000000-26-000001", "source": "dataset"}]
    monkeypatch.setattr(S, "last_watermark", lambda sf: None)
    monkeypatch.setattr(S, "target_types", lambda sf: {v[0]: {} for v in S.TABLES.values()})
    monkeypatch.setattr(S, "extract", lambda mysql, since, page: iter([(batch, datetime(2026, 12, 1))]))
    monkeypatch.setattr(S, "upload", lambda sf, tmp, rows, cols: None)
    monkeypatch.setattr(S, "merge_sql", lambda *a, **k: "MERGE INTO t")
    monkeypatch.setattr(S, "replace_sql", lambda *a, **k: ["DELETE FROM t"])
    S.sync(None, SF())
    begin, commit = seen.index("BEGIN"), seen.index("COMMIT")
    assert any(s.startswith("CREATE") and "TMP_ACCESSIONS" in s for s in seen[:begin])
    assert not [s for s in seen[begin:commit] if s.split()[0] in ("CREATE", "DROP", "ALTER", "TRUNCATE")]
