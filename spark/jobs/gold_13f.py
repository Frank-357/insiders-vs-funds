"""Gold for 13F: three-way join and the fund-buying numbers (CLO-54).

Silver -> Gold in three steps:

1. **Event dates.** The holder count for a quarter may only use filings that
   were public on the event day (quarter end + 45 days, rolled forward off
   weekends and holidays; spec section 4). Silver resolved its amendments with
   ``as_of=None``, i.e. everything SEC ever filed, so Gold re-resolves them
   against each quarter's event date. Skipping this is look-ahead: a late
   amendment filed in month 5 would count as if it had been public in month 2.
2. **Three-way join.** 13F holdings carry a CUSIP; Form 4 issuers are CIKs and
   prices are tickers. ``id_map`` (CLO-49, one CSV per quarter on GCS) is the
   bridge: CUSIP -> CIK -> ticker, point in time, one file per quarter.
3. **Holder counts, growth, percentile.** Distinct filer CIKs per (quarter,
   CUSIP) for the by-CUSIP table. For the signal, distinct filer CIKs per
   (quarter, issuer): every eligible common-stock CUSIP the company has that
   quarter counted together and deduplicated on the fund CIK, so a fund that
   holds both GOOG and GOOGL counts once (D10 rule A, ``signals.yaml`` v4,
   CLO-54). Then quarter-on-quarter growth matched by issuer CIK, then the
   80th percentile of that growth.

   Gold does **not** choose a price security (D10 rule B). That needs the
   entry-day price, which lives in Snowflake, so the backtest does it there
   (CLO-72, PR #56). The ``cusip`` / ``ticker`` / ``category`` /
   ``title_of_class`` columns on the issuer table are a label for reading the
   table; no number is computed from them.

What Gold cannot do, and why its percentile is not the signal
-------------------------------------------------------------
Spec section 2 puts five conditions on the universe the percentile is ranked
in. Databricks can apply three of them (security category, CUSIP check digit,
>= 10 holders last quarter). The other two need data that is not in the
lakehouse: "the issuer filed a Form 3/4/5 in the last 4 quarters" lives in
Cloud SQL, and "the stock has a price on the entry day" is a Snowflake
Marketplace table. So the column here is ``holder_growth_p80_lakehouse`` and
the flag is ``is_fund_buying_lakehouse``: honest about being ranked in a
superset of the real universe. Snowflake re-ranks on the full universe for the
actual signal; the per-issuer inputs it needs (``holders``, ``holders_prev``,
``holder_growth``) are in the table and do not change.

Performance (the rubric's "performance considered"), measured by the notebook
into ``gold.run_log``:

* Both Gold tables are partitioned by ``quarter``. Every downstream read is
  per quarter, and a re-run replaces one quarter's partition in place.
* ``id_map`` is ~5-10k rows per quarter, so it is broadcast rather than
  shuffled against the ~2-4M holding rows per quarter.
* Amendment resolution runs on the driver over Silver's filing table (hundreds
  of thousands of rows, not the holdings), the same shape Silver already uses,
  and reaches Spark as one small broadcast set of effective accession numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

SOURCE = "13f"

# --- Event dates (spec section 4) ----------------------------------------

DEADLINE_DAYS = 45

QUARTER_RE = re.compile(r"^(\d{4})Q([1-4])$")

_QUARTER_END_MONTH_DAY = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}


def quarter_end(quarter: str) -> date:
    """``"2025Q3"`` -> ``date(2025, 9, 30)``."""
    match = QUARTER_RE.match(quarter or "")
    if not match:
        raise ValueError("not a quarter label: {!r}".format(quarter))
    year = int(match.group(1))
    month, day = _QUARTER_END_MONTH_DAY[int(match.group(2))]
    return date(year, month, day)


def previous_quarter(quarter: str) -> str:
    """``"2025Q1"`` -> ``"2024Q4"``."""
    match = QUARTER_RE.match(quarter or "")
    if not match:
        raise ValueError("not a quarter label: {!r}".format(quarter))
    year, number = int(match.group(1)), int(match.group(2))
    return "{}Q{}".format(year - 1, 4) if number == 1 else "{}Q{}".format(year, number - 1)


def _roll_forward(day: date) -> date:
    """The next day the NYSE is open, ``day`` itself if it already is.

    Uses pandas' US federal holiday calendar, which is what
    ``ingestion/eda/thirteenf_eda.py`` uses for the same purpose. That calendar
    is not the NYSE one (it keeps Columbus Day and Veterans Day, which the NYSE
    trades, and misses Good Friday, which it does not), but for 13F deadlines
    the two agree exactly: every quarter from 2013Q2 to 2026Q2 was checked and
    no deadline moved. The four dates involved -- Feb 14, May 15, Aug 14,
    Nov 14 -- never roll into a day where the calendars differ.
    """
    import pandas as pd
    from pandas.tseries.holiday import USFederalHolidayCalendar

    offset = pd.offsets.CustomBusinessDay(calendar=USFederalHolidayCalendar())
    return offset.rollforward(pd.Timestamp(day)).date()


def event_date(quarter: str) -> date:
    """Quarter end + 45 days, rolled forward to a trading day (spec section 4).

    This is both SEC's 13F deadline and the spec's event day, on purpose: a
    filing that arrives on the deadline itself was public in time and counts.
    """
    return _roll_forward(quarter_end(quarter) + timedelta(days=DEADLINE_DAYS))


def event_dates(quarters: Iterable[str]) -> Dict[str, date]:
    """``{quarter: event date}``, which is what ``resolve_amendments`` takes."""
    return {quarter: event_date(quarter) for quarter in sorted(set(quarters))}


# --- id_map (CLO-49) ------------------------------------------------------

ID_MAP_CSV = "id_map_v1_{}.csv"

# Columns Gold reads. The file has more (name_13f, name_sim, method, ...);
# they stay in the file for whoever reviews a mapping by hand.
ID_MAP_COLUMNS: Tuple[str, ...] = (
    "cusip",
    "cusip6",
    "cik",
    "ticker",
    "category",
    "needs_review",
)

# Only these are linked to a Form 4 issuer at all (id_map README). ADR is a
# real mapping but spec D1 keeps ADRs out of the universe: their executives do
# not file Form 4, so they would all land in "no insider selling".
CATEGORY_COMMON = "common"
CATEGORY_ADR = "adr"
CATEGORY_UNKNOWN = "unknown"


def id_map_blob(quarter: str) -> str:
    """Where ``ingestion/id_map`` uploads one quarter's map (its README)."""
    if not QUARTER_RE.match(quarter or ""):
        raise ValueError("not a quarter label: {!r}".format(quarter))
    return "staged/id_map/{}/{}".format(quarter, ID_MAP_CSV.format(quarter))


