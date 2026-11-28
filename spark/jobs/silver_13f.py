"""Silver for the 13F dataset: Bronze strings -> typed, cleaned rows (CLO-53).

Bronze (CLO-52) keeps SEC's tables as they are: every column a string, nothing
renamed, nothing dropped. Silver types them and applies the four cleaning rules
the issue asks for, without throwing any row away:

1. **VALUE unit.** SEC moved the 13F ``VALUE`` column from thousands of USD to
   whole USD. The break is by **filing date**, not by quarter end: filings dated
   before ``VALUE_UNIT_SWITCH_DATE`` are thousands, from that day on they are
   dollars, so one quarter end can hold both units (CLO-76 measured the break at
   1000x exactly: median implied price $0.050/share before, $56.23/share after;
   ``docs/eda/13f/thirteenf_eda.md`` section 2). The cleaned column is
   ``value_usd``, per the naming convention in CLAUDE.md.
2. **Amendments.** ``13F-HR/A`` is either a RESTATEMENT (the whole report again)
   or NEW HOLDINGS (an addition). ``resolve_amendments`` below reproduces
   ``snowflake/05_mart.sql`` section 5 (CLO-60) line for line -- the two have to
   agree or CLO-67's reconciliation turns a rule difference into what looks like
   a data problem.
3. **CUSIP** to 9 upper-case characters, with the Excel-stripped leading zero put
   back when that makes the check digit work.
4. **SH vs PRN** (shares vs bond principal) split into two columns, and put /
   call flagged, so a stock holding is one documented predicate.

The rules are written up in Chinese in ``docs/silver_13f_rules.md``.

**Where the logic lives.** Everything that decides a value is a plain Python
function in this module, unit-tested in ``spark/tests/test_silver_13f.py``
without Spark or a cluster. The two places where that would normally force a
second, untested implementation in Spark are handled by resolving the rule on
the driver over a *small* input and broadcasting the answer back:

- the amendment rules need only SUBMISSION + COVERPAGE, one row per filing
  (408k rows in all 54 data set files, CLO-76), not the 124M INFOTABLE rows;
- the CUSIP rules need only the distinct CUSIP values, not every row.

So the big table gets joins and casts, never a re-statement of a rule. What is
*not* covered by the local tests is Spark itself: the reads, the two joins and
the Delta write only run on Databricks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

# --- Constants shared with the warehouse ----------------------------------

SOURCE = "13f"

# SEC writes every date in the data sets as 30-SEP-2025.
SEC_DATE_FORMAT = "%d-%b-%Y"

# 13F VALUE is thousands of USD on filings before this date, whole USD from it.
# Same constant as snowflake/05_mart.sql section 5 and ingestion/eda/thirteenf_eda.py.
VALUE_UNIT_SWITCH_DATE = date(2023, 1, 3)
VALUE_UNIT_THOUSANDS = "THOUSANDS_USD"
VALUE_UNIT_DOLLARS = "USD"

# Holdings reports only; 13F-NT is a notice and carries no INFOTABLE rows.
HOLDINGS_SUBMISSION_TYPES: Tuple[str, ...] = ("13F-HR", "13F-HR/A")
HOLDINGS_REPORT_TYPES: Tuple[str, ...] = ("13F HOLDINGS REPORT", "13F COMBINATION REPORT")

AMENDMENT_SUBMISSION_TYPE = "13F-HR/A"
RESTATEMENT = "RESTATEMENT"
NEW_HOLDINGS = "NEW HOLDINGS"

# COVERPAGE.ISAMENDMENT is Y / N as filed; Snowflake casts it with TO_BOOLEAN.
# Both spellings are accepted here because Bronze keeps the raw string.
TRUE_STRINGS: Tuple[str, ...] = ("Y", "YES", "T", "TRUE", "1")

AMOUNT_TYPE_SHARES = "SH"
AMOUNT_TYPE_PRINCIPAL = "PRN"
PUT = "PUT"
CALL = "CALL"

# What a filing is, once the amendment rules have been applied to its
# (fund, quarter) group.
ROLE_BASE = "BASE"                               # the report everything else amends
ROLE_ADDITIVE = "ADDITIVE"                       # NEW HOLDINGS merged on top of the base
ROLE_SUPERSEDED = "SUPERSEDED"                   # replaced by a later base
ROLE_EXCLUDED = "EXCLUDED"                       # amendment with a blank / unknown AMENDMENTTYPE
ROLE_NOT_HOLDINGS_REPORT = "NOT_HOLDINGS_REPORT"  # 13F-NT, or a report type outside the whitelist
ROLE_NOT_YET_VISIBLE = "NOT_YET_VISIBLE"         # filed after the as-of date the caller passed
EFFECTIVE_ROLES: Tuple[str, ...] = (ROLE_BASE, ROLE_ADDITIVE)

CUSIP_LENGTH = 9
# A CUSIP is 9 of these; CINS codes also use * @ # in the issuer part, which the
# check-digit routine in ingestion/id_map/sources.py accepts (CLO-49).
CUSIP_FORMAT_RE = re.compile(r"^[0-9A-Z]{9}$")
CUSIP_CHECK_RE = re.compile(r"^[0-9A-Z*@#]{9}$")
EIGHT_DIGITS_RE = re.compile(r"^\d{8}$")
WHITESPACE_RE = re.compile(r"\s+")

QUARTER_RE = re.compile(r"^\d{4}Q[1-4]$")


# --- Small value-level rules ----------------------------------------------


def clean_string(value: Any) -> Optional[str]:
    """Trim, and read an empty string as missing.

    Bronze reads the TSV with ``inferSchema=false``, so a missing field arrives
    as ``''`` from some writers and as ``None`` from others. Everything below
    goes through here so the two cannot behave differently.
    """
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize_cik(value: Any) -> Optional[str]:
    """CIK zero-padded to 10 characters (CLAUDE.md "约定"), like the warehouse's LPAD."""
    text = clean_string(value)
    if text is None:
        return None
    return text.zfill(10)


def parse_sec_date(value: Any) -> Optional[date]:
    """``30-SEP-2025`` -> ``date(2025, 9, 30)``; anything unparseable -> None."""
    text = clean_string(value)
    if text is None:
        return None
    try:
        return datetime.strptime(text, SEC_DATE_FORMAT).date()
    except ValueError:
        return None


