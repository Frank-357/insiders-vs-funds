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