def id_map_volume_file(volume_root: str, quarter: str) -> str:
    return "{}/{}/{}".format(volume_root.rstrip("/"), quarter, ID_MAP_CSV.format(quarter))


# --- Rules, read from config/signals.yaml --------------------------------
#
# CLAUDE.md: thresholds and rules are read from config/signals.yaml, never
# written into the code. Snowflake does the same through OPS.SIGNAL_CONFIG
# (snowflake/03_signal_config.py), so both sides move together when the yaml
# changes and the version is bumped.

SIGNALS_YAML = Path(__file__).resolve().parents[2] / "config" / "signals.yaml"

# The one D10 holder rule this job implements (signals.yaml v4, CLO-54): all of
# a company's eligible common stock counted together, deduplicated on the fund
# CIK. Gold writes the name into every row as ``holders_rule`` so a reader --
# and the backtest's check in PR #56 -- can tell which rule produced the number
# instead of guessing from the config version.
HOLDERS_RULE_COMBINE_DISTINCT_FUNDS = "combine_distinct_funds"
IMPLEMENTED_HOLDERS_RULES: Tuple[str, ...] = (HOLDERS_RULE_COMBINE_DISTINCT_FUNDS,)

MIN_HOLDERS_BASIS_PRIOR_QUARTER = "prior_quarter"

# fund_buying.require_positive_shares (signals.yaml v5, CLO-119): a 13F row
# with shares = 0 is not a holding. Some filers list thousands of securities
# at 0 shares as a placeholder, and counting those moves both the holder count
# and the 80th-percentile threshold in the quarters the filer comes and goes.
#
# Versions up to 4 were written before the key existed, so a missing key there
# means the old rule (count every row). From version 5 the key must be named:
# missing stops the run. A key that is present but not a boolean stops the run
# at any version. Same three rules as snowflake/06_signal_quarter.sql (-20007),
# so the two sides cannot drift apart silently.
REQUIRE_POSITIVE_SHARES_FROM_VERSION = 5

_MISSING = object()


@dataclass(frozen=True)
class SignalRules:
    """The part of ``config/signals.yaml`` this job has to obey."""

    version: int
    holders_rule: str
    min_prior_holders: int
    growth_percentile: float
    require_positive_shares: bool = False


def parse_signal_rules(config: Mapping[str, Any]) -> SignalRules:
    """Read the rules Gold implements, and refuse anything it does not.

    Loud on purpose. A config Gold does not understand must stop the run: the
    alternative is a Gold table built by one rule and stamped with the version
    of another, which is exactly what PR #56's check (-20104 / -20105) exists
    to catch downstream. Better to fail here, before anything is written.
    """
    fund_buying = config.get("fund_buying") or {}
    universe = config.get("universe") or {}

    multi_class = universe.get("multi_class")
    if not isinstance(multi_class, dict):
        raise ValueError(
            "config/signals.yaml universe.multi_class is {!r}, not a mapping. "
            "Gold needs the v4 shape with universe.multi_class.holders "
            "(CLO-54; the yaml change is PR #55).".format(multi_class)
        )
    holders_rule = multi_class.get("holders")
    if holders_rule not in IMPLEMENTED_HOLDERS_RULES:
        raise ValueError(
            "config/signals.yaml universe.multi_class.holders is {!r}; this job "
            "only implements {}. Teach gold_13f.py the new rule before building "
            "Gold with that config (CLO-54).".format(
                holders_rule, ", ".join(IMPLEMENTED_HOLDERS_RULES)
            )
        )

    basis = fund_buying.get("min_holders_basis")
    if basis != MIN_HOLDERS_BASIS_PRIOR_QUARTER:
        raise ValueError(
            "config/signals.yaml fund_buying.min_holders_basis is {!r}; Gold "
            "applies the holder floor to the previous quarter only "
            "({!r}, D2).".format(basis, MIN_HOLDERS_BASIS_PRIOR_QUARTER)
        )

    for key in ("min_holders", "growth_percentile"):
        if fund_buying.get(key) is None:
            raise ValueError("config/signals.yaml fund_buying.{} is missing".format(key))
    if config.get("version") is None:
        raise ValueError("config/signals.yaml has no version")
    version = int(config["version"])

    positive = fund_buying.get("require_positive_shares", _MISSING)
    if positive is _MISSING:
        if version >= REQUIRE_POSITIVE_SHARES_FROM_VERSION:
            raise ValueError(
                "config/signals.yaml fund_buying.require_positive_shares is "
                "missing at version {}. It is required from v{} (CLO-119); only "
                "version {} or earlier may leave it out, where it is read as "
                "false (the old rule: every 13F row counts, 0 shares too).".format(
                    version,
                    REQUIRE_POSITIVE_SHARES_FROM_VERSION,
                    REQUIRE_POSITIVE_SHARES_FROM_VERSION - 1,
                )
            )
        positive = False
    # isinstance(True, int) is True, so test for bool and nothing else: a yaml
    # `require_positive_shares: 1` must stop the run, not be read as true.
    if not isinstance(positive, bool):
        raise ValueError(
            "config/signals.yaml fund_buying.require_positive_shares is {!r}; "
            "it must be true or false (CLO-119).".format(positive)
        )

    return SignalRules(
        version=version,
        holders_rule=holders_rule,
        min_prior_holders=int(fund_buying["min_holders"]),
        growth_percentile=float(fund_buying["growth_percentile"]),
        require_positive_shares=positive,
    )


