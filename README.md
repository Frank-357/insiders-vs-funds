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
  → Cloud SQL (operational store, ID map ticker ↔ CIK ↔ CUSIP)
  → Snowflake (star schema, SCD2, signals, reconciliation)
  → Streamlit dashboard + Claude over MCP
```

## Repo layout

| Folder | Stage | Owner |
|---|---|---|
| `ingestion/` | Download SEC files to GCS; live Form 4 poller | Jonathan |
| `cloudsql/` | Schema and loaders for the operational store | Tianrun |
| `snowflake/` | Star schema, transforms, signals, reconciliation | Frank |
| `app/` | Streamlit dashboard | Xinran |
| `mcp/` | MCP server for Claude | Xinran |
| `docs/` | Architecture diagram, EDA, slides | All |

## Setup

1. Copy `.env.example` to `.env` and fill in your credentials. Never commit `.env` or key files.
2. _TODO: environment and run instructions._

## Data sources

All free and public, from [SEC EDGAR](https://www.sec.gov/edgar/sec-api-documentation). SEC requires a `User-Agent`
with name and email and allows at most 10 requests per second.
