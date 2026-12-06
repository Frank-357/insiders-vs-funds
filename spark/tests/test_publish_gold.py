"""Tests for spark/jobs/publish_gold.py (CLO-56).

The things that can go wrong here are quiet ones: a second run landing on the
first run's path (which objectCreator forbids, so it fails loudly) or, worse,
a second run doubling the rows in Snowflake (which nothing forbids). So these
tests are mostly about run ids, paths and the COPY pattern that keeps one run
separate from the next.
"""

import os
from datetime import datetime, timezone

import pytest

from jobs.gold_13f import FUND_BUYING_COLUMNS, HOLDERS_BY_CUSIP_COLUMNS
from jobs.publish_gold import (
    MANIFEST_COLUMNS,
    PUBLISH_COLUMNS,
    PUBLISHED_TABLES,
    PublishedTable,
    RowCheck,
    blob_for,
    check_rows,
    copy_pattern,
    format_rows,
    gold_prefix,
    gold_volume_dir,
    make_run_id,
    manifest_blob,
    manifest_csv,
    mismatches,
    parquet_files,
    parse_manifest_csv,
    snowflake_copy_sql,
    spark_write_succeeded,
    upload_plan,
)

RUN = "20261120T215500Z"
OTHER_RUN = "20261121T090000Z"
TABLE = "thirteenf_fund_buying"


# --- run ids --------------------------------------------------------------


def test_run_id_is_utc_and_sortable():
    moment = datetime(2026, 11, 20, 21, 55, 0, tzinfo=timezone.utc)
    assert make_run_id(moment) == RUN


def test_run_id_is_converted_to_utc_not_just_labelled():
    from datetime import timedelta

    east = timezone(timedelta(hours=8))
    moment = datetime(2026, 11, 21, 5, 55, 0, tzinfo=east)  # = 21:55Z the day before
    assert make_run_id(moment) == RUN


def test_run_id_refuses_a_naive_datetime():
    # A naive datetime would silently publish under the wrong hour, and run
    # ids are what "newest run wins" sorts on.
    with pytest.raises(ValueError, match="naive"):
        make_run_id(datetime(2026, 11, 20, 21, 55, 0))


def test_two_runs_in_one_day_get_different_ids():
    # objectCreator cannot overwrite, so a date-only id would make the second
    # run of a day fail on upload.
    morning = make_run_id(datetime(2026, 11, 21, 9, 0, 0, tzinfo=timezone.utc))
    evening = make_run_id(datetime(2026, 11, 21, 21, 0, 0, tzinfo=timezone.utc))
    assert morning != evening
    assert morning < evening  # sortable, so DESC really is newest-first


# --- paths ----------------------------------------------------------------


def test_gold_prefix_is_one_directory_per_run():
    assert gold_prefix(TABLE, RUN) == "gold/thirteenf_fund_buying/run_id=20261120T215500Z/"
    assert gold_prefix(TABLE, RUN) != gold_prefix(TABLE, OTHER_RUN)


def test_manifest_lives_outside_the_table_directories():
    # A CSV sitting next to the Parquet would be handed to COPY as data.
    manifest = manifest_blob(RUN)
    assert manifest == "gold/_manifests/run_id=20261120T215500Z/manifest.csv"
    for table in PUBLISHED_TABLES:
        assert not manifest.startswith(gold_prefix(table, RUN))


def test_the_copy_pattern_does_not_reach_the_manifest_or_another_run():
    import re

    pattern = re.compile(copy_pattern(TABLE, RUN))
    assert pattern.match("gold/thirteenf_fund_buying/run_id=20261120T215500Z/part-0.parquet")
    assert not pattern.match("gold/thirteenf_fund_buying/run_id=20261121T090000Z/part-0.parquet")
    assert not pattern.match("gold/thirteenf_holders_by_cusip/run_id=20261120T215500Z/part-0.parquet")
    assert not pattern.match(manifest_blob(RUN))


def test_the_copy_pattern_only_matches_parquet():
    import re

    pattern = re.compile(copy_pattern(TABLE, RUN))
    base = "gold/thirteenf_fund_buying/run_id=20261120T215500Z/"
    assert not pattern.match(base + "_SUCCESS")
    assert not pattern.match(base + ".part-0.parquet.crc")


@pytest.mark.parametrize("bad", ["2026-11-20", "20261120", "", "../etc", "20261120t215500z"])
def test_a_bad_run_id_is_refused_everywhere_it_is_used(bad):
    for call in (gold_prefix, copy_pattern):
        with pytest.raises(ValueError):
            call(TABLE, bad)
    with pytest.raises(ValueError):
        manifest_blob(bad)