def load_signal_rules(path: Any = None) -> SignalRules:
    """Parse ``config/signals.yaml`` from the repo, or any path, for tests."""
    import yaml

    with open(str(path or SIGNALS_YAML), "r", encoding="utf-8") as handle:
        return parse_signal_rules(yaml.safe_load(handle))


# --- Universe, as far as the lakehouse can tell (spec section 2) ----------

# TITLEOFCLASS tokens that mean "not common stock" (spec section 2). Matched
# token by token, never as a substring of the whole title: UNITED STATES STL
# is common stock and a substring search would throw it out.
#
# Split in two because the tokens are not the same kind of word. The spec
# writes the list as stems, and a title says PREFERRED or NOTES at least as
# often as PREF or NOTE, so these match any token that starts with them:
NON_COMMON_STEMS: Tuple[str, ...] = (
    "PFD",
    "PREF",      # PREFERRED, PREFERENCE
    "NOTE",      # NOTES
    "BOND",      # BONDS
    "DEBT",
    "WARRANT",   # WARRANTS
    "RIGHT",     # RIGHTS
    "ETF",
)
# ...and these are short enough that a prefix match would catch real common
# stock (UNIT would eat UNITED), so they match the token exactly, or its
# plural:
NON_COMMON_EXACT: Tuple[str, ...] = ("WT", "UNIT", "FUND")

NON_COMMON_TOKENS: Tuple[str, ...] = NON_COMMON_STEMS + NON_COMMON_EXACT

_TOKEN_SPLIT_RE = re.compile(r"[^A-Z0-9]+")


def non_common_title_regex() -> str:
    """The same rule as ``title_looks_non_common``, for Spark's ``rlike``.

    The title test runs per holding row, so it has to be a SQL expression
    rather than a Python UDF. Two implementations of one rule is a liability,
    so ``test_the_regex_and_the_python_rule_agree`` runs both over a list of
    real-looking titles and requires the same answer on every one.
    """
    stems = "|".join(NON_COMMON_STEMS)
    exact = "|".join(NON_COMMON_EXACT)
    return r"(^|[^A-Z0-9])(({})[A-Z0-9]*|({})S?)($|[^A-Z0-9])".format(stems, exact)

# The two section-2 conditions Databricks cannot check. Named here so the
# notebook, the doc and the Linear comment all say the same thing.
UNIVERSE_CONDITIONS_NOT_APPLIED: Tuple[str, ...] = (
    "issuer filed a Form 3/4/5 in the 4 quarters before the event day (Cloud SQL)",
    "the stock has a price on the entry day (Snowflake Marketplace)",
)


def title_looks_non_common(title_of_class: Optional[str]) -> bool:
    """True when TITLEOFCLASS names a preferred, debt, warrant, unit or fund.

    ``PREFERRED SER A`` and ``NOTES 3.5%`` are caught by the stems;
    ``UNITED STATES STL`` is not, because the short tokens match exactly.
    An empty or missing title is not evidence either way, so it is False.
    """
    if not title_of_class:
        return False
    tokens = {token for token in _TOKEN_SPLIT_RE.split(title_of_class.upper()) if token}
    for token in tokens:
        if any(token.startswith(stem) for stem in NON_COMMON_STEMS):
            return True
        if any(token == exact or token == exact + "S" for exact in NON_COMMON_EXACT):
            return True
    return False


def security_in_universe(
    category: Optional[str], cik: Optional[str], title_of_class: Optional[str]
) -> bool:
    """Spec section 2, the "security category" row, as far as id_map can say.

    ``common`` is in. ``unknown`` is in when it resolved to an issuer CIK and
    the title does not look like something other than common stock -- those are
    mostly companies that later delisted, and dropping them would be exactly
    the survivorship bias the spec is guarding against. Everything else,
    including ``adr`` (D1), is out.
    """
    value = (category or "").strip().lower()
    if value == CATEGORY_COMMON:
        return True
    if value == CATEGORY_UNKNOWN:
        return bool(cik) and not title_looks_non_common(title_of_class)
    return False


def security_eligible(
    category: Optional[str],
    cik: Optional[str],
    title_of_class: Optional[str],
    check_digit_ok: bool,
) -> bool:
    """Is this CUSIP one of the company's eligible common shares?

    The per-CUSIP half of section 2: the security category (D1) and the CUSIP
    check digit (D9). Under D10 v4 this is also the test for "counts towards
    the company's holders". D9 drops the CUSIP, not the company: a bad check
    digit means that CUSIP is not counted and cannot be priced, while the
    company stays in on its other share classes (CLO-54 rule A, spec 2).
    """
    return security_in_universe(category, cik, title_of_class) and bool(check_digit_ok)


def company_in_universe_lakehouse(
    has_eligible_security: bool,
    holders_prev: Optional[int],
    min_prior_holders: int,
) -> bool:
    """The three section-2 conditions the lakehouse can apply, per company.

    Not the real universe -- see ``UNIVERSE_CONDITIONS_NOT_APPLIED`` and the
    module docstring. Deliberately a superset, so Snowflake narrows it rather
    than having to add rows back.
    """
    return (
        bool(has_eligible_security)
        and holders_prev is not None
        and holders_prev >= min_prior_holders
    )


# --- Holder counts, growth, percentile (spec 3.2) ------------------------


def holder_growth(holders: Optional[int], holders_prev: Optional[int]) -> Optional[float]:
    """``this / last - 1`` as a decimal (0.15 is +15%), or None.

    None when there is no previous quarter, and also when last quarter was 0:
    the growth is undefined, not infinite. In practice D2 (>= 10 holders last
    quarter) removes those rows from the ranking anyway, but the column is
    computed for every row, including the ones outside the universe.
    """
    if holders is None or holders_prev is None or holders_prev == 0:
        return None
    return holders / holders_prev - 1.0


