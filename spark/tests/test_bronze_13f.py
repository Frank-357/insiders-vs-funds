"""Tests for spark/jobs/bronze_13f.py (CLO-52).

No Spark here: these cover the parts that decide what gets loaded and whether
the load is correct, which is where a mistake would be silent on Databricks.
The Spark reader options and the Delta write are exercised by running the
notebook; the options that matter for row counts are pinned in
test_read_options_disable_quoting_and_escaping.
"""

import hashlib
import json
import os

import pytest

from ingestion.sec_stage import staged_path
from jobs.bronze_13f import (
    ALL_TABLES,
    BRONZE_TABLES,
    LOAD_COLUMNS,
    READ_OPTIONS,
    CountCheck,
    StagedTable,
    bronze_table_name,
    check_counts,
    format_counts,
    load_plan,
    mismatches,
    parse_staged_manifest,
    ragged_entries,
    sha256_of,
    volume_copy_is_current,
    periods_in,
    qualified_name,
    replace_where,
    select_tables,
    staged_blob,
    staged_manifest_blob,
    volume_dir,
    volume_file,
)

Q2 = "01jun2025-31aug2025"
Q3 = "01sep2025-30nov2025"


def manifest_line(period, table, rows, **extra):
    record = {
        "source": "13f",
        "period": period,
        "table": table,
        "rows": rows,
        "columns": 10,
        "gcs_uri": "gs://bucket/staged/13f/{}/{}.tsv.gz".format(period, table),
        "sha256": "abc123",
    }
    record.update(extra)
    return json.dumps(record, sort_keys=True)


def manifest_text(*lines):
    return "\n".join(lines) + "\n"


def entries_for(*pairs):
    return [
        StagedTable(
            period=period,
            table=table,
            rows=rows,
            gcs_uri="gs://bucket/staged/13f/{}/{}.tsv.gz".format(period, table),
            sha256="abc123",
        )
        for period, table, rows in pairs
    ]


# --- paths ----------------------------------------------------------------


def test_staged_blob_matches_what_sec_stage_wrote():
    # Bronze reads the objects ingestion/sec_stage.py produced. The two cannot
    # share code (the notebook's sys.path on Databricks is spark/), so pin them
    # against each other here instead.
    for period in (Q2, Q3, "2025q3"):
        for table in ALL_TABLES:
            assert staged_blob(period, table) == staged_path("13f", period, table)


def test_staged_manifest_blob_is_the_one_sec_stage_writes():
    assert staged_manifest_blob() == "manifests/staged_13f.jsonl"


def test_staged_blob_uppercases_the_table():
    assert staged_blob(Q3, "infotable") == "staged/13f/{}/INFOTABLE.tsv.gz".format(Q3)


def test_volume_file_puts_every_period_in_its_own_directory():
    # The bug this layout exists to avoid: both quarters ship INFOTABLE.tsv.gz,
    # so a flat volume would have the second download overwrite the first.
    root = "/Volumes/workspace/bronze/staged13f"
    q2 = volume_file(root, Q2, "INFOTABLE")
    q3 = volume_file(root, Q3, "INFOTABLE")
    assert q2 != q3
    assert q2 == root + "/" + Q2 + "/INFOTABLE.tsv.gz"
    assert volume_dir(root, Q3) == root + "/" + Q3


def test_volume_file_tolerates_a_trailing_slash_on_the_root():
    assert volume_file("/Volumes/a/b/c/", Q3, "SUBMISSION") == volume_file(
        "/Volumes/a/b/c", Q3, "SUBMISSION"
    )


# --- manifest parsing -----------------------------------------------------


def test_parse_staged_manifest_reads_rows_and_sorts():
    text = manifest_text(
        manifest_line(Q3, "SUBMISSION", 5_641),
        manifest_line(Q2, "INFOTABLE", 1_234_567),
        manifest_line(Q3, "INFOTABLE", 1_301_988),
    )
    entries = parse_staged_manifest(text)
    assert [(entry.period, entry.table, entry.rows) for entry in entries] == [
        (Q2, "INFOTABLE", 1_234_567),
        (Q3, "INFOTABLE", 1_301_988),
        (Q3, "SUBMISSION", 5_641),
    ]
    assert entries[0].gcs_uri.startswith("gs://bucket/staged/13f/")
    assert entries[0].sha256 == "abc123"


