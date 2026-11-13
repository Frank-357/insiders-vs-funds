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


# --- One period, one zip (CLO-110) -----------------------------------------


def test_zips_for_period_refuses_two_zips_for_the_same_period():
    # The staged manifest is keyed by period/TABLE, so a second zip would be staged
    # over the first one's objects and then skipped as "already staged".
    records = RAW_MANIFEST + [
        {"period": "2025q3", "filename": "2025q3_form345_corrected.zip", "sha256": "ff"}
    ]
    with pytest.raises(ValueError) as excinfo:
        zips_for_period(records, "2025q3")
    message = str(excinfo.value)
    assert "2025q3_form345.zip" in message and "2025q3_form345_corrected.zip" in message


# --- The re-runnable part (CLO-110) ----------------------------------------
#
# stage_zip / already_staged / StagedManifest had no tests, and this is where
# "a second run stages nothing" is decided.

import json  # noqa: E402
from pathlib import Path  # noqa: E402

from ingestion.sec_stage import (  # noqa: E402
    StagedEntry,
    StagedManifest,
    already_staged,
    stage_zip,
)


def make_entry(**over):
    fields = dict(
        source="form345",
        period="2025q3",
        table="SUBMISSION",
        rows=2,
        columns=3,
        ragged_rows=0,
        raw_bytes=len(SUBMISSION),
        gz_bytes=120,
        sha256="staged-sha",
        source_zip="gs://b/raw/form345/2025q3/2025q3_form345.zip",
        staged_at_utc="2026-11-13T00:00:00+00:00",
        gcs_uri="gs://b/staged/form345/2025q3/SUBMISSION.tsv.gz",
        source_sha256="zip-sha",
    )
    fields.update(over)
    return StagedEntry(**fields)


class FakeBlob:
    def __init__(self, bucket, name):
        self.bucket = bucket
        self.name = name
        self.size = bucket.sizes.get(name)

    def exists(self):
        return self.name in self.bucket.texts

    def download_as_text(self):
        return self.bucket.texts[self.name]

    def upload_from_string(self, text, content_type=None):
        self.bucket.texts[self.name] = text

    def upload_from_filename(self, path, content_type=None):
        self.bucket.uploaded.append(self.name)
        self.bucket.sizes[self.name] = Path(path).stat().st_size

    def download_to_filename(self, path):
        Path(path).write_bytes(self.bucket.blobs[self.name])


class FakeBucket:
    name = "b"

    def __init__(self, blobs=None, sizes=None, texts=None):
        self.blobs = blobs or {}
        self.sizes = sizes or {}
        self.texts = texts or {}
        self.uploaded = []

    def blob(self, name):
        return FakeBlob(self, name)

    def get_blob(self, name):
        if name in self.sizes or name in self.blobs:
            return FakeBlob(self, name)
        return None


STAGED_OBJECT = "staged/form345/2025q3/SUBMISSION.tsv.gz"


def manifest_with(entry):
    bucket = FakeBucket()
    manifest = StagedManifest(bucket, "form345")
    manifest.add(entry)
    return bucket, manifest


def test_already_staged_is_true_when_gcs_and_the_manifest_agree():
    entry = make_entry()
    bucket, manifest = manifest_with(entry)
    bucket.sizes[STAGED_OBJECT] = entry.gz_bytes
    assert already_staged(bucket, manifest, "2025q3", "SUBMISSION", "zip-sha") is True


def test_already_staged_is_false_when_the_object_is_gone():
    bucket, manifest = manifest_with(make_entry())
    assert already_staged(bucket, manifest, "2025q3", "SUBMISSION", "zip-sha") is False


def test_already_staged_is_false_when_the_size_disagrees():
    entry = make_entry()
    bucket, manifest = manifest_with(entry)
    bucket.sizes[STAGED_OBJECT] = entry.gz_bytes + 1
    assert already_staged(bucket, manifest, "2025q3", "SUBMISSION", "zip-sha") is False


