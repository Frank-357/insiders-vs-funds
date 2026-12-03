"""Unit tests for ingestion.id_map.rules. Each case is a failure seen in the CLO-48 spike."""
import pandas as pd

from ingestion.id_map import rules
from ingestion.id_map.openfigi import id_type
from ingestion.id_map.sources import quarter_end, shift_quarter, window_of


def L(ticker, exch, st="Common Stock", st2="Common Stock", ms="Equity", name="X"):
    return {"ticker": ticker, "exchCode": exch, "securityType": st, "securityType2": st2,
            "marketSector": ms, "name": name}


SEC = pd.DataFrame({"ticker": ["AVBC", "GE", "GEV", "SERV", "TEVA", "AAPL"],
                    "cik": ["0002058758", "0000040545", "0001996810", "0001832483", "0000818686", "0000320193"],
                    "name": ["Avidia Bancorp, Inc.", "GENERAL ELECTRIC CO", "GE Vernova Inc.",
                             "Serve Robotics Inc.", "TEVA PHARMACEUTICAL INDUSTRIES LTD", "Apple Inc."]}
                   ).set_index("ticker")


def test_norm_ticker():
    assert rules.norm_ticker("BRK/B") == "BRK-B"
    assert rules.norm_ticker("brk.b") == "BRK-B"
    assert rules.norm_ticker("AVB*") == "AVB"
    assert rules.norm_ticker("NYSE:FLG") == "FLG" and rules.norm_ticker("Nasdaq: ABC") == "ABC"
    assert rules.norm_ticker(None) is None and rules.norm_ticker(float("nan")) is None


def test_cins_uses_its_own_id_type():
    assert id_type("G7997R103") == "ID_CINS"   # Seagate
    assert id_type("037833100") == "ID_CUSIP"  # Apple


def test_foreign_ticker_collision_rejected():
    # AvalonBay: only Vienna/Mexico listings; 'AVBC' on NYSE is Avidia Bancorp.
    f = rules.figi_info({"data": [L("AVBC", "AV", "REIT", "REIT"), L("AVB*", "MM", "REIT", "REIT")]}, None)
    assert f.primary is None and f.cands == {"AVBC": False, "AVB": False}
    assert rules.choose_ticker(f, "AVALONBAY CMNTYS INC", SEC, "name") is None


def test_foreign_ticker_accepted_when_names_agree():
    f = rules.figi_info({"data": [L("TEVAN", "MM", "ADR", "Depositary Receipt"),
                                  L("TEVA", "SW", "ADR", "Depositary Receipt")]}, None)
    assert rules.choose_ticker(f, "TEVA PHARMACEUTICAL INDS LTD", SEC, "name") == "TEVA"


def test_currency_suffix_not_stripped():
    # 'SERVUSD' must not become SERV (Serve Robotics) for ServiceMaster.
    f = rules.figi_info({"data": [L("SERVUSD", "X2")]}, None)
    assert rules.choose_ticker(f, "SERVICEMASTER GLOBAL HOLDING", SEC, "name") is None


def pit_table(rows):
    """ticker -> cik, issuer_name, dist_days, n (shape of rules.pit_ticker_table)."""
    return pd.DataFrame(rows, columns=["ticker", "cik", "issuer_name", "dist_days", "n"]).set_index("ticker")


def test_primary_us_ticker_beats_name_ranking():
    # 'GE AEROSPACE' name-matches GE Vernova better than GENERAL ELECTRIC CO.
    f = rules.figi_info({"data": [L("GE", "US"), L("GEV", "UN")]}, None)
    assert f.primary == "GE"
    pit = pit_table([("GE", "0000040545", "GENERAL ELECTRIC CO", 0, 96),
                     ("GEV", "0001996810", "GE Vernova Inc.", 0, 40)])
    assert rules.choose_ticker(f, "GE AEROSPACE", pit, "issuer_name") == "GE"
    # Current SEC list (no PIT signal): primary is the only candidate; it fails the
    # name check for a non-ADR, so nothing is returned rather than GEV.
    assert rules.choose_ticker(f, "GE AEROSPACE", SEC, "name") is None


