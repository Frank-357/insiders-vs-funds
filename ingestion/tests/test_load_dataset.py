"""CLO-47: ingestion.form4.load_dataset maps SEC data set rows to Form4 objects (no database)."""
import io
import zipfile
from decimal import Decimal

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