def test_already_staged_is_false_when_the_raw_zip_was_re_downloaded():
    entry = make_entry()
    bucket, manifest = manifest_with(entry)
    bucket.sizes[STAGED_OBJECT] = entry.gz_bytes          # the staged object is intact
    assert already_staged(bucket, manifest, "2025q3", "SUBMISSION", "a-different-sha") is False


def test_already_staged_falls_back_to_the_size_check_for_older_entries():
    # Entries written before source_sha256 existed must not all re-stage.
    entry = make_entry(source_sha256="")
    bucket, manifest = manifest_with(entry)
    bucket.sizes[STAGED_OBJECT] = entry.gz_bytes
    assert already_staged(bucket, manifest, "2025q3", "SUBMISSION", "any-sha") is True


def test_staged_manifest_reloads_a_line_written_without_source_sha256():
    old_line = json.dumps({
        k: v for k, v in make_entry().__dict__.items() if k != "source_sha256"
    })
    bucket = FakeBucket(texts={"manifests/staged_form345.jsonl": old_line})
    manifest = StagedManifest(bucket, "form345")
    manifest.load()
    assert manifest.get("2025q3", "SUBMISSION").source_sha256 == ""


def test_staged_manifest_round_trips_through_gcs():
    bucket = FakeBucket()
    manifest = StagedManifest(bucket, "form345")
    manifest.add(make_entry())
    manifest.save()

    reloaded = StagedManifest(bucket, "form345")
    reloaded.load()
    assert reloaded.get("2025q3", "SUBMISSION").source_sha256 == "zip-sha"


def raw_zip_bytes():
    return make_zip({"SUBMISSION.tsv": SUBMISSION, "FORM_345_readme.htm": b"<html>"}).getvalue()


def test_stage_zip_uploads_the_table_and_records_the_zip_sha(tmp_path):
    raw = "raw/form345/2025q3/2025q3_form345.zip"
    bucket = FakeBucket(blobs={raw: raw_zip_bytes()}, sizes={raw: len(raw_zip_bytes())})
    manifest = StagedManifest(bucket, "form345")
    record = {"period": "2025q3", "filename": "2025q3_form345.zip", "sha256": "zip-sha"}

    staged = stage_zip(bucket, manifest, "form345", "2025q3", record, None, False, tmp_path)

    assert [e.table for e in staged] == ["SUBMISSION"]
    assert staged[0].rows == 2
    assert staged[0].source_sha256 == "zip-sha"
    assert bucket.uploaded == [STAGED_OBJECT]
    assert not list(tmp_path.iterdir())                    # temp files cleaned up


def test_stage_zip_stages_nothing_on_a_second_run(tmp_path):
    raw = "raw/form345/2025q3/2025q3_form345.zip"
    bucket = FakeBucket(blobs={raw: raw_zip_bytes()}, sizes={raw: len(raw_zip_bytes())})
    manifest = StagedManifest(bucket, "form345")
    record = {"period": "2025q3", "filename": "2025q3_form345.zip", "sha256": "zip-sha"}

    stage_zip(bucket, manifest, "form345", "2025q3", record, None, False, tmp_path)
    bucket.uploaded.clear()
    again = stage_zip(bucket, manifest, "form345", "2025q3", record, None, False, tmp_path)

    assert again == []
    assert bucket.uploaded == []


def test_stage_zip_restages_when_the_raw_zip_changed(tmp_path):
    raw = "raw/form345/2025q3/2025q3_form345.zip"
    bucket = FakeBucket(blobs={raw: raw_zip_bytes()}, sizes={raw: len(raw_zip_bytes())})
    manifest = StagedManifest(bucket, "form345")
    record = {"period": "2025q3", "filename": "2025q3_form345.zip", "sha256": "zip-sha"}
    stage_zip(bucket, manifest, "form345", "2025q3", record, None, False, tmp_path)
    bucket.uploaded.clear()

    record = dict(record, sha256="re-downloaded-sha")
    again = stage_zip(bucket, manifest, "form345", "2025q3", record, None, False, tmp_path)

    assert [e.table for e in again] == ["SUBMISSION"]
    assert bucket.uploaded == [STAGED_OBJECT]
