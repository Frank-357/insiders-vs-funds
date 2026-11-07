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
3. _TODO: how to run the pipeline._

## Data sources

All free and public, from [SEC EDGAR](https://www.sec.gov/edgar/sec-api-documentation), plus daily prices from the Snowflake Marketplace.
Sizes and known issues: [`docs/data_sources.md`](docs/data_sources.md).
SEC requires a `User-Agent` with name and email and allows at most 10 requests per second.