def test_parse_staged_manifest_skips_other_sources_and_blank_lines():
    text = manifest_text(
        json.dumps({"source": "form345", "period": "2025q3", "table": "SUBMISSION", "rows": 9}),
        "",
        manifest_line(Q3, "COVERPAGE", 7),
        "   ",
    )
    entries = parse_staged_manifest(text)
    assert [entry.table for entry in entries] == ["COVERPAGE"]


def test_parse_staged_manifest_falls_back_when_gcs_uri_is_missing():
    # Lines written before sec_stage recorded gcs_uri/sha256 still have to load:
    # _source_file then holds the object path, which is enough to trace a row.
    line = json.dumps({"source": "13f", "period": Q3, "table": "INFOTABLE", "rows": 3})
    entry = parse_staged_manifest(line + "\n")[0]
    assert entry.gcs_uri == "staged/13f/{}/INFOTABLE.tsv.gz".format(Q3)
    assert entry.sha256 == ""


def test_parse_staged_manifest_says_which_line_is_bad():
    text = manifest_text(manifest_line(Q3, "COVERPAGE", 7), "{not json")
    with pytest.raises(ValueError, match="line 2"):
        parse_staged_manifest(text)


def test_parse_staged_manifest_carries_the_ragged_row_count():
    text = manifest_text(manifest_line(Q3, "INFOTABLE", 9, ragged_rows=2))
    assert parse_staged_manifest(text)[0].ragged_rows == 2


def test_a_manifest_line_from_before_the_field_existed_reads_as_zero():
    line = json.dumps({"source": "13f", "period": Q3, "table": "INFOTABLE", "rows": 3})
    assert parse_staged_manifest(line + "\n")[0].ragged_rows == 0


def test_ragged_entries_names_only_the_files_that_cannot_be_trusted():
    # The row-count check in section 5 cannot see a ragged row: Spark pads a
    # short one with NULLs and truncates a long one, so the count still
    # matches while the values sit in the wrong columns.
    text = manifest_text(
        manifest_line(Q3, "SUBMISSION", 5),
        manifest_line(Q3, "INFOTABLE", 9, ragged_rows=2),
    )
    bad = ragged_entries(parse_staged_manifest(text))
    assert [(entry.table, entry.ragged_rows) for entry in bad] == [("INFOTABLE", 2)]


def test_ragged_entries_is_empty_when_every_file_is_clean():
    text = manifest_text(manifest_line(Q3, "SUBMISSION", 5), manifest_line(Q3, "INFOTABLE", 9))
    assert ragged_entries(parse_staged_manifest(text)) == []


def test_periods_in_is_sorted_and_unique():
    entries = entries_for((Q3, "INFOTABLE", 1), (Q2, "INFOTABLE", 1), (Q3, "SUBMISSION", 1))
    assert periods_in(entries) == [Q2, Q3]


# --- selecting what to load ----------------------------------------------


def full_manifest(*periods):
    return entries_for(*[(period, table, 100) for period in periods for table in ALL_TABLES])


def test_select_tables_defaults_to_the_four_tables_over_every_period():
    selected = select_tables(full_manifest(Q2, Q3))
    assert [(entry.period, entry.table) for entry in selected] == [
        (period, table) for period in (Q2, Q3) for table in BRONZE_TABLES
    ]


def test_select_tables_can_take_all_seven():
    selected = select_tables(full_manifest(Q3), tables=ALL_TABLES)
    assert [entry.table for entry in selected] == list(ALL_TABLES)


def test_select_tables_narrows_to_the_periods_asked_for():
    selected = select_tables(full_manifest(Q2, Q3), periods=[Q3])
    assert {entry.period for entry in selected} == {Q3}


def test_select_tables_rejects_a_period_the_manifest_does_not_have():
    # Quietly loading nothing for 2024q1 would look like a successful backfill.
    with pytest.raises(KeyError, match="2024q1"):
        select_tables(full_manifest(Q3), periods=["2024q1"])


def test_select_tables_rejects_a_period_with_a_table_missing():
    entries = [entry for entry in full_manifest(Q2, Q3) if not (entry.period == Q2 and entry.table == "SUMMARYPAGE")]
    with pytest.raises(KeyError, match="SUMMARYPAGE"):
        select_tables(entries)


def test_select_tables_rejects_an_empty_manifest():
    with pytest.raises(KeyError, match="empty"):
        select_tables([])