@pytest.mark.parametrize("bad", ["Gold Table", "../x", "", "thirteenf-fund-buying", "T1"])
def test_a_bad_table_name_is_refused(bad):
    # These names end up in a GCS path and in a regex.
    with pytest.raises(ValueError):
        gold_prefix(bad, RUN)


def test_every_published_table_has_a_legal_name():
    for table in PUBLISHED_TABLES:
        assert gold_prefix(table, RUN).startswith("gold/" + table + "/")


def test_the_run_log_is_not_published():
    # gold.run_log is about how long a Databricks run took; Snowflake has no
    # use for it and it is not part of the row-count check.
    assert "run_log" not in PUBLISHED_TABLES


def test_volume_dir_mirrors_the_object_prefix():
    local = gold_volume_dir("/Volumes/workspace/gold/publish/", TABLE, RUN)
    assert local == "/Volumes/workspace/gold/publish/thirteenf_fund_buying/run_id=" + RUN
    assert gold_prefix(TABLE, RUN).startswith("gold/" + TABLE + "/run_id=" + RUN)


def test_blob_for_keeps_a_subdirectory():
    root = "/Volumes/x/" + TABLE + "/run_id=" + RUN
    prefix = gold_prefix(TABLE, RUN)
    assert blob_for(prefix, root + "/part-0.parquet", root) == prefix + "part-0.parquet"
    assert blob_for(prefix, root + "/a=1/part-0.parquet", root) == prefix + "a=1/part-0.parquet"


# --- what gets uploaded ---------------------------------------------------


def write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


def test_only_parquet_is_uploaded(tmp_path):
    directory = str(tmp_path / "out")
    write(directory + "/part-0.parquet")
    write(directory + "/part-1.parquet")
    write(directory + "/_SUCCESS", "")
    write(directory + "/.part-0.parquet.crc")
    assert [os.path.basename(path) for path in parquet_files(directory)] == [
        "part-0.parquet",
        "part-1.parquet",
    ]


def test_parquet_files_are_sorted_so_two_runs_upload_in_the_same_order(tmp_path):
    directory = str(tmp_path / "out")
    for name in ("part-2.parquet", "part-0.parquet", "part-1.parquet"):
        write(directory + "/" + name)
    names = [os.path.basename(path) for path in parquet_files(directory)]
    assert names == sorted(names)


def test_parquet_files_of_an_empty_directory_is_empty(tmp_path):
    assert parquet_files(str(tmp_path)) == []


def test_a_write_without_success_is_not_published(tmp_path):
    directory = str(tmp_path / "out")
    write(directory + "/part-0.parquet")
    assert spark_write_succeeded(directory) is False
    write(directory + "/_SUCCESS", "")
    assert spark_write_succeeded(directory) is True


def test_upload_plan_pairs_each_file_with_its_object_name(tmp_path):
    root = str(tmp_path)
    directory = gold_volume_dir(root, TABLE, RUN)
    write(directory + "/part-0.parquet")
    write(directory + "/_SUCCESS", "")
    plan = upload_plan(root, TABLE, RUN)
    assert plan == [(directory + "/part-0.parquet", gold_prefix(TABLE, RUN) + "part-0.parquet")]


# --- the manifest ---------------------------------------------------------


def published(table, rows):
    return PublishedTable(run_id=RUN, table=table, rows=rows, files=2, bytes=1024)


def test_manifest_round_trips():
    entries = [published("thirteenf_fund_buying", 4321), published("thirteenf_holders_by_cusip", 98765)]
    text = manifest_csv(entries, "2026-11-20T21:55:00+00:00")
    rows = parse_manifest_csv(text)
    assert [row["table"] for row in rows] == [
        "thirteenf_fund_buying",
        "thirteenf_holders_by_cusip",
    ]
    assert rows[1]["rows"] == "98765"
    assert rows[0]["run_id"] == RUN
    assert rows[0]["written_at_utc"] == "2026-11-20T21:55:00+00:00"


def test_manifest_is_sorted_by_table_so_two_runs_diff_cleanly():
    entries = [published("thirteenf_holders_by_cusip", 1), published("thirteenf_fund_buying", 2)]
    lines = manifest_csv(entries, "t").splitlines()
    assert lines[0] == ",".join(MANIFEST_COLUMNS)
    assert lines[1].startswith(RUN + ",thirteenf_fund_buying,")


