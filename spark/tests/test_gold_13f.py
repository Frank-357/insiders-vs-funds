"""Tests for spark/jobs/gold_13f.py (CLO-54).

No Spark. These cover the arithmetic the signal rests on: which day counts as
"public by now", how a company's holders are counted across its share classes
(D10 rule A), how growth is matched across quarters, and where the 80th
percentile lands. Every one of those is a place where a quiet mistake would
move stocks between the 2x2 cells and never raise an error.
"""

from datetime import date, timedelta

import pytest
import yaml

from jobs import gold_13f
from jobs.gold_13f import (
    CATEGORY_ADR,
    CATEGORY_COMMON,
    CATEGORY_UNKNOWN,
    DEADLINE_DAYS,
    HOLDERS_RULE_COMBINE_DISTINCT_FUNDS,
    REQUIRE_POSITIVE_SHARES_FROM_VERSION,
    SIGNALS_YAML,
    UNIVERSE_CONDITIONS_NOT_APPLIED,
    FundBuyingRow,
    HolderRow,
    RunStage,
    SignalRules,
    Timer,
    combine_distinct_funds,
    company_in_universe_lakehouse,
    event_date,
    event_dates,
    format_run_log,
    fund_buying_rows,
    holder_growth,
    id_map_blob,
    id_map_volume_file,
    is_fund_buying,
    label_security,
    load_signal_rules,
    missing_previous_quarters,
    non_common_title_regex,
    parse_signal_rules,
    percentile_cont,
    previous_quarter,
    qualified_name,
    quarter_end,
    replace_where_quarters,
    security_eligible,
    security_in_universe,
    thresholds_by_quarter,
    title_looks_non_common,
)

MIN_PRIOR_HOLDERS = 10  # D2 in config/signals.yaml; see the config tests below
GROWTH_PERCENTILE = 0.80


def rules(
    holders_rule=HOLDERS_RULE_COMBINE_DISTINCT_FUNDS,
    min_prior_holders=MIN_PRIOR_HOLDERS,
    growth_percentile=GROWTH_PERCENTILE,
    require_positive_shares=False,
):
    return SignalRules(
        version=4,
        holders_rule=holders_rule,
        min_prior_holders=min_prior_holders,
        growth_percentile=growth_percentile,
        require_positive_shares=require_positive_shares,
    )


def config_v4(**overrides):
    """A signals.yaml the way v4 writes the parts Gold reads."""
    config = {
        "version": 4,
        "fund_buying": {
            "min_holders": MIN_PRIOR_HOLDERS,
            "min_holders_basis": "prior_quarter",
            "growth_percentile": GROWTH_PERCENTILE,
        },
        "universe": {"multi_class": {"holders": HOLDERS_RULE_COMBINE_DISTINCT_FUNDS}},
    }
    config.update(overrides)
    return config


def config_v5(**overrides):
    """A signals.yaml the way v5 writes it: v4 plus require_positive_shares."""
    config = config_v4()
    config["version"] = 5
    config["fund_buying"]["require_positive_shares"] = True
    config.update(overrides)
    return config

# The seven quarters spec section 4 lists as rolling, over 2017Q4-2025Q3.
ROLLED_QUARTERS = {"2020Q3", "2020Q4", "2021Q1", "2021Q2", "2021Q3", "2022Q1", "2022Q2"}


def all_quarters(first: str, last: str):
    quarter = first
    while True:
        yield quarter
        if quarter == last:
            return
        year, number = int(quarter[:4]), int(quarter[-1])
        quarter = "{}Q1".format(year + 1) if number == 4 else "{}Q{}".format(year, number + 1)


# --- quarters and event dates --------------------------------------------


def test_quarter_end():
    assert quarter_end("2025Q1") == date(2025, 3, 31)
    assert quarter_end("2025Q2") == date(2025, 6, 30)
    assert quarter_end("2025Q3") == date(2025, 9, 30)
    assert quarter_end("2025Q4") == date(2025, 12, 31)


@pytest.mark.parametrize("bad", ["2025Q5", "2025", "25Q3", "", None, "2025q3"])
def test_quarter_end_rejects_anything_else(bad):
    with pytest.raises(ValueError):
        quarter_end(bad)


def test_previous_quarter_wraps_the_year():
    assert previous_quarter("2025Q1") == "2024Q4"
    assert previous_quarter("2025Q4") == "2025Q3"


