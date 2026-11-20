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
   CUSIP), then one primary CUSIP per issuer (D10), then quarter-on-quarter
   growth matched by issuer CIK, then the 80th percentile of that growth.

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


# --- Universe, as far as the lakehouse can tell (spec section 2) ----------

MIN_PRIOR_HOLDERS = 10  # D2: at least this many holders LAST quarter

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


def in_universe_lakehouse(
    category: Optional[str],
    cik: Optional[str],
    title_of_class: Optional[str],
    check_digit_ok: bool,
    holders_prev: Optional[int],
) -> bool:
    """The three section-2 conditions the lakehouse can apply.

    Not the real universe -- see ``UNIVERSE_CONDITIONS_NOT_APPLIED`` and the
    module docstring. Deliberately a superset, so Snowflake narrows it rather
    than having to add rows back.
    """
    return (
        security_in_universe(category, cik, title_of_class)
        and bool(check_digit_ok)
        and holders_prev is not None
        and holders_prev >= MIN_PRIOR_HOLDERS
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


FUND_BUYING_PERCENTILE = 0.80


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
    """One (quarter, CUSIP) after the three-way join."""

    quarter: str
    cusip: str
    holders: int
    cik: Optional[str] = None
    ticker: Optional[str] = None
    category: Optional[str] = None
    title_of_class: Optional[str] = None
    check_digit_ok: bool = True


def pick_primary_cusip(rows: Sequence[HolderRow]) -> Optional[HolderRow]:
    """D10: one CUSIP per issuer per quarter -- the one the most funds hold.

    Ties break on the CUSIP string so two runs, and the lakehouse and the
    warehouse, pick the same one.

    Note for review: D10's wording in section 2 is "the one with the most
    holders LAST quarter", while section 3.2 says "this quarter and last
    quarter each use their own quarter's primary CUSIP". This follows 3.2,
    because 3.2 is the paragraph that defines this computation and is
    self-consistent (a quarter's primary does not depend on a quarter that may
    not exist). Flagged in the Linear comment for Frank to settle.
    """
    if not rows:
        return None
    return sorted(rows, key=lambda row: (-row.holders, row.cusip))[0]


@dataclass(frozen=True)
class FundBuyingRow:
    """One (quarter, issuer CIK): the row the signal is computed on."""

    quarter: str
    cik: str
    cusip: str
    ticker: Optional[str]
    holders: int
    holders_prev: Optional[int]
    holder_growth: Optional[float]
    in_universe_lakehouse: bool


def fund_buying_rows(
    holders_by_quarter: Mapping[str, Sequence[HolderRow]]
) -> List[FundBuyingRow]:
    """Collapse (quarter, CUSIP) to (quarter, issuer) and attach last quarter.

    Quarters are matched **by issuer CIK, not by CUSIP** (spec 3.2): a CUSIP
    changes when a company does a reverse split, and matching on it would read
    as a ~100% drop in holders and push the company into "funds did not buy".
    """
    primary: Dict[Tuple[str, str], HolderRow] = {}
    for quarter, rows in holders_by_quarter.items():
        by_cik: Dict[str, List[HolderRow]] = {}
        for row in rows:
            if row.cik:
                by_cik.setdefault(row.cik, []).append(row)
        for cik, cik_rows in by_cik.items():
            best = pick_primary_cusip(cik_rows)
            if best is not None:
                primary[(quarter, cik)] = best

    out: List[FundBuyingRow] = []
    for (quarter, cik), row in sorted(primary.items()):
        previous = primary.get((previous_quarter(quarter), cik))
        holders_prev = previous.holders if previous is not None else None
        out.append(
            FundBuyingRow(
                quarter=quarter,
                cik=cik,
                cusip=row.cusip,
                ticker=row.ticker,
                holders=row.holders,
                holders_prev=holders_prev,
                holder_growth=holder_growth(row.holders, holders_prev),
                in_universe_lakehouse=in_universe_lakehouse(
                    row.category, row.cik, row.title_of_class, row.check_digit_ok, holders_prev
                ),
            )
        )
    return out


def thresholds_by_quarter(rows: Sequence[FundBuyingRow]) -> Dict[str, Optional[float]]:
    """The 80th percentile of growth per quarter, over the ranked set only."""
    growths: Dict[str, List[float]] = {}
    for row in rows:
        if row.in_universe_lakehouse and row.holder_growth is not None:
            growths.setdefault(row.quarter, []).append(row.holder_growth)
    return {
        quarter: percentile_cont(values, FUND_BUYING_PERCENTILE)
        for quarter, values in growths.items()
    }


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


def build_holders_df(spark, holding_df, accessions: Sequence[str], id_map_df):
    """(quarter, CUSIP) -> how many funds held it, plus the id_map join.

    Only stock holdings (spec 3.2: ``SSHPRNAMTTYPE = 'SH'`` and no PUTCALL),
    only filings that were public on the event day, and ``countDistinct`` on
    the filer CIK rather than a row count -- one fund can report the same CUSIP
    on several rows, for different managers or voting authority.
    """
    from pyspark.sql import functions as F

    stock = holding_df.where(
        F.col("is_stock_holding") & F.col("cusip_format_ok") & F.col("cusip").isNotNull()
    ).join(F.broadcast(effective_df(spark, accessions)), on="accession_number", how="inner")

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
        .withColumn(
            "title_looks_non_common",
            F.coalesce(F.col("title_of_class").rlike(non_common_title_regex()), F.lit(False)),
        )
        .withColumn(
            "in_universe_lakehouse",
            (
                (F.col("category") == F.lit(CATEGORY_COMMON))
                | (
                    (F.col("category") == F.lit(CATEGORY_UNKNOWN))
                    & F.col("cik").isNotNull()
                    & (~F.col("title_looks_non_common"))
                )
            )
            & F.col("cusip_check_digit_ok"),
        )
    )


