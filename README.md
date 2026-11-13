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
2. Install the secret-scan hook once per clone: see [Secrets](#secrets).
3. Environment setup: [`docs/setup.md`](docs/setup.md).
4. Create a virtualenv and install dependencies:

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

### Staging for Snowflake (CLO-37)

Snowflake's `COPY` cannot read a `.zip`. `ingestion/sec_stage.py` reads a raw
zip back out of GCS, writes every table it contains as a gzip TSV, and uploads
them to `gs://$GCS_BUCKET/staged/<source>/<period>/<TABLE>.tsv.gz`.

```bash
# List the zips that would be staged.
./.venv/bin/python -m ingestion.sec_stage --source form345 --period 2025q3 --dry-run

# Stage every table in two quarters.
./.venv/bin/python -m ingestion.sec_stage --source form345 --period 2025q3 --period 2025q4

# Stage one table only.
./.venv/bin/python -m ingestion.sec_stage --source form345 --period 2024q4 --only SUBMISSION
```

| Flag | Meaning |
|---|---|
| `--source` | `form345`, `13f` or `fsn` (required) |
| `--period` | period directory under `raw/<source>/`; repeat for more than one (required) |
| `--only TABLE` | only stage this table; repeat for more than one |
| `--dry-run` | list the zips and exit, staging nothing |
| `--force` | re-stage tables that are already in the staged manifest |
| `--verbose` | debug logging |

The output is what the CLO-37 handover agreed on: gzip TSV, UTF-8, header on
the first line, SEC's own column names, which Snowflake reads with
```
FILE_FORMAT = (TYPE = CSV FIELD_DELIMITER = '\t' SKIP_HEADER = 1
               ESCAPE_UNENCLOSED_FIELD = NONE FIELD_OPTIONALLY_ENCLOSED_BY = NONE)
```

The last two options are not optional: SEC's text contains backslashes, and
Snowflake treats `\` as an escape character by default, so a field ending in one
swallows the following tab. `snowflake/01_raw_copy.sql` loads with exactly this
format, and "rows here == records COPY reports" only holds with it. The bytes
are passed through unchanged — no re-encoding, no quoting, no renaming — and
the gzip header carries neither a timestamp nor a path, so staging the same
member twice gives the same sha256.

Which raw zips exist comes from `manifests/<source>.jsonl`, not from listing
the bucket, so a period that was never downloaded fails with the list of
periods that were. Every table that lands is recorded in
`manifests/staged_<source>.jsonl` (fields: `source`, `period`, `table`, `rows`,
`columns`, `ragged_rows`, `raw_bytes`, `gz_bytes`, `sha256`, `source_zip`,
`staged_at_utc`, `gcs_uri`), and a re-run skips a table when the manifest knows
it *and* the object in GCS has the same size.

Two checks run on every table. The uncompressed byte count has to match what
the zip's own directory says the member is, which catches a truncated read. And
`rows` counts lines, which is what `COPY` counts too, so the number in the
manifest is directly comparable with the row count after loading;
`ragged_rows` counts data lines whose field count differs from the header,
which is the warning sign that a field contained a stray tab or newline.

Run the tests with:

```bash
./.venv/bin/python -m pytest ingestion/tests/ -q
```

## Secrets

Course rule: no key, password, token or connection string may appear in the repo, the zip, the slides or the recording.

1. Passwords, keys and tokens live only on your own machine, in `.env` (already in `.gitignore`) or the system keychain. The repo only has `.env.example`, which lists variable names without values.
2. Snowflake: connect through `~/.snowflake/connections.toml` and a `connection_name`, as in the Assignment 5 kit. No account identifier, user name or password in code.
3. Google Cloud: use `gcloud auth application-default login`. Do not create or download service account JSON keys.
4. Project ID, bucket name and Cloud SQL connection name are not secrets, but they stay out of the repo too. Put them in `.env`; the values are in Linear CLO-27.
5. Before a screenshot or a screen recording, check that no connection string, account identifier or project ID is visible.

### Pre-commit secret scan (gitleaks)

Install the hook once in every clone. After that, each `git commit` runs [gitleaks](https://github.com/gitleaks/gitleaks) on the staged changes and stops the commit if anything looks like a secret.

```bash
uv tool install pre-commit   # or: pip install pre-commit
pre-commit install
```

On a branch created before `.pre-commit-config.yaml` reached `main`, `git commit` stops with `No .pre-commit-config.yaml file was found`. Merge `main` into that branch first (`git fetch origin && git merge origin/main`), then commit again.

The hook only protects machines where it is installed. A CI scan comes later (P13-2); we want both.

If a secret does get committed, editing the file and committing again is not enough: the secret is still in git history. Treat anything that was pushed as leaked and rotate it right away.

### Snowflake key pair

Snowflake is restricting password-only sign-in, so scripts should use key-pair authentication. The private key stays in `~/.snowflake/` and never enters the repo (`*.p8` is in `.gitignore`).

1. Generate the key pair:

   ```bash
   mkdir -p ~/.snowflake
   openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out ~/.snowflake/rsa_key.p8 -nocrypt
   openssl rsa -in ~/.snowflake/rsa_key.p8 -pubout -out ~/.snowflake/rsa_key.pub
   ```

2. Set the public key on your Snowflake user. The value is the content of `rsa_key.pub` without the `-----BEGIN PUBLIC KEY-----` and `-----END PUBLIC KEY-----` lines; this prints it on one line:

   ```bash
   grep -v "PUBLIC KEY" ~/.snowflake/rsa_key.pub | tr -d '\n'
   ```

   According to the Snowflake docs, a user cannot set this on themselves without OWNERSHIP or MODIFY PROGRAMMATIC AUTHENTICATION METHODS on their own user. So send the public key to a Snowflake admin (the public key is not a secret; the private key is), who runs:

   ```sql
   ALTER USER <NAME> SET RSA_PUBLIC_KEY = '<public key content>';
   ```

3. Point your connection at the private key in `~/.snowflake/connections.toml`:

   ```toml
   [<connection_name>]
   account = "<account identifier>"
   user = "<NAME>"
   authenticator = "SNOWFLAKE_JWT"
   private_key_file = "/Users/<you>/.snowflake/rsa_key.p8"
   ```

4. Check it: `snow connection test -c <connection_name>`.

## Data sources

All free and public, from [SEC EDGAR](https://www.sec.gov/edgar/sec-api-documentation), plus daily prices from the Snowflake Marketplace.
Sizes and known issues: [`docs/data_sources.md`](docs/data_sources.md).
SEC requires a `User-Agent` with name and email and allows at most 10 requests per second.
