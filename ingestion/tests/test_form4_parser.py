"""Unit tests for ingestion.form4.parser on 22 real EDGAR Form 4 filings.

Fixtures (tests/fixtures/form4/<accession>.xml) cover: schemas X0306 (2015-2022),
X0508, X0609; codes A C D F G J M P S; Table I and II; holdings; a 4/A; 7 joint
owners; 21 lines; 10b5-1 flag as 0/1, true/false and absent; price only in a footnote.
"""
import re
from decimal import Decimal
from pathlib import Path

import pytest

from ingestion.form4 import Form4ParseError, parse_form4

FX = Path(__file__).parent / "fixtures" / "form4"
FILES = sorted(FX.glob("*.xml"))


def load(acc):
    return parse_form4((FX / f"{acc}.xml").read_bytes(), accession=acc)


def test_fixture_count():
    assert len(FILES) >= 20


# ------------------------------------------------------------ invariants, every file

@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_invariants(path):
    d = parse_form4(path.read_bytes(), accession=path.stem)
    assert d.document_type in {"4", "4/A"}
    assert re.fullmatch(r"\d{10}", d.issuer_cik)
    assert d.owners and all(re.fullmatch(r"\d{10}", o.cik) for o in d.owners)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.period_of_report)
    assert d.transactions, "every fixture has at least one transaction line"
    for r in d.transactions:
        assert r.table in {"non_derivative", "derivative"} and not r.is_holding
        assert r.code and re.fullmatch(r"[A-Z]", r.code)
        assert r.acquired_disposed in {"A", "D"}
        assert r.transaction_date is None or re.fullmatch(r"\d{4}-\d{2}-\d{2}", r.transaction_date)
        assert r.shares is None or r.shares >= 0
        assert r.direct_indirect in {"D", "I", None}
        # every footnote referenced by a line is defined in the filing
        assert set(r.footnote_ids) <= set(d.footnotes)
    for h in d.holdings:
        assert h.is_holding and h.code is None
    # the 10b5-1 checkbox exists from schema X0508 (April 2023) on
    if d.schema_version == "X0306":
        assert d.aff10b5_one is None
    else:
        assert d.aff10b5_one in (True, False)
    rows = d.to_rows()
    assert len(rows) == len(d.transactions)
    assert all(r["accession"] == path.stem and r["issuer_cik"] == d.issuer_cik for r in rows)


# ------------------------------------------------------------ hand-checked values

def test_option_exercise_and_tax_withholding():
    d = load("0001437749-26-035218")  # Parke Bancorp, COO: RSU vest M + tax F
    assert (d.issuer_cik, d.issuer_ticker) == ("0001315399", "PKBK")
    o = d.owners[0]
    assert o.is_officer and not o.is_director and o.officer_title == "Chief Operating Officer"
    m, f, deriv = d.transactions
    assert (m.code, m.shares, m.price, m.acquired_disposed, m.shares_after) == \
        ("M", Decimal("660"), Decimal("0"), "A", Decimal("1477"))
    assert (f.code, f.shares, f.price, f.acquired_disposed, f.shares_after) == \
        ("F", Decimal("213"), Decimal("32.51"), "D", Decimal("1264"))
    assert deriv.table == "derivative" and deriv.security_title == "Restricted Stock Units"
    assert deriv.conversion_or_exercise_price == Decimal("0") and deriv.underlying_shares == Decimal("660")
    assert len(d.holdings) == 2 and d.aff10b5_one is False


def test_open_market_sale_under_10b5_1_plan():
    d = load("0001654737-26-000015")  # Arlo CFO; XML lives under the filer-agent CIK path
    assert d.issuer_cik == "0001736946" and d.aff10b5_one is True and d.mentions_10b5_1
    (s,) = d.transactions
    assert (s.code, s.shares, s.price, s.acquired_disposed) == ("S", Decimal("33394"), Decimal("15.0286"), "D")
    assert s.price_footnote_ids == ["F2"]  # weighted-average price explained in a footnote


@pytest.mark.parametrize("acc,expected", [
    ("0001654737-26-000015", True),   # <aff10b5One>1</aff10b5One>
    ("0001193125-26-449144", True),   # <aff10b5One>true</aff10b5One>
    ("0001193125-26-449627", False),  # <aff10b5One>false</aff10b5One>
    ("0001437749-26-035218", False),  # <aff10b5One>0</aff10b5One>
    ("0001209191-15-079403", None),   # 2015: element does not exist
])
def test_10b5_1_checkbox_spellings(acc, expected):
    assert load(acc).aff10b5_one is expected


def test_open_market_purchase():
    d = load("0001193125-26-448980")  # director buy
    (p,) = d.transactions
    assert p.code == "P" and p.acquired_disposed == "A" and p.price == Decimal("9.1299")
    assert d.owners[0].is_director and not d.owners[0].is_officer