def test_select_tables_rejects_an_empty_table_list():
    with pytest.raises(ValueError, match="no tables"):
        select_tables(full_manifest(Q3), tables=[])


def test_select_tables_is_case_insensitive_about_table_names():
    selected = select_tables(full_manifest(Q3), tables=["infotable"])
    assert [entry.table for entry in selected] == ["INFOTABLE"]


# --- names and the replaceWhere predicate --------------------------------


def test_bronze_table_name_spells_out_13f():
    # Unity Catalog names cannot start with a digit.
    assert bronze_table_name("INFOTABLE") == "thirteenf_infotable"
    assert not bronze_table_name("INFOTABLE")[0].isdigit()


def test_qualified_name():
    assert qualified_name("workspace", "bronze", "SUBMISSION") == "workspace.bronze.thirteenf_submission"


def test_replace_where_targets_one_period():
    assert replace_where(Q3) == "_source_period = '{}'".format(Q3)


@pytest.mark.parametrize("period", ["2025q3'; DROP TABLE x --", "has space", "", "a/b"])
def test_replace_where_rejects_anything_that_would_break_the_predicate(period):
    with pytest.raises(ValueError):
        replace_where(period)


def test_load_columns_cannot_collide_with_a_sec_column():
    # SEC's own column names are bare uppercase; the load columns are prefixed.
    assert all(name.startswith("_") for name in LOAD_COLUMNS)
    assert "_source_period" in LOAD_COLUMNS  # the partition column write_bronze uses


# --- reusing what is already in the volume --------------------------------


def sha256_of_bytes(body):
    return hashlib.sha256(body).hexdigest()


def staged(tmp_path, body, sha256="abc123"):
    """A file in a fake volume plus the manifest line that describes it."""
    target = tmp_path / "INFOTABLE.tsv.gz"
    target.write_bytes(body)
    entry = parse_staged_manifest(
        manifest_text(manifest_line(Q3, "INFOTABLE", 9, sha256=sha256))
    )[0]
    return str(target), entry


def test_sha256_of_matches_hashlib(tmp_path):
    body = b"a" * (1024 * 1024 + 7)  # more than one chunk
    target = tmp_path / "f.gz"
    target.write_bytes(body)
    assert sha256_of(str(target)) == hashlib.sha256(body).hexdigest()


def test_a_file_that_is_not_there_is_not_current(tmp_path):
    _, entry = staged(tmp_path, b"x")
    assert volume_copy_is_current(str(tmp_path / "nope.gz"), entry, 1) is False


def test_the_same_bytes_are_reused(tmp_path):
    body = b"hello"
    target, entry = staged(tmp_path, body, sha256=sha256_of_bytes(body))
    assert volume_copy_is_current(target, entry, len(body)) is True


def test_a_restaged_file_of_the_same_length_is_downloaded_again(tmp_path):
    # The bug size alone cannot see: the table was corrected, came back the
    # same number of bytes, and the run would write last week's rows while
    # stamping _source_sha256 with this week's digest.
    old, new = b"12345", b"54321"
    target, entry = staged(tmp_path, old, sha256=sha256_of_bytes(new))
    assert len(old) == len(new)
    assert volume_copy_is_current(target, entry, len(new)) is False


def test_a_manifest_line_without_a_digest_still_falls_back_to_size(tmp_path):
    body = b"hello"
    target = tmp_path / "INFOTABLE.tsv.gz"
    target.write_bytes(body)
    line = json.dumps({"source": "13f", "period": Q3, "table": "INFOTABLE", "rows": 3})
    entry = parse_staged_manifest(line + "\n")[0]
    assert entry.sha256 == ""
    assert volume_copy_is_current(str(target), entry, len(body)) is True
    assert volume_copy_is_current(str(target), entry, len(body) + 1) is False


# --- the notebook must not ask for permissions the key does not have ------


def test_the_notebook_does_not_call_bucket_exists():
    """GET bucket needs storage.buckets.get; databricks-gcs has objectViewer.

    The client raises on the 403 instead of returning False, so this one line
    stopped the first real run in cell 1, dry run included. It survived two
    reviews before being removed (Tianrun's review of PR #50, 11/21 and
    11/28), hence a test rather than a comment.
    """
    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "01_bronze_13f.py"
    )
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            code = line.split("#", 1)[0]
            assert "bucket.exists()" not in code, (
                "01_bronze_13f.py:{} calls bucket.exists(), which 403s with "
                "objectViewer; use an object GET instead".format(number)
            )


