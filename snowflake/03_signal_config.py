"""Load config/signals.yaml into INSIDERS.OPS.SIGNAL_CONFIG (CLO-60).

Signal SQL reads every threshold from that table (CLAUDE.md: thresholds live only in
config/signals.yaml). One row per config `version`, the whole file as a VARIANT.

Prints SQL; pipe it into the Snowflake CLI:

    python3 snowflake/03_signal_config.py | snow sql -c <connection_name> --stdin

Re-running the same version is a no-op. If signals.yaml changed but `version` did not, the
run stops with an error, so a threshold cannot change silently under the same version
(docs/signal_spec.md: changes go through a PR and a note in Linear CLO-24). Comment-only
edits do not count as a change: the check hashes the parsed config, not the file text.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "signals.yaml"


def canonical_json(config: dict) -> str:
    return json.dumps(config, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sql_string(text: str) -> str:
    """A Snowflake single-quoted literal. Backslashes are escapes inside such literals."""
    return "'" + text.replace("\\", "\\\\").replace("'", "''") + "'"


def build_sql(yaml_text: str, source_file: str = "config/signals.yaml") -> str:
    config = yaml.safe_load(yaml_text)
    version = config.get("version") if isinstance(config, dict) else None
    if not isinstance(version, int) or isinstance(version, bool):
        raise ValueError(f"{source_file}: top-level `version` must be an integer, got {version!r}")
    body = canonical_json(config)
    sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return f"""USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;

CREATE TABLE IF NOT EXISTS INSIDERS.OPS.SIGNAL_CONFIG (
  version        NUMBER        NOT NULL,
  config         VARIANT       NOT NULL,   -- config/signals.yaml, parsed
  config_sha256  VARCHAR(64)   NOT NULL,   -- of the parsed config (sorted-key JSON), not of the file text
  source_file    VARCHAR       NOT NULL,
  loaded_at_utc  TIMESTAMP_NTZ NOT NULL,
  PRIMARY KEY (version)
) COMMENT = 'Signal thresholds, one row per signals.yaml version (CLO-60; snowflake/03_signal_config.py)';

EXECUTE IMMEDIATE $$
DECLARE
  changed_without_version EXCEPTION (-20002, 'config/signals.yaml changed but its version did not. Bump version (and note it in Linear CLO-24).');
BEGIN
  IF (EXISTS (SELECT 1 FROM INSIDERS.OPS.SIGNAL_CONFIG
              WHERE version = {version} AND config_sha256 <> '{sha}')) THEN
    RAISE changed_without_version;
  END IF;
  RETURN 'version {version}: ok';
END;
$$;

INSERT INTO INSIDERS.OPS.SIGNAL_CONFIG
SELECT {version}, PARSE_JSON({sql_string(body)}), '{sha}', {sql_string(source_file)},
       CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())::TIMESTAMP_NTZ
WHERE NOT EXISTS (SELECT 1 FROM INSIDERS.OPS.SIGNAL_CONFIG WHERE version = {version});

SELECT version, config_sha256, loaded_at_utc FROM INSIDERS.OPS.SIGNAL_CONFIG ORDER BY version;
"""


def main() -> int:
    sys.stdout.write(build_sql(CONFIG.read_text(encoding="utf-8")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
