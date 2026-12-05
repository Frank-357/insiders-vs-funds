# One command per step (CLO-91). Run from the repo root; `make help` lists the targets.
# What each step needs (accounts, connections) is in README.md "How to run" and docs/setup.md section 4.

SHELL := /bin/bash

# The interpreter of the repo's virtualenv if there is one (make install creates it), else python3.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
# Same ruff and rule set as CI (.github/workflows/ci.yml).
RUFF ?= $(PYTHON) -m ruff

# make checks: the periods 07_recon_checks.sql compares, which must be the ones 01_raw_copy.sql loaded
# (07's header). Override on the command line, e.g.
#   make checks FORM345_PERIODS='2025q3' FORM13F_PERIODS='01sep2025-30nov2025'
FORM345_PERIODS ?= 2024q4|2025q1|2025q2|2025q3|2025q4
FORM13F_PERIODS ?= [^/]+

.DEFAULT_GOAL := help
.PHONY: help install lint test app mcp checks recon datatests

help:  ## List the targets
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/' | expand -t 12

install:  ## Create .venv and install requirements.txt plus the ruff version CI uses
	python3 -m venv .venv
	.venv/bin/pip install -r requirements.txt ruff==0.16.3

lint:  ## ruff with CI's rule set (errors that break the code)
	$(RUFF) check --select E9,F63,F7,F82 --extend-exclude "spark/[0-9][0-9]_*.py" .

test: lint  ## What CI runs: lint, pytest, the offline test of cloudsql/setup_instance.sh. No cloud access
	$(PYTHON) -m pytest -q
	bash cloudsql/tests/test_setup_instance.sh

app:  ## Streamlit app on the warehouse, locally (needs .streamlit/secrets.toml, app/README.md)
	@test -f .streamlit/secrets.toml || { \
	  echo "Missing .streamlit/secrets.toml: cp .streamlit/secrets.toml.example .streamlit/secrets.toml"; \
	  echo "and put in the name of your connection (app/README.md)."; exit 2; }
	$(PYTHON) -m streamlit run app/streamlit_app.py

mcp:  ## MCP server over stdio, as Claude Code starts it from .mcp.json (Ctrl-C to stop; mcp/README.md)
	@test -n "$$SNOWFLAKE_DEFAULT_CONNECTION_NAME" || { \
	  echo "Set SNOWFLAKE_DEFAULT_CONNECTION_NAME to your connection name (mcp/README.md, step 4)."; exit 2; }
	@echo "MCP server on stdin/stdout. Normally you do not run this: start claude from the repo root" >&2
	@echo "and it launches the server from .mcp.json. Ctrl-C to stop." >&2
	$(PYTHON) mcp/server.py

checks:  ## Reconciliation (07), then data tests (15) on Snowflake; needs TRANSFORMER
	$(MAKE) recon
	$(MAKE) datatests

recon:  ## 07_recon_checks.sql: appends one batch of MATCH/DIFF rows to OPS.RECON_CHECK and prints it
	bash scripts/run_snowflake.sh snowflake/07_recon_checks.sql \
	  -D "FORM345_PERIODS=$(FORM345_PERIODS)" -D "FORM13F_PERIODS=$(FORM13F_PERIODS)"

datatests:  ## 15_data_tests.sql: keys, not-null, foreign keys, SCD2 on MART; fails if any test has bad rows
	bash scripts/run_snowflake.sh snowflake/15_data_tests.sql