def test_amendment_4a():
    d = load("0000320193-22-000078")  # Apple CFO, 4/A
    assert d.document_type == "4/A" and d.is_amendment
    assert d.date_of_original_submission == "2022-08-19"
    assert d.aff10b5_one is None and d.mentions_10b5_1  # pre-checkbox: plan only in footnotes
    assert [(r.code, r.shares, r.price) for r in d.transactions] == [
        ("S", Decimal("66390"), Decimal("174.66")), ("S", Decimal("30345"), Decimal("175.60"))]


def test_old_schema_2015():
    d = load("0001209191-15-079403")  # Tim Cook, Apple
    assert d.schema_version == "X0306" and d.issuer_ticker == "AAPL"
    o = d.owners[0]
    assert o.name == "COOK TIMOTHY D" and o.is_director and o.is_officer
    (s,) = d.transactions
    assert (s.code, s.shares, s.price, s.shares_after) == ("S", Decimal("10000"), Decimal("120.81"), Decimal("1039598"))


def test_price_only_in_footnote():
    d = load("0000320193-19-000123")  # RSU vest: price given as footnote, no value
    m = d.transactions[0]
    assert m.code == "M" and m.price is None and m.price_footnote_ids == ["F1"]
    assert "F1" in d.footnotes and d.footnotes["F1"]


def test_joint_filing_seven_owners():
    d = load("0001231919-26-001540")
    assert len(d.owners) == 7 and d.owners[0].is_ten_percent_owner
    assert all(r.direct_indirect == "I" for r in d.transactions)
    assert d.to_rows()[0]["n_owners"] == 7


def test_many_lines_and_holding():
    d = load("0001225208-26-008733")  # ADP director, 21 sale lines
    assert len(d.transactions) == 21 and {r.code for r in d.transactions} == {"S"}
    assert len(d.holdings) == 1


def test_derivative_conversion():
    d = load("0002117905-26-000047")  # code C, Table II only
    assert [r.table for r in d.transactions] == ["derivative", "derivative"]
    assert {r.code for r in d.transactions} == {"C"}
    assert all(r.underlying_shares == Decimal("8217") for r in d.transactions)


def test_gift_and_disposition_to_issuer():
    assert {r.code for r in load("0001256944-26-000006").transactions} == {"G"}
    d = load("0001999371-26-024599")
    assert len(d.owners) == 2 and {r.code for r in d.transactions} == {"D"}


# ------------------------------------------------------------ edge cases (synthetic)

MINI = """<?xml version="1.0"?>
<ownershipDocument>
  <schemaVersion>X0306</schemaVersion>
  <documentType>{doc_type}</documentType>
  <periodOfReport>2015-11-09-05:00</periodOfReport>
  <issuer><issuerCik>320193</issuerCik><issuerName>Apple</issuerName>
          <issuerTradingSymbol>aapl</issuerTradingSymbol></issuer>
  <reportingOwner><reportingOwnerId><rptOwnerCik>1214156</rptOwnerCik></reportingOwnerId>
    <reportingOwnerRelationship><isDirector>true</isDirector></reportingOwnerRelationship></reportingOwner>
  <nonDerivativeTable><nonDerivativeTransaction>
    <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
    <transactionAmounts><transactionShares><value>1,000</value></transactionShares>
      <transactionPricePerShare><footnoteId id="F1"/></transactionPricePerShare>
      <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts>
  </nonDerivativeTransaction></nonDerivativeTable>
  <footnotes><footnote id="F1">Weighted
     average price.</footnote></footnotes>
</ownershipDocument>"""


def test_normalization():
    d = parse_form4(MINI.format(doc_type="4"))
    assert d.period_of_report == "2015-11-09"          # timezone suffix dropped
    assert d.issuer_cik == "0000320193" and d.issuer_ticker == "AAPL"
    assert d.owners[0].cik == "0001214156" and d.owners[0].is_director
    r = d.transactions[0]
    assert r.shares == Decimal("1000") and r.price is None and r.price_footnote_ids == ["F1"]
    assert d.footnotes["F1"] == "Weighted average price."  # whitespace collapsed


def test_rejects_other_documents():
    with pytest.raises(Form4ParseError):
        parse_form4(MINI.format(doc_type="10-K"))
    with pytest.raises(Form4ParseError):
        parse_form4("<edgarSubmission/>")
    with pytest.raises(Form4ParseError):
        parse_form4(b"<ownershipDocument><broken>")


# ------------------------------------------------------------ review fixes (PR #3)

def test_str_input_keeps_declared_encoding():
    xml = MINI.format(doc_type="4").replace('<?xml version="1.0"?>',
                                           "<?xml version='1.0' encoding='ISO-8859-1'?>")
    xml = xml.replace("<issuerName>Apple</issuerName>", "<issuerName>MÜLLER AG</issuerName>")
    assert parse_form4(xml).issuer_name == "MÜLLER AG"                      # str
    assert parse_form4(xml.encode("latin-1")).issuer_name == "MÜLLER AG"    # bytes


def test_leading_whitespace_before_declaration():
    xml = "\n  " + MINI.format(doc_type="4")
    assert parse_form4(xml).document_type == "4"
    assert parse_form4(xml.encode("utf-8")).document_type == "4"