def test_stale_current_ticker_rejected_other_candidate_used():
    # MGP: OpenFIGI's current primary is CASK, which in 2026Q2 belonged to Heritage
    # Distilling (inactive at the quarter, names differ). MGPI was active -> use it.
    pit = pit_table([("CASK", "0001788230", "Heritage Distilling Holding Company, Inc.", 281, 16),
                     ("MGPI", "0000835011", "MGP INGREDIENTS INC", 0, 56)])
    f = rules.figi_info({"data": [L("CASK", "US"), L("MGPI", "UQ")]}, None)
    assert rules.choose_ticker(f, "MGP INGREDIENTS INC NEW", pit, "issuer_name") == "MGPI"
    # Helix: HOS was Hornbeck in 2026Q2 and is the only candidate -> no PIT match.
    pit = pit_table([("HOS", "0000866829", "HORNBECK OFFSHORE SERVICES, INC.", 64, 31)])
    f = rules.figi_info({"data": [L("HOS", "US")]}, None)
    assert rules.choose_ticker(f, "HELIX ENERGY SOLUTIONS GRP I", pit, "issuer_name") is None


def test_similar_name_different_first_word_rejected():
    pit = pit_table([("CRC", "0001609253", "California Resources Corp", 30, 12)])
    f = rules.figi_info({"data": [L("CRC", "UN")]}, None)
    assert rules.choose_ticker(f, "CANADIAN NAT RES LTD", pit, "issuer_name") is None
    # even when CRC is active at the quarter, a secondary ticker needs a name link
    pit = pit_table([("CNQ", "0001017413", "CANADIAN NATURAL RESOURCES LTD", 400, 1),
                     ("CRC", "0001609253", "California Resources Corp", 0, 25)])
    f = rules.figi_info({"data": [L("CNQ", "US"), L("CRC", "UN")]}, None)
    assert rules.choose_ticker(f, "CANADIAN NAT RES LTD", pit, "issuer_name") == "CNQ"


def test_lead_word_allows_reordering():
    assert rules.shares_lead_word("WILEY JOHN & SONS INC", "John Wiley & Sons, Inc.")
    assert rules.shares_lead_word("SIRIUSXM HOLDINGS INC", "Sirius XM Holdings Inc.")
    assert rules.shares_lead_word("STATE STR SPDR S&P 500 ETF T", "SPDR S&P 500 ETF TRUST")
    assert not rules.shares_lead_word("CANADIAN NAT RES LTD", "California Resources Corp")


def test_rare_stray_pit_pair_rejected():
    # Alphabet: one stray Form 4 used 'GOOG' under the old Google Inc CIK (n=1, 14 days off).
    pit = pit_table([("GOOG", "0001288776", "GOOGLE INC.", 14, 1)])
    f = rules.figi_info({"data": [L("GOOG", "US")]}, None)
    assert rules.choose_ticker(f, "ALPHABET INC", pit, "issuer_name") is None


def test_active_pit_issuer_accepted_despite_name():
    pit = pit_table([("WAB", "0000943452", "WESTINGHOUSE AIR BRAKE TECHNOLOGIES CORP", 0, 40)])
    f = rules.figi_info({"data": [L("WAB", "US")]}, None)
    assert rules.choose_ticker(f, "WABTEC", pit, "issuer_name") == "WAB"


def test_adr_translated_name_needs_flag():
    sec = pd.DataFrame({"ticker": ["ERIC"], "cik": ["0000717826"],
                        "name": ["ERICSSON LM TELEPHONE CO"]}).set_index("ticker")
    f = rules.figi_info({"data": [L("ERIC", "US", "ADR", "Depositary Receipt")]}, None)
    assert rules.choose_ticker(f, "TELEFONAKTIEBOLAGET LM ERICS", sec, "name") is None
    assert rules.choose_ticker(f, "TELEFONAKTIEBOLAGET LM ERICS", sec, "name", allow_low_sim=True) == "ERIC"


def test_abbreviations_expand_on_both_sides():
    assert rules.norm_name("DOW CHEM CO") == rules.norm_name("DOW CHEMICAL CO /DE/".replace(" /DE/", ""))
    assert rules.norm_name("VARIAN MED SYS INC") == rules.norm_name("VARIAN MEDICAL SYSTEMS INC")
    assert rules.norm_name("SVB FINL GROUP") == rules.norm_name("SVB FINANCIAL GROUP")
    assert rules.norm_name("HOSPITALITY PPTYS TR") == rules.norm_name("Hospitality Properties Trust")
    # still distinct companies
    assert rules.norm_name("EXCO TECHNOLOGIES LTD") != rules.norm_name("ESCO TECHNOLOGIES INC")


