"""Tests for ingestion.form4.check_vs_dataset (review of PR #3)."""
import io
import zipfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

from ingestion.form4.check_vs_dataset import classify, read

FX = Path(__file__).parent / "fixtures" / "form4"


def _zip(files: dict) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    buf.seek(0)
    return zipfile.ZipFile(buf)


def test_read_matches_whole_file_name():
    # NONDERIV_TRANS.tsv comes first and also ends with "DERIV_TRANS.TSV"
    z = _zip({"NONDERIV_TRANS.tsv": "ACCESSION_NUMBER\tWHICH\na\tnonderiv\n",
              "DERIV_TRANS.tsv": "ACCESSION_NUMBER\tWHICH\na\tderiv\n"})
    assert read(z, "DERIV_TRANS.TSV").WHICH.iat[0] == "deriv"
    assert read(z, "NONDERIV_TRANS.TSV").WHICH.iat[0] == "nonderiv"


def test_parse_failure_counts_as_mismatch():
    status, _ = classify(b"<ownershipDocument><broken>", "x", {}, {})
    assert status == "PARSE-ERROR"


def test_match_and_diff():
    acc = "0001437749-26-035218"  # PKBK: Table I M 660 + F 213, Table II M 660
    content = (FX / f"{acc}.xml").read_bytes()
    nd = {acc: (2, Counter({"M": 1, "F": 1}), Decimal("873"))}
    dv = {acc: (1, Counter({"M": 1}), Decimal("660"))}
    assert classify(content, acc, nd, dv)[0] == "MATCH"
    assert classify(content, acc, nd, {})[0] == "DIFF"