def test_event_day_for_2025q3_does_not_roll():
    # spec section 4: 2025Q3 is 2025-11-14, a Friday.
    assert event_date("2025Q3") == date(2025, 11, 14)


def test_event_day_for_2025q4_rolls_over_the_weekend_and_presidents_day():
    # spec section 4: 2026-02-14 is a Saturday, 2/16 is Presidents Day, so 2/17.
    assert event_date("2025Q4") == date(2026, 2, 17)


def test_exactly_the_seven_quarters_the_spec_lists_roll():
    # The whole point of the roll is that a filing on the deadline itself is
    # public in time. Getting the set wrong shifts a quarter's holder count.
    rolled = {
        quarter
        for quarter in all_quarters("2017Q4", "2025Q3")
        if event_date(quarter) != quarter_end(quarter) + timedelta(days=DEADLINE_DAYS)
    }
    assert rolled == ROLLED_QUARTERS


def test_a_rolled_event_day_is_never_earlier_than_the_deadline():
    for quarter in all_quarters("2017Q4", "2025Q3"):
        assert event_date(quarter) >= quarter_end(quarter) + timedelta(days=DEADLINE_DAYS)


def test_event_dates_is_keyed_by_quarter_for_resolve_amendments():
    mapping = event_dates(["2025Q3", "2025Q2", "2025Q3"])
    assert mapping == {"2025Q2": date(2025, 8, 14), "2025Q3": date(2025, 11, 14)}


# --- id_map paths ---------------------------------------------------------


def test_id_map_blob_matches_the_path_the_uploader_uses():
    # ingestion/id_map/README.md: gs://$GCS_BUCKET/staged/id_map/<Q>/
    assert id_map_blob("2025Q3") == "staged/id_map/2025Q3/id_map_v1_2025Q3.csv"


def test_id_map_blob_rejects_a_non_quarter():
    with pytest.raises(ValueError):
        id_map_blob("01sep2025-30nov2025")  # a source period, not a quarter


def test_id_map_volume_file_is_one_directory_per_quarter():
    root = "/Volumes/workspace/gold/idmap"
    assert id_map_volume_file(root + "/", "2025Q3") == root + "/2025Q3/id_map_v1_2025Q3.csv"


# --- universe -------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    ["PFD SER A", "NOTE 3.5% 2030", "COM WT", "UNIT 99/12/31", "ETF", "RIGHT", "BOND"],
)
def test_title_looks_non_common_catches_the_spec_tokens(title):
    assert title_looks_non_common(title) is True


@pytest.mark.parametrize(
    "title",
    ["PREFERRED", "PREFERENCE SHS", "NOTES 3.5%", "WARRANTS", "RIGHTS", "BONDS", "UNITS", "WTS"],
)
def test_title_looks_non_common_catches_plurals_and_spelled_out_words(title):
    # A title says PREFERRED or NOTES at least as often as PREF or NOTE.
    assert title_looks_non_common(title) is True


@pytest.mark.parametrize(
    "title", ["COM", "CL A", "UNITED STATES STL", "COM PAR $0.01", "SHS", "UNITIL CORP"]
)
def test_title_looks_non_common_does_not_eat_common_stock(title):
    # UNITED and UNITIL must not match UNIT: that is why the short tokens are
    # matched exactly and only the unambiguous stems match by prefix.
    assert title_looks_non_common(title) is False


def test_a_missing_title_is_not_evidence_either_way():
    assert title_looks_non_common(None) is False
    assert title_looks_non_common("") is False


TITLES = [
    "COM", "CL A", "COM PAR $0.01", "SHS", "UNITED STATES STL", "UNITIL CORP",
    "ORD SHS", "COM NEW", "CLASS A COMMON", "COM STK", "AMERICAN DEP SHS",
    "PFD SER A", "PREFERRED", "PREFERENCE SHS", "NOTE 3.5% 2030", "NOTES",
    "BOND", "BONDS", "DEBT", "COM WT", "WTS", "WARRANT", "WARRANTS",
    "RIGHT", "RIGHTS", "UNIT 99/12/31", "UNITS", "ETF", "FUND", "FUNDS",
    "", "COM CL B", "SBI", "DEP SHS REP 1/1000 PFD",
]


