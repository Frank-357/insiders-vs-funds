"""Tests for ingestion/sec_stage.py (CLO-37)."""

import gzip
import io
import zipfile

import pytest

from ingestion.sec_stage import (
    convert_member,
    convert_to_gzip,
    select_members,
    staged_path,
    table_members,
    table_name,
    zips_for_period,
)

# The shape of a Form 3/4/5 zip: tables plus the two documentation files that
# SEC ships inside every archive.
ZIP_NAMES = [
    "SUBMISSION.tsv",
    "REPORTINGOWNER.tsv",
    "NONDERIV_TRANS.tsv",
    "FORM_345_metadata.json",
    "FORM_345_readme.htm",
]

SUBMISSION = (
    b"ACCESSION_NUMBER\tFILING_DATE\tISSUERCIK\n"
    b"0001393311-25-000124\t31-JUL-2025\t0000320193\n"
    b"0001437749-25-024154\t31-JUL-2025\t0002058758\n"
)


def make_zip(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    buffer.seek(0)
    return buffer


def test_table_members_keeps_only_tsv_and_sorts_them():
    assert table_members(ZIP_NAMES) == [
        "NONDERIV_TRANS.tsv",
        "REPORTINGOWNER.tsv",
        "SUBMISSION.tsv",
    ]


def test_table_members_ignores_directories_and_archive_noise():
    names = ["__MACOSX/SUBMISSION.tsv", "nested/", ".hidden.tsv", "SUBMISSION.tsv"]
    assert table_members(names) == ["SUBMISSION.tsv"]


def test_table_name_strips_the_suffix():
    assert table_name("SUBMISSION.tsv") == "SUBMISSION"
    assert table_name("nested/infotable.tsv") == "INFOTABLE"


def test_staged_path_follows_the_handover_layout():
    assert (
        staged_path("form345", "2025q3", "SUBMISSION")
        == "staged/form345/2025q3/SUBMISSION.tsv.gz"
    )
    assert (
        staged_path("13f", "01jun2025-31aug2025", "INFOTABLE")
        == "staged/13f/01jun2025-31aug2025/INFOTABLE.tsv.gz"
    )


def test_select_members_defaults_to_every_table():
    members = table_members(ZIP_NAMES)
    assert select_members(members, None) == members
    assert select_members(members, []) == members


def test_select_members_filters_case_insensitively():
    members = table_members(ZIP_NAMES)
    assert select_members(members, ["submission"]) == ["SUBMISSION.tsv"]


def test_select_members_rejects_a_table_the_zip_does_not_have():
    # Staging nothing would look like success and leave CLO-59 with no file.
    with pytest.raises(KeyError) as excinfo:
        select_members(table_members(ZIP_NAMES), ["SUMMARYPAGE"])
    assert "SUMMARYPAGE" in str(excinfo.value)


def test_convert_member_counts_data_rows_not_the_header():
    out = io.BytesIO()
    stats = convert_member(io.BytesIO(SUBMISSION), out)
    assert stats.rows == 2
    assert stats.columns == 3
    assert stats.ragged_rows == 0
    assert stats.raw_bytes == len(SUBMISSION)
    assert out.getvalue() == SUBMISSION


def test_convert_member_passes_the_bytes_through_unchanged():
    # Empty fields, a trailing tab and a non-ASCII name all have to survive:
    # the only transformation this script makes is the gzip wrapper.
    body = "A\tB\tC\nx\t\tBeyoncé Inc\ny\tz\t\n".encode("utf-8")
    out = io.BytesIO()
    stats = convert_member(io.BytesIO(body), out)
    assert out.getvalue() == body
    assert stats.rows == 2
    assert stats.ragged_rows == 0


def test_convert_member_flags_rows_with_the_wrong_field_count():
    body = b"A\tB\tC\nok\t1\t2\nbroken\t1\n"
    stats = convert_member(io.BytesIO(body), io.BytesIO())
    assert stats.rows == 2
    assert stats.ragged_rows == 1


def test_convert_member_handles_a_file_with_no_trailing_newline():
    body = b"A\tB\nlast\trow"
    stats = convert_member(io.BytesIO(body), io.BytesIO())
    assert stats.rows == 1
    assert stats.raw_bytes == len(body)


def test_convert_member_rejects_an_empty_member():
    with pytest.raises(ValueError):
        convert_member(io.BytesIO(b""), io.BytesIO())


def test_convert_to_gzip_roundtrips_and_reports_the_gzip_size(tmp_path):
    with zipfile.ZipFile(make_zip({"SUBMISSION.tsv": SUBMISSION})) as archive:
        destination = tmp_path / "SUBMISSION.tsv.gz"
        stats, gz_bytes, sha256 = convert_to_gzip(archive, "SUBMISSION.tsv", destination)

    assert gzip.decompress(destination.read_bytes()) == SUBMISSION
    assert stats.rows == 2
    assert gz_bytes == destination.stat().st_size
    assert len(sha256) == 64


def test_convert_to_gzip_is_byte_identical_between_runs(tmp_path):
    # No timestamp in the gzip header, so re-staging the same member twice
    # produces the same sha256 and a mismatch means the data really changed.
    digests = []
    for index in range(2):
        with zipfile.ZipFile(make_zip({"SUBMISSION.tsv": SUBMISSION})) as archive:
            _, _, sha256 = convert_to_gzip(
                archive, "SUBMISSION.tsv", tmp_path / "out{}.gz".format(index)
            )
            digests.append(sha256)
    assert digests[0] == digests[1]


def test_convert_to_gzip_stops_when_the_zip_disagrees_about_the_size(tmp_path):
    buffer = make_zip({"SUBMISSION.tsv": SUBMISSION})
    with zipfile.ZipFile(buffer) as archive:
        archive.getinfo("SUBMISSION.tsv").file_size += 1
        with pytest.raises(RuntimeError) as excinfo:
            convert_to_gzip(archive, "SUBMISSION.tsv", tmp_path / "out.gz")
    assert "SUBMISSION.tsv" in str(excinfo.value)


RAW_MANIFEST = [
    {"period": "2025q3", "filename": "2025q3_form345.zip", "gcs_uri": "gs://b/raw/form345/2025q3/2025q3_form345.zip"},
    {"period": "2025q4", "filename": "2025q4_form345.zip", "gcs_uri": "gs://b/raw/form345/2025q4/2025q4_form345.zip"},
    {"period": "_docs", "filename": "readme.pdf", "gcs_uri": "gs://b/raw/form345/_docs/readme.pdf"},
]


def test_zips_for_period_finds_the_zip_and_skips_the_docs():
    assert zips_for_period(RAW_MANIFEST, "2025q3") == [RAW_MANIFEST[0]]
    with pytest.raises(KeyError):
        zips_for_period(RAW_MANIFEST, "_docs")


def test_zips_for_period_lists_what_is_available_when_a_period_is_missing():
    with pytest.raises(KeyError) as excinfo:
        zips_for_period(RAW_MANIFEST, "2024q4")
    message = str(excinfo.value)
    assert "2025q3" in message and "2025q4" in message