def test_parse_manifest_rejects_a_file_missing_a_column():
    with pytest.raises(KeyError, match="rows"):
        parse_manifest_csv("run_id,table\n{},x\n".format(RUN))


def test_published_table_knows_its_prefix():
    assert published(TABLE, 1).prefix == gold_prefix(TABLE, RUN)


# --- row counts -----------------------------------------------------------


def test_row_counts_match():
    checks = check_rows({"a": 10, "b": 20}, {"a": 10, "b": 20})
    assert [check.status for check in checks] == ["MATCH", "MATCH"]
    assert mismatches(checks) == []


def test_a_table_missing_from_the_upload_is_a_diff_not_a_skip():
    # Publishing one of two tables and reporting success is the failure this
    # check exists for.
    checks = check_rows({"a": 10, "b": 20}, {"a": 10})
    by_table = {check.table: check for check in checks}
    assert by_table["b"].status == "DIFF"
    assert by_table["b"].diff == -20


def test_an_unexpected_table_in_the_upload_is_also_a_diff():
    checks = check_rows({"a": 10}, {"a": 10, "stray": 7})
    assert [check.table for check in mismatches(checks)] == ["stray"]


def test_format_rows_reports_both_statuses_and_the_totals():
    report = format_rows(
        [
            RowCheck(table="thirteenf_fund_buying", expected_rows=4_321, actual_rows=4_321),
            RowCheck(table="thirteenf_holders_by_cusip", expected_rows=98_765, actual_rows=98_700),
        ]
    )
    assert "4,321" in report and "98,700" in report
    assert "MATCH" in report and "DIFF" in report
    assert "-65" in report
    assert "2 table(s), 103,021 rows, 1 MATCH, 1 DIFF" in report


def test_format_rows_handles_nothing_published():
    assert format_rows([]) == "0 table(s) published"


# --- the generated COPY ---------------------------------------------------


def test_the_generated_copy_names_this_run_only():
    sql = snowflake_copy_sql(
        "INSIDERS.RAW.GCS_RAW", "INSIDERS.RAW.GOLD_13F_FUND_BUYING", TABLE, RUN
    )
    assert "COPY INTO INSIDERS.RAW.GOLD_13F_FUND_BUYING" in sql
    assert "@INSIDERS.RAW.GCS_RAW/" + gold_prefix(TABLE, RUN) in sql
    assert copy_pattern(TABLE, RUN) in sql
    assert OTHER_RUN not in sql


def test_the_generated_copy_takes_a_stage_with_or_without_the_at_sign():
    with_at = snowflake_copy_sql("@S", "T", TABLE, RUN)
    without = snowflake_copy_sql("S", "T", TABLE, RUN)
    assert with_at == without
    assert "@@" not in with_at


def test_the_generated_copy_matches_columns_by_name():
    # Gold's columns are defined in spark/jobs/gold_13f.py; repeating them in
    # the COPY would be a second place to keep in step.
    sql = snowflake_copy_sql("S", "T", TABLE, RUN)
    assert "MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE" in sql
    assert "TYPE = PARQUET" in sql


def test_the_publish_columns_are_what_newest_run_wins_sorts_on():
    assert "_run_id" in PUBLISH_COLUMNS
    assert "_published_at_utc" in PUBLISH_COLUMNS


# --- the checked-in SQL and this module must not drift -------------------

SQL_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "snowflake",
    "10_gold_publish.sql",
)
RUN_ID_TEMPLATE = "<% RUN_ID %>"


def sql_text():
    with open(SQL_PATH, encoding="utf-8") as handle:
        return handle.read()


def test_the_sql_file_exists_where_the_notebook_tells_people_to_look():
    assert os.path.exists(SQL_PATH)


def test_every_published_table_is_copied_by_the_sql():
    text = sql_text()
    for table in PUBLISHED_TABLES:
        prefix = gold_prefix(table, RUN).replace(RUN, RUN_ID_TEMPLATE)
        assert prefix in text, "{} is published but never COPYed".format(table)


def test_the_sql_patterns_are_the_ones_this_module_generates():
    # The notebook prints a COPY built by snowflake_copy_sql(); the file is run
    # by hand. If the two patterns drift, one of them loads the wrong run.
    text = sql_text()
    for table in PUBLISHED_TABLES:
        pattern = copy_pattern(table, RUN).replace(RUN, RUN_ID_TEMPLATE)
        # The SQL writes the pattern inside quotes, where a trailing $ would be
        # read by the templating engine, so it is the one part allowed to differ.
        assert pattern.rstrip("$") in text, "pattern for {} is not in the SQL".format(table)