# --- reader options -------------------------------------------------------


def test_read_options_disable_quoting_and_escaping():
    # Same reason snowflake/01_raw_copy.sql sets ESCAPE_UNENCLOSED_FIELD = NONE
    # and FIELD_OPTIONALLY_ENCLOSED_BY = NONE (CLO-110): with the defaults a
    # field ending in a backslash, or containing a double quote, swallows the
    # delimiter after it and the row count drifts from the manifest.
    assert READ_OPTIONS["quote"] == ""
    assert READ_OPTIONS["escape"] == ""
    assert READ_OPTIONS["sep"] == "\t"
    assert READ_OPTIONS["header"] == "true"
    assert READ_OPTIONS["inferSchema"] == "false"  # Bronze keeps every column a string
    assert READ_OPTIONS["multiLine"] == "false"


def test_read_options_refuse_a_row_whose_field_count_is_wrong():
    # PERMISSIVE would pad or truncate it and the manifest count would still
    # say MATCH, with the values one column over. Snowflake aborts the COPY on
    # the same file (01_raw_copy.sql keeps ON_ERROR = ABORT_STATEMENT and
    # ERROR_ON_COLUMN_COUNT_MISMATCH), and Bronze is meant to be those bytes.
    assert READ_OPTIONS["mode"] == "FAILFAST"


# --- the row-count check --------------------------------------------------


def test_check_counts_matches_per_period_not_per_table():
    entries = entries_for((Q2, "INFOTABLE", 100), (Q3, "INFOTABLE", 200))
    checks = check_counts(entries, {(Q2, "INFOTABLE"): 100, (Q3, "INFOTABLE"): 200})
    assert [check.status for check in checks] == ["MATCH", "MATCH"]
    assert mismatches(checks) == []


def test_check_counts_flags_a_short_load():
    entries = entries_for((Q3, "INFOTABLE", 1_301_988))
    checks = check_counts(entries, {(Q3, "INFOTABLE"): 1_301_900})
    assert checks[0].status == "DIFF"
    assert checks[0].diff == -88
    assert mismatches(checks) == checks


def test_check_counts_flags_a_period_loaded_twice():
    # The failure replaceWhere exists to prevent: re-running appends instead of
    # replacing, so the period holds double.
    entries = entries_for((Q3, "COVERPAGE", 5_641))
    checks = check_counts(entries, {(Q3, "COVERPAGE"): 11_282})
    assert checks[0].status == "DIFF"
    assert checks[0].diff == 5_641


def test_check_counts_will_not_skip_a_table_with_no_count():
    entries = entries_for((Q3, "INFOTABLE", 1), (Q3, "SUBMISSION", 1))
    with pytest.raises(KeyError, match="SUBMISSION"):
        check_counts(entries, {(Q3, "INFOTABLE"): 1})


def test_format_counts_reports_both_statuses_and_the_totals():
    checks = [
        CountCheck(period=Q3, table="INFOTABLE", expected_rows=1_301_988, actual_rows=1_301_988),
        CountCheck(period=Q3, table="SUBMISSION", expected_rows=5_641, actual_rows=5_640),
    ]
    report = format_counts(checks)
    assert "1,301,988" in report
    assert "MATCH" in report and "DIFF" in report
    assert "-1" in report
    assert "2 table(s), 1,307,628 rows, 1 MATCH, 1 DIFF" in report


def test_format_counts_handles_nothing_loaded():
    assert format_counts([]) == "0 table(s) loaded"


# --- the dry-run plan -----------------------------------------------------


def test_load_plan_shows_every_hop_of_one_table():
    entries = entries_for((Q3, "INFOTABLE", 1_301_988))
    row = load_plan(entries, "workspace", "bronze", "/Volumes/workspace/bronze/staged13f")[0]
    assert row == {
        "period": Q3,
        "table": "INFOTABLE",
        "gcs_object": "staged/13f/{}/INFOTABLE.tsv.gz".format(Q3),
        "volume_file": "/Volumes/workspace/bronze/staged13f/{}/INFOTABLE.tsv.gz".format(Q3),
        "delta_table": "workspace.bronze.thirteenf_infotable",
        "manifest_rows": "1301988",
    }
