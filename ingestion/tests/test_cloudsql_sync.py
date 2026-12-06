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


# ---------------------------------------------------------------- upload retry, failed run rows, connection
# (#48 review follow-ups: Tianrun's 11/30 upload failures in Linear CLO-47; "one row per run" in 09)

class _Cur:
    def __init__(self, seen, fail_on=None):
        self.seen, self.fail_on = seen, fail_on

    def execute(self, sql, args=None):
        s = " ".join(sql.split())
        self.seen.append(s)
        if self.fail_on and self.fail_on in s:
            raise RuntimeError(f"boom on {self.fail_on}")

    def fetchone(self):
        return (None,)


class _SF:
    def __init__(self, fail_on=None):
        self.seen, self.fail_on = [], fail_on

    def cursor(self):
        return _Cur(self.seen, self.fail_on)


def _offline_sync(monkeypatch, **overrides):
    batch = {t: [] for t in S.TABLES}
    batch["filing"] = [{"accession": "0000000000-26-000001", "source": "dataset"}]
    monkeypatch.setattr(S, "last_watermark", lambda sf: datetime(2026, 12, 1, 12, 0))
    monkeypatch.setattr(S, "target_types", lambda sf: {v[0]: {} for v in S.TABLES.values()})
    monkeypatch.setattr(S, "extract", lambda mysql, since, page: iter([(batch, datetime(2026, 12, 2))]))
    monkeypatch.setattr(S, "upload", lambda sf, tmp, rows, cols: None)
    monkeypatch.setattr(S, "merge_sql", lambda *a, **k: "MERGE INTO t")
    monkeypatch.setattr(S, "replace_sql", lambda *a, **k: ["DELETE FROM t"])
    for name, fn in overrides.items():
        monkeypatch.setattr(S, name, fn)


def _failed_rows(seen):
    return [s for s in seen if s.startswith("INSERT INTO INSIDERS.OPS.CLOUDSQL_SYNC_RUN") and "'failed'" in s]


def _upload_sf_and_rows():
    sf = _SF()
    return sf, [{"accession": "a1", "n": 1}], ["accession", "n"]


def test_upload_retries_only_failed_uploads_then_succeeds(monkeypatch):
    pytest.importorskip("pandas")
    calls, waits = [], []

    def flaky(sf, df, table):
        calls.append(table)
        if len(calls) <= 2:
            raise Exception("250003: Failed to upload files. Connection refused (os error 61)")
        return (True, 1, 1, None)

    monkeypatch.setattr(S, "_write_pandas", flaky)
    sf, rows, cols = _upload_sf_and_rows()
    S.upload(sf, "TMP_FILING", rows, cols, sleep=waits.append)
    assert calls == ["TMP_FILING"] * 3
    assert waits == list(S.UPLOAD_RETRY_SECONDS[:2])
    assert sf.seen[0].startswith("CREATE TEMPORARY TABLE IF NOT EXISTS TMP_FILING")


def test_upload_does_not_retry_other_errors(monkeypatch):
    pytest.importorskip("pandas")
    waits = []

    def broken(sf, df, table):
        raise ValueError("Numeric value 'x' is not recognized")

    monkeypatch.setattr(S, "_write_pandas", broken)
    sf, rows, cols = _upload_sf_and_rows()
    with pytest.raises(ValueError):
        S.upload(sf, "TMP_FILING", rows, cols, sleep=waits.append)
    assert waits == []


def test_upload_gives_up_after_the_last_wait(monkeypatch):
    pytest.importorskip("pandas")
    calls, waits = [], []

    def always(sf, df, table):
        calls.append(1)
        raise Exception("Failed to upload files. Connection refused")

    monkeypatch.setattr(S, "_write_pandas", always)
    sf, rows, cols = _upload_sf_and_rows()
    with pytest.raises(Exception, match="Failed to upload files"):
        S.upload(sf, "TMP_FILING", rows, cols, sleep=waits.append)
    assert len(calls) == len(S.UPLOAD_RETRY_SECONDS) + 1
    assert waits == list(S.UPLOAD_RETRY_SECONDS)


