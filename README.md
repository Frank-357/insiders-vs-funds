# Insiders Sell, Funds Buy: Who Is Right?

ADSP 31011 Cloud Native Data Engineering — Final Project, Team 6
Frank Guo · Jonathan Weng · Tianrun Liao · Xinran Liu

When a company's executives are selling while big funds are buying, which side is usually right?
We combine SEC EDGAR financial facts (XBRL), insider trades (Form 3/4/5) and institutional holdings (13F),
flag stocks where the two groups disagree, and test what happened to those stocks afterwards.

## Pipeline

```
SEC EDGAR bulk + live Form 4 feed
  → Cloud Storage (raw landing, unchanged)
  → Cloud SQL (operational store: Form 4, company and insider registers, ID map ticker ↔ CIK ↔ CUSIP)
  → Databricks (13F and financial statements: cleaning and the CIK–CUSIP–ticker join)
  → Snowflake (star schema, SCD2, signals, reconciliation)
  → Streamlit dashboard + Claude over MCP
```

## Repo layout

| Folder | Stage |
|---|---|
| `ingestion/` | Download SEC files to GCS; live Form 4 poller and parser |
| `cloudsql/` | Schema and loaders for the operational store |
| `spark/` | Databricks (PySpark) notebooks and jobs |
| `snowflake/` | Star schema, transforms, signals, reconciliation |
| `app/` | Streamlit dashboard |
| `mcp/` | MCP server for Claude |
| `config/` | Shared configuration, such as signal thresholds |
| `docs/` | Context map, workflow, data model, data sources, setup, course requirements |

Stage owners will be listed here once the team assigns them.

## Working on this repo

Tasks, progress and decisions live in Linear (team `CLO`); code and docs live here.
Start with [`CLAUDE.md`](CLAUDE.md) for the team rules and [`docs/CONTEXT.md`](docs/CONTEXT.md) for where to find things.
Team docs are written in Chinese.

## Setup

1. Copy `.env.example` to `.env` and fill it in. Never commit `.env` or key files.
2. Environment setup: [`docs/setup.md`](docs/setup.md).
3. Create a virtualenv and install dependencies:

   ```bash
   python3 -m venv .venv
   ./.venv/bin/pip install -r requirements.txt
   ```

   On Apple Silicon, make sure the interpreter is native `arm64`
   (`python3 -c "import platform; print(platform.machine())"`). An x86_64 build,
   such as the one Anaconda ships, has no prebuilt wheels and will try to compile
   `cryptography` from source.

## Ingestion

### SEC bulk downloads (CLO-33)

`ingestion/sec_download.py` scrapes an SEC dataset page for its `.zip` links,
downloads each file, verifies it, and uploads it to
`gs://$GCS_BUCKET/raw/<source>/<period>/<filename>`.

```bash
# List what would be downloaded; needs no cloud credentials.
./.venv/bin/python ingestion/sec_download.py --source form345 --dry-run

# Download and upload, including the page's field documentation.
./.venv/bin/python ingestion/sec_download.py --source form345 --with-docs
```

| Flag | Meaning |
|---|---|
| `--source` | `form345`, `13f`, `fsn` or `daily` (required) |
| `--dry-run` | list the files and exit, downloading nothing |
| `--only SUBSTRING` | only handle files whose name contains `SUBSTRING` |
| `--limit N` | only handle the first N files |
| `--with-docs` | also fetch the readme / metadata into `raw/<source>/_docs/` |
| `--allow-undated` | accept dataset files whose name names no period |
| `--verbose` | debug logging |

`<period>` comes from the file name: a quarter (`2025q3_form345.zip` ->
`2025q3`), a 13F date range (`01dec2024-28feb2025_form13f.zip`), or an FSN
month (`2025_10_notes.zip` -> `2025m10`). Only the `daily` snapshots carry no
period, and they are filed under the UTC date they were downloaded on. If SEC
ever publishes a dataset file this does not recognise, the run stops rather
than filing it under today's date and downloading it again tomorrow; teach
`period_for()` the new naming, or pass `--allow-undated` to accept it.

The run is restartable. Every file that lands is appended to
`gs://$GCS_BUCKET/manifests/<source>.jsonl` (fields: `source`, `period`, `url`,
`filename`, `bytes`, `sha256`, `downloaded_at_utc`, `gcs_uri`). On the next run a
file is skipped when the manifest knows it *and* the object in GCS has the same
size, so a second pass reports `0 new file(s)`. Downloads stream to a `.part`
file in a temp directory and are only uploaded after the body is complete, so an
interrupted run leaves nothing half-written in the bucket.

Requests carry `SEC_USER_AGENT` from `.env` and are capped at 5 per second
(SEC allows 10). `429` and `5xx` responses and timeouts are retried up to 5
times with exponential backoff.

Run the tests with:

```bash
./.venv/bin/python -m pytest ingestion/tests/ -q
```

## Data sources

All free and public, from [SEC EDGAR](https://www.sec.gov/edgar/sec-api-documentation), plus daily prices from the Snowflake Marketplace.
Sizes and known issues: [`docs/data_sources.md`](docs/data_sources.md).
SEC requires a `User-Agent` with name and email and allows at most 10 requests per second.