def percentile_cont(values: Sequence[float], q: float) -> Optional[float]:
    """``PERCENTILE_CONT(q)``: linear interpolation between the two neighbours.

    Written out rather than taken from a library so the tests can pin it
    against the definition Snowflake and Spark both use -- the signal is
    "growth strictly greater than this number", so the two engines disagreeing
    in the last decimal would move stocks between cells.
    """
    if not 0.0 <= q <= 1.0:
        raise ValueError("q must be in [0, 1], got {!r}".format(q))
    clean = sorted(value for value in values if value is not None)
    if not clean:
        return None
    if len(clean) == 1:
        return float(clean[0])
    position = q * (len(clean) - 1)
    low = int(position)
    high = min(low + 1, len(clean) - 1)
    weight = position - low
    return float(clean[low] + (clean[high] - clean[low]) * weight)


def is_fund_buying(growth: Optional[float], threshold: Optional[float]) -> bool:
    """Strictly greater than the 80th percentile (spec 3.2).

    Strict on purpose. Holder counts are integers, so growth values tie heavily
    (a 10 -> 11 move is +0.1 for every stock that made it); ``>=`` would sweep
    a whole tie group in at once, and NTILE / PERCENT_RANK would split the tie
    group arbitrarily.
    """
    if growth is None or threshold is None:
        return False
    return growth > threshold


@dataclass(frozen=True)
class HolderRow:
    """One (quarter, CUSIP) after the three-way join.

    ``fund_ciks`` is which filers reported the CUSIP that quarter. D10 rule A
    needs it: a company's holder count is the distinct funds across all of its
    eligible CUSIPs, and that cannot be recovered from the per-CUSIP
    ``holders`` numbers, because a fund holding both GOOG and GOOGL is counted
    in each of them. Spark computes the same thing with ``countDistinct`` over
    the holding rows; this Python version is the specification the notebook is
    read against.
    """

    quarter: str
    cusip: str
    holders: int
    cik: Optional[str] = None
    ticker: Optional[str] = None
    category: Optional[str] = None
    title_of_class: Optional[str] = None
    check_digit_ok: bool = True
    fund_ciks: Tuple[str, ...] = ()

    @property
    def eligible(self) -> bool:
        """D1 and D9: may this CUSIP count towards the company (spec 2)."""
        return security_eligible(
            self.category, self.cik, self.title_of_class, self.check_digit_ok
        )


def combine_distinct_funds(rows: Sequence[HolderRow]) -> int:
    """D10 rule A: funds holding *any* eligible common stock of the company.

    Deduplicated on the fund CIK, so a fund that reports both share classes
    counts once. The signal asks whether funds like the company, not whether
    they like a share class, and counting one class only drops the holders of
    the others and jumps when a company adds a class (Google's C shares in
    2014). Decided 11/23 in CLO-54; ``signals.yaml`` calls it
    ``combine_distinct_funds``.
    """
    funds = set()
    for row in rows:
        if row.eligible:
            funds.update(row.fund_ciks)
    return len(funds)


def label_security(rows: Sequence[HolderRow]) -> Optional[HolderRow]:
    """A readable CUSIP for the company row: the eligible one most funds hold.

    A label, and nothing else. Holders come from ``combine_distinct_funds``
    over every eligible CUSIP, and the backtest chooses the security it prices
    on its own, in Snowflake, from the previous quarter (D10 rule B, CLO-72 /
    PR #56). No number in either Gold table is computed from what comes back
    from here, which is why choosing it with this quarter's counts is not
    look-ahead. Ties break on the CUSIP string so two runs agree.
    """
    eligible = [row for row in rows if row.eligible]
    if not eligible:
        return None
    return sorted(eligible, key=lambda row: (-row.holders, row.cusip))[0]


@dataclass(frozen=True)
class FundBuyingRow:
    """One (quarter, issuer CIK): the row the signal is computed on."""

    quarter: str
    cik: str
    cusip: Optional[str]
    ticker: Optional[str]
    holders: int
    holders_prev: Optional[int]
    holder_growth: Optional[float]
    in_universe_lakehouse: bool
    n_cusips: int = 0
    holders_rule: str = HOLDERS_RULE_COMBINE_DISTINCT_FUNDS
    require_positive_shares: bool = False


def fund_buying_rows(
    holders_by_quarter: Mapping[str, Sequence[HolderRow]],
    rules: SignalRules,
) -> List[FundBuyingRow]:
    """Collapse (quarter, CUSIP) to (quarter, issuer) and attach last quarter.

    The holder count is combined over the company's eligible CUSIPs and
    deduplicated on the fund CIK (D10 rule A), not read off one primary CUSIP
    as in v3. Quarters are matched **by issuer CIK, not by CUSIP** (spec 3.2):
    a CUSIP changes when a company does a reverse split, and matching on it
    would read as a ~100% drop in holders and push the company into "funds did
    not buy".

    Each quarter is grouped with its own quarter's id_map -- the caller passes
    one ``HolderRow`` list per quarter, already joined -- so last quarter's
    holders are attributed to the company the way last quarter's map saw it
    (spec 2, D10 v4). Snowflake's ``06_signal_quarter.sql`` still uses one
    map for both quarters; that difference is noted on PR #55.
    """
    by_company: Dict[Tuple[str, str], List[HolderRow]] = {}
    for quarter, rows in holders_by_quarter.items():
        for row in rows:
            if row.cik:
                by_company.setdefault((quarter, row.cik), []).append(row)

    holders: Dict[Tuple[str, str], int] = {
        key: combine_distinct_funds(rows) for key, rows in by_company.items()
    }

    out: List[FundBuyingRow] = []
    for (quarter, cik), rows in sorted(by_company.items()):
        label = label_security(rows)
        if label is None:
            # Nothing eligible this quarter -- only preferred, warrants, ADRs
            # or bad check digits. Not a candidate company, and Spark's
            # build_company_holders_df does not produce a row for it either.
            continue
        holders_prev = holders.get((previous_quarter(quarter), cik))
        count = holders[(quarter, cik)]
        out.append(
            FundBuyingRow(
                quarter=quarter,
                cik=cik,
                cusip=label.cusip if label is not None else None,
                ticker=label.ticker if label is not None else None,
                holders=count,
                holders_prev=holders_prev,
                holder_growth=holder_growth(count, holders_prev),
                in_universe_lakehouse=company_in_universe_lakehouse(
                    True, holders_prev, rules.min_prior_holders
                ),
                n_cusips=sum(1 for row in rows if row.eligible),
                holders_rule=rules.holders_rule,
                require_positive_shares=rules.require_positive_shares,
            )
        )
    return out


