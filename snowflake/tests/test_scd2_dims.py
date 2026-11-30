"""CLO-62: SCD2 dimensions in 05_mart.sql.

The ticker cleanup of dim_company is applied here in Python with the patterns taken from the SQL
text, on tickers as they appear in the SEC data sets (2017q1-2025q4). The same cases return the same
values in Snowflake (checked 2026-11-30). Snowflake's REGEXP_REPLACE replaces every match, like re.sub.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MART = (ROOT / "snowflake" / "05_mart.sql").read_text(encoding="utf-8")


def _company_select() -> str:
    return re.search(r"CREATE OR REPLACE TEMPORARY TABLE DIM_COMPANY_NEW AS\n(.*?);\n", MART, re.S).group(1)


def _cleanup():
    sel = _company_select()
    m = re.search(r"TRIM\(REGEXP_REPLACE\(REGEXP_REPLACE\(REGEXP_REPLACE\(issuer_ticker_as_filed,\s*"
                  r"'([^']*)', ''\),\s*'([^']*)', ''\),\s*'([^']*)', ''\)\) AS ticker_clean", sel)
    assert m, "ticker cleanup not found"
    patterns = [re.compile(p) for p in m.groups()]
    placeholders = re.search(r"IFF\(ticker_clean IN \(([^)]*)\), NULL, ticker_clean\) AS ticker", sel).group(1)
    nulls = {v.strip().strip("'") for v in placeholders.split(",")}

    def clean(ticker):
        if ticker is None:
            return None
        for p in patterns:
            ticker = p.sub("", ticker)
        ticker = ticker.strip(" ")
        return None if ticker in nulls else ticker
    return clean


CASES = [
    # real tickers stay
    ("META", "META"), ("BRK.A", "BRK.A"), ("BF-B", "BF-B"), ("OTC", "OTC"),
    # exchange label in front or behind
    ("NYSE: KRC", "KRC"), ("NYSE:FLG", "FLG"), ("NYSE/TRN", "TRN"), ("(NYSE:FBC)", "FBC"), ("NASDAQ:RMR", "RMR"),
    ("ASX:CRN", "CRN"), ("OTC;RAKR", "RAKR"), ("NTIP-NYSE", "NTIP"), ("DYSL:OB", "DYSL"), ("NWIN(OB)", "NWIN"),
    ("VHAI OTC", "VHAI"),
    # brackets and quotes around it
    ("(SIRI)", "SIRI"), ("[EXFY]", "EXFY"), ('"OMEX"', "OMEX"), ("BTOC]", "BTOC"),
    # placeholders
    ("NONE", None), ("N/A", None), ("NA", None), ("N.A.", None), ("-", None), ("--", None), ("[NONE]", None),
    ("[N/A]", None), (None, None),
    # left as filed (lists of share classes, odd values)
    ("LEN, LEN.B", "LEN, LEN.B"), ("MOGA/MOGB", "MOGA/MOGB"), ("Z AND ZG", "Z AND ZG"), ("N O G", "N O G"),
    ("1314152", "1314152"),
]


@pytest.mark.parametrize("filed, expected", CASES)
def test_ticker_cleanup(filed, expected):
    assert _cleanup()(filed) == expected


@pytest.mark.parametrize("dim, key", [("DIM_COMPANY", "cik"), ("DIM_INSIDER", "owner_cik"), ("DIM_SECURITY", "cusip")])
def test_scd2_columns_and_version_rule(dim, key):
    sel = re.search(rf"CREATE OR REPLACE TEMPORARY TABLE {dim}_NEW AS\n(.*?);\n", MART, re.S).group(1)
    for col in ["valid_from", "valid_to", "is_current", "hash_diff"]:
        assert re.search(rf"\bAS {col}\b|\b{col},|\b{col}\n", sel), f"{dim}: no {col}"
    # A version starts when the tracked columns' hash differs from the row before it (per natural key) ...
    assert re.search(rf"QUALIFY LAG\(.*?\)\s+OVER \(PARTITION BY {key} ORDER BY \w+\) IS DISTINCT FROM hash_diff", sel, re.S)
    # ... ends where the next one starts (exclusive), and only the last one is current.
    assert re.search(rf"COALESCE\(LEAD\(\w+\) OVER \(PARTITION BY {key} ORDER BY \w+\), '9999-12-31'::DATE\) AS valid_to", sel)
    assert "valid_to = '9999-12-31'::DATE AS is_current" in sel


def test_company_versions_use_the_cleaned_ticker():
    sel = _company_select()
    assert "MD5(COALESCE(name_norm, '') || '|' || COALESCE(ticker, ''))" in sel
    daily = re.search(r"\), daily AS \((.*?)\), versions AS", sel, re.S).group(1)
    assert "FROM filed" in daily and "issuer_ticker_as_filed" not in daily


def test_security_recon_counts_cusips_not_rows():
    # With more than one id_map quarter a CUSIP can have several versions, so rows are not comparable.
    assert "SELECT 'DIM_SECURITY distinct cusip', (SELECT COUNT(DISTINCT cusip) FROM INSIDERS.MART.DIM_SECURITY)" in MART
