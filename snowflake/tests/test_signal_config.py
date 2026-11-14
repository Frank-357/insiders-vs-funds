"""CLO-60: snowflake/03_signal_config.py turns config/signals.yaml into SQL for OPS.SIGNAL_CONFIG."""
import importlib.util
import json
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("signal_config", ROOT / "snowflake" / "03_signal_config.py")
signal_config = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(signal_config)


def _literal_json(sql: str) -> dict:
    """Undo sql_string() on the PARSE_JSON('...') literal and parse it."""
    m = re.search(r"PARSE_JSON\('((?:[^']|'')*)'\)", sql)
    assert m, "no PARSE_JSON literal"
    return json.loads(m.group(1).replace("''", "'").replace("\\\\", "\\"))


def test_real_config_round_trips():
    text = (ROOT / "config" / "signals.yaml").read_text(encoding="utf-8")
    sql = signal_config.build_sql(text)
    config = yaml.safe_load(text)
    assert _literal_json(sql) == config
    # Read the version from the file so a version bump (e.g. 2 -> 3, PR #33) does not break this test.
    assert f"WHERE version = {config['version']}" in sql


def test_quotes_and_backslashes_are_escaped():
    sql = signal_config.build_sql("version: 7\nnote: \"it's a \\\\ test\"\n")
    assert _literal_json(sql) == {"version": 7, "note": "it's a \\ test"}


def test_hash_ignores_comments_but_not_values():
    sha = lambda s: re.search(r"config_sha256 <> '([0-9a-f]{64})'", signal_config.build_sql(s)).group(1)
    base = sha("version: 3\nfund_buying:\n  growth_percentile: 0.80\n")
    assert sha("# a comment\nversion: 3\nfund_buying:\n  growth_percentile: 0.80  # why\n") == base
    assert sha("version: 3\nfund_buying:\n  growth_percentile: 0.90\n") != base


@pytest.mark.parametrize("text", ["fund_buying: {}\n", "version: '2'\n", "version: true\n", "- 1\n"])
def test_version_must_be_an_integer(text):
    with pytest.raises(ValueError):
        signal_config.build_sql(text)