def test_prefix_key():
    assert rules.prefix_name_key("HELIX ENERGY SOLUTIONS GRP I") == "HELIX ENERGY SOLUTIONS"
    assert rules.prefix_name_key("AT&T INC") is None  # not truncated
    # 29 chars: not truncated, so no prefix matching (it would hit SECURITY NATIONAL FINANCIAL)
    assert rules.prefix_name_key("SECURITY NATIONAL CORPORATION") is None


def test_us_filtered_requery_supplies_primary():
    f = rules.figi_info({"data": [L("XOM", "UZ")]}, {"data": [L("XOM", "US")]})
    assert f.primary == "XOM" and f.cands["XOM"] is True


def test_not_found():
    f = rules.figi_info({"warning": "No identifier found."}, None)
    assert not f.found and rules.choose_ticker(f, "ANY", SEC, "name") is None
    assert rules.category(f, 0.9, "NOTE 0.25% 6/15/28") == "debt"


def test_categories():
    assert rules.category(rules.figi_info({"data": [L("IVV", "US", "ETP", "ETP")]}, None)) == "etf_fund"
    assert rules.category(rules.figi_info({"data": [L("BTI", "US", "ADR", "Depositary Receipt")]}, None)) == "adr"
    assert rules.category(rules.figi_info({"data": [L("ETSY 0.25", "US", "US DOMESTIC", "", "Corp")]}, None)) == "debt"
    assert rules.category(rules.figi_info({"data": [L("AAPL", "US")]}, None)) == "common"


def test_warrants_are_not_common():
    # CLO-116: 27 warrants (ticker XXXXW, 13F title '*W EXP ...') were 'common' in 2025Q3, because
    # OpenFIGI's securityType for them is 'Equity WRT', which has no 'Warrant' in it.
    def cat(st, st2):
        return rules.category(rules.figi_info({"data": [L("ABCDW", "US", st, st2)]}, None), 0.0, "*W EXP 12/31/2030")
    assert cat("Equity WRT", "Warrant") == "warrant_right"
    assert cat("Equity WRT", "") == "warrant_right"          # securityType alone is enough
    assert cat("", "Warrant") == "warrant_right"             # securityType2 alone is enough
    assert cat("", "Right") == "warrant_right"
    assert cat("Common Stock", "Common Stock") == "common"   # no collateral damage
    assert cat("REIT", "REIT") == "common"


def test_pit_ticker_table_handles_reuse_and_redomicile():
    f = pd.DataFrame({
        "ACCESSION_NUMBER": list("abcdefg"),
        "ISSUERTRADINGSYMBOL": ["BNY", "BNY", "BNY", "XOM", "XOM", "XOM", "BK"],
        "ISSUERCIK": ["0001390777", "0001390777", "0001137390", "0000034088", "0000034088", "0002115436", "0001390777"],
        "ISSUERNAME": ["BlackRock NY Muni", "BlackRock NY Muni", "Bank of New York Mellon", "EXXON MOBIL CORP",
                       "EXXON MOBIL CORP", "ExxonMobil Holdings", "Bank of New York Mellon"],
        "FILING_DATE": pd.to_datetime(["2024-11-18", "2026-02-11", "2026-07-06", "2025-05-01", "2026-07-06",
                                       "2026-10-01", "2025-01-01"]),
    })
    t = rules.pit_ticker_table(f, pd.Timestamp("2025-06-30"))
    assert t.at["BNY", "cik"] == "0001390777"      # 2025: still the BlackRock fund
    assert t.at["XOM", "cik"] == "0000034088"      # before the holding-company switch
    t = rules.pit_ticker_table(f, pd.Timestamp("2026-09-30"))
    assert t.at["BNY", "cik"] == "0001137390"      # 2026Q3: BNY Mellon


def test_exact_name_only_normalization():
    assert rules.norm_name("ONEOK INC NEW") == rules.norm_name("ONEOK INC /NEW/")
    assert rules.norm_name("EXCO TECHNOLOGIES LTD COM") != rules.norm_name("ESCO TECHNOLOGIES INC")


