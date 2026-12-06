"""CLO-72: the CUSIP check in 02_staging.sql section 6 is split by the 13F report quarter.

From 2017Q4 (the first FACT_FUND_HOLDING quarter) and in ID_MAP it must stay 0; before 2017Q4 it is
a report (the raw SEC 13F has CUSIPs of the wrong length there: 185,306 rows on 12/5). These read the
SQL text and run the two checks on a small SQLite copy; they do not connect to Snowflake.
"""
import re
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
STAGING = (ROOT / "snowflake" / "02_staging.sql").read_text(encoding="utf-8")
MART = (ROOT / "snowflake" / "05_mart.sql").read_text(encoding="utf-8")
SIGNALS = (ROOT / "config" / "signals.yaml").read_text(encoding="utf-8")

WINDOW = "CUSIP not 9 upper-case characters (FORM13F_INFOTABLE 2017Q4 on, ID_MAP)"
REPORT = "CUSIP not 9 upper-case characters (FORM13F_INFOTABLE before 2017Q4), report only"


def _code(text: str) -> str:
    """The SQL without -- comments (string literals here never contain --)."""
    return "\n".join(line.split("--", 1)[0] for line in text.splitlines())


def _section_6_checks() -> dict[str, str]:
    """check_name -> the n_bad expression, for every branch of the section 6 SELECT."""
    code = _code(STAGING)
    start = code.index("SELECT 'FILING duplicate accession' AS check_name")
    body = code[start:code.index("ORDER BY check_name;", start)]
    out = {}
    for branch in re.split(r"\s+UNION ALL\s+", body.strip()):
        m = re.fullmatch(r"SELECT '([^']+)'(?: AS check_name)?,\s*(.*)", branch.strip(), re.S)
        assert m, branch[:80]
        out[m.group(1)] = m.group(2)
    return out


CHECKS = _section_6_checks()


def _quarter_start(q: str) -> str:
    year, n = int(q[:4]), int(q[5])
    return f"{year}-{3 * (n - 1) + 1:02d}-01"


def test_the_cusip_check_is_two_rows_and_only_the_old_one_is_a_report():
    assert [n for n in CHECKS if n.startswith("CUSIP")] == [WINDOW, REPORT]
    assert [n for n in CHECKS if "report only" in n] == [REPORT]
    head = STAGING[STAGING.index("-- 6. Keys"):STAGING.index("SELECT 'FILING duplicate accession'")]
    assert "Expect 0 everywhere" in head and 'except the one row whose name ends in "report only"' in head


def test_the_window_starts_at_the_first_fact_fund_holding_quarter():
    # 02 runs before 05 and has no HOLDING_QUARTERS, so 2017Q4 is written in 02; it must stay the first
    # all-history quarter in 05's header and the quarter before backtest.first_quarter.
    all_history = MART[MART.index("All history"):MART.index("(one line on the command line)")]
    quarters = re.findall(r"'(\d{4}Q[1-4])'", all_history)
    assert len(quarters) == 32 and quarters[0] == "2017Q4"
    first_backtest = re.search(r"^\s+first_quarter: (\d{4}Q[1-4])", SIGNALS, re.M).group(1)
    assert first_backtest == "2018Q1"   # its signals need the quarter before: 2017Q4
    start = _quarter_start(quarters[0])
    assert f"s.PERIODOFREPORT >= '{start}'::DATE" in CHECKS[WINDOW]
    assert f"s.PERIODOFREPORT < '{start}'::DATE" in CHECKS[REPORT]
    assert "FROM ID_MAP" in CHECKS[WINDOW] and "ID_MAP" not in CHECKS[REPORT]


class _CountIf:
    """Snowflake COUNT_IF: the rows whose condition is TRUE, but NULL (not 0) when there are no rows
    at all (checked on Snowflake 12/6). SQLite has no COUNT_IF, and its TOTAL / COUNT give 0 there."""
    def __init__(self):
        self.n = None

    def step(self, cond):
        self.n = (self.n or 0) + (cond == 1)

    def finalize(self):
        return self.n