def thresholds_by_quarter(
    rows: Sequence[FundBuyingRow], percentile: float
) -> Dict[str, Optional[float]]:
    """The growth percentile per quarter, over the ranked set only."""
    growths: Dict[str, List[float]] = {}
    for row in rows:
        if row.in_universe_lakehouse and row.holder_growth is not None:
            growths.setdefault(row.quarter, []).append(row.holder_growth)
    return {
        quarter: percentile_cont(values, percentile)
        for quarter, values in growths.items()
    }


def missing_previous_quarters(
    output_quarters: Iterable[str],
    available_quarters: Iterable[str],
    history_starts_at: Optional[str] = None,
) -> List[str]:
    """Quarters we are about to write whose previous quarter is not in the input.

    Growth, the ">= 10 holders last quarter" floor and therefore the whole
    universe flag all read last quarter's holder count. When last quarter is
    not in the batch -- rebuilding a single quarter, or a quarter whose id_map
    has not been built -- all three come out NULL, and ``write_gold``'s
    ``replaceWhere`` would overwrite a good partition with that. The job stops
    instead of writing it (Tianrun's review of PR #52, 11/22).

    ``history_starts_at`` is the earliest quarter the input can ever have. The
    quarter before it does not exist, so a missing previous there is expected
    rather than a mistake.
    """
    available = set(available_quarters)
    missing: List[str] = []
    for quarter in sorted(set(output_quarters)):
        if previous_quarter(quarter) in available:
            continue
        if history_starts_at is not None and quarter <= history_starts_at:
            continue
        missing.append(quarter)
    return missing


# --- Table names and layout ----------------------------------------------

GOLD_HOLDERS_TABLE = "thirteenf_holders_by_cusip"
GOLD_FUND_BUYING_TABLE = "thirteenf_fund_buying"
GOLD_RUN_LOG_TABLE = "run_log"

PARTITION_COLUMN = "quarter"


def qualified_name(catalog: str, schema: str, table: str) -> str:
    return "{}.{}.{}".format(catalog, schema, table)


def replace_where_quarters(quarters: Sequence[str]) -> str:
    """The Delta predicate for replacing exactly the quarters just rebuilt."""
    if not quarters:
        raise ValueError("no quarters to replace")
    for quarter in quarters:
        if not QUARTER_RE.match(quarter or ""):
            raise ValueError("not a quarter label: {!r}".format(quarter))
    quoted = ", ".join("'{}'".format(quarter) for quarter in sorted(set(quarters)))
    return "{} IN ({})".format(PARTITION_COLUMN, quoted)


# --- Run log (the issue's "record the runtime and the partitioning") ------


@dataclass(frozen=True)
class RunStage:
    name: str
    seconds: float
    rows: Optional[int] = None
    note: str = ""


def format_run_log(stages: Sequence[RunStage]) -> str:
    """A fixed-width timing table for the notebook output and the Linear comment."""
    if not stages:
        return "0 stage(s)"
    width = max(len("STAGE"), max(len(stage.name) for stage in stages))
    lines = [
        "{:<{w}}  {:>10}  {:>14}  {}".format("STAGE", "SECONDS", "ROWS", "NOTE", w=width)
    ]
    for stage in stages:
        lines.append(
            "{:<{w}}  {:>10.1f}  {:>14}  {}".format(
                stage.name,
                stage.seconds,
                format(stage.rows, ",") if stage.rows is not None else "-",
                stage.note,
                w=width,
            )
        )
    lines.append("")
    lines.append("total {:.1f}s over {} stage(s)".format(sum(s.seconds for s in stages), len(stages)))
    return "\n".join(lines)


class Timer:
    """``with timer("read silver"):`` -- collects RunStage rows for the log."""

    def __init__(self) -> None:
        self.stages: List[RunStage] = []
        self._name = ""
        self._note = ""
        self._start = 0.0
        self.rows: Optional[int] = None

    def __call__(self, name: str, note: str = "") -> "Timer":
        self._name = name
        self._note = note
        self.rows = None
        return self

    def __enter__(self) -> "Timer":
        import time

        self._start = time.monotonic()
        return self

    def __exit__(self, *exc: Any) -> None:
        import time

        self.stages.append(
            RunStage(
                name=self._name,
                seconds=time.monotonic() - self._start,
                rows=self.rows,
                note=self._note,
            )
        )

    def report(self) -> str:
        return format_run_log(self.stages)


# --- Spark -----------------------------------------------------------------

# Spark reads the id_map CSVs with quoting ON, unlike the SEC TSVs: id_map is
# written by pandas' to_csv, so an issuer name containing a comma is quoted.
ID_MAP_READ_OPTIONS: Mapping[str, str] = {
    "sep": ",",
    "header": "true",
    "inferSchema": "false",
    "quote": '"',
    "escape": '"',
    "multiLine": "true",
    "mode": "PERMISSIVE",
    "encoding": "UTF-8",
}