def test_quarter_helpers():
    assert str(quarter_end("2026Q2")) == "2026-06-30" and shift_quarter("2026Q1", -1) == "2025Q4"
    w = window_of("/x/01jun2026-31aug2026_form13f.zip")
    assert (str(w[0]), str(w[1])) == ("2026-06-01", "2026-08-31")
    w = window_of("/x/2016q4_form13f.zip")
    assert (str(w[0]), str(w[1])) == ("2016-10-01", "2016-12-31")


def test_unique_map_skips_keys_with_several_values():
    df = pd.DataFrame({"key": ["NEWS", "NEWS", "FOX", "FOX", "AAPL", "AAPL", "NONE"],
                       "cik": ["0001564708", "0001308161", "0001754301", "0001754301", "0000320193",
                               "0000320193", None]})
    ok, conflicts = rules.unique_map(df, "key", "cik")
    assert conflicts == ["NEWS"]                       # two CIKs: not used, reported
    assert ok.to_dict() == {"FOX": "0001754301", "AAPL": "0000320193"}   # same CIK twice is fine


def test_coverage_report_counts_unknown_and_ambiguous():
    from ingestion.id_map import build
    sel = pd.DataFrame({
        "cusip": ["A", "B", "C", "D"], "category": ["common", "common", "unknown", "unknown"],
        "cik": ["0000000001", "0000000002", None, "0000000003"], "method": ["pit_form4"] * 2 + [None, "exact_name"],
        "holders": [50, 12, 30, 11], "rows": [100, 40, 60, 10], "value": [1000.0, 400.0, 600.0, 100.0],
        "needs_review": [False] * 4, "check_digit_ok": [True, True, False, True]})
    sel.attrs["ambiguous"] = {"cusip6_groups": 2, "cusip6_blocked": 3, "name_keys": 4, "name_blocked": 5}
    uni = pd.DataFrame({"cusip": list("ABCDE"), "rows": [100, 40, 60, 10, 5], "value": [1000.0, 400, 600, 100, 50]})
    f345 = pd.DataFrame({"DOCUMENT_TYPE": ["4"], "FILING_DATE": pd.to_datetime(["2026-05-01"]),
                         "ISSUERCIK": ["0000000001"], "ACCESSION_NUMBER": ["x"], "ISSUERTRADINGSYMBOL": ["AAA"]})
    md = build.coverage("2026Q2", uni, sel, f345, 2, None)
    # equity + unknown, >= 10 holders: 4 CUSIPs, 3 with a CIK; rows with CIK = (100 + 40 + 10) / 210
    assert "| equity + `unknown` held by >= 10 filers" in md and "| 4 | 75.0% | 71.4% |" in md
    assert "Not in the signal universe: 2 CUSIPs with category `unknown` held by >= 10 filers (70 holding rows" in md
    assert "2 issuer codes (cusip6) map to more than one CIK (3 CUSIPs" in md
    assert "whose check digit is wrong: 1 (60 holding rows" in md
    assert "4 normalized names belong to more than one CIK (5 CUSIPs" in md


def test_cusip_check_digit_and_stripped_zero():
    from ingestion.id_map.openfigi import valid_response
    from ingestion.id_map.sources import cusip_check_digit_ok, fix_stripped_zero
    assert cusip_check_digit_ok("037833100") and cusip_check_digit_ok("594918104")   # Apple, Microsoft
    assert cusip_check_digit_ok("G0450A105")                                          # CINS (letter first)
    assert not cusip_check_digit_ok("594918904") and not cusip_check_digit_ok("03783310")
    assert fix_stripped_zero("37833100") == "037833100"       # Excel dropped the leading zero
    assert fix_stripped_zero("12345678") == "12345678"        # adding a zero would not give a valid CUSIP
    assert fix_stripped_zero("037833100") == "037833100"
    assert valid_response({"data": []}) and valid_response({"warning": "No identifier found."})
    assert not valid_response({"error": "Too many"}) and not valid_response(None) and not valid_response("x")


# ------------------------------------------------------------------ resolve_tickers (Frank, CLO-49 11/12)

def _sel(rows):
    return pd.DataFrame(rows, columns=["cusip", "cik", "ticker", "figi_ticker", "category"])