def build_fund_buying_df(spark, holders_df, quarters: Sequence[str]):
    """(quarter, issuer CIK): primary CUSIP, holders, growth, 80th percentile.

    The quarters are matched on ``cik``, never on ``cusip``: a reverse split
    gives a company a new CUSIP, and matching on it would read as a ~100% drop
    (spec 3.2).
    """
    from pyspark.sql import Window
    from pyspark.sql import functions as F

    with_cik = holders_df.where(F.col("cik").isNotNull())
    ordering = Window.partitionBy("quarter", "cik").orderBy(
        F.col("holders").desc(), F.col("cusip").asc()
    )
    primary = (
        with_cik.withColumn("rank", F.row_number().over(ordering))
        .where(F.col("rank") == 1)
        .drop("rank")
    )

    previous = primary.select(
        F.col("quarter").alias("prev_quarter"),
        F.col("cik"),
        F.col("holders").alias("holders_prev"),
        F.col("cusip").alias("cusip_prev"),
    )
    joined = (
        primary.join(F.broadcast(quarter_pairs_df(spark, quarters)), on="quarter", how="left")
        .join(previous, on=["prev_quarter", "cik"], how="left")
        .withColumn(
            "holder_growth",
            F.when(F.col("holders_prev") > 0, F.col("holders") / F.col("holders_prev") - 1.0),
        )
        .withColumn(
            "in_universe_lakehouse",
            F.col("in_universe_lakehouse") & (F.col("holders_prev") >= F.lit(MIN_PRIOR_HOLDERS)),
        )
    )

    # Exact percentile, not percentile_approx: the signal is "strictly greater
    # than this number", so an approximation would move stocks between cells.
    thresholds = (
        joined.where(F.col("in_universe_lakehouse") & F.col("holder_growth").isNotNull())
        .groupBy("quarter")
        .agg(
            F.expr("percentile(holder_growth, {})".format(FUND_BUYING_PERCENTILE)).alias(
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
        .select(
            "quarter",
            "cik",
            "cusip",
            "ticker",
            "category",
            "title_of_class",
            "holders",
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
    )


def write_gold(spark, df, full_name: str, quarters: Optional[Sequence[str]] = None) -> None:
    """Write a Gold table, replacing whole quarters.

    Same shape as Silver's writer: partitioned by ``quarter``; a full rebuild
    overwrites, a partial one replaces only the quarters it rebuilt, so the
    other 50 stay put.
    """
    writer = df.write.format("delta").partitionBy(PARTITION_COLUMN)
    if quarters and spark.catalog.tableExists(full_name):
        writer = writer.mode("overwrite").option("replaceWhere", replace_where_quarters(quarters))
    else:
        writer = writer.mode("overwrite").option("overwriteSchema", "true")
    writer.saveAsTable(full_name)
