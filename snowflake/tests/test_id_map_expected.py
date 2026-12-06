"""CLO-120: 01_raw_copy.sql must stop unless exactly ID_MAP_EXPECTED id_map quarters are staged."""
import re
from pathlib import Path

SQL = (Path(__file__).resolve().parents[1] / "01_raw_copy.sql").read_text(encoding="utf-8")


def test_header_check_block_stops_on_missing_id_map_quarters():
    block = SQL[SQL.index("EXECUTE IMMEDIATE $$"):]
    block = block[:block.index("$$;", 10)]
    # Quarters, not files: a wider ID_MAP_QUARTERS would otherwise let extra files hide a gap.
    assert re.search(r"n_id_map := \(SELECT COUNT\(DISTINCT REGEXP_SUBSTR\(file_name,\s*"
                     r"'id_map/\(\[0-9\]\{4\}Q\[1-4\]\)/', 1, 1, 'e'\)\)\s+"
                     r"FROM HEADER_CHECK WHERE raw_table = 'ID_MAP_V1'\);", block)
    assert re.search(r"IF \(n_id_map <> <% ID_MAP_EXPECTED %>\) THEN\s+RAISE id_map_missing;", block)
    assert "id_map_missing EXCEPTION (-20002," in block


def test_the_check_runs_before_any_copy_and_the_variable_is_documented():
    assert SQL.index("RAISE id_map_missing") < SQL.index("COPY INTO ID_MAP_V1")
    head = SQL[:SQL.index("CREATE ")]
    assert '-D "ID_MAP_EXPECTED=' in head and "2017Q4|201[89]Q[1-4]|202[0-4]Q[1-4]|2025Q[1-3]" in head


def test_the_all_history_pattern_matches_exactly_32_quarters():
    pat = re.compile(r"(2017Q4|201[89]Q[1-4]|202[0-4]Q[1-4]|2025Q[1-3])")
    quarters = [f"{y}Q{n}" for y in range(2016, 2027) for n in range(1, 5)]
    assert [q for q in quarters if pat.fullmatch(q)] == [
        q for q in (f"{y}Q{n}" for y in range(2017, 2026) for n in range(1, 5)) if "2017Q4" <= q <= "2025Q3"]
    assert sum(bool(pat.fullmatch(q)) for q in quarters) == 32