def test_resolve_tickers_rules():
    sel = _sel([
        ("084670702", "0001067983", "BRKB", "BRK-B", "common"),    # Form 4 symbol -> market ticker
        ("682680103", "0001039684", None, None, "common"),         # ONEOK via exact_name, no FIGI
        ("438516106", "0000773840", None, None, "unknown"),        # Honeywell, not in OpenFIGI
        ("02079K305", "0001652044", None, None, "common"),         # multi-class: two common CUSIPs ...
        ("02079K107", "0001652044", None, None, "common"),         # ... for one CIK -> do not guess
        ("12345W110", "0000000077", None, None, "warrant_right"),  # warrant: never the common ticker
        ("99999X101", "0000000088", None, None, "common"),         # its Form 4 ticker is taken
        ("55555X101", "0000000099", None, None, "common"),         # only in SEC's current list
        ("77777X101", None, None, "ZZZ", "common"),                # no CIK -> no ticker
    ])
    pit = pd.Series({"0001039684": "OKE", "0000773840": "HON", "0001652044": "GOOGL",
                     "0000000077": "WRNT", "0000000088": "BRK-B"})
    sec = pd.Series({"0000000099": "SECX"})
    out = rules.resolve_tickers(sel, pit, sec).set_index("cusip")
    got = {c: (out.at[c, "ticker"], out.at[c, "ticker_source"]) for c in out.index}
    assert got["084670702"] == ("BRK-B", "figi_format")
    assert got["682680103"] == ("OKE", "cik_form4")
    assert got["438516106"] == ("HON", "cik_form4")
    assert pd.isna(got["02079K305"][0]) and pd.isna(got["02079K107"][0])
    assert pd.isna(got["12345W110"][0])
    assert pd.isna(got["99999X101"][0])          # BRK-B already belongs to 084670702
    assert got["55555X101"] == ("SECX", "cik_sec")
    assert pd.isna(got["77777X101"][0])


def test_resolved_as_of_ticker_beats_todays_figi_and_funds_keep_exchange_ticker():
    sel = pd.DataFrame([
        ("064058100", "0001390777", "BK", "BNY", "common", True, "COM"),       # renamed after the quarter
        ("00302M106", "0001362481", "AGD", "XAGDX", "etf_fund", True, "COM"),  # CEF: FIGI has the NAV symbol
        ("00999X101", "0000000055", None, "XYZX", "etf_fund", True, "COM"),     # fund w/o resolved: no FIGI fill
        ("44444X101", "0000000066", None, "NEWT", "common", True, "COM"),       # stock w/o resolved: FIGI fill
    ], columns=["cusip", "cik", "ticker", "figi_ticker", "category", "check_digit_ok", "title_13f"])
    out = rules.resolve_tickers(sel, pd.Series(dtype=str), pd.Series(dtype=str)).set_index("cusip")
    assert (out.at["064058100", "ticker"], out.at["064058100", "ticker_source"]) == ("BK", "resolved")
    assert out.at["00302M106", "ticker"] == "AGD"
    assert pd.isna(out.at["00999X101", "ticker"])
    assert (out.at["44444X101", "ticker"], out.at["44444X101", "ticker_source"]) == ("NEWT", "figi")


def test_as_of_form4_ticker_before_todays_figi_and_warrants_not_filled():
    sel = pd.DataFrame([
        ("83001A102", "0001801661", None, "FIRY", "common", True, "COM CL A"),     # Skillz, renamed later
        ("12345W110", "0000000077", None, "ABCWW", "common", True, "*W EXP 01/01/203"),  # warrant row
    ], columns=["cusip", "cik", "ticker", "figi_ticker", "category", "check_digit_ok", "title_13f"])
    out = rules.resolve_tickers(sel, pd.Series({"0001801661": "SKLZ", "0000000077": "ABC"}),
                                pd.Series(dtype=str)).set_index("cusip")
    assert (out.at["83001A102", "ticker"], out.at["83001A102", "ticker_source"]) == ("SKLZ", "cik_form4")
    assert pd.isna(out.at["12345W110", "ticker"])