def read_id_map(spark, path: str, quarter: str):
    """One quarter's id_map CSV, narrowed to the columns Gold joins on."""
    from pyspark.sql import functions as F

    df = spark.read.options(**ID_MAP_READ_OPTIONS).csv(path)
    missing = [column for column in ID_MAP_COLUMNS if column not in df.columns]
    if missing:
        raise KeyError(
            "{} has no column(s) {}; it has {}".format(
                path, ", ".join(missing), ", ".join(df.columns)
            )
        )
    return (
        df.select(*ID_MAP_COLUMNS)
        .withColumn("cusip", F.upper(F.trim(F.col("cusip"))))
        .withColumn("cik", F.when(F.trim(F.col("cik")) == "", None).otherwise(F.trim(F.col("cik"))))
        .withColumn("ticker", F.upper(F.trim(F.col("ticker"))))
        .withColumn("category", F.lower(F.trim(F.col("category"))))
        .withColumn("quarter", F.lit(quarter))
        .dropDuplicates(["quarter", "cusip"])
    )


SILVER_FILING_TABLE = "thirteenf_filing"
SILVER_HOLDING_TABLE = "thirteenf_holding"

# What building a Filing needs. Silver stores these already typed, so unlike
# silver.read_filings (which parses Bronze strings) this is a straight read.
SILVER_FILING_FIELDS: Tuple[str, ...] = (
    "accession_number",
    "fund_cik",
    "filing_date",
    "period_of_report",
    "quarter",
    "submission_type",
    "report_type",
    "is_amendment",
    "amendment_type",
    "amendment_no",
    "filing_manager_name",
    "_source_period",
)


def filing_from_silver(row: Mapping[str, Any]):
    """One ``silver.thirteenf_filing`` row back into a ``Filing``."""
    from jobs.silver_13f import Filing

    return Filing(
        accession=row["accession_number"],
        fund_cik=row["fund_cik"],
        filing_date=row["filing_date"],
        period_of_report=row["period_of_report"],
        quarter=row["quarter"],
        submission_type=row["submission_type"],
        report_type=row["report_type"],
        is_amendment=bool(row["is_amendment"]),
        amendment_type=row["amendment_type"],
        amendment_no=row["amendment_no"],
        filing_manager_name=row["filing_manager_name"],
        source_period=row["_source_period"],
    )


def read_silver_filings(spark, catalog: str, schema: str) -> List[Any]:
    """Every filing Silver holds, as ``Filing`` objects on the driver.

    All of them, never a subset, even when only some quarters are being
    rebuilt: the amendment rules resolve inside a (fund, quarter) group, and a
    quarter's filings are spread over several data set files (52 of 53
    quarters are, CLO-76). This is the filing table, not the holding table --
    hundreds of thousands of rows, the same thing Silver already collects.
    """
    name = qualified_name(catalog, schema, SILVER_FILING_TABLE)
    rows = spark.table(name).select(*SILVER_FILING_FIELDS).collect()
    return [filing_from_silver(row.asDict()) for row in rows]


def effective_accessions(resolutions: Mapping[str, Any]) -> List[str]:
    """The accession numbers whose INFOTABLE rows count, as of the event day."""
    return sorted(
        accession
        for accession, resolution in resolutions.items()
        if resolution.is_effective
    )


def effective_df(spark, accessions: Sequence[str]):
    """The effective accession numbers as a one-column DataFrame to broadcast."""
    from pyspark.sql.types import StringType, StructField, StructType

    schema = StructType([StructField("accession_number", StringType(), False)])
    return spark.createDataFrame([(value,) for value in accessions], schema=schema)


def quarter_pairs_df(spark, quarters: Sequence[str]):
    """``(quarter, prev_quarter)`` for the quarters in play, to broadcast.

    Built from the tested Python rather than reimplemented as a SQL string
    expression, so the year wrap (2025Q1 -> 2024Q4) has one definition.
    """
    from pyspark.sql.types import StringType, StructField, StructType

    schema = StructType(
        [
            StructField("quarter", StringType(), False),
            StructField("prev_quarter", StringType(), False),
        ]
    )
    rows = [(quarter, previous_quarter(quarter)) for quarter in sorted(set(quarters))]
    return spark.createDataFrame(rows, schema=schema)


def primary_titles_df(stock_df):
    """The TITLEOFCLASS most holding rows report for each (quarter, CUSIP).

    One CUSIP is one security, so the titles should already agree; taking the
    most frequent one (ties broken alphabetically) keeps a single mistyped row
    from deciding whether the security is common stock, and keeps the answer
    the same on every run.
    """
    from pyspark.sql import Window
    from pyspark.sql import functions as F

    ordering = Window.partitionBy("quarter", "cusip").orderBy(
        F.col("title_rows").desc(), F.col("title_of_class").asc()
    )
    return (
        stock_df.where(F.col("title_of_class").isNotNull())
        .groupBy("quarter", "cusip", "title_of_class")
        .agg(F.count(F.lit(1)).alias("title_rows"))
        .withColumn("rank", F.row_number().over(ordering))
        .where(F.col("rank") == 1)
        .select("quarter", "cusip", "title_of_class")
    )


def stock_holdings_df(
    spark,
    holding_df,
    accessions: Sequence[str],
    require_positive_shares: bool = False,
):
    """The holding rows that count: stock only, usable CUSIP, public that day.

    Spec 3.2: ``SSHPRNAMTTYPE = 'SH'`` and no PUTCALL, and only filings that
    were already public on the event day.

    Split out of ``build_holders_df`` because D10 rule A needs the rows
    themselves. Deduplicating funds across a company's share classes cannot be
    done from the per-CUSIP counts -- by then the fund that held both GOOG and
    GOOGL has already been counted twice.

    ``require_positive_shares`` (signals.yaml v5, CLO-119) drops a fund's rows
    for a CUSIP when the fund's **total** for that (quarter, fund, CUSIP) is
    not above zero. Summing first is what makes this the same rule Snowflake
    applies: ``06_signal_quarter.sql`` filters ``FACT_FUND_HOLDING.shares > 0``,
    and that table is already one row per (fund, CUSIP, quarter), summed from
    the INFOTABLE rows (docs/data_model.md, MART.fact_fund_holding). Here the
    rows are still per INFOTABLE line -- a fund reports the same CUSIP several
    times, for different managers or voting authority -- so filtering line by
    line would keep a fund whose lines cancel out to zero, and drop one whose
    lines are 0 and 500. Neither is what 06 counts.

    A null ``shares`` behaves the same on both sides: SUM over nulls is null,
    ``null > 0`` is not true, and the fund is not a holder.
    """
    from pyspark.sql import Window
    from pyspark.sql import functions as F

    stock = holding_df.where(
        F.col("is_stock_holding") & F.col("cusip_format_ok") & F.col("cusip").isNotNull()
    ).join(F.broadcast(effective_df(spark, accessions)), on="accession_number", how="inner")

    if not require_positive_shares:
        return stock

    # A window rather than groupBy + join back: one shuffle instead of two,
    # and every column of the row survives untouched.
    per_fund_cusip = Window.partitionBy("quarter", "fund_cik", "cusip")
    return (
        stock.withColumn("_fund_cusip_shares", F.sum("shares").over(per_fund_cusip))
        .where(F.col("_fund_cusip_shares") > 0)
        .drop("_fund_cusip_shares")
    )