def test_empty_table_is_created_but_not_uploaded(monkeypatch):
    pytest.importorskip("pandas")
    monkeypatch.setattr(S, "_write_pandas", lambda *a: pytest.fail("nothing to upload"))
    sf = _SF()
    S.upload(sf, "TMP_FOOTNOTE", [], ["accession"])
    assert sf.seen == ["CREATE TEMPORARY TABLE IF NOT EXISTS TMP_FOOTNOTE (accession VARCHAR)"]


def test_failure_before_begin_still_writes_a_failed_run_row(monkeypatch):
    def upload_fails(sf, tmp, rows, cols):
        raise RuntimeError("Failed to upload files. Connection refused")

    _offline_sync(monkeypatch, upload=upload_fails)
    sf = _SF()
    with pytest.raises(RuntimeError, match="Failed to upload"):
        S.sync(None, sf)
    assert "BEGIN" not in sf.seen and "ROLLBACK" not in sf.seen
    assert len(_failed_rows(sf.seen)) == 1
    assert not [s for s in sf.seen if "'ok'" in s]


def test_missing_09_tables_writes_a_failed_run_row_and_exits(monkeypatch):
    def no_tables(sf):
        raise SystemExit("run snowflake/09_cloudsql_sync.sql first: missing RAW.['CLOUDSQL_FILING']")

    _offline_sync(monkeypatch, target_types=no_tables)
    sf = _SF()
    with pytest.raises(SystemExit):
        S.sync(None, sf)
    assert len(_failed_rows(sf.seen)) == 1


def test_failure_inside_the_transaction_rolls_back_then_writes_the_failed_row(monkeypatch):
    _offline_sync(monkeypatch)
    sf = _SF(fail_on="MERGE INTO t")
    with pytest.raises(RuntimeError, match="boom"):
        S.sync(None, sf)
    rollback = sf.seen.index("ROLLBACK")
    failed = sf.seen.index(_failed_rows(sf.seen)[0])
    assert sf.seen.index("BEGIN") < rollback < failed
    assert "COMMIT" not in sf.seen


def test_unreachable_snowflake_raises_the_original_error(monkeypatch, capsys):
    """If even the failed-row INSERT fails, the run still ends with the first error, and the log says so."""
    def watermark_fails(sf):
        raise RuntimeError("could not connect")

    _offline_sync(monkeypatch, last_watermark=watermark_fails)
    sf = _SF(fail_on="INSERT INTO INSIDERS.OPS.CLOUDSQL_SYNC_RUN")
    with pytest.raises(RuntimeError, match="could not connect"):
        S.sync(None, sf)
    assert "could not write the failed run row" in capsys.readouterr().out


def test_successful_run_writes_one_ok_row_and_no_failed_row(monkeypatch):
    _offline_sync(monkeypatch)
    sf = _SF()
    stats = S.sync(None, sf)
    assert [s for s in sf.seen if "'ok'" in s] and not _failed_rows(sf.seen)
    assert stats["watermark_from"] == datetime(2026, 12, 1, 12, 0) - S.OVERLAP
    assert stats["watermark_to"] == datetime(2026, 12, 2)


def test_snowflake_connect_kwargs():
    assert S.snowflake_connect_kwargs("team6", {}) == {"connection_name": "team6"}
    env = {"SNOWFLAKE_PRIVATE_KEY_FILE": "/secrets/snowflake/rsa_key.p8", "SNOWFLAKE_ACCOUNT": "acct",
           "SNOWFLAKE_USER": "SYNC_SVC", "SNOWFLAKE_ROLE": "CLOUDSQL_SYNC"}
    kw = S.snowflake_connect_kwargs(None, env)
    assert kw == {"account": "acct", "user": "SYNC_SVC", "authenticator": "SNOWFLAKE_JWT",
                  "private_key_file": "/secrets/snowflake/rsa_key.p8", "role": "CLOUDSQL_SYNC",
                  "warehouse": "TEAM6_WH", "database": "INSIDERS"}
    assert "password" not in kw
    assert S.snowflake_connect_kwargs("team6", env) == {"connection_name": "team6"}   # the named entry wins
    with pytest.raises(SystemExit, match="SNOWFLAKE_USER"):
        S.snowflake_connect_kwargs(None, {"SNOWFLAKE_PRIVATE_KEY_FILE": "/k", "SNOWFLAKE_ACCOUNT": "a"})
    with pytest.raises(SystemExit, match="--connection"):
        S.snowflake_connect_kwargs(None, {})
