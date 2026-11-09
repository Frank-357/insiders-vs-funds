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
4. _TODO: how to run the pipeline._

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