def _run(expr: str, submissions, infotable, id_map):
    """One section 6 expression on SQLite. Dates are ISO text, which compares like DATE."""
    db = sqlite3.connect(":memory:")
    db.create_function("REGEXP_LIKE", 2, lambda s, p: None if s is None else int(re.fullmatch(p, s) is not None))
    db.create_aggregate("COUNT_IF", 1, _CountIf)
    db.execute("CREATE TABLE FORM13F_SUBMISSION (ACCESSION_NUMBER TEXT, PERIODOFREPORT TEXT)")
    db.execute("CREATE TABLE FORM13F_INFOTABLE (ACCESSION_NUMBER TEXT, CUSIP TEXT)")
    db.execute("CREATE TABLE ID_MAP (cusip TEXT)")
    db.executemany("INSERT INTO FORM13F_SUBMISSION VALUES (?, ?)", submissions)
    db.executemany("INSERT INTO FORM13F_INFOTABLE VALUES (?, ?)", infotable)
    db.executemany("INSERT INTO ID_MAP VALUES (?)", [(c,) for c in id_map])
    return db.execute("SELECT " + expr.replace("::DATE", "")).fetchone()[0]


SUBMISSIONS = [("a2016q3", "2016-09-30"), ("a2017q3", "2017-09-30"), ("a2017q4", "2017-12-31"),
               ("a2025q3", "2025-09-30")]
GOOD = "037833100"


def test_on_the_12_5_shape_the_window_is_0_and_the_old_rows_are_reported():
    # 12/5: every bad CUSIP is 1-8 characters and in a report quarter before 2017Q4.
    infotable = [("a2016q3", "03783310"), ("a2016q3", "3783310"), ("a2017q3", "AB"), ("a2017q3", GOOD),
                 ("a2017q4", GOOD), ("a2025q3", GOOD)]
    args = (SUBMISSIONS, infotable, [GOOD])
    assert _run(CHECKS[WINDOW], *args) == 0
    assert _run(CHECKS[REPORT], *args) == 3


@pytest.mark.parametrize("infotable, id_map, window, report", [
    ([("a2017q4", "03783310")], [GOOD], 1, 0),            # first window quarter
    ([("a2025q3", "037833100x")], [GOOD], 1, 0),          # too long
    ([("a2025q3", "037833l00")], [GOOD], 1, 0),           # lower case
    ([("no-submission", "0378")], [GOOD], 1, 0),          # accession not in SUBMISSION: still counted
    ([("a2025q3", GOOD)], ["0378331"], 1, 0),             # ID_MAP, any quarter
    ([("a2017q3", "0378"), ("a2017q4", "0378")], ["0378"], 2, 1),
])
def test_bad_cusips_from_2017q4_or_in_id_map_are_not_0(infotable, id_map, window, report):
    args = (SUBMISSIONS, infotable, id_map)
    assert _run(CHECKS[WINDOW], *args) == window
    assert _run(CHECKS[REPORT], *args) == report


@pytest.mark.parametrize("infotable, id_map, window, report", [
    ([("a2025q3", GOOD)], [GOOD], 0, 0),                  # check-in: no 13F before 2017Q4
    ([("a2016q3", "0378")], ["0378331"], 1, 1),           # no 13F from 2017Q4: ID_MAP still counted
    ([], [], 0, 0),                                       # nothing staged
])
def test_no_rows_on_one_side_gives_0_not_null(infotable, id_map, window, report):
    # COUNT_IF over no rows is NULL in Snowflake, so each count needs COALESCE(..., 0).
    args = (SUBMISSIONS, infotable, id_map)
    assert _run(CHECKS[WINDOW], *args) == window
    assert _run(CHECKS[REPORT], *args) == report
