"""CLO-117: a dim_security version in 05_mart.sql ends when its CUSIP leaves id_map, so a ticker that
later belongs to another security is not priced as the old one (spec 5.4, the BBBY example).

Rule (option B, Tianrun 12/2): a CUSIP missing from the next loaded id_map quarter stays valid through
that quarter and ends on the first day of the quarter after it. Missing for one quarter and back with
the same columns: one version. Missing for two quarters or more: the version ends, and the CUSIP starts
a new one when it comes back. Only CUSIPs in the latest loaded quarter have a current version.

The cases are made up (CUSIPs, tickers and dates only look like BBBY); they are not real id_map rows.
Here they go through a Python version of the rule and the date-bounded price join of app/queries.py.
The DIM_SECURITY_NEW SQL, run on the same cases in TEMPORARY tables, returns the same versions and the
same prices in Snowflake (checked 2026-12-02).
"""
import re
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MART = (ROOT / "snowflake" / "05_mart.sql").read_text(encoding="utf-8")
CODE = "\n".join(line.split("--", 1)[0] for line in MART.splitlines())
END = date(9999, 12, 31)

QUARTERS = [f"{y}Q{n}" for y in (2023, 2024, 2025) for n in (1, 2, 3, 4)][:11]   # 2023Q1 .. 2025Q3


def _span(first: str, last: str, ticker: str) -> dict:
    return {q: ticker for q in QUARTERS[QUARTERS.index(first):QUARTERS.index(last) + 1]}


# cusip -> {quarter: ticker} for the quarters the CUSIP is in id_map (same issuer CIK and 13F name throughout)
CASES = {
    "OLDBBBY00": _span("2023Q1", "2023Q1", "BBBY"),                                    # gone after 2023Q1
    "BEYOND000": {**_span("2023Q1", "2023Q3", "OSTK"), **_span("2023Q4", "2025Q2", "BYON"),
                  **_span("2025Q3", "2025Q3", "BBBY")},                                # later takes BBBY
    "GAPONE000": {**_span("2023Q1", "2023Q1", "GAP1"), **_span("2023Q3", "2025Q3", "GAP1")},  # misses 2023Q2
    "GAPTWO000": {**_span("2023Q1", "2023Q1", "GAP2"), **_span("2023Q4", "2025Q3", "GAP2")},  # misses Q2 and Q3
    "RENAMED00": {**_span("2023Q1", "2023Q1", "OLDT"), **_span("2023Q3", "2025Q3", "NEWT")},  # back renamed
    "LEFTLAST0": _span("2023Q1", "2025Q2", "LEFT"),                                    # not in the latest quarter
    "ALWAYS000": _span("2023Q1", "2025Q3", "ALWS"),
}

# cusip -> versions (ticker, valid_from, valid_to exclusive), written by hand from the rule above
EXPECTED = {
    "OLDBBBY00": [("BBBY", date(2023, 1, 1), date(2023, 7, 1))],
    "BEYOND000": [("OSTK", date(2023, 1, 1), date(2023, 10, 1)), ("BYON", date(2023, 10, 1), date(2025, 7, 1)),
                  ("BBBY", date(2025, 7, 1), END)],
    "GAPONE000": [("GAP1", date(2023, 1, 1), END)],
    "GAPTWO000": [("GAP2", date(2023, 1, 1), date(2023, 7, 1)), ("GAP2", date(2023, 10, 1), END)],
    "RENAMED00": [("OLDT", date(2023, 1, 1), date(2023, 7, 1)), ("NEWT", date(2023, 7, 1), END)],
    "LEFTLAST0": [("LEFT", date(2023, 1, 1), date(2025, 10, 1))],
    "ALWAYS000": [("ALWS", date(2023, 1, 1), END)],
}

# (ticker, date) rows of the price table, and which CUSIP each one must be attached to (None: no CUSIP)
PRICES = [
    ("BBBY", date(2023, 3, 31), "OLDBBBY00"),   # last quarter in id_map
    ("BBBY", date(2023, 6, 30), "OLDBBBY00"),   # the quarter it is missing from: still the old security
    ("BBBY", date(2023, 7, 3), None),           # after the end, before anyone else has the ticker
    ("BBBY", date(2025, 9, 30), "BEYOND000"),   # the ticker now belongs to another CUSIP
    ("LEFT", date(2025, 8, 15), "LEFTLAST0"),   # entry day in the quarter it left 13F
    ("LEFT", date(2025, 10, 15), None),
]


def _quarter_start(q: str) -> date:
    return date(int(q[:4]), (int(q[-1]) - 1) * 3 + 1, 1)