def test_the_regex_and_the_python_rule_agree():
    # build_holders_df runs the title test per holding row, so it has to be a
    # Spark `rlike` rather than a Python UDF. Two implementations of one rule
    # drift; this is what stops them.
    import re

    pattern = re.compile(non_common_title_regex())
    for title in TITLES:
        assert bool(pattern.search(title.upper())) is title_looks_non_common(title), title


def test_common_is_in_the_universe():
    assert security_in_universe(CATEGORY_COMMON, "0000320193", "COM") is True


def test_adr_is_out_even_though_it_has_a_cik():
    # D1: ADR issuers' executives do not file Form 4, so every ADR would land
    # in "no insider selling" and the cell would mean nothing.
    assert security_in_universe(CATEGORY_ADR, "0000320193", "COM") is False


def test_unknown_with_a_cik_and_a_plain_title_is_kept():
    # Mostly companies that delisted later; dropping them is survivorship bias.
    assert security_in_universe(CATEGORY_UNKNOWN, "0000320193", "COM") is True


def test_unknown_without_a_cik_is_out():
    assert security_in_universe(CATEGORY_UNKNOWN, None, "COM") is False
    assert security_in_universe(CATEGORY_UNKNOWN, "", "COM") is False


def test_unknown_that_looks_like_preferred_is_out():
    assert security_in_universe(CATEGORY_UNKNOWN, "0000320193", "PFD SER B") is False


@pytest.mark.parametrize("category", ["debt", "etf_fund", "preferred", "warrant_right", "", None])
def test_every_other_category_is_out(category):
    assert security_in_universe(category, "0000320193", "COM") is False


def test_category_matching_is_case_insensitive():
    assert security_in_universe("COMMON", "0000320193", "COM") is True


def test_in_universe_needs_ten_holders_last_quarter():
    assert company_in_universe_lakehouse(True, MIN_PRIOR_HOLDERS, MIN_PRIOR_HOLDERS) is True
    assert company_in_universe_lakehouse(True, MIN_PRIOR_HOLDERS - 1, MIN_PRIOR_HOLDERS) is False
    assert company_in_universe_lakehouse(True, None, MIN_PRIOR_HOLDERS) is False


def test_a_company_with_no_eligible_security_is_out():
    assert company_in_universe_lakehouse(False, 500, MIN_PRIOR_HOLDERS) is False


def test_a_bad_check_digit_drops_the_cusip_not_the_company():
    # D9 v4 (CLO-54 rule A): the CUSIP stops counting, the company stays in on
    # its other share classes. Under v3 a bad check digit on the primary CUSIP
    # took the whole company out.
    assert security_eligible(CATEGORY_COMMON, "0000320193", "COM", False) is False
    assert security_eligible(CATEGORY_COMMON, "0000320193", "COM", True) is True

    good = holder("2025Q3", "AAAAAAAA1", 30, cik="0000111111")
    bad = holder("2025Q3", "BBBBBBBB2", 5, cik="0000111111", check_digit_ok=False)
    assert combine_distinct_funds([good, bad]) == 30


def test_the_two_conditions_the_lakehouse_cannot_apply_are_named():
    # The doc, the notebook and the Linear comment all quote this list; if it
    # ever shrinks, someone has wired up Form 4 or prices and the column name
    # (is_fund_buying_lakehouse) should change with it.
    assert len(UNIVERSE_CONDITIONS_NOT_APPLIED) == 2
    assert any("Form 3/4/5" in item for item in UNIVERSE_CONDITIONS_NOT_APPLIED)
    assert any("price" in item for item in UNIVERSE_CONDITIONS_NOT_APPLIED)


# --- growth ---------------------------------------------------------------


def test_growth_is_a_decimal_not_a_percentage():
    assert holder_growth(115, 100) == pytest.approx(0.15)


def test_growth_is_none_without_a_previous_quarter():
    assert holder_growth(115, None) is None


def test_growth_is_none_rather_than_infinite_when_last_quarter_was_zero():
    assert holder_growth(5, 0) is None


def test_growth_can_be_negative():
    assert holder_growth(80, 100) == pytest.approx(-0.2)


# --- percentile -----------------------------------------------------------


def test_percentile_cont_interpolates_like_snowflake():
    # PERCENTILE_CONT(0.8) over 1..5: position 3.2 -> 4 + 0.2*(5-4) = 4.2
    assert percentile_cont([1, 2, 3, 4, 5], 0.8) == pytest.approx(4.2)
    assert percentile_cont([0, 10], 0.5) == pytest.approx(5.0)
    assert percentile_cont([1, 2, 3, 4, 5], 0.0) == pytest.approx(1.0)
    assert percentile_cont([1, 2, 3, 4, 5], 1.0) == pytest.approx(5.0)


