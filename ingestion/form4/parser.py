"""Parse SEC Form 4 (and 3/5, same schema) ownership XML into Python objects.

Usage:
    from ingestion.form4.parser import parse_form4
    doc = parse_form4(xml_bytes, accession="0001654737-26-000015")
    doc.issuer_cik, doc.aff10b5_one, doc.transactions[0].code, doc.to_rows()

Conventions (team data contract): CIK = 10-digit zero-padded string; dates = ISO
"YYYY-MM-DD" strings; numbers = Decimal (exact; None when absent); booleans None when
the filing does not say (e.g. aff10b5One before April 2023).

Schema notes learned from real filings (X0306 → X0508 → X0609):
  * most leaf values are wrapped in <value>; footnote refs (<footnoteId id="F1"/>) can
    sit inside any field, sometimes instead of a value (e.g. price "see footnote");
  * booleans appear as 0/1 and as true/false;
  * <aff10b5One> (Rule 10b5-1 checkbox) exists only from X0508 (April 2023) on;
  * 4/A amendments carry <dateOfOriginalSubmission>;
  * some old filings append a timezone to dates ("2015-11-09-05:00").
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation

__all__ = ["Form4", "ReportingOwner", "Row", "Form4ParseError", "parse_form4"]

SUPPORTED_TYPES = {"3", "3/A", "4", "4/A", "5", "5/A"}


class Form4ParseError(ValueError):
    """Raised when the XML is not an ownershipDocument we can read."""


@dataclass
class ReportingOwner:
    cik: str | None
    name: str | None
    is_director: bool
    is_officer: bool
    is_ten_percent_owner: bool
    is_other: bool
    officer_title: str | None
    other_text: str | None


@dataclass
class Row:
    """One line of Table I (non-derivative) or Table II (derivative)."""
    table: str                      # "non_derivative" | "derivative"
    is_holding: bool                # True = holding line, no transaction
    security_title: str | None
    transaction_date: str | None
    deemed_execution_date: str | None
    code: str | None                # S, P, F, G, M, A, D, C, J, ...
    form_type: str | None           # transactionFormType (usually "4")
    equity_swap: bool | None
    timeliness: str | None          # E = early, L = late, None = on time
    shares: Decimal | None
    price: Decimal | None
    acquired_disposed: str | None   # A | D
    shares_after: Decimal | None    # sharesOwnedFollowingTransaction
    value_after: Decimal | None     # valueOwnedFollowingTransaction (rare)
    direct_indirect: str | None     # D | I
    nature_of_ownership: str | None
    # Table II only
    conversion_or_exercise_price: Decimal | None = None
    exercise_date: str | None = None
    expiration_date: str | None = None
    underlying_title: str | None = None
    underlying_shares: Decimal | None = None
    footnote_ids: list[str] = field(default_factory=list)
    price_footnote_ids: list[str] = field(default_factory=list)


@dataclass
class Form4:
    accession: str | None
    schema_version: str | None
    document_type: str
    period_of_report: str | None
    date_of_original_submission: str | None   # set on amendments (4/A)
    not_subject_to_section16: bool | None
    aff10b5_one: bool | None                  # Rule 10b5-1 plan checkbox (2023-04+)
    issuer_cik: str | None
    issuer_name: str | None
    issuer_ticker: str | None
    owners: list[ReportingOwner]
    transactions: list[Row]
    holdings: list[Row]
    footnotes: dict[str, str]
    remarks: str | None
    signature_name: str | None
    signature_date: str | None

    @property
    def is_amendment(self) -> bool:
        return self.document_type.endswith("/A")

    @property
    def mentions_10b5_1(self) -> bool:
        """True if footnotes/remarks *mention* Rule 10b5-1 (useful before the checkbox existed).

        Only "mentioned": it is also True for "... NOT pursuant to a Rule 10b5-1 plan". Treat it as
        a hint for pre-2023 filings, not as the plan flag (CLO-70 decides how to use it)."""
        text = " ".join(self.footnotes.values()) + " " + (self.remarks or "")
        return bool(re.search(r"10b5\s*-\s*1", text, re.I))

    def to_rows(self) -> list[dict]:
        """Flat records, one per transaction line, with filing-level columns repeated.

        Owner columns describe the first reporting owner; `n_owners` tells when there are
        more (joint filings: same transactions reported by several owners).
        """
        o = self.owners[0] if self.owners else None
        base = {
            "accession": self.accession, "document_type": self.document_type,
            "period_of_report": self.period_of_report, "issuer_cik": self.issuer_cik,
            "issuer_ticker": self.issuer_ticker, "aff10b5_one": self.aff10b5_one,
            "owner_cik": o.cik if o else None, "owner_name": o.name if o else None,
            "is_director": o.is_director if o else None, "is_officer": o.is_officer if o else None,
            "is_ten_percent_owner": o.is_ten_percent_owner if o else None,
            "officer_title": o.officer_title if o else None, "n_owners": len(self.owners),
        }
        out = []
        for i, r in enumerate(self.transactions):
            d = asdict(r)
            d["footnote_ids"] = ",".join(r.footnote_ids)
            d["price_footnote_ids"] = ",".join(r.price_footnote_ids)
            out.append({**base, "line": i, **d})
        return out


# ----------------------------------------------------------------- helpers


def _strip_ns(root: ET.Element) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]


def _text(el: ET.Element | None) -> str | None:
    if el is None:
        return None
    v = el.find("value")
    t = (v.text if v is not None else el.text) or ""
    t = t.strip()
    return t or None


def _get(el: ET.Element | None, path: str) -> str | None:
    return _text(el.find(path)) if el is not None else None


def _bool(s: str | None) -> bool | None:
    if s is None:
        return None
    s = s.strip().lower()
    if s in ("1", "true", "y", "yes"):
        return True
    if s in ("0", "false", "n", "no"):
        return False
    return None


def _num(s: str | None) -> Decimal | None:
    if s is None:
        return None
    s = s.replace(",", "").replace("$", "").strip()
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _date(s: str | None) -> str | None:
    if s is None:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else None


def _cik(s: str | None) -> str | None:
    if s is None:
        return None
    s = re.sub(r"\D", "", s)
    return s.zfill(10) if s else None


def _footnote_ids(el: ET.Element | None) -> list[str]:
    if el is None:
        return []
    return sorted({f.get("id") for f in el.iter("footnoteId") if f.get("id")},
                  key=lambda x: (len(x), x))


def _row(el: ET.Element, table: str, is_holding: bool) -> Row:
    amounts = el.find("transactionAmounts")
    coding = el.find("transactionCoding")
    under = el.find("underlyingSecurity")
    post = el.find("postTransactionAmounts")
    nature = el.find("ownershipNature")
    price_el = amounts.find("transactionPricePerShare") if amounts is not None else None
    return Row(
        table=table,
        is_holding=is_holding,
        security_title=_get(el, "securityTitle"),
        transaction_date=_date(_get(el, "transactionDate")),
        deemed_execution_date=_date(_get(el, "deemedExecutionDate")),
        code=_get(coding, "transactionCode"),
        form_type=_get(coding, "transactionFormType"),
        equity_swap=_bool(_get(coding, "equitySwapInvolved")),
        timeliness=_get(el, "transactionTimeliness"),
        shares=_num(_get(amounts, "transactionShares")),
        price=_num(_text(price_el)),
        acquired_disposed=_get(amounts, "transactionAcquiredDisposedCode"),
        shares_after=_num(_get(post, "sharesOwnedFollowingTransaction")),
        value_after=_num(_get(post, "valueOwnedFollowingTransaction")),
        direct_indirect=_get(nature, "directOrIndirectOwnership"),
        nature_of_ownership=_get(nature, "natureOfOwnership"),
        conversion_or_exercise_price=_num(_get(el, "conversionOrExercisePrice")),
        exercise_date=_date(_get(el, "exerciseDate")),
        expiration_date=_date(_get(el, "expirationDate")),
        underlying_title=_get(under, "underlyingSecurityTitle"),
        underlying_shares=_num(_get(under, "underlyingSecurityShares")),
        footnote_ids=_footnote_ids(el),
        price_footnote_ids=_footnote_ids(price_el),
    )


# ----------------------------------------------------------------- main


def parse_form4(xml: bytes | str, accession: str | None = None) -> Form4:
    # str goes to ElementTree as-is (re-encoding to UTF-8 would garble a document that
    # declares ISO-8859-1); leading whitespace before <?xml is not allowed, so strip it.
    try:
        root = ET.fromstring(xml.lstrip())
    except ET.ParseError as e:
        raise Form4ParseError(f"not well-formed XML: {e}") from e
    _strip_ns(root)
    if root.tag != "ownershipDocument":
        raise Form4ParseError(f"root is <{root.tag}>, expected <ownershipDocument>")
    doc_type = (root.findtext("documentType") or "").strip()
    if doc_type not in SUPPORTED_TYPES:
        raise Form4ParseError(f"unsupported documentType {doc_type!r}")

    owners = []
    for o in root.findall("reportingOwner"):
        rel = o.find("reportingOwnerRelationship")
        owners.append(ReportingOwner(
            cik=_cik(_get(o, "reportingOwnerId/rptOwnerCik")),
            name=_get(o, "reportingOwnerId/rptOwnerName"),
            is_director=bool(_bool(_get(rel, "isDirector"))),
            is_officer=bool(_bool(_get(rel, "isOfficer"))),
            is_ten_percent_owner=bool(_bool(_get(rel, "isTenPercentOwner"))),
            is_other=bool(_bool(_get(rel, "isOther"))),
            officer_title=_get(rel, "officerTitle"),
            other_text=_get(rel, "otherText"),
        ))

    tx, hold = [], []
    for el in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        tx.append(_row(el, "non_derivative", False))
    for el in root.findall("derivativeTable/derivativeTransaction"):
        tx.append(_row(el, "derivative", False))
    for el in root.findall("nonDerivativeTable/nonDerivativeHolding"):
        hold.append(_row(el, "non_derivative", True))
    for el in root.findall("derivativeTable/derivativeHolding"):
        hold.append(_row(el, "derivative", True))

    footnotes = {}
    for f in root.findall("footnotes/footnote"):
        fid = f.get("id")
        if fid:
            footnotes[fid] = " ".join("".join(f.itertext()).split())

    return Form4(
        accession=accession,
        schema_version=_get(root, "schemaVersion"),
        document_type=doc_type,
        period_of_report=_date(_get(root, "periodOfReport")),
        date_of_original_submission=_date(_get(root, "dateOfOriginalSubmission")),
        not_subject_to_section16=_bool(_get(root, "notSubjectToSection16")),
        aff10b5_one=_bool(_get(root, "aff10b5One")),
        issuer_cik=_cik(_get(root, "issuer/issuerCik")),
        issuer_name=_get(root, "issuer/issuerName"),
        issuer_ticker=(_get(root, "issuer/issuerTradingSymbol") or "").upper() or None,
        owners=owners,
        transactions=tx,
        holdings=hold,
        footnotes=footnotes,
        remarks=_get(root, "remarks"),
        signature_name=_get(root, "ownerSignature/signatureName"),
        signature_date=_date(_get(root, "ownerSignature/signatureDate")),
    )