def test_option_rows_do_not_block_or_get_a_ticker():
    sel = pd.DataFrame([
        ("438516106", "0000773840", None, None, "unknown", True, "COM"),   # Honeywell common
        ("438516956", "0000773840", None, None, "unknown", False, "PUT"),  # its PUT row
    ], columns=["cusip", "cik", "ticker", "figi_ticker", "category", "check_digit_ok", "title_13f"])
    out = rules.resolve_tickers(sel, pd.Series({"0000773840": "HON"}), pd.Series(dtype=str)).set_index("cusip")
    assert out.at["438516106", "ticker"] == "HON" and pd.isna(out.at["438516956", "ticker"])


def test_resolved_ticker_kept_when_no_figi():
    out = rules.resolve_tickers(_sel([("11111X101", "0000000011", "ABCD", None, "common")]),
                                pd.Series(dtype=str), pd.Series(dtype=str))
    assert out.iloc[0].ticker == "ABCD" and out.iloc[0].ticker_source == "resolved"


def test_cik_ticker_from_pit_prefers_active_and_most_used():
    pit = pd.DataFrame({"ticker": ["OKE", "OKE2", "OLD"], "cik": ["1", "1", "2"],
                        "issuer_name": ["x"] * 3, "dist_days": [0, 0, 30], "n": [50, 2, 9]}).set_index("ticker")
    s = rules.cik_ticker_from_pit(pit)
    assert s["1"] == "OKE" and "2" not in s.index


def test_sec_current_ticker_replaced_by_as_of_form4_ticker():
    # Facebook's CUSIP in 2019: resolved via SEC's current list as META; its 2019 Form 4s said FB.
    sel = pd.DataFrame([
        ("30303M102", "0001326801", "META", "META", "common", True, "CL A", "sec_current"),
        ("12345X101", "0000000012", "ABC", None, "common", True, "COM", "pit_form4"),   # pit-resolved: kept
    ], columns=["cusip", "cik", "ticker", "figi_ticker", "category", "check_digit_ok", "title_13f", "method"])
    pit = pd.Series({"0001326801": "FB", "0000000012": "XYZ"})
    out = rules.resolve_tickers(sel, pit, pd.Series(dtype=str)).set_index("cusip")
    assert (out.at["30303M102", "ticker"], out.at["30303M102", "ticker_source"]) == ("FB", "cik_form4_asof")
    assert (out.at["12345X101", "ticker"], out.at["12345X101", "ticker_source"]) == ("ABC", "resolved")


def test_mlp_units_are_stock_but_dated_and_spac_units_are_not():
    rows = [("A00000001", "COM UNIT REP LTD"), ("A00000002", "UNIT LTD PARTN"),
            ("A00000003", "UNIT 06/01/2027"), ("A00000004", "UNITS"), ("A00000005", "COM")]
    sel = pd.DataFrame([(c, f"00000000{k}", None, f"T{k}", "common", True, t) for k, (c, t) in enumerate(rows)],
                       columns=["cusip", "cik", "ticker", "figi_ticker", "category", "check_digit_ok", "title_13f"])
    out = rules.resolve_tickers(sel, pd.Series(dtype=str), pd.Series(dtype=str)).set_index("cusip")
    got = {c: out.at[c, "ticker"] for c in out.index}
    assert got["A00000001"] == "T0" and got["A00000002"] == "T1" and got["A00000005"] == "T4"
    assert pd.isna(got["A00000003"]) and pd.isna(got["A00000004"])


def test_figi_step_skips_a_ticker_already_taken():
    sel = pd.DataFrame([("B00000001", "0000000001", "DUP", None, "common", True, "COM"),
                        ("B00000002", "0000000002", None, "DUP", "common", True, "COM")],
                       columns=["cusip", "cik", "ticker", "figi_ticker", "category", "check_digit_ok", "title_13f"])
    out = rules.resolve_tickers(sel, pd.Series(dtype=str), pd.Series(dtype=str)).set_index("cusip")
    assert out.at["B00000001", "ticker"] == "DUP" and pd.isna(out.at["B00000002", "ticker"])


def test_invalid_idvalue_is_a_cacheable_not_found_but_other_errors_are_not():
    from ingestion.id_map.openfigi import definite_not_found, valid_response
    r = definite_not_found({"error": "Invalid idValue format."})
    assert valid_response(r) and "data" not in r
    assert not valid_response(definite_not_found({"error": "Too many requests"}))