def quarter_label(value: Optional[date]) -> Optional[str]:
    """``date(2025, 9, 30)`` -> ``2025Q3``, the spelling DIM_DATE.quarter uses."""
    if value is None:
        return None
    return "{}Q{}".format(value.year, (value.month - 1) // 3 + 1)


def parse_int(value: Any) -> Optional[int]:
    """SEC's integer columns as text. Keeps None for blanks instead of 0."""
    text = clean_string(value)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            return int(float(text))
        except ValueError:
            return None


def to_bool(value: Any) -> bool:
    """COVERPAGE's Y / N flags. Blank is False, as TO_BOOLEAN + COALESCE gives."""
    text = clean_string(value)
    return text is not None and text.upper() in TRUE_STRINGS


# --- Rule 1: the VALUE unit break -----------------------------------------


def value_multiplier(filing_date: Optional[date]) -> int:
    """1000 while VALUE was filed in thousands of USD, 1 after SEC's change.

    By **filing date**: the same quarter end holds both units, because a late
    filing for 2022Q4 made in 2023 already uses dollars (EDA section 2).
    An unparseable filing date gets 1 -- never silently multiply by 1000.
    """
    if filing_date is None:
        return 1
    return 1000 if filing_date < VALUE_UNIT_SWITCH_DATE else 1


def value_unit_as_filed(filing_date: Optional[date]) -> str:
    return VALUE_UNIT_THOUSANDS if value_multiplier(filing_date) == 1000 else VALUE_UNIT_DOLLARS


def value_to_usd(value: Any, filing_date: Optional[date]) -> Optional[int]:
    """The ``value_usd`` column: VALUE as filed, converted to whole USD."""
    amount = parse_int(value)
    if amount is None:
        return None
    return amount * value_multiplier(filing_date)


# --- Rule 3: CUSIP --------------------------------------------------------


def cusip_check_digit_ok(cusip: Any) -> bool:
    """CUSIP / CINS modulus-10 check digit (the 9th character).

    Deliberately the same routine as ``ingestion.id_map.sources.cusip_check_digit_ok``
    (CLO-49); ``spark/tests/test_silver_13f.py`` asserts the two agree, because
    this module cannot import ``ingestion`` on Databricks -- the notebook's
    sys.path is ``spark/``.
    """
    if not isinstance(cusip, str) or not CUSIP_CHECK_RE.match(cusip):
        return False
    total = 0
    for index, char in enumerate(cusip[:8]):
        if char.isdigit():
            weight = int(char)
        elif char.isalpha():
            weight = ord(char) - 55
        else:
            weight = {"*": 36, "@": 37, "#": 38}[char]
        if index % 2:
            weight *= 2
        total += weight // 10 + weight % 10
    if not cusip[8].isdigit():
        return False
    return int(cusip[8]) == (10 - total % 10) % 10


def cusip_format_ok(cusip: Optional[str]) -> bool:
    """9 characters, upper case, letters and digits only."""
    return isinstance(cusip, str) and bool(CUSIP_FORMAT_RE.match(cusip))


def cusip_as_filed(value: Any) -> Optional[str]:
    """``UPPER(TRIM())`` and nothing else -- what ``snowflake/02_staging.sql`` stores.

    Kept beside the cleaned column so CLO-67 can reconcile Silver against
    STAGING.FORM13F_INFOTABLE on equal terms.
    """
    text = clean_string(value)
    return text.upper() if text is not None else None


def normalize_cusip(value: Any) -> Optional[str]:
    """The ``cusip`` key: upper case, no whitespace, 9 characters where possible.

    Three steps, in order:

    1. trim and upper-case (what the warehouse does);
    2. drop whitespace *inside* the value -- a CUSIP never contains a space, so
       ``037833 100`` and ``037833100`` are the same security, and leaving the
       space in would split one holding into two join keys;
    3. put back a leading zero Excel ate, but only when that makes the check
       digit come out right (``fix_stripped_zero``, CLO-49 / CLO-76).

    Anything else is left exactly as it is, so a bad value shows up as bad in
    ``cusip_format_ok`` / ``cusip_check_digit_ok`` instead of being quietly
    rewritten into a different security.
    """
    text = cusip_as_filed(value)
    if text is None:
        return None
    text = WHITESPACE_RE.sub("", text)
    if not text:
        return None
    if EIGHT_DIGITS_RE.match(text) and cusip_check_digit_ok("0" + text):
        return "0" + text
    return text


def cusip_fixed_leading_zero(value: Any) -> bool:
    """True when ``normalize_cusip`` restored a zero Excel stripped."""
    text = cusip_as_filed(value)
    if text is None:
        return False
    stripped = WHITESPACE_RE.sub("", text)
    return bool(EIGHT_DIGITS_RE.match(stripped)) and cusip_check_digit_ok("0" + stripped)


@dataclass(frozen=True)
class CusipRow:
    """One distinct CUSIP value out of Bronze, with the cleaned form and its flags."""

    cusip_as_filed: Optional[str]
    cusip: Optional[str]
    cusip_fixed_leading_zero: bool
    cusip_format_ok: bool
    cusip_check_digit_ok: bool


def cusip_lookup(values: Iterable[Any]) -> List[CusipRow]:
    """Clean a set of distinct CUSIP values once, to be broadcast over INFOTABLE.

    INFOTABLE has ~124M rows and only a few hundred thousand distinct CUSIPs, so
    the check digit is computed here, in tested Python, instead of being written
    a second time as a Spark expression.
    """
    rows: List[CusipRow] = []
    seen = set()
    for raw in values:
        key = cusip_as_filed(raw)
        if key in seen:
            continue
        seen.add(key)
        cleaned = normalize_cusip(raw)
        rows.append(
            CusipRow(
                cusip_as_filed=key,
                cusip=cleaned,
                cusip_fixed_leading_zero=cusip_fixed_leading_zero(raw),
                cusip_format_ok=cusip_format_ok(cleaned),
                cusip_check_digit_ok=cusip_check_digit_ok(cleaned),
            )
        )
    return sorted(rows, key=lambda row: (row.cusip_as_filed is None, row.cusip_as_filed or ""))


# --- Rule 4: SH / PRN and put / call --------------------------------------
#
# These six functions (plus value_to_usd, rule 1) are the rule as the tests see
# it, and they are NOT what
# runs on Databricks: ``build_holding_df`` writes the same rule as Spark column
# expressions, because a Python UDF over a hundred million rows is not an
# option (Tianrun's review of PR #51, 11/21 -- the tests passing says nothing
# about the code that runs).
#
# The two are kept honest three ways, none of which is a proof:
#   * both sides go through the constants below, never through the literals
#     'SH' / 'PRN' -- SPARK_RULE_PAIRS names each pair and a test checks it;
#   * the expressions are deliberately one-to-one, in the same order;
#   * CLO-67 reconciles the finished numbers against the warehouse.
# Actually running the Spark side in CI needs pyspark and a JVM in the test
# job, which is a decision for the team, not for this PR.


# Python rule -> the Spark expression in build_holding_df that must match it.
SPARK_RULE_PAIRS: Mapping[str, str] = {
    "normalize_amount_type": 'F.upper(blank_to_null(F.col("SSHPRNAMTTYPE")))',
    "normalize_put_call": 'F.upper(blank_to_null(F.col("PUTCALL")))',
    "is_option": "put_call.isNotNull()",
    "is_stock_holding": (
        "(amount_type == F.lit(AMOUNT_TYPE_SHARES)) & put_call.isNull()"
    ),
    "shares_of": "F.when(amount_type == F.lit(AMOUNT_TYPE_SHARES), amount_as_filed)",
    "principal_of": "F.when(amount_type == F.lit(AMOUNT_TYPE_PRINCIPAL), amount_as_filed)",
    "value_to_usd": (
        'value_as_filed * F.coalesce(F.col("value_multiplier"), F.lit(1))'
    ),
}


def normalize_amount_type(value: Any) -> Optional[str]:
    """``SSHPRNAMTTYPE`` upper-cased: SH (shares) or PRN (bond principal).

    A third value is not dropped or folded into one of these two: CLO-76 found
    0 rows outside SH / PRN in 54 files, so one appearing later is news, and it
    should surface as itself rather than as a missing holding.
    """
    text = clean_string(value)
    return text.upper() if text is not None else None


def normalize_put_call(value: Any) -> Optional[str]:
    """``PUTCALL`` upper-cased (PUT / CALL), blank -> None.

    Bronze holds the empty string where the warehouse holds NULL, and
    ``05_mart.sql`` selects stock holdings with ``PUTCALL IS NULL``; mapping
    blank to None here is what keeps the two filters equivalent.
    """
    text = clean_string(value)
    return text.upper() if text is not None else None


def is_option(put_call: Optional[str]) -> bool:
    return put_call is not None


def is_stock_holding(amount_type: Optional[str], put_call: Optional[str]) -> bool:
    """spec 3.2's "股票持仓": SSHPRNAMTTYPE = SH and no put / call.

    Written as a positive test on SH, like ``05_mart.sql`` and
    ``config/signals.yaml``, not as "not PRN and not an option": the two agree on
    today's data (CLO-76 finding 3) but only this one stays right if SEC adds a
    third amount type.
    """
    return amount_type == AMOUNT_TYPE_SHARES and put_call is None


def shares_of(amount: Any, amount_type: Optional[str]) -> Optional[int]:
    """``SSHPRNAMT`` when it counts shares, else None."""
    return parse_int(amount) if amount_type == AMOUNT_TYPE_SHARES else None


def principal_of(amount: Any, amount_type: Optional[str]) -> Optional[int]:
    """``SSHPRNAMT`` when it is a bond principal amount (USD face value), else None.

    No unit conversion: the thousands-to-dollars change was to ``VALUE`` only.
    """
    return parse_int(amount) if amount_type == AMOUNT_TYPE_PRINCIPAL else None


# --- Rule 2: amendments ---------------------------------------------------


def is_amendment_filing(submission_type: Any, isamendment: Any) -> bool:
    """spec 3.2: ``SUBMISSIONTYPE = 13F-HR/A`` **or** ``COVERPAGE.ISAMENDMENT = Y``.

    Either one is enough. ISAMENDMENT is blank on most originals, so a blank does
    not mean "original"; and CLO-76 counted 41 filings across all 54 files that
    are typed ``13F-HR`` but tick the box (25 RESTATEMENT, 16 NEW HOLDINGS).
    """
    text = clean_string(submission_type)
    return (text is not None and text.upper() == AMENDMENT_SUBMISSION_TYPE) or to_bool(isamendment)


def normalize_amendment_type(value: Any) -> Optional[str]:
    """``AMENDMENTTYPE`` upper-cased: RESTATEMENT, NEW HOLDINGS, or something else."""
    text = clean_string(value)
    return text.upper() if text is not None else None


@dataclass(frozen=True)
class Filing:
    """One 13F submission, typed: what the amendment rules need and nothing else."""

    accession: str
    fund_cik: Optional[str]
    filing_date: Optional[date]
    period_of_report: Optional[date]
    quarter: Optional[str]
    submission_type: Optional[str]
    report_type: Optional[str]
    is_amendment: bool
    amendment_type: Optional[str]
    amendment_no: Optional[int] = None
    filing_manager_name: Optional[str] = None
    source_period: Optional[str] = None

    @property
    def is_holdings_report(self) -> bool:
        """A holdings (or combination) report, so it carries INFOTABLE rows.

        Same pair of tests as ``05_mart.sql``: the submission type and the cover
        page's REPORTTYPE. A filing with no cover page row fails here, which is
        what the SQL's inner join does.
        """
        return (
            self.submission_type in HOLDINGS_SUBMISSION_TYPES
            and self.report_type in HOLDINGS_REPORT_TYPES
        )

    @property
    def is_restatement(self) -> bool:
        return self.is_amendment and self.amendment_type == RESTATEMENT

    @property
    def is_new_holdings(self) -> bool:
        return self.is_amendment and self.amendment_type == NEW_HOLDINGS

    @property
    def group_key(self) -> Tuple[Optional[str], Optional[str]]:
        """(fund, quarter): the amendment rules are resolved inside this group."""
        return (self.fund_cik, self.quarter)

    @property
    def order_key(self) -> Tuple[date, str]:
        """Filing order. FILING_DATE has day granularity, so the accession number
        breaks ties: its last block is the filer's sequence number, so the larger
        one was submitted later (spec 3.2; 19 of the 24 filer-quarters this rule
        touches are same-day, CLO-76)."""
        return (self.filing_date or date.min, self.accession)


def filing_from_bronze(
    accession: Any,
    cik: Any,
    filing_date: Any,
    period_of_report: Any,
    submission_type: Any,
    report_type: Any = None,
    isamendment: Any = None,
    amendment_type: Any = None,
    amendment_no: Any = None,
    filing_manager_name: Any = None,
    source_period: Any = None,
) -> Filing:
    """Build a ``Filing`` from one Bronze SUBMISSION row joined to its COVERPAGE row."""
    period = parse_sec_date(period_of_report)
    submission = clean_string(submission_type)
    report = clean_string(report_type)
    return Filing(
        accession=(clean_string(accession) or ""),
        fund_cik=normalize_cik(cik),
        filing_date=parse_sec_date(filing_date),
        period_of_report=period,
        quarter=quarter_label(period),
        submission_type=submission.upper() if submission else None,
        report_type=report.upper() if report else None,
        is_amendment=is_amendment_filing(submission_type, isamendment),
        amendment_type=normalize_amendment_type(amendment_type),
        amendment_no=parse_int(amendment_no),
        filing_manager_name=clean_string(filing_manager_name),
        source_period=clean_string(source_period),
    )


@dataclass(frozen=True)
class Resolution:
    """What one filing turned out to be, inside its (fund, quarter) group."""

    accession: str
    role: str
    base_accession: Optional[str] = None
    base_filing_date: Optional[date] = None
    base_is_restatement: bool = False
    is_orphan_base: bool = False
    holding_is_amendment: bool = False

    @property
    def is_effective(self) -> bool:
        """True when this filing's INFOTABLE rows belong in the holding."""
        return self.role in EFFECTIVE_ROLES

    @property
    def row_is_amendment(self) -> bool:
        """``is_amendment`` for *this filing's own rows*, the warehouse's value.

        ``snowflake/05_mart.sql`` builds its ``used`` CTE from the base (with
        ``base_is_restatement``) plus the ADDITIVE filings (with ``TRUE``), then
        takes ``BOOLOR_AGG`` per (fund, CUSIP, quarter) over stock rows only
        (``:300-327``). So a CUSIP that only the base reported is FALSE there
        while ``holding_is_amendment`` -- which is one value for the whole
        (fund, quarter) -- is TRUE as soon as anything was added.

        Keeping both: ``holding_is_amendment`` answers "was this quarter
        amended at all", this one is the same rule MART applies, which is what
        CLO-67 reconciles against (Tianrun's review of PR #51, 11/21).

        "The same rule" is not "the same answer on the written table".
        ``write_silver`` resolves with ``as_of=None`` -- every filing Bronze
        has -- while MART's ``sub`` CTE keeps only the filings dated on or
        before the event day (``snowflake/05_mart.sql:289``). A RESTATEMENT
        filed after the event day changes which filing is the base, so the two
        sides disagree on rows that are both correct. To compare them row for
        row, resolve again with the event dates first, the way
        ``spark/03_gold_13f.py`` does (Tianrun's review of PR #51, 11/27).
        """
        return self.base_is_restatement or self.role == ROLE_ADDITIVE


AsOf = Union[None, date, Mapping[Optional[str], date]]


def _cutoff_for(as_of: AsOf, quarter: Optional[str]) -> Optional[date]:
    """The point-in-time cutoff for one filing's quarter.

    A mapping that does not mention the quarter is an error, not "no cutoff":
    a caller that forgets a quarter would otherwise get that quarter resolved
    over every filing Bronze holds, including ones filed years later, and the
    result looks like an ordinary answer (Tianrun's review of PR #51, 11/21 --
    the case he had in mind is Gold reaching back to the previous quarter).

    ``quarter is None`` is the one exception: the filing's PERIODOFREPORT could
    not be parsed, so there is no quarter to look up. Those filings are in a
    group of their own and no quarter-filtered read ever sees them.
    """
    if as_of is None:
        return None
    if isinstance(as_of, date):
        return as_of
    if quarter is None:
        return None
    if quarter not in as_of:
        raise KeyError(
            "as_of has no cutoff for {}. Pass one for every quarter being "
            "resolved -- a quarter left out would silently be resolved over "
            "every filing, not the ones public on its event day. Have: "
            "{}.".format(quarter, ", ".join(sorted(str(q) for q in as_of)) or "nothing")
        )
    return as_of[quarter]


def _resolve_group(filings: Sequence[Filing]) -> List[Resolution]:
    """The amendment rules for one (fund, quarter). Mirrors snowflake/05_mart.sql §5."""
    base_candidates = [f for f in filings if not f.is_amendment or f.is_restatement]
    new_holdings = [f for f in filings if f.is_new_holdings]

    orphan = False
    if base_candidates:
        # The latest RESTATEMENT; a restatement always wins over an original,
        # which is what `ORDER BY is_amend DESC, filing_date DESC, acc DESC` says.
        base = max(base_candidates, key=lambda f: (f.is_amendment, f.order_key))
        base_is_restatement = base.is_amendment
    elif new_holdings:
        # No original and no restatement: the earliest NEW HOLDINGS is the base.
        # These are originals with the wrong box ticked -- 2 funds, 16 fund-quarters,
        # 7,766 stock rows in all history (spec 3.2 11/13, CLO-76). Dropping them
        # loses the fund for that quarter; nothing else can double count them.
        base = min(new_holdings, key=lambda f: f.order_key)
        base_is_restatement = False
        orphan = True
    else:
        # Only amendments with a blank or unknown AMENDMENTTYPE: no base to build.
        return [Resolution(accession=f.accession, role=ROLE_EXCLUDED) for f in filings]

    # Added on top of the base: NEW HOLDINGS filed after it. An orphan base meets
    # itself here and compares equal, so it is never added twice.
    additive = {f.accession for f in new_holdings if f.order_key > base.order_key}
    holding_is_amendment = base_is_restatement or bool(additive)

    resolutions: List[Resolution] = []
    for filing in filings:
        if filing.accession == base.accession:
            role = ROLE_BASE
        elif filing.accession in additive:
            role = ROLE_ADDITIVE
        elif filing.is_amendment and filing.amendment_type not in (RESTATEMENT, NEW_HOLDINGS):
            role = ROLE_EXCLUDED
        else:
            role = ROLE_SUPERSEDED
        resolutions.append(
            Resolution(
                accession=filing.accession,
                role=role,
                base_accession=base.accession,
                base_filing_date=base.filing_date,
                base_is_restatement=base_is_restatement,
                is_orphan_base=orphan and filing.accession == base.accession,
                holding_is_amendment=holding_is_amendment,
            )
        )
    return resolutions


def resolve_amendments(filings: Iterable[Filing], as_of: AsOf = None) -> Dict[str, Resolution]:
    """Which filings a (fund, quarter) holding is built from, per spec 3.2.

    Returns one ``Resolution`` per input filing, keyed by accession number:

    - **BASE** -- the latest RESTATEMENT, else the latest original, else (when
      the fund filed nothing but NEW HOLDINGS that quarter) the earliest of them.
    - **ADDITIVE** -- NEW HOLDINGS filed after the base; merged into it.
    - **SUPERSEDED** -- replaced by the base. A NEW HOLDINGS filed *before* the
      latest RESTATEMENT lands here: the restatement re-files the whole report
      and already contains it, so adding it again would double count (11/12).
    - **EXCLUDED** -- an amendment whose AMENDMENTTYPE is blank or unrecognised:
      neither a base nor an addition, same as the warehouse.
    - **NOT_HOLDINGS_REPORT** -- 13F-NT, or a REPORTTYPE outside the whitelist.
    - **NOT_YET_VISIBLE** -- filed after ``as_of``.

    ``as_of`` is how a point-in-time view is taken: a single date, or a mapping
    of quarter -> date (the event date, quarter end + 45 days rolled forward).
    **Silver writes the table with ``as_of=None``**, i.e. everything Bronze
    holds, because Silver is a cleaning layer and the event date needs a trading
    calendar. The fund-buying signal must not read that resolution as is: CLO-54
    (Gold) calls this function again with its event dates, otherwise a late
    amendment that was not public on the event day leaks into the signal
    (spec 3.2 "只算事件日当时已经公开的申报").
    """
    resolutions: Dict[str, Resolution] = {}
    groups: Dict[Tuple[Optional[str], Optional[str]], List[Filing]] = {}

    for filing in filings:
        if not filing.is_holdings_report:
            resolutions[filing.accession] = Resolution(
                accession=filing.accession, role=ROLE_NOT_HOLDINGS_REPORT
            )
            continue
        cutoff = _cutoff_for(as_of, filing.quarter)
        if cutoff is not None and (filing.filing_date is None or filing.filing_date > cutoff):
            resolutions[filing.accession] = Resolution(
                accession=filing.accession, role=ROLE_NOT_YET_VISIBLE
            )
            continue
        groups.setdefault(filing.group_key, []).append(filing)

    for group in groups.values():
        for resolution in _resolve_group(sorted(group, key=lambda f: f.order_key)):
            resolutions[resolution.accession] = resolution
    return resolutions


# --- The Silver tables ----------------------------------------------------

SILVER_FILING_TABLE = "thirteenf_filing"
SILVER_HOLDING_TABLE = "thirteenf_holding"

FILING_COLUMNS: Tuple[str, ...] = (
    "accession_number",
    "fund_cik",
    "filing_date",
    "period_of_report",
    "quarter",
    "submission_type",
    "report_type",
    "is_holdings_report",
    "is_amendment",
    "amendment_type",
    "amendment_no",
    "is_restatement",
    "is_new_holdings",
    "filing_manager_name",
    "value_multiplier",
    "value_unit_as_filed",
    "resolved_role",
    "is_effective",
    "base_accession",
    "base_filing_date",
    "base_is_restatement",
    "is_orphan_base",
    "holding_is_amendment",
    "row_is_amendment",
    "_source_period",
)

HOLDING_COLUMNS: Tuple[str, ...] = (
    "accession_number",
    "fund_cik",
    "quarter",
    "period_of_report",
    "filing_date",
    "cusip",
    "cusip_as_filed",
    "cusip_fixed_leading_zero",
    "cusip_format_ok",
    "cusip_check_digit_ok",
    "name_of_issuer",
    "title_of_class",
    "figi",
    "value_usd",
    "value_as_filed",
    "value_unit_as_filed",
    "amount_as_filed",
    "amount_type",
    "shares",
    "principal_usd",
    "put_call",
    "is_option",
    "is_stock_holding",
    "investment_discretion",
    "other_manager",
    "voting_auth_sole",
    "voting_auth_shared",
    "voting_auth_none",
    "resolved_role",
    "is_effective",
    "base_accession",
    "holding_is_amendment",
    "row_is_amendment",
    "_source_period",
)


def bronze_table_name(table: str) -> str:
    """Bronze spells 13F as ``thirteenf`` -- a UC name cannot start with a digit."""
    return "thirteenf_{}".format(table.lower())


def qualified_name(catalog: str, schema: str, table: str) -> str:
    return "{}.{}.{}".format(catalog, schema, table)


def bronze_name(catalog: str, schema: str, table: str) -> str:
    return qualified_name(catalog, schema, bronze_table_name(table))


def replace_where_quarters(quarters: Sequence[str]) -> str:
    """Delta predicate for rewriting only the quarters a partial run rebuilt.

    Silver is partitioned by ``quarter`` (what every Gold and Snowflake read
    filters on), not by ``_source_period``: one quarter's filings are spread over
    several data set files (52 quarters are, CLO-76), so the amendment rules have
    to see the whole quarter at once.
    """
    if not quarters:
        raise ValueError("no quarters to replace")
    bad = [q for q in quarters if not QUARTER_RE.match(str(q))]
    if bad:
        raise ValueError("not a quarter label: {}".format(", ".join(map(str, bad))))
    values = ", ".join("'{}'".format(q) for q in sorted(set(quarters)))
    return "quarter IN ({})".format(values)


def quarters_for_periods(
    rows: Sequence[Mapping[str, Any]], periods: Optional[Sequence[str]]
) -> Optional[List[str]]:
    """Which quarters a partial run has to rebuild, given the periods it loaded.

    ``None`` means "all of them": the caller passed no periods, which is the
    normal full rebuild.

    A partial run cannot simply write the filings from the chosen periods.
    Silver is partitioned by ``quarter`` and rewritten with ``replaceWhere
    quarter IN (...)``, so writing only those filings would *delete* the rest
    of each quarter -- the late filings and amendments for 2025Q2 that arrive
    in the 01sep2025-30nov2025 file would replace 2025Q2 entirely, dropping
    every row that came from 01jun2025-31aug2025. The row-count check would
    not notice, because it compared the same chosen periods on both sides
    (Tianrun's review of PR #51, 11/21).

    So the periods only *name the quarters*. Those quarters are then rebuilt
    from the whole of Bronze, which is also what makes the amendment rules
    right: one quarter's filings are spread over several data set files (52
    quarters are, CLO-76), and the base has to be picked with all of them in
    view.
    """
    if not periods:
        return None
    wanted = set(periods)
    quarters = {
        row["quarter"]
        for row in rows
        if row.get("_source_period") in wanted and row.get("quarter")
    }
    return sorted(quarters)


def cache_if_supported(df, note: str = ""):
    """``df.cache()`` where the runtime has it, the plain DataFrame where not.

    Databricks serverless only supports DataFrame caching from environment
    version 5 on, with a Public Preview turned on, and Free Edition is
    serverless only -- so a bare ``.cache()`` can kill the run on the very
    workspace this notebook is written for (Tianrun's review of PR #51,
    11/21). Nothing here depends on caching for correctness; it only saves
    recomputing a DataFrame built on the driver.
    """
    try:
        return df.cache()
    except Exception as error:  # noqa: BLE001 -- the point is to keep going
        print("cache() not available{}: {}".format(" for " + note if note else "", error))
        return df


def filing_rows(
    filings: Sequence[Filing], resolutions: Mapping[str, Resolution]
) -> List[Dict[str, Any]]:
    """The ``silver.thirteenf_filing`` rows: one per Bronze SUBMISSION row."""
    rows: List[Dict[str, Any]] = []
    for filing in filings:
        resolution = resolutions.get(
            filing.accession, Resolution(accession=filing.accession, role=ROLE_EXCLUDED)
        )
        rows.append(
            {
                "accession_number": filing.accession,
                "fund_cik": filing.fund_cik,
                "filing_date": filing.filing_date,
                "period_of_report": filing.period_of_report,
                "quarter": filing.quarter,
                "submission_type": filing.submission_type,
                "report_type": filing.report_type,
                "is_holdings_report": filing.is_holdings_report,
                "is_amendment": filing.is_amendment,
                "amendment_type": filing.amendment_type,
                "amendment_no": filing.amendment_no,
                "is_restatement": filing.is_restatement,
                "is_new_holdings": filing.is_new_holdings,
                "filing_manager_name": filing.filing_manager_name,
                "value_multiplier": value_multiplier(filing.filing_date),
                "value_unit_as_filed": value_unit_as_filed(filing.filing_date),
                "resolved_role": resolution.role,
                "is_effective": resolution.is_effective,
                "base_accession": resolution.base_accession,
                "base_filing_date": resolution.base_filing_date,
                "base_is_restatement": resolution.base_is_restatement,
                "is_orphan_base": resolution.is_orphan_base,
                "holding_is_amendment": resolution.holding_is_amendment,
                "row_is_amendment": resolution.row_is_amendment,
                "_source_period": filing.source_period,
            }
        )
    return rows


def cusip_rows(values: Iterable[Any]) -> List[Dict[str, Any]]:
    """``cusip_lookup`` as dicts, ready for ``spark.createDataFrame``."""
    return [
        {
            "cusip_as_filed": row.cusip_as_filed,
            "cusip": row.cusip,
            "cusip_fixed_leading_zero": row.cusip_fixed_leading_zero,
            "cusip_format_ok": row.cusip_format_ok,
            "cusip_check_digit_ok": row.cusip_check_digit_ok,
        }
        for row in cusip_lookup(values)
    ]


def summarize_filings(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Per-quarter counts of what the amendment rules decided, for the notebook.

    One row per quarter: how many filings, how many are holdings reports, how
    many ended up effective, and the three amendment cases. The orphan-base
    count is the one to compare with CLO-76 (16 fund-quarters in all history).
    """
    by_quarter: Dict[Optional[str], Dict[str, Any]] = {}
    for row in rows:
        bucket = by_quarter.setdefault(
            row.get("quarter"),
            {
                "quarter": row.get("quarter"),
                "filings": 0,
                "holdings_reports": 0,
                "effective": 0,
                "amendments": 0,
                "restatements": 0,
                "new_holdings": 0,
                "additive": 0,
                "superseded": 0,
                "excluded": 0,
                "orphan_bases": 0,
            },
        )
        bucket["filings"] += 1
        bucket["holdings_reports"] += int(bool(row.get("is_holdings_report")))
        bucket["effective"] += int(bool(row.get("is_effective")))
        bucket["amendments"] += int(bool(row.get("is_amendment")))
        bucket["restatements"] += int(bool(row.get("is_restatement")))
        bucket["new_holdings"] += int(bool(row.get("is_new_holdings")))
        bucket["additive"] += int(row.get("resolved_role") == ROLE_ADDITIVE)
        bucket["superseded"] += int(row.get("resolved_role") == ROLE_SUPERSEDED)
        bucket["excluded"] += int(row.get("resolved_role") == ROLE_EXCLUDED)
        bucket["orphan_bases"] += int(bool(row.get("is_orphan_base")))
    return [by_quarter[key] for key in sorted(by_quarter, key=lambda q: (q is None, q or ""))]


# --- Spark (runs on Databricks only) --------------------------------------

# Bronze keeps SEC's own column names; Silver renames to lower_snake_case.
SUBMISSION_FIELDS: Tuple[str, ...] = (
    "ACCESSION_NUMBER",
    "CIK",
    "FILING_DATE",
    "PERIODOFREPORT",
    "SUBMISSIONTYPE",
    "_source_period",
)
COVERPAGE_FIELDS: Tuple[str, ...] = (
    "ACCESSION_NUMBER",
    "REPORTTYPE",
    "ISAMENDMENT",
    "AMENDMENTTYPE",
    "AMENDMENTNO",
    "FILINGMANAGER_NAME",
)

# INFOTABLE is the one Bronze table Silver joins other columns onto, so its
# column names are listed here and the test suite checks that nothing a join
# brings in collides with one. Spark folds case by default
# (``spark.sql.caseSensitive = false``, and serverless will not let us change
# it), so Bronze's ``CUSIP`` and the lookup's ``cusip`` are the same name to
# Spark and every later reference to either is ambiguous -- the whole write
# fails (Tianrun's review of PR #51, 11/21).
INFOTABLE_FIELDS: Tuple[str, ...] = (
    "ACCESSION_NUMBER",
    "NAMEOFISSUER",
    "TITLEOFCLASS",
    "CUSIP",
    "FIGI",
    "VALUE",
    "SSHPRNAMT",
    "SSHPRNAMTTYPE",
    "PUTCALL",
    "INVESTMENTDISCRETION",
    "OTHERMANAGER",
    "VOTING_AUTH_SOLE",
    "VOTING_AUTH_SHARED",
    "VOTING_AUTH_NONE",
)

# Renamed out of the way before the joins. Underscore-prefixed like Bronze's
# own load columns, which is the repo's mark for "internal, not a Silver
# column".
INFOTABLE_RENAMES: Mapping[str, str] = {"CUSIP": "_cusip_bronze"}

# What the two broadcast joins add. Listed here rather than written inline in
# build_holding_df so that infotable_name_clashes() below can check them.
FILING_SIDE_FIELDS: Tuple[str, ...] = (
    "fund_cik",
    "quarter",
    "period_of_report",
    "filing_date",
    "value_multiplier",
    "value_unit_as_filed",
    "resolved_role",
    "is_effective",
    "base_accession",
    "holding_is_amendment",
    "row_is_amendment",
)
CUSIP_SIDE_FIELDS: Tuple[str, ...] = (
    "cusip_as_filed",
    "cusip",
    "cusip_fixed_leading_zero",
    "cusip_format_ok",
    "cusip_check_digit_ok",
)


# The aliases the two joins bring in. They are not in either list above, so
# only a Bronze column of the same name could collide with them.
JOIN_KEY_ALIASES: Tuple[str, ...] = ("_acc", "_cusip_key")


def infotable_name_clashes(bronze_columns: Optional[Iterable[str]] = None) -> List[str]:
    """Column names a join would make ambiguous, case-folded like Spark does.

    Empty is the only acceptable answer; ``spark/tests/test_silver_13f.py``
    asserts it, and ``build_holding_df`` refuses to run otherwise.

    With no argument this is the check the test suite can run: the SEC fields
    in ``INFOTABLE_FIELDS``, with ``INFOTABLE_RENAMES`` applied. That list is
    written by hand, so ``build_holding_df`` passes the DataFrame's real
    columns instead -- Bronze's INFOTABLE also carries the ``_source_file`` /
    ``_source_period`` / ``_source_sha256`` / ``_loaded_at_utc`` that
    ``bronze_13f.py`` adds, and the SEC can add a column to the data set
    without anyone here noticing (Tianrun's review of PR #51, 11/27). Pass the
    columns *after* renaming: that is the frame the joins actually see.
    """
    if bronze_columns is None:
        bronze_columns = [
            INFOTABLE_RENAMES.get(name, name) for name in INFOTABLE_FIELDS
        ]
    bronze = {str(name).lower() for name in bronze_columns}
    joined = [
        name.lower()
        for name in FILING_SIDE_FIELDS + CUSIP_SIDE_FIELDS + JOIN_KEY_ALIASES
    ]
    return sorted({name for name in joined if name in bronze})


def read_bronze(spark, catalog: str, schema: str, table: str, periods: Optional[Sequence[str]] = None):
    """One Bronze table, optionally narrowed to some ``_source_period`` values."""
    df = spark.table(bronze_name(catalog, schema, table))
    if periods:
        df = df.where(df["_source_period"].isin(list(periods)))
    return df


def read_filings(spark, catalog: str, schema: str, periods: Optional[Sequence[str]] = None) -> List[Filing]:
    """Every 13F submission in Bronze, typed, as a list on the driver.

    One row per filing: 408k over all 54 data set files (CLO-76), so this fits
    comfortably and lets the amendment rules stay in tested Python instead of
    being written a second time as window functions.
    """
    submission = read_bronze(spark, catalog, schema, "SUBMISSION", periods).select(*SUBMISSION_FIELDS)
    coverpage = read_bronze(spark, catalog, schema, "COVERPAGE", periods).select(*COVERPAGE_FIELDS)
    joined = submission.join(coverpage, on="ACCESSION_NUMBER", how="left")
    return [
        filing_from_bronze(
            accession=row["ACCESSION_NUMBER"],
            cik=row["CIK"],
            filing_date=row["FILING_DATE"],
            period_of_report=row["PERIODOFREPORT"],
            submission_type=row["SUBMISSIONTYPE"],
            report_type=row["REPORTTYPE"],
            isamendment=row["ISAMENDMENT"],
            amendment_type=row["AMENDMENTTYPE"],
            amendment_no=row["AMENDMENTNO"],
            filing_manager_name=row["FILINGMANAGER_NAME"],
            source_period=row["_source_period"],
        )
        for row in joined.toLocalIterator()
    ]


def filing_schema():
    """Explicit schema for the filing DataFrame: inference cannot read all-None columns."""
    from pyspark.sql.types import (
        BooleanType,
        DateType,
        IntegerType,
        StringType,
        StructField,
        StructType,
    )

    string_fields = (
        "accession_number",
        "fund_cik",
        "quarter",
        "submission_type",
        "report_type",
        "amendment_type",
        "filing_manager_name",
        "value_unit_as_filed",
        "resolved_role",
        "base_accession",
        "_source_period",
    )
    date_fields = ("filing_date", "period_of_report", "base_filing_date")
    bool_fields = (
        "is_holdings_report",
        "is_amendment",
        "is_restatement",
        "is_new_holdings",
        "is_effective",
        "base_is_restatement",
        "is_orphan_base",
        "holding_is_amendment",
        "row_is_amendment",
    )
    by_name = {name: StructField(name, StringType(), True) for name in string_fields}
    by_name.update({name: StructField(name, DateType(), True) for name in date_fields})
    by_name.update({name: StructField(name, BooleanType(), True) for name in bool_fields})
    by_name["amendment_no"] = StructField("amendment_no", IntegerType(), True)
    by_name["value_multiplier"] = StructField("value_multiplier", IntegerType(), True)
    return StructType([by_name[name] for name in FILING_COLUMNS])


def cusip_schema():
    from pyspark.sql.types import BooleanType, StringType, StructField, StructType

    return StructType(
        [
            StructField("cusip_as_filed", StringType(), True),
            StructField("cusip", StringType(), True),
            StructField("cusip_fixed_leading_zero", BooleanType(), True),
            StructField("cusip_format_ok", BooleanType(), True),
            StructField("cusip_check_digit_ok", BooleanType(), True),
        ]
    )


def build_filing_df(spark, filings: Sequence[Filing], resolutions: Mapping[str, Resolution]):
    """``silver.thirteenf_filing`` as a DataFrame."""
    rows = filing_rows(filings, resolutions)
    return spark.createDataFrame(rows, schema=filing_schema()).select(*FILING_COLUMNS)


def build_cusip_df(spark, infotable):
    """The distinct-CUSIP lookup, cleaned on the driver and sent back as a DataFrame."""
    values = [row["CUSIP"] for row in infotable.select("CUSIP").distinct().toLocalIterator()]
    return spark.createDataFrame(cusip_rows(values), schema=cusip_schema())


def build_holding_df(spark, infotable, filing_df, cusip_df):
    """``silver.thirteenf_holding``: one row per Bronze INFOTABLE row, cleaned.

    Nothing is filtered out -- not options, not PRN, not superseded amendments --
    so the row count must equal Bronze's, and Gold picks what it needs with
    ``is_effective`` and ``is_stock_holding``. The two joins are broadcast: both
    right-hand sides are small (one row per filing, one per distinct CUSIP) and
    both carry values the tested Python above worked out.
    """
    from pyspark.sql import functions as F

    def blank_to_null(column):
        """Bronze has '' where the warehouse has NULL (it reads every column as text)."""
        return F.when(F.trim(column) == F.lit(""), None).otherwise(F.trim(column))

    filing_side = filing_df.select(
        F.col("accession_number").alias("_acc"), *FILING_SIDE_FIELDS
    )
    cusip_side = cusip_df.select(
        F.col("cusip_as_filed").alias("_cusip_key"), *CUSIP_SIDE_FIELDS
    )

    # Bronze's CUSIP moves out of the way before anything is joined on: the
    # lookup brings in a lower-case `cusip`, and to Spark that is the same name.
    rows = infotable
    for sec_name, internal in INFOTABLE_RENAMES.items():
        rows = rows.withColumnRenamed(sec_name, internal)
    rows = rows.withColumn(
        "_cusip_as_filed", F.upper(blank_to_null(F.col(INFOTABLE_RENAMES["CUSIP"])))
    )

    # Against the real frame, not INFOTABLE_FIELDS: this is the one check that
    # sees Bronze's own _source_* columns and anything the SEC added to the
    # data set since that list was written.
    clashes = infotable_name_clashes(rows.columns)
    if clashes:
        raise AssertionError(
            "these column names exist on both sides of the join and Spark folds "
            "case, so every reference to them would be ambiguous: {}. Rename the "
            "Bronze side in INFOTABLE_RENAMES, or stop carrying the name on the "
            "join side (FILING_SIDE_FIELDS / CUSIP_SIDE_FIELDS).".format(
                ", ".join(clashes)
            )
        )

    rows = rows.join(F.broadcast(filing_side), F.col("ACCESSION_NUMBER") == F.col("_acc"), "left")
    rows = rows.join(
        F.broadcast(cusip_side), F.col("_cusip_as_filed").eqNullSafe(F.col("_cusip_key")), "left"
    )

    amount_type = F.upper(blank_to_null(F.col("SSHPRNAMTTYPE")))
    put_call = F.upper(blank_to_null(F.col("PUTCALL")))
    value_as_filed = F.col("VALUE").cast("decimal(38,0)")
    amount_as_filed = F.col("SSHPRNAMT").cast("decimal(38,0)")

    return rows.select(
        F.col("ACCESSION_NUMBER").alias("accession_number"),
        F.col("fund_cik"),
        F.col("quarter"),
        F.col("period_of_report"),
        F.col("filing_date"),
        F.col("cusip"),
        F.col("cusip_as_filed"),
        F.coalesce(F.col("cusip_fixed_leading_zero"), F.lit(False)).alias("cusip_fixed_leading_zero"),
        F.coalesce(F.col("cusip_format_ok"), F.lit(False)).alias("cusip_format_ok"),
        F.coalesce(F.col("cusip_check_digit_ok"), F.lit(False)).alias("cusip_check_digit_ok"),
        blank_to_null(F.col("NAMEOFISSUER")).alias("name_of_issuer"),
        blank_to_null(F.col("TITLEOFCLASS")).alias("title_of_class"),
        F.upper(blank_to_null(F.col("FIGI"))).alias("figi"),
        # The unit fix. The multiplier came from this filing's own date (1000
        # before 2023-01-03, 1 from it), so this is the only place VALUE is touched.
        (value_as_filed * F.coalesce(F.col("value_multiplier"), F.lit(1))).alias("value_usd"),
        value_as_filed.alias("value_as_filed"),
        F.col("value_unit_as_filed"),
        amount_as_filed.alias("amount_as_filed"),
        amount_type.alias("amount_type"),
        F.when(amount_type == F.lit(AMOUNT_TYPE_SHARES), amount_as_filed).alias("shares"),
        F.when(amount_type == F.lit(AMOUNT_TYPE_PRINCIPAL), amount_as_filed).alias("principal_usd"),
        put_call.alias("put_call"),
        put_call.isNotNull().alias("is_option"),
        ((amount_type == F.lit(AMOUNT_TYPE_SHARES)) & put_call.isNull()).alias("is_stock_holding"),
        F.upper(blank_to_null(F.col("INVESTMENTDISCRETION"))).alias("investment_discretion"),
        blank_to_null(F.col("OTHERMANAGER")).alias("other_manager"),
        F.col("VOTING_AUTH_SOLE").cast("decimal(38,0)").alias("voting_auth_sole"),
        F.col("VOTING_AUTH_SHARED").cast("decimal(38,0)").alias("voting_auth_shared"),
        F.col("VOTING_AUTH_NONE").cast("decimal(38,0)").alias("voting_auth_none"),
        F.coalesce(F.col("resolved_role"), F.lit(ROLE_NOT_HOLDINGS_REPORT)).alias("resolved_role"),
        F.coalesce(F.col("is_effective"), F.lit(False)).alias("is_effective"),
        F.col("base_accession"),
        F.coalesce(F.col("holding_is_amendment"), F.lit(False)).alias("holding_is_amendment"),
        F.coalesce(F.col("row_is_amendment"), F.lit(False)).alias("row_is_amendment"),
        F.col("_source_period"),
    )


def count_infotable_rows_for(infotable, filing_df) -> int:
    """Bronze INFOTABLE rows belonging to the filings in ``filing_df``.

    The expected side of the row-count check on a partial run. The plain
    Bronze count cannot be used there: it covers every quarter, while the run
    wrote only some. Narrowing Bronze by ``_source_period`` instead is what
    the check used to do, and it is exactly the comparison that could not see
    a partial run deleting the rest of a quarter -- both sides were built from
    the same periods, so they agreed by construction (Tianrun's review of
    PR #51, 11/21).
    """
    from pyspark.sql import functions as F

    keys = filing_df.select(F.col("accession_number").alias("_acc")).distinct()
    return infotable.join(
        F.broadcast(keys), F.col("ACCESSION_NUMBER") == F.col("_acc"), "inner"
    ).count()


def write_silver(spark, df, full_name: str, quarters: Optional[Sequence[str]] = None) -> None:
    """Write a Silver table, partitioned by ``quarter``.

    ``quarters=None`` is the normal run: a full rebuild from whatever Bronze
    holds. Passing quarters replaces those quarters whole, so the caller must
    hand over every row of them -- see ``quarters_for_periods``, which is how
    the notebook turns "I just loaded this data set file" into a safe set of
    quarters. Writing part of a quarter here deletes the rest of it.
    """
    writer = df.write.format("delta").partitionBy("quarter")
    if quarters and spark.catalog.tableExists(full_name):
        writer = writer.mode("overwrite").option("replaceWhere", replace_where_quarters(quarters))
    else:
        writer = writer.mode("overwrite").option("overwriteSchema", "true")
    writer.saveAsTable(full_name)


# --- The row-count check (the notebook's last section) --------------------


@dataclass(frozen=True)
class RowCheck:
    what: str
    bronze_rows: int
    silver_rows: int

    @property
    def diff(self) -> int:
        return self.silver_rows - self.bronze_rows

    @property
    def status(self) -> str:
        return "MATCH" if self.diff == 0 else "DIFF"


def check_rows(counts: Sequence[Tuple[str, int, int]]) -> List[RowCheck]:
    """Silver must keep every Bronze row: cleaning never drops one."""
    return [RowCheck(what=what, bronze_rows=int(bronze), silver_rows=int(silver)) for what, bronze, silver in counts]


def mismatches(checks: Iterable[RowCheck]) -> List[RowCheck]:
    return [check for check in checks if check.status == "DIFF"]


def format_rows(checks: Sequence[RowCheck]) -> str:
    if not checks:
        return "0 table(s) built"
    width = max(len("TABLE"), max(len(check.what) for check in checks))
    lines = [
        "{:<{w}}  {:>14}  {:>14}  {:>8}  {}".format(
            "TABLE", "BRONZE ROWS", "SILVER ROWS", "DIFF", "STATUS", w=width
        )
    ]
    for check in checks:
        lines.append(
            "{:<{w}}  {:>14}  {:>14}  {:>8}  {}".format(
                check.what,
                format(check.bronze_rows, ","),
                format(check.silver_rows, ","),
                format(check.diff, "+,") if check.diff else "0",
                check.status,
                w=width,
            )
        )
    bad = mismatches(checks)
    lines.append("")
    lines.append(
        "{} table(s), {} MATCH, {} DIFF".format(len(checks), len(checks) - len(bad), len(bad))
    )
    return "\n".join(lines)