# The two Gold tables' output columns, in the order 10_gold_publish.sql
# declares them. Named rather than left implicit in the .select() calls so that
# test_publish_gold.py can hold them against the RAW DDL: COPY matches by name
# and drops a column the table does not have WITHOUT an error (Tianrun's review
# of PR #53, 11/27), so a column added here and not there would simply never
# arrive in Snowflake, and nothing before the backtest's -20104 would say so.
HOLDERS_BY_CUSIP_COLUMNS: Tuple[str, ...] = (
    "quarter",
    "cusip",
    "holders",
    "holding_rows",
    "value_usd",
    "cusip_check_digit_ok",
    "title_of_class",
    "title_looks_non_common",
    "cusip6",
    "cik",
    "ticker",
    "category",
    "needs_review",
    "in_universe_lakehouse",
)

FUND_BUYING_COLUMNS: Tuple[str, ...] = (
    "quarter",
    "cik",
    "cusip",
    "ticker",
    "category",
    "title_of_class",
    "holders",
    "holders_rule",
    "require_positive_shares",
    "n_cusips",
    "prev_quarter",
    "cusip_prev",
    "holders_prev",
    "holder_growth",
    "holder_growth_p80_lakehouse",
    "in_universe_lakehouse",
    "is_fund_buying_lakehouse",
    "holding_rows",
    "value_usd",
    "needs_review",
)


def build_holders_df(spark, stock_df, id_map_df):
    """(quarter, CUSIP) -> how many funds held it, plus the id_map join.

    ``countDistinct`` on the filer CIK rather than a row count -- one fund can
    report the same CUSIP on several rows, for different managers or voting
    authority.
    """
    from pyspark.sql import functions as F

    stock = stock_df

    counts = stock.groupBy("quarter", "cusip").agg(
        F.countDistinct("fund_cik").alias("holders"),
        F.count(F.lit(1)).alias("holding_rows"),
        F.sum("value_usd").alias("value_usd"),
        # cusip_check_digit_ok is a property of the CUSIP string, so every row
        # agrees; min() turns "all rows say ok" into the column.
        F.min(F.col("cusip_check_digit_ok").cast("int")).cast("boolean").alias("cusip_check_digit_ok"),
    )

    return (
        counts.join(primary_titles_df(stock), on=["quarter", "cusip"], how="left")
        # id_map is ~5-10k rows per quarter against millions of holding rows:
        # broadcast it rather than shuffle both sides.
        .join(F.broadcast(id_map_df), on=["quarter", "cusip"], how="left")
        # upper() before the match, and lower() on the category: the Python
        # rules fold case (``title_looks_non_common`` upper-cases, and
        # ``security_in_universe`` lower-cases and strips), so matching the raw
        # column here would disagree with them. A title written "Preferred
        # Stock" rather than "PREFERRED STOCK" would be read as common stock
        # and, under rule A, counted into the company's holders
        # (Tianrun's review of PR #52, 11/22).
        .withColumn(
            "title_looks_non_common",
            F.coalesce(
                F.upper(F.col("title_of_class")).rlike(non_common_title_regex()), F.lit(False)
            ),
        )
        .withColumn("_category", F.lower(F.trim(F.col("category"))))
        .withColumn(
            "in_universe_lakehouse",
            (
                (F.col("_category") == F.lit(CATEGORY_COMMON))
                | (
                    (F.col("_category") == F.lit(CATEGORY_UNKNOWN))
                    & F.col("cik").isNotNull()
                    & (~F.col("title_looks_non_common"))
                )
            )
            & F.col("cusip_check_digit_ok"),
        )
        # select, not drop("_category"): this pins the output shape to what the
        # RAW table declares, so a column arriving from a wider id_map cannot
        # ride along unnoticed into a COPY that would drop it anyway.
        .select(*HOLDERS_BY_CUSIP_COLUMNS)
    )


def build_company_holders_df(spark, stock_df, holders_df):
    """D10 rule A: distinct funds per (quarter, issuer CIK) over every eligible CUSIP.

    Not the sum of the per-CUSIP counts, and not the biggest of them: a fund
    that reports two share classes of the same company must count once. So the
    holding rows are joined back to the eligible (quarter, CUSIP) -> issuer
    rows and counted with ``countDistinct`` on the fund CIK -- the same thing
    ``combine_distinct_funds`` does in Python.

    Each quarter joins its own quarter's id_map, because ``holders_df`` was
    built that way, so a company that remapped between quarters is compared
    with itself (spec 2, D10 v4).
    """
    from pyspark.sql import functions as F

    eligible = holders_df.where(
        F.col("in_universe_lakehouse") & F.col("cik").isNotNull()
    ).select("quarter", "cusip", "cik")

    return (
        stock_df.join(F.broadcast(eligible), on=["quarter", "cusip"], how="inner")
        .groupBy("quarter", "cik")
        .agg(
            F.countDistinct("fund_cik").alias("holders"),
            F.countDistinct("cusip").alias("n_cusips"),
            F.count(F.lit(1)).alias("holding_rows"),
            F.sum("value_usd").alias("value_usd"),
        )
    )


