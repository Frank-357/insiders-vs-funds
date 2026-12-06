"""CLO-47: 05_mart.sql dates filings by their public date, so live-feed filings (no filing_date yet) get
versions, surrogate keys and a place in the 4/A chain (Frank, Linear CLO-61, 12/1).

Public date = filing_date, otherwise the New York date of accepted_at_utc (the rule of
ingestion/form4/load.py). STAGING keeps both columns as Cloud SQL has them.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MART = (ROOT / "snowflake" / "05_mart.sql").read_text(encoding="utf-8")
CODE = "\n".join(line.split("--", 1)[0] for line in MART.splitlines())

PUBLIC_DATE = "COALESCE(filing_date, CONVERT_TIMEZONE('UTC', 'America/New_York', accepted_at_utc)::DATE) AS public_date"
USERS = ["DIM_COMPANY", "DIM_INSIDER", "FACT_INSIDER_TXN", "BRIDGE_FILING_OWNER"]


def _body(table: str) -> str:
    return re.search(rf"CREATE OR REPLACE TEMPORARY TABLE {table} AS\n(.*?);\n", CODE, re.S).group(1)


def test_public_date_is_defined_once_before_its_users():
    assert CODE.count("CREATE OR REPLACE TEMPORARY TABLE FILING_PUBLIC_DATE AS") == 1
    body = " ".join(_body("FILING_PUBLIC_DATE").split())
    assert body == f"SELECT accession, {PUBLIC_DATE} FROM INSIDERS.STAGING.FILING"
    first = CODE.index("CREATE OR REPLACE TEMPORARY TABLE FILING_PUBLIC_DATE AS")
    assert all(first < CODE.index(f"CREATE OR REPLACE TEMPORARY TABLE {t}_NEW AS") for t in USERS)


def test_versions_joins_and_chain_use_the_public_date():
    for table in USERS:
        body = _body(f"{table}_NEW")
        assert "FILING_PUBLIC_DATE" in body, table
        # no filter, partition, order or join on STAGING's filing_date is left
        assert not re.search(r"filing_date IS NOT NULL", body), table
        assert not re.search(r"(PARTITION BY|ORDER BY)[^)]*\bfiling_date\b", body), table
        assert not re.search(r"\bf\.filing_date\s*[<>]=?", body), table
    for dim in ["DIM_COMPANY", "DIM_INSIDER"]:
        body = _body(f"{dim}_NEW")
        assert "public_date AS valid_from" in body, dim
        assert re.search(r"MD5\(\w+ \|\| '\|' \|\| TO_VARCHAR\(public_date\)\) AS \w+_sk", body), dim
    fact = _body("FACT_INSIDER_TXN_NEW")
    assert "p.public_date >= c.valid_from AND p.public_date < c.valid_to" in fact
    assert "COALESCE(rp.public_date, p.public_date) AS root_filing_date" in fact
    assert "LEFT JOIN FILING_PUBLIC_DATE rp ON rp.accession = ch.root_accession" in fact
    assert "ch.next_public_date AS superseded_filing_date" in fact
    assert "IFF(f.document_type LIKE '%/A', f.date_of_original_submission, p.public_date)" in fact
    bridge = _body("BRIDGE_FILING_OWNER_NEW")
    assert "p.public_date >= i.valid_from AND p.public_date < i.valid_to" in bridge


def test_fact_filing_date_is_the_public_date():
    # Frank, PR #75 review (12/2): the fact's filing_date is the public date, so a live line has one and
    # 06, 15 and app/queries.py need no public-date rule of their own. STAGING.FILING keeps the original.
    fact = _body("FACT_INSIDER_TXN_NEW")
    assert re.search(r"t\.transaction_date, p\.public_date AS filing_date, f\.accepted_at_utc,", fact)
    assert not re.search(r"\bf\.filing_date\b", fact)


def test_windows_order_by_the_public_date():
    # Frank, PR #75 reviews (12/3, 12/4): the checks above still pass when one window of the 4/A chain,
    # or a dimension's LAG / LEAD, stops ordering by the public date. These pin the ORDER BY.
    chain = re.search(r"\bchain AS \((.*?)\n\), fn AS", _body("FACT_INSIDER_TXN_NEW"), re.S).group(1)
    assert re.findall(r"OVER \(([^)]*)\)", chain) == ["PARTITION BY family ORDER BY is_amend, public_date, accession"] * 4
    for dim, key in [("DIM_COMPANY", "cik"), ("DIM_INSIDER", "owner_cik")]:
        body = _body(f"{dim}_NEW")
        assert len(re.findall(r"\b(?:LAG|LEAD)\(", body)) == 2, dim
        # windows partitioned by the key alone: the LAG that starts a version and the LEAD that ends it
        assert re.findall(rf"OVER \(PARTITION BY {key} ([^)]*)\)", body) == ["ORDER BY public_date"] * 2, dim