def test_percentile_cont_ignores_order_and_nones():
    assert percentile_cont([5, None, 1, 3, None, 2, 4], 0.8) == pytest.approx(4.2)


def test_percentile_cont_of_one_value_is_that_value():
    assert percentile_cont([7.0], 0.8) == pytest.approx(7.0)


def test_percentile_cont_of_nothing_is_none():
    assert percentile_cont([], 0.8) is None
    assert percentile_cont([None, None], 0.8) is None


@pytest.mark.parametrize("q", [-0.1, 1.1])
def test_percentile_cont_rejects_a_q_outside_zero_one(q):
    with pytest.raises(ValueError):
        percentile_cont([1, 2, 3], q)


def test_fund_buying_is_strictly_greater_than_the_threshold():
    # Holder counts are integers, so growth ties in big groups. >= would sweep
    # a whole tie group across the line at once.
    assert is_fund_buying(0.21, 0.20) is True
    assert is_fund_buying(0.20, 0.20) is False
    assert is_fund_buying(0.19, 0.20) is False


def test_fund_buying_is_false_when_either_side_is_missing():
    assert is_fund_buying(None, 0.2) is False
    assert is_fund_buying(0.9, None) is False


# --- the rules come from config/signals.yaml -----------------------------


def test_the_v4_config_gives_the_rule_and_the_thresholds():
    parsed = parse_signal_rules(config_v4())
    assert parsed.holders_rule == HOLDERS_RULE_COMBINE_DISTINCT_FUNDS
    assert parsed.min_prior_holders == MIN_PRIOR_HOLDERS
    assert parsed.growth_percentile == GROWTH_PERCENTILE


def test_a_v3_config_is_refused_rather_than_counted_the_old_way():
    # v3 wrote `multi_class: most_held_cusip`, a string. Building Gold from it
    # with the v4 code would stamp v3 numbers as v4 -- the exact failure PR #56
    # raises -20105 for downstream. Stop here instead.
    config = config_v4()
    config["universe"]["multi_class"] = "most_held_cusip"
    with pytest.raises(ValueError, match="multi_class"):
        parse_signal_rules(config)


def test_a_holder_rule_this_job_does_not_implement_is_refused():
    config = config_v4()
    config["universe"]["multi_class"]["holders"] = "some_future_rule"
    with pytest.raises(ValueError, match="only implements"):
        parse_signal_rules(config)


def test_the_holder_floor_must_still_be_the_previous_quarter():
    config = config_v4()
    config["fund_buying"]["min_holders_basis"] = "this_quarter"
    with pytest.raises(ValueError, match="min_holders_basis"):
        parse_signal_rules(config)


@pytest.mark.parametrize("key", ["min_holders", "growth_percentile"])
def test_a_missing_threshold_is_refused(key):
    config = config_v4()
    del config["fund_buying"][key]
    with pytest.raises(ValueError, match=key):
        parse_signal_rules(config)