def company_label_df(holders_df):
    """One readable CUSIP per (quarter, issuer): the eligible one most funds hold.

    A label for reading the table. See ``label_security``: no number is
    computed from it, and the backtest picks the security it prices itself
    (D10 rule B, PR #56).
    """
    from pyspark.sql import Window
    from pyspark.sql import functions as F

    ordering = Window.partitionBy("quarter", "cik").orderBy(
        F.col("holders").desc(), F.col("cusip").asc()
    )
    return (
        holders_df.where(F.col("in_universe_lakehouse") & F.col("cik").isNotNull())
        .withColumn("_rank", F.row_number().over(ordering))
        .where(F.col("_rank") == 1)
        .select("quarter", "cik", "cusip", "ticker", "category", "title_of_class", "needs_review")
    )


def build_fund_buying_df(
    spark,
    company_df,
    label_df,
    quarters: Sequence[str],
    rules: SignalRules,
    history_starts_at: Optional[str] = None,
):
    """(quarter, issuer CIK): holders, growth, the percentile, and the label.

    ``company_df`` comes from ``build_company_holders_df`` and must already
    cover each output quarter *and* the quarter before it; the guard below
    stops the run rather than write NULL growth over a good partition. The
    quarters are matched on ``cik``, never on ``cusip``: a reverse split gives
    a company a new CUSIP, and matching on it would read as a ~100% drop
    (spec 3.2).

    Only ``quarters`` come out. The extra previous quarters in ``company_df``
    are there to be counted against, not to be rewritten.
    """
    from pyspark.sql import functions as F

    available = sorted(
        row["quarter"] for row in company_df.select("quarter").distinct().collect()
    )
    missing = missing_previous_quarters(quarters, available, history_starts_at)
    if missing:
        raise ValueError(
            "no previous quarter to compare against for {}. Growth, the >= {} "
            "holders floor and in_universe_lakehouse would all be NULL, and a "
            "partial write would replace good partitions with that. Rebuild "
            "with {} included, or pass history_starts_at when the input really "
            "does begin there. Input has: {}.".format(
                ", ".join(missing),
                rules.min_prior_holders,
                ", ".join(sorted({previous_quarter(q) for q in missing})),
                ", ".join(available) or "no quarters",
            )
        )

    previous = company_df.select(
        F.col("quarter").alias("prev_quarter"),
        F.col("cik"),
        F.col("holders").alias("holders_prev"),
    )
    previous_label = label_df.select(
        F.col("quarter").alias("prev_quarter"),
        F.col("cik"),
        F.col("cusip").alias("cusip_prev"),
    )

    joined = (
        # inner, not left: this is what restricts the output to `quarters`
        # while company_df still carries the previous quarters to count.
        company_df.join(F.broadcast(quarter_pairs_df(spark, quarters)), on="quarter", how="inner")
        .join(label_df, on=["quarter", "cik"], how="left")
        .join(previous, on=["prev_quarter", "cik"], how="left")
        .join(previous_label, on=["prev_quarter", "cik"], how="left")
        .withColumn(
            "holder_growth",
            F.when(F.col("holders_prev") > 0, F.col("holders") / F.col("holders_prev") - 1.0),
        )
        .withColumn(
            # company_df only has companies with at least one eligible CUSIP,
            # so the security conditions are already met here; what is left of
            # the lakehouse universe is D2. coalesce because holders_prev is
            # NULL for a company that was not held at all last quarter.
            "in_universe_lakehouse",
            F.coalesce(
                F.col("holders_prev") >= F.lit(rules.min_prior_holders), F.lit(False)
            ),
        )
        .withColumn("holders_rule", F.lit(rules.holders_rule))
        # Stamped per row for the same reason as holders_rule: CLO-119 moves
        # the holder counts (~0.9% of "funds buying" flips) without changing
        # any threshold, so a reader holding two Gold runs side by side cannot
        # otherwise tell which rule produced them. PR #56's backtest check
        # reads this table, not the config.
        .withColumn("require_positive_shares", F.lit(rules.require_positive_shares))
    )

    # Exact percentile, not percentile_approx: the signal is "strictly greater
    # than this number", so an approximation would move stocks between cells.
    thresholds = (
        joined.where(F.col("in_universe_lakehouse") & F.col("holder_growth").isNotNull())
        .groupBy("quarter")
        .agg(
            F.expr("percentile(holder_growth, {})".format(rules.growth_percentile)).alias(
                "holder_growth_p80_lakehouse"
            )
        )
    )

    return (
        joined.join(F.broadcast(thresholds), on="quarter", how="left")
        .withColumn(
            "is_fund_buying_lakehouse",
            F.coalesce(
                F.col("in_universe_lakehouse")
                & (F.col("holder_growth") > F.col("holder_growth_p80_lakehouse")),
                F.lit(False),
            ),
        )
        .select(*FUND_BUYING_COLUMNS)
    )


def write_gold(spark, df, full_name: str, quarters: Optional[Sequence[str]] = None) -> None:
    """Write a Gold table, replacing whole quarters.

    Same shape as Silver's writer: partitioned by ``quarter``; a full rebuild
    overwrites, a partial one replaces only the quarters it rebuilt, so the
    other 50 stay put.

    ``mergeSchema`` on the partial path: ``replaceWhere`` does not carry
    ``overwriteSchema``, so the first partial run after a column is added
    (``holders_rule``, ``n_cusips``, now ``require_positive_shares``) fails on
    an existing table without it.
    """
    writer = df.write.format("delta").partitionBy(PARTITION_COLUMN)
    if quarters and spark.catalog.tableExists(full_name):
        writer = (
            writer.mode("overwrite")
            .option("replaceWhere", replace_where_quarters(quarters))
            .option("mergeSchema", "true")
        )
    else:
        writer = writer.mode("overwrite").option("overwriteSchema", "true")
    writer.saveAsTable(full_name)