def test_the_sql_dedupes_on_the_run_id_column_this_module_stamps():
    text = sql_text()
    assert "_RUN_ID" in text
    assert "MAX(_RUN_ID)" in text, "STAGING must take the newest run, or a re-run doubles the rows"


def test_the_sql_does_not_append_to_the_shared_recon_table():
    # OPS.RECON_CHECK's reporting reads "the newest batch" as
    # checked_at_utc = MAX(checked_at_utc). A batch from this file would hide
    # every check 07_recon_checks.sql wrote. CLO-56 uses OPS.GOLD_PUBLISH_LOG.
    text = sql_text()
    assert "INSERT INTO INSIDERS.OPS.RECON_CHECK" not in text
    assert "GOLD_PUBLISH_LOG" in text


# --- the RAW DDL and Gold's output columns must not drift ---------------
#
# COPY matches by name and drops a column the file has and the table does not
# WITHOUT raising (Tianrun tested it on 11/27 for PR #53: LOADED, 3 rows, 0
# errors). So nothing at load time would say that a column added in Databricks
# never reached Snowflake -- the first complaint would come from the backtest's
# -20104, a release later. These tests are that complaint, at commit time.

RAW_TABLE_FOR = {
    "thirteenf_holders_by_cusip": "GOLD_13F_HOLDERS_BY_CUSIP",
    "thirteenf_fund_buying": "GOLD_13F_FUND_BUYING",
}

GOLD_COLUMNS_FOR = {
    "thirteenf_holders_by_cusip": HOLDERS_BY_CUSIP_COLUMNS,
    "thirteenf_fund_buying": FUND_BUYING_COLUMNS,
}

# Not in the Parquet: COPY fills these from INCLUDE_METADATA.
METADATA_COLUMNS = ("_source_file", "_file_last_modified", "_loaded_at")


def ddl_columns(raw_table):
    """The column names of one CREATE TABLE in 10_gold_publish.sql, lowercased."""
    text = sql_text()
    head = "CREATE TABLE IF NOT EXISTS {} (".format(raw_table)
    assert head in text, "{} is never created".format(raw_table)
    start = text.index(head) + len(head)
    body = text[start : text.index(");", start)]
    names = []
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("--"):
            continue
        names.append(line.split()[0].lower())
    return names


@pytest.mark.parametrize("table", PUBLISHED_TABLES)
def test_the_raw_table_declares_every_column_gold_writes(table):
    declared = set(ddl_columns(RAW_TABLE_FOR[table]))
    written = set(GOLD_COLUMNS_FOR[table]) | set(PUBLISH_COLUMNS)
    missing = sorted(written - declared)
    assert not missing, (
        "{} writes {} but {} does not declare it, so COPY would drop it in "
        "silence".format(table, ", ".join(missing), RAW_TABLE_FOR[table])
    )


@pytest.mark.parametrize("table", PUBLISHED_TABLES)
def test_the_raw_table_declares_nothing_gold_does_not_write(table):
    declared = set(ddl_columns(RAW_TABLE_FOR[table]))
    written = set(GOLD_COLUMNS_FOR[table]) | set(PUBLISH_COLUMNS) | set(METADATA_COLUMNS)
    extra = sorted(declared - written)
    assert not extra, (
        "{} declares {}, which nothing writes -- it would be NULL on every "
        "row".format(RAW_TABLE_FOR[table], ", ".join(extra))
    )


@pytest.mark.parametrize("table", PUBLISHED_TABLES)
def test_the_metadata_columns_the_copy_fills_are_declared(table):
    declared = set(ddl_columns(RAW_TABLE_FOR[table]))
    assert set(METADATA_COLUMNS) <= declared


def test_the_columns_added_after_v3_are_also_added_by_alter():
    # CREATE IF NOT EXISTS is a no-op on a table that already exists, and these
    # RAW tables are deliberately never recreated (recreating makes Snowflake
    # forget which files it loaded). So a column that v3's table did not have
    # has to appear in an ALTER too, or an account that loaded before v4 keeps
    # the old shape and quietly drops the column.
    text = sql_text()
    for column in ("HOLDERS_RULE", "N_CUSIPS"):
        statement = (
            "ALTER TABLE GOLD_13F_FUND_BUYING ADD COLUMN IF NOT EXISTS {}".format(column)
        )
        assert statement in text, "{} is in the CREATE but never ALTERed in".format(column)