def test_the_repo_config_still_carries_the_thresholds_gold_expects():
    # Not a copy of the numbers in the code -- the code reads them now. This is
    # here so that changing a threshold in signals.yaml without saying so in
    # CLO-24 shows up as a failing test rather than as a different Gold table.
    with open(str(SIGNALS_YAML), "r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    assert config["fund_buying"]["min_holders"] == MIN_PRIOR_HOLDERS
    assert config["fund_buying"]["growth_percentile"] == GROWTH_PERCENTILE
    assert config["fund_buying"]["min_holders_basis"] == "prior_quarter"


# --- fund_buying.require_positive_shares (signals.yaml v5, CLO-119) ------
#
# The same three rules snowflake/06_signal_quarter.sql enforces with -20007.
# They are here because the two sides must not drift: a Gold built counting
# 0-share placeholder rows and a signal table built without them differ by
# about 0.9% of "funds buying" under identical thresholds, and nothing in the
# numbers themselves says which rule produced them.


def test_v5_reads_the_positive_shares_rule():
    assert parse_signal_rules(config_v5()).require_positive_shares is True


def test_v5_can_turn_the_rule_off_explicitly():
    config = config_v5()
    config["fund_buying"]["require_positive_shares"] = False
    assert parse_signal_rules(config).require_positive_shares is False


def test_v5_without_the_key_is_refused_rather_than_guessed():
    config = config_v5()
    del config["fund_buying"]["require_positive_shares"]
    with pytest.raises(ValueError, match="require_positive_shares"):
        parse_signal_rules(config)


def test_v4_without_the_key_keeps_the_old_rule():
    # v4 was written before the key existed. Reading a missing key as "count
    # every row" is what v4 Gold actually did, so an old config still builds
    # the table it used to build.
    assert config_v4().get("fund_buying", {}).get("require_positive_shares") is None
    assert parse_signal_rules(config_v4()).require_positive_shares is False


@pytest.mark.parametrize("value", [1, 0, "true", "false", None, []])
def test_a_non_boolean_is_refused_at_any_version(value):
    # isinstance(True, int) is True in Python, so `require_positive_shares: 1`
    # would read as true if the check were loose. 06 refuses it too.
    for config in (config_v4(), config_v5()):
        config["fund_buying"]["require_positive_shares"] = value
        with pytest.raises(ValueError, match="require_positive_shares"):
            parse_signal_rules(config)


def test_the_version_the_key_becomes_required_at_matches_06():
    # 06_signal_quarter.sql: "only version 4 or earlier may leave it out".
    assert REQUIRE_POSITIVE_SHARES_FROM_VERSION == 5


def test_the_repo_config_is_v5_and_says_what_it_wants():
    with open(str(SIGNALS_YAML), "r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    if int(config["version"]) < REQUIRE_POSITIVE_SHARES_FROM_VERSION:
        pytest.skip("config/signals.yaml is still pre-v5; the key lands with PR #85")
    assert isinstance(config["fund_buying"]["require_positive_shares"], bool)
    assert load_signal_rules().require_positive_shares is True


def test_the_rule_is_stamped_on_every_output_row():
    # Same reason as holders_rule: PR #56's backtest reads the table, not the
    # config, so the table has to say how its numbers were counted.
    rows = fund_buying_rows(
        {"2025Q3": [holder("2025Q3", "037833100", 12)]},
        rules(require_positive_shares=True),
    )
    assert rows
    assert all(row.require_positive_shares is True for row in rows)


def test_the_shares_filter_sums_per_fund_and_cusip_before_comparing():
    """Pins the Spark expression; there is no pyspark in CI to run it.

    06 filters ``FACT_FUND_HOLDING.shares > 0``, and that table is already one
    row per (fund, CUSIP, quarter), summed from the INFOTABLE rows. Gold's
    rows are still per INFOTABLE line, so the sum has to happen first. Filter
    line by line instead and the two sides count different funds: a fund whose
    lines are +500 and -500 would stay a holder here and not in Snowflake, and
    one whose lines are 0 and +500 would be dropped here and kept there.
    """
    import inspect

    source = inspect.getsource(gold_13f.stock_holdings_df)
    assert 'Window.partitionBy("quarter", "fund_cik", "cusip")' in source
    assert 'F.sum("shares").over(per_fund_cusip)' in source
    assert '"_fund_cusip_shares") > 0' in source


def test_the_filter_is_off_unless_the_config_asks_for_it():
    import inspect

    signature = inspect.signature(gold_13f.stock_holdings_df)
    assert signature.parameters["require_positive_shares"].default is False


def test_the_repo_config_is_readable_once_the_v4_yaml_lands():
    with open(str(SIGNALS_YAML), "r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    if not isinstance((config.get("universe") or {}).get("multi_class"), dict):
        pytest.skip("config/signals.yaml is still v3; the v4 shape lands with PR #55")
    assert load_signal_rules().holders_rule == HOLDERS_RULE_COMBINE_DISTINCT_FUNDS


# --- D10 rule A: the company's holders, and the quarter-on-quarter match --


def holder(quarter, cusip, holders, cik="0000320193", funds=None, **kw):
    """One (quarter, CUSIP) row, with `holders` distinct funds behind it.

    The fund CIKs are made up from the CUSIP, so two share classes have
    disjoint holders unless a test passes `funds` to make them overlap. That
    is the case rule A exists for.
    """
    kw.setdefault("category", CATEGORY_COMMON)
    kw.setdefault("title_of_class", "COM")
    kw.setdefault("ticker", "AAPL")
    if funds is None:
        funds = tuple("{}-{:05d}".format(cusip, i) for i in range(holders))
    return HolderRow(
        quarter=quarter, cusip=cusip, holders=holders, cik=cik, fund_ciks=tuple(funds), **kw
    )


def test_a_companys_share_classes_are_counted_together():
    # GOOGL and GOOG, held by different funds: the company has both sets.
    rows = [holder("2025Q3", "02079K305", 300), holder("2025Q3", "02079K107", 900)]
    assert combine_distinct_funds(rows) == 1200


def test_a_fund_holding_two_share_classes_counts_once():
    # The whole point of rule A. Summing the per-CUSIP counts would say 150.
    shared = tuple("F{:05d}".format(i) for i in range(100))
    rows = [
        holder("2025Q3", "02079K305", 100, funds=shared),
        holder("2025Q3", "02079K107", 50, funds=shared[:50]),
    ]
    assert combine_distinct_funds(rows) == 100


def test_an_ineligible_class_does_not_add_holders():
    # id_map says `common` or it does not; for `unknown` the title decides
    # (D1). Either way the preferred line must not reach the company's count,
    # or rule A would quietly fold preferred holders into the signal.
    common = holder("2025Q3", "AAAAAAAA1", 40, cik="0000111111")
    preferred = holder(
        "2025Q3",
        "BBBBBBBB2",
        25,
        cik="0000111111",
        category=CATEGORY_UNKNOWN,
        title_of_class="PREFERRED SER A",
    )
    adr = holder("2025Q3", "CCCCCCCC3", 70, cik="0000111111", category=CATEGORY_ADR)
    assert combine_distinct_funds([common, preferred, adr]) == 40


def test_combining_nothing_is_zero():
    assert combine_distinct_funds([]) == 0


def test_the_label_is_the_eligible_cusip_most_funds_hold():
    rows = [holder("2025Q3", "02079K305", 300), holder("2025Q3", "02079K107", 900)]
    assert label_security(rows).cusip == "02079K107"


def test_the_label_breaks_ties_on_the_cusip_so_two_runs_agree():
    rows = [holder("2025Q3", "BBBBBBBB1", 100), holder("2025Q3", "AAAAAAAA1", 100)]
    assert label_security(rows).cusip == "AAAAAAAA1"


def test_the_label_never_names_an_ineligible_cusip():
    # It is only a label, but a preferred-stock CUSIP in the `cusip` column
    # would read as if the signal had been computed on preferred stock.
    rows = [
        holder("2025Q3", "AAAAAAAA1", 10, cik="0000111111"),
        holder(
            "2025Q3",
            "BBBBBBBB2",
            900,
            cik="0000111111",
            category=CATEGORY_UNKNOWN,
            title_of_class="PFD SER B",
        ),
    ]
    assert label_security(rows).cusip == "AAAAAAAA1"


def test_the_label_of_nothing_is_none():
    assert label_security([]) is None


def test_quarters_are_matched_by_issuer_not_by_cusip():
    # The reverse-split case spec 3.2 warns about: the company kept its CIK but
    # got a new CUSIP. Matching on CUSIP would read as -100% and misfile it as
    # "funds did not buy".
    rows = fund_buying_rows(
        {
            "2025Q2": [holder("2025Q2", "OLDCUSIP1", 100, cik="0000111111")],
            "2025Q3": [holder("2025Q3", "NEWCUSIP2", 110, cik="0000111111")],
        },
        rules(),
    )
    q3 = next(row for row in rows if row.quarter == "2025Q3")
    assert q3.holders_prev == 100
    assert q3.holder_growth == pytest.approx(0.10)
    assert q3.cusip == "NEWCUSIP2"  # this quarter's own primary


def test_both_quarters_count_every_share_class():
    # v3 read the holders off one primary CUSIP per quarter, so this company
    # went 80 -> 95 (+19%). Counting the company, it goes 130 -> 155 (+19% too
    # here, but the level is right and a class appearing or vanishing no longer
    # moves it).
    rows = fund_buying_rows(
        {
            "2025Q2": [
                holder("2025Q2", "AAAAAAAA1", 50, cik="0000111111"),
                holder("2025Q2", "BBBBBBBB2", 80, cik="0000111111"),
            ],
            "2025Q3": [
                holder("2025Q3", "AAAAAAAA1", 95, cik="0000111111"),
                holder("2025Q3", "BBBBBBBB2", 60, cik="0000111111"),
            ],
        },
        rules(),
    )
    by_quarter = {row.quarter: row for row in rows}
    assert by_quarter["2025Q2"].holders == 130
    assert by_quarter["2025Q3"].holders == 155
    assert by_quarter["2025Q3"].holders_prev == 130
    assert by_quarter["2025Q3"].n_cusips == 2
    # the label is this quarter's most-held eligible CUSIP, and nothing else
    assert by_quarter["2025Q3"].cusip == "AAAAAAAA1"


def test_a_new_share_class_does_not_jump_the_holder_count():
    # Google split out the C shares in 2014. Under v3 the primary CUSIP could
    # switch to the new class and the count would step for no real reason.
    shared = tuple("F{:05d}".format(i) for i in range(100))
    rows = fund_buying_rows(
        {
            "2025Q2": [holder("2025Q2", "AAAAAAAA1", 100, cik="0000111111", funds=shared)],
            "2025Q3": [
                holder("2025Q3", "AAAAAAAA1", 100, cik="0000111111", funds=shared),
                holder("2025Q3", "BBBBBBBB2", 90, cik="0000111111", funds=shared[:90]),
            ],
        },
        rules(),
    )
    q3 = next(row for row in rows if row.quarter == "2025Q3")
    assert q3.holders == 100  # the same funds, now holding two classes
    assert q3.holder_growth == 0.0


def test_every_row_says_which_rule_counted_it():
    # PR #56 stops the backtest when this column is missing or is not the rule
    # in signals.yaml (-20104 / -20105), so it has to be on every row.
    rows = fund_buying_rows(
        {"2025Q3": [holder("2025Q3", "AAAAAAAA1", 42, cik="0000111111")]}, rules()
    )
    assert [row.holders_rule for row in rows] == [HOLDERS_RULE_COMBINE_DISTINCT_FUNDS]


def test_the_first_quarter_has_no_previous_and_no_growth():
    rows = fund_buying_rows({"2025Q3": [holder("2025Q3", "AAAAAAAA1", 42)]}, rules())
    assert rows[0].holders_prev is None
    assert rows[0].holder_growth is None
    assert rows[0].in_universe_lakehouse is False  # D2 needs a previous quarter


def test_a_holding_with_no_issuer_cik_is_dropped_from_the_issuer_table():
    # It stays in the per-CUSIP table; it just cannot take part in a per-issuer
    # growth rate, because there is nothing to match the quarters on.
    rows = fund_buying_rows({"2025Q3": [holder("2025Q3", "AAAAAAAA1", 42, cik=None)]}, rules())
    assert rows == []


def test_a_company_with_nothing_eligible_gets_no_row():
    # Only preferred stock this quarter: not a candidate company. Spark's
    # build_company_holders_df drops it the same way, by only counting over
    # the eligible CUSIPs.
    rows = fund_buying_rows(
        {
            "2025Q3": [
                holder(
                    "2025Q3",
                    "BBBBBBBB2",
                    40,
                    cik="0000111111",
                    category=CATEGORY_UNKNOWN,
                    title_of_class="PREFERRED SER A",
                )
            ]
        },
        rules(),
    )
    assert rows == []


def test_rows_come_back_in_a_stable_order():
    rows = fund_buying_rows(
        {
            "2025Q3": [holder("2025Q3", "AAAAAAAA1", 1, cik="0000000002")],
            "2025Q2": [holder("2025Q2", "AAAAAAAA1", 1, cik="0000000001")],
        },
        rules(),
    )
    assert [(row.quarter, row.cik) for row in rows] == [
        ("2025Q2", "0000000001"),
        ("2025Q3", "0000000002"),
    ]


# --- thresholds -----------------------------------------------------------


def buying(quarter, cik, growth, in_universe=True):
    return FundBuyingRow(
        quarter=quarter,
        cik=cik,
        cusip="AAAAAAAA1",
        ticker="X",
        holders=100,
        holders_prev=100,
        holder_growth=growth,
        in_universe_lakehouse=in_universe,
    )


def test_the_threshold_is_computed_per_quarter():
    rows = [buying("2025Q2", str(i), float(i)) for i in range(1, 6)]
    rows += [buying("2025Q3", str(i), float(i) * 10) for i in range(1, 6)]
    thresholds = thresholds_by_quarter(rows, GROWTH_PERCENTILE)
    assert thresholds["2025Q2"] == pytest.approx(4.2)
    assert thresholds["2025Q3"] == pytest.approx(42.0)


def test_rows_outside_the_universe_do_not_move_the_threshold():
    ranked = [buying("2025Q3", str(i), float(i)) for i in range(1, 6)]
    noise = [buying("2025Q3", "x{}".format(i), 1000.0, in_universe=False) for i in range(20)]
    assert thresholds_by_quarter(ranked + noise, GROWTH_PERCENTILE)["2025Q3"] == pytest.approx(
        4.2
    )


def test_a_quarter_with_no_growth_values_has_no_threshold():
    assert thresholds_by_quarter([buying("2025Q3", "1", None)], GROWTH_PERCENTILE) == {}


# --- the previous quarter has to be in the batch -------------------------


def test_nothing_is_missing_when_each_quarter_has_its_predecessor():
    assert missing_previous_quarters(["2025Q3"], ["2025Q2", "2025Q3"]) == []


def test_rebuilding_one_quarter_alone_is_caught():
    # The case from Tianrun's review: rebuild 2025Q3 on its own and growth, the
    # holder floor and in_universe_lakehouse are all NULL, which replaceWhere
    # would then write over a good partition.
    assert missing_previous_quarters(["2025Q3"], ["2025Q3"]) == ["2025Q3"]


def test_a_quarter_whose_predecessor_has_no_id_map_is_caught():
    # QUARTERS skips quarters with no id_map, so the previous quarter can be
    # absent even in a full run.
    assert missing_previous_quarters(
        ["2025Q1", "2025Q3"], ["2025Q1", "2025Q3", "2024Q4"]
    ) == ["2025Q3"]


def test_the_year_wrap_is_the_previous_quarter_not_the_previous_number():
    assert missing_previous_quarters(["2025Q1"], ["2024Q4", "2025Q1"]) == []


def test_the_first_quarter_of_the_data_is_allowed_to_have_no_predecessor():
    assert missing_previous_quarters(["2013Q1"], ["2013Q1"], history_starts_at="2013Q1") == []
    assert missing_previous_quarters(["2013Q2"], ["2013Q2"], history_starts_at="2013Q1") == [
        "2013Q2"
    ]


# --- table layout ---------------------------------------------------------


def test_qualified_name():
    assert qualified_name("workspace", "gold", "thirteenf_fund_buying") == (
        "workspace.gold.thirteenf_fund_buying"
    )


def test_replace_where_lists_the_quarters_rebuilt():
    assert replace_where_quarters(["2025Q3", "2025Q2"]) == "quarter IN ('2025Q2', '2025Q3')"


def test_replace_where_deduplicates():
    assert replace_where_quarters(["2025Q3", "2025Q3"]) == "quarter IN ('2025Q3')"


@pytest.mark.parametrize("bad", [["2025Q3'; DROP TABLE x --"], ["01sep2025-30nov2025"], [""]])
def test_replace_where_rejects_anything_that_is_not_a_quarter(bad):
    with pytest.raises(ValueError):
        replace_where_quarters(bad)


def test_replace_where_rejects_an_empty_list():
    # An empty IN () would replace nothing and silently leave the table stale.
    with pytest.raises(ValueError):
        replace_where_quarters([])


# --- the run log ----------------------------------------------------------


def test_format_run_log_shows_seconds_rows_and_a_total():
    report = format_run_log(
        [
            RunStage(name="read silver", seconds=12.34, rows=1_234_567, note="broadcast"),
            RunStage(name="write gold", seconds=5.0, rows=9_876),
        ]
    )
    assert "12.3" in report and "1,234,567" in report
    assert "broadcast" in report
    assert "total 17.3s over 2 stage(s)" in report


def test_format_run_log_handles_nothing_measured():
    assert format_run_log([]) == "0 stage(s)"


def test_timer_records_a_stage_with_its_row_count():
    timer = Timer()
    with timer("read silver", note="per quarter") as stage:
        stage.rows = 42
    assert len(timer.stages) == 1
    assert timer.stages[0].name == "read silver"
    assert timer.stages[0].rows == 42
    assert timer.stages[0].note == "per quarter"
    assert timer.stages[0].seconds >= 0.0
    assert "read silver" in timer.report()