def _next_quarter_start(d: date) -> date:
    return date(d.year + d.month // 10, (d.month + 2) % 12 + 1, 1)


def versions(cases: dict) -> dict:
    """The rule of the module docstring, on {cusip: {quarter: ticker}}."""
    loaded = sorted({_quarter_start(q) for by_q in cases.values() for q in by_q})
    covered_to = {q: _next_quarter_start(loaded[i + 1]) if i + 1 < len(loaded) else END for i, q in enumerate(loaded)}
    out = {}
    for cusip, by_q in cases.items():
        runs = []
        for q, ticker in sorted(by_q.items(), key=lambda r: _quarter_start(r[0])):
            start = _quarter_start(q)
            if runs and runs[-1][0] == ticker and runs[-1][2] >= start:
                runs[-1][2] = covered_to[start]
            else:
                runs.append([ticker, start, covered_to[start]])
        out[cusip] = [(t, start, min(cov, runs[i + 1][1]) if i + 1 < len(runs) else cov)
                      for i, (t, start, cov) in enumerate(runs)]
    return out


def attached_to(ticker: str, day: date, dims: dict) -> list:
    """CUSIPs a price row joins to: ticker = price_ticker and valid_from <= date < valid_to (app/queries.py)."""
    return sorted(c for c, vs in dims.items() for t, start, end in vs if t == ticker and start <= day < end)


def test_next_quarter_start():
    assert [_next_quarter_start(date(2025, m, 1)) for m in (1, 4, 7, 10)] == [
        date(2025, 4, 1), date(2025, 7, 1), date(2025, 10, 1), date(2026, 1, 1)]


@pytest.mark.parametrize("cusip", sorted(CASES))
def test_versions(cusip):
    assert versions(CASES)[cusip] == EXPECTED[cusip]


def test_only_cusips_in_the_latest_quarter_are_current():
    current = {c for c, vs in EXPECTED.items() for _, _, end in vs if end == END}
    assert current == {c for c, by_q in CASES.items() if by_q.get(QUARTERS[-1])}
    assert all(sum(end == END for _, _, end in vs) <= 1 for vs in EXPECTED.values())


def test_versions_of_a_cusip_do_not_overlap():
    for vs in EXPECTED.values():
        assert all(start < end for _, start, end in vs)
        assert all(a[2] <= b[1] for a, b in zip(vs, vs[1:]))


@pytest.mark.parametrize("ticker, day, cusip", PRICES)
def test_a_later_price_of_the_ticker_is_not_attached_to_a_gone_cusip(ticker, day, cusip):
    assert attached_to(ticker, day, EXPECTED) == ([cusip] if cusip else [])


def _body(table: str) -> str:
    return " ".join(re.search(rf"CREATE OR REPLACE TEMPORARY TABLE {table} AS\n(.*?);\n", CODE, re.S).group(1).split())


def test_the_sql_ends_a_version_one_loaded_quarter_after_the_cusip_leaves():
    body = _body("DIM_SECURITY_NEW")
    assert ("COALESCE(DATEADD(quarter, 1, LEAD(quarter_start) OVER (ORDER BY quarter_start)), '9999-12-31'::DATE)"
            " AS covered_to FROM (SELECT DISTINCT quarter_start FROM q)") in body
    assert ("IFF(LAG(q.hash_diff) OVER (PARTITION BY q.cusip ORDER BY q.quarter_start) IS DISTINCT FROM q.hash_diff"
            " OR LAG(l.covered_to) OVER (PARTITION BY q.cusip ORDER BY q.quarter_start) < q.quarter_start,"
            " 1, 0) AS starts_version") in body
    assert "MAX(covered_to) OVER (PARTITION BY cusip, version_no) AS version_covered_to" in body
    assert ("LEAST(version_covered_to, COALESCE(LEAD(quarter_start) OVER (PARTITION BY cusip ORDER BY quarter_start),"
            " '9999-12-31'::DATE)) AS valid_to") in body
    assert "valid_to = '9999-12-31'::DATE AS is_current" in body


def test_the_check_wants_a_current_version_only_for_the_latest_quarter():
    checks = " ".join(CODE[CODE.index("SELECT 'DIM_DATE duplicate date'"):].split())
    assert ("LEFT JOIN (SELECT DISTINCT cusip FROM INSIDERS.STAGING.ID_MAP WHERE quarter = "
            "(SELECT MAX(quarter) FROM INSIDERS.STAGING.ID_MAP)) l ON l.cusip = d.cusip "
            "GROUP BY d.cusip HAVING COUNT_IF(d.is_current) <> IFF(MAX(l.cusip) IS NULL, 0, 1)") in checks
    assert "SELECT cusip FROM DIM_SECURITY GROUP BY cusip HAVING COUNT_IF(is_current) <> 1" not in checks
