"""CLO-62: SCD2 dimensions in 05_mart.sql.

The ticker cleanup of dim_company is applied here in Python with the patterns taken from the SQL
text, on tickers as they appear in the SEC data sets (2017q1-2025q4). The same cases return the same
values in Snowflake (checked 2026-11-30). Snowflake's REGEXP_REPLACE replaces every match, like re.sub.
The pick of one filing per entity and day is evaluated the same way, from the ORDER BY of the daily
QUALIFY; those cases also return the same filing in Snowflake (checked 2026-12-01).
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


@pytest.mark.parametrize("dim", ["DIM_COMPANY", "DIM_INSIDER", "DIM_SECURITY"])
def test_scd2_columns(dim):
    sel = re.search(rf"CREATE OR REPLACE TEMPORARY TABLE {dim}_NEW AS\n(.*?);\n", MART, re.S).group(1)
    for col in ["valid_from", "valid_to", "is_current", "hash_diff"]:
        assert re.search(rf"\bAS {col}\b|\b{col},|\b{col}\n", sel), f"{dim}: no {col}"


# DIM_SECURITY also ends a version when its CUSIP leaves id_map (CLO-117): test_dim_security_end.py.
@pytest.mark.parametrize("dim, key", [("DIM_COMPANY", "cik"), ("DIM_INSIDER", "owner_cik")])
def test_scd2_version_rule(dim, key):
    sel = re.search(rf"CREATE OR REPLACE TEMPORARY TABLE {dim}_NEW AS\n(.*?);\n", MART, re.S).group(1)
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


def _select(dim: str) -> str:
    return re.search(rf"CREATE OR REPLACE TEMPORARY TABLE {dim}_NEW AS\n(.*?);\n", MART, re.S).group(1)


def _split_top(expr: str, sep: str) -> list:
    parts, depth, cur = [], 0, ""
    for ch in expr:
        depth += (ch == "(") - (ch == ")")
        if ch == sep and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return parts + [cur.strip()]


def _name_norm(dim: str):
    m = re.search(r"TRIM\(REGEXP_REPLACE\(REGEXP_REPLACE\(UPPER\([\w.]+\), '([^']*)', ''\), '([^']*)', ' '\)\) AS name_norm",
                  _select(dim))
    assert m, f"{dim}: name_norm not found"
    drop, spaces = (re.compile(p) for p in m.groups())
    return lambda name: None if name is None else spaces.sub(" ", drop.sub("", name.upper())).strip(" ")


def _missing(col: str, or_empty: bool):          # IFF(col IS NULL [OR col = ''], 1, 0)
    return lambda r: int(r[col] is None or (or_empty and r[col] == ""))


def _value(col: str):
    return lambda r: r[col]


def _plus(terms: list):
    return terms[0] if len(terms) == 1 else (lambda r: sum(t(r) for t in terms))


def _day_pick(dim: str, key: str):
    """The daily QUALIFY as a function: the rows of one key and filing day -> the row kept."""
    daily = re.search(r"daily AS \((.*?)\n\), versions AS", _select(dim), re.S).group(1)
    m = re.search(r"QUALIFY ROW_NUMBER\(\) OVER \(PARTITION BY (.*?)\s+ORDER BY (.*)\) = 1$", daily.strip(), re.S)
    assert m, f"{dim}: no per-day QUALIFY"
    assert [c.split(".")[-1] for c in _split_top(m.group(1), ",")] == [key, "public_date"]
    order = []
    for item in _split_top(" ".join(m.group(2).split()), ","):
        desc = item.endswith(" DESC")
        terms = []
        for term in _split_top(item[:-len(" DESC")] if desc else item, "+"):
            missing = re.fullmatch(r"IFF\((\w+) IS NULL( OR \1 = '')?, 1, 0\)", term)
            column = re.fullmatch(r"(?:\w+\.)?(\w+)", term)
            assert missing or column, f"{dim}: unexpected ORDER BY term {term!r}"
            terms.append(_missing(missing.group(1), bool(missing.group(2))) if missing else _value(column.group(1)))
        order.append((_plus(terms), desc))

    def pick(rows):
        rows = list(rows)
        for sort_key, desc in reversed(order):   # stable sorts, least significant key first
            rows.sort(key=sort_key, reverse=desc)
        return rows[0]
    return pick


# One CIK and filing day: (accession, issuer name as filed, issuer ticker as filed) ... -> accession kept
COMPANY_DAYS = [
    # Meta 2021-02-16 in STAGING: the higher accession has no name (it made a one-day empty version)
    ([("0000950103-21-002352", "Facebook Inc", "FB"), ("0000950103-21-002353", None, "FB")], "0000950103-21-002352"),
    # an empty or punctuation-only name, a missing or placeholder ticker count as missing
    ([("0000950103-21-000001", "Facebook Inc", "FB"), ("0000950103-21-000002", "", "FB")], "0000950103-21-000001"),
    ([("0000950103-21-000001", "Facebook Inc", "FB"), ("0000950103-21-000002", ".", "FB")], "0000950103-21-000001"),
    ([("0000950103-21-000001", "Facebook Inc", "FB"), ("0000950103-21-000002", "Facebook Inc", None)], "0000950103-21-000001"),
    ([("0000950103-21-000001", "Facebook Inc", "FB"), ("0000950103-21-000002", "Facebook Inc", "N/A")], "0000950103-21-000001"),
    # missing one beats missing both
    ([("0000950103-21-000001", "Facebook Inc", None), ("0000950103-21-000002", None, None)], "0000950103-21-000001"),
    # otherwise the highest accession
    ([("0000950103-21-000001", "Facebook Inc", "FB"), ("0001326801-21-000009", "Meta Platforms, Inc.", "FB")], "0001326801-21-000009"),
    ([("0000950103-21-000001", None, "FB"), ("0001326801-21-000009", "Facebook Inc", None)], "0001326801-21-000009"),
]

# One owner CIK and filing day: (accession, owner name as filed) ... -> accession kept
INSIDER_DAYS = [
    # Zuckerberg 2021-02-16 in STAGING: the higher accession has no owner name
    ([("0000950103-21-002352", "Zuckerberg Mark"), ("0000950103-21-002353", None)], "0000950103-21-002352"),
    ([("0000950103-21-000001", "Zuckerberg Mark"), ("0000950103-21-000002", "")], "0000950103-21-000001"),
    ([("0000950103-21-000001", "Zuckerberg Mark"), ("0001209191-21-000009", "ZUCKERBERG MARK E")], "0001209191-21-000009"),
]


@pytest.mark.parametrize("day, kept", COMPANY_DAYS)
def test_company_day_prefers_a_filing_with_name_and_ticker(day, kept):
    pick, norm, clean = _day_pick("DIM_COMPANY", "cik"), _name_norm("DIM_COMPANY"), _cleanup()
    rows = [{"accession": a, "name_norm": norm(n), "ticker": clean(t)} for a, n, t in day]
    for rows_in in (rows, rows[::-1]):
        assert pick(rows_in)["accession"] == kept


@pytest.mark.parametrize("day, kept", INSIDER_DAYS)
def test_insider_day_prefers_a_filing_with_a_name(day, kept):
    pick, norm = _day_pick("DIM_INSIDER", "owner_cik"), _name_norm("DIM_INSIDER")
    rows = [{"accession": a, "name_norm": norm(n)} for a, n in day]
    for rows_in in (rows, rows[::-1]):
        assert pick(rows_in)["accession"] == kept


def test_security_recon_counts_cusips_not_rows():
    # With more than one id_map quarter a CUSIP can have several versions, so rows are not comparable.
    assert "SELECT 'DIM_SECURITY distinct cusip', (SELECT COUNT(DISTINCT cusip) FROM INSIDERS.MART.DIM_SECURITY)" in MART
