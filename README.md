# DAS_Request — Indonesian Macroeconomic Data Engineering & ETL Pipeline

Modular Python ETL pipeline extracting, validating, normalizing, and engineering Indonesian macroeconomic time-series indicators from **BPS (Badan Pusat Statistik)**, **Bank Indonesia (BI)**, and **Kementerian Keuangan (Kemenkeu)** for credit risk modeling (**Application Risk Scoring**, **Collection Scoring**, and **Portfolio Stress Testing**).

---

## Why — Commercial & Quantitative Value

Macroeconomic shifts directly drive retail/corporate Probability of Default (PD), Loss Given Default (LGD), and Cure Rates:
- **Application Risk Scoring**: Captures macro cycle entry conditions (inflation pressure, policy rate tightening, consumer confidence, rural purchasing power via NTP) to calibrate through-the-cycle vs. point-in-time underwriting cutoffs.
- **Collection Scoring**: Monitors borrower cash-flow stress triggers (food inflation shocks, IDR depreciation, unemployment/TPT trends, manufacturing PMI contraction) for early delinquency prioritization.
- **Portfolio Stress Testing**: Provides clean, lag-aligned, point-in-time monthly/quarterly macroeconomic matrices (`release_date >= period_end_date`) preventing backtesting data leakage.

---

## Repository Structure

```text
DAS_Request/
├── .github/
│   └── workflows/
│       └── scheduled_etl.yml     # GitHub Actions release-calendar cron (Days 1-2, 5-6 Qtr, 16)
├── config/
│   ├── bps_indicators.json       # Verified BPS WebAPI var_id, vervar_id, turvar_id, th_codes (24 vars)
│   └── indicators.yaml           # Centralized indicator metadata registry (26 indicators)
├── docs/
│   └── HANDOVER_IMPALA_INGESTION.md # 1-page Data Engineering handover guide for HDFS/Impala
├── notebooks/
│   └── 01_bsi_analytics_quickstart.ipynb # Dual-mode SQL + synthetic portfolio As-Of sensitivity quickstart
├── reports/
│   ├── bsi_macro_release_infographic.html # Print-ready A4 Dual-Mode executive infographic
│   └── bsi_macro_release_infographic.pdf  # Auto-exported 1-page A4 PDF release sheet
├── sql/
│   └── ddl_impala_edl_external.sql # Apache Impala CREATE EXTERNAL TABLE DDLs & validation queries
├── data/
│   ├── raw/                      # Cached raw API/Excel/HTML payloads (by agency)
│   └── processed/
│       ├── macro_indicators_long.csv      # Canonical Long Time-Series (fact_macro_economic_indicators)
│       ├── macro_indicators_long.parquet  # PyArrow Parquet equivalent
│       ├── macro_features_wide.csv        # Closed-Month Wide Matrix (observation_period aligned, < current month)
│       ├── macro_features_asof_wide.csv   # Point-in-Time As-Of Wide Matrix (release_date <= as_of_date, zero leakage)
│       ├── macro_features_live_snapshot.csv # Current unfinished month live/nowcast snapshot
│       ├── macro_feature_lineage.csv      # Feature-level audit catalog (source_url & api_endpoint per feature)
│       └── etl_freshness_report.json      # Automated freshness & silent-drop regression monitor
├── scripts/
│   ├── discover_bps_vars.py      # BPS WebAPI v1 discovery & verification tool
│   ├── run_scheduled_etl.ps1     # Windows Task Scheduler runner aligned to BPS/BI release calendar
│   └── sync_onedrive.ps1         # Optional manual OneDrive copy helper (excludes .git & secrets)
├── src/
│   ├── macro_sdk.py              # Dual-Mode Analytics SDK (query_macro_sql & as_of_join_portfolio)
│   ├── extractors/
│   │   ├── http_utils.py         # Browser session, polite throttling, 429/5xx exponential backoff
│   │   ├── bps_extractor.py      # BPS WebAPI v1 extractor
│   │   ├── bi_extractor.py       # BIS Statistical API v2 (WS_CBPOL, WS_EER), BI SDDS Excel & report extractor
│   │   └── kemenkeu_extractor.py # Kemenkeu APBN (SDDS) & SBN 10Y Yield extractor
│   ├── transformers/
│   │   ├── normalizer.py         # Indonesian formatting parser, Pydantic v2 validation, anti-leakage
│   │   └── feature_builder.py    # Wide pivot, As-Of Point-in-Time pivot, __yoy_pct/__yoy_diff, lineage
│   └── storage/
│       ├── exporter.py           # Atomic idempotent CSV + Parquet writer with integrity assertions
│       └── monitor.py            # Freshness & silent-drop row-count regression monitor
├── main.py                       # CLI orchestrator (--source, --lookback-years, --refresh-raw)
├── requirements.txt
├── .env.example
└── AlphaTech.antigravityrules
```

---

## Setup & Usage

### 1. Environment Setup
```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env and set your BPS_API_KEY
```

### 2. Optional: Re-run BPS Variable Discovery
```bash
python scripts/discover_bps_vars.py
```

### 3. Run ETL Pipeline
```bash
# Run all agencies for the past 10 years (default)
python main.py --source all --lookback-years 10

# Run a single agency (merges cleanly into processed datasets if others exist)
python main.py --source bps --lookback-years 5
python main.py --source bi --lookback-years 10
python main.py --source kemenkeu --lookback-years 10

# Bypass data/raw/ cache and re-fetch live sources
python main.py --source all --lookback-years 10 --refresh-raw
```

### 4. Automated Release-Calendar Scheduling
Follows official BPS/BI publication dates (Day 1–2 `12:30 WIB` Inflasi & NTP, Day 5–6 Feb/May/Aug/Nov `13:00 WIB` PDB & TPT, Day 16 `14:00 WIB` Trade & Real Sector):
```powershell
# Run locally using automatic calendar detection
.\scripts\run_scheduled_etl.ps1 -ScheduleMode auto

# Optional: register Windows Task Scheduler jobs
.\scripts\run_scheduled_etl.ps1 -RegisterTasks
```
For cloud automation, `.github/workflows/scheduled_etl.yml` runs the same schedule on GitHub Actions using the `BPS_API_KEY` repository secret. Every run writes `data/processed/etl_freshness_report.json` to flag silent drops (`ROW_COUNT_DROP`) or stale feeds (`STALE_INDICATOR`).

### 5. Dual-Mode Analytics SDK, Infographic & Big Data Handover
- **Local Impala-Dialect SQL & Point-in-Time Join (`src/macro_sdk.py`)**:
  ```python
  from src.macro_sdk import query_macro_sql, as_of_join_portfolio

  df_macro = query_macro_sql("SELECT as_of_month, BI_RATE, BPS_INFLATION_YOY FROM edl_external.macro_features_asof_wide")
  df_model = as_of_join_portfolio(df_kredit, date_col="application_date")
  ```
- **Quickstart Notebook**: Open [`notebooks/01_bsi_analytics_quickstart.ipynb`](notebooks/01_bsi_analytics_quickstart.ipynb) for an executed 1,000-application BSI sensitivity walkthrough.
- **Infographic (HTML + 1-Page A4 PDF)**: Run `python scripts/build_infographic.py` to regenerate [`reports/bsi_macro_release_infographic.html`](reports/bsi_macro_release_infographic.html) and [`reports/bsi_macro_release_infographic.pdf`](reports/bsi_macro_release_infographic.pdf).
- **Big Data / Impala Handover**: Execute [`sql/ddl_impala_edl_external.sql`](sql/ddl_impala_edl_external.sql) following [`docs/HANDOVER_IMPALA_INGESTION.md`](docs/HANDOVER_IMPALA_INGESTION.md) once HDFS/Impala cluster access is active.

---

## Data Dictionary

### 1. `fact_macro_economic_indicators` (`macro_indicators_long.csv` / `.parquet`)

| Column | Type | Description |
| :--- | :--- | :--- |
| `indicator_code` | `string` | Unique standardized indicator identifier (see indicator table below) |
| `indicator_name` | `string` | Human-readable indicator title |
| `category` | `string` | Macro risk domain (`inflation`, `economic_growth`, `monetary_policy`, `fiscal_apbn`, etc.) |
| `observation_period` | `string` | Reference period (`YYYY-MM` for monthly/semiannual, `YYYY-QX` for quarterly) |
| `period_end_date` | `date` | Calendar end date of the observation period (`YYYY-MM-DD`) |
| `release_date` | `date` | Earliest date the observation became publicly available (`>= period_end_date`) |
| `value` | `float64` | Cleaned numeric value (Indonesian separators & `%`/currency symbols normalized) |
| `unit` | `string` | Measurement unit (`% (YoY)`, `IDR/USD`, `Juta US$`, `Milyar Rupiah`, `Index`, etc.) |
| `measure_type` | `string` | Semantic type (`rate_pct`, `yoy_pct`, `mtm_pct`, `qoq_pct`, `index`, `level`, `flow`) |
| `frequency` | `string` | Native reporting cadence (`monthly`, `quarterly`, `semiannual`) |
| `source_agency` | `string` | Official source agency (`BPS`, `Bank Indonesia`, `Kemenkeu`) |
| `source_detail` | `string` | Specific endpoint / SDDS series / publication used |
| `source_url` | `string` | Official web address of the source dataset/publication |
| `api_endpoint` | `string` | Direct API/download endpoint used (with `{BPS_API_KEY}` placeholder for BPS) |
| `ingested_at_utc` | `datetime` | UTC timestamp when the record was normalized |

> **Anti-Leakage Rule (`release_date`)**: Backtesting pipelines MUST filter by `release_date <= scoring_cutoff_date` (not `period_end_date`) to eliminate look-ahead bias from reporting lags (e.g., Q4 GDP released ~36 days after quarter-end, TPT ~65 days after February/August).

### 2. `macro_features_wide.csv`, `macro_features_asof_wide.csv`, & `macro_features_live_snapshot.csv`

- **`macro_features_wide.csv` (Closed Months Only)**: Monthly calendar-aligned feature matrix (`observation_period < current_month`) for macro trend inspection & scenario stress testing.
- **`macro_features_asof_wide.csv` (Point-in-Time / Anti-Leakage Training Table)**: Indexed by `as_of_month` & `as_of_date` (month-end). Every cell strictly pulls the latest observation where **`release_date <= as_of_date`** (with staleness caps: 95d monthly, 185d quarterly, 275d semiannual). Use this table for **Application Risk Scoring** and **Collection Scoring** training joins to guarantee zero look-ahead bias.
- **`macro_features_live_snapshot.csv`**: Isolates the current unfinished calendar month (`>= current_month`) as a live/nowcast snapshot so intra-month prints do not contaminate historical training rows.
- **Derived feature columns per indicator**:
  - `<INDICATOR_CODE>__delta_3m`: 3-month absolute change (`series.diff(3)`).
  - `<INDICATOR_CODE>__delta_6m`: 6-month absolute change (`series.diff(6)`).
  - `<INDICATOR_CODE>__yoy_pct`: 12-month YoY `%` growth (`pct_change(12) * 100`) for positive stock/flow indicators (`BI_JISDOR_USD_IDR`, `BI_FX_RESERVES_USD`, `BPS_GDP_CONSTANT_IDR`, `BPS_EXPORT_TOTAL_USD`, `BPS_IMPORT_TOTAL_USD`, `KEMENKEU_APBN_REVENUE_IDR`, `KEMENKEU_APBN_EXPENDITURE_IDR`).
  - `<INDICATOR_CODE>__yoy_diff`: 12-month absolute point difference (`diff(12)`) for rates, indices, growth rates, and signed balances (`BI_RATE`, `BPS_TRADE_BALANCE_USD`, `KEMENKEU_APBN_BALANCE_IDR`, `BPS_INFLATION_*`, `BPS_GDP_GROWTH_*`, `BPS_UNEMPLOYMENT_TPT`, `BPS_NTP_INDEX`, `BI_PMI_MANUFACTURING`, `BI_CONSUMER_CONFIDENCE_IKK`, `KEMENKEU_SBN_10Y_YIELD`).
- **Provenance columns per indicator**:
  - `<INDICATOR_CODE>__source_url` and `<INDICATOR_CODE>__api_endpoint`: Populated strictly on rows where the indicator has an observed/as-of value (empty string when `NaN`).
- **Historical Reconstruction Notes**:
  - `BPS_INFLATION_YOY` (`2016-01`–`2023-12`) is reconstructed via rolling 12-month compounding of official `BPS_INFLATION_MTM` (`var_id=1`) to bridge the `2022=100` base-year break seamlessly.
  - `BPS_TRADE_BALANCE_USD` (`2016-01`–`2020-12`) is computed directly from `BPS_EXPORT_TOTAL_USD - BPS_IMPORT_TOTAL_USD` (`var_id=196 - var_id=497`) to eliminate BPS's pre-2021 Billion-USD rounding artifact.

### 3. `macro_feature_lineage.csv`

Feature-level data lineage table containing 1 row per numeric feature column (`base`, `delta_3m`, `delta_6m`, `yoy_pct`, `yoy_diff`), documenting `source_agency`, primary `source_url`, primary `api_endpoint`, `observed_source_urls`, `observed_api_endpoints`, period coverage, and non-null count.

### 4. Configured Indicators (`config/indicators.yaml`)

| `indicator_code` | Agency | Category | Frequency | Unit |
| :--- | :--- | :--- | :--- | :--- |
| `BPS_INFLATION_MTM` | BPS | `inflation` | `monthly` | `% (MtM)` |
| `BPS_INFLATION_YOY` | BPS | `inflation` | `monthly` | `% (YoY)` |
| `BPS_INFLATION_FOOD_YOY` | BPS | `inflation_food` | `monthly` | `% (YoY)` |
| `BPS_INFLATION_FOOD_MTM` | BPS | `inflation_food` | `monthly` | `% (MtM)` |
| `BPS_GDP_GROWTH_YOY` | BPS | `economic_growth` | `quarterly` | `% (YoY)` |
| `BPS_GDP_GROWTH_QOQ` | BPS | `economic_growth` | `quarterly` | `% (QoQ)` |
| `BPS_GDP_CONSTANT_IDR` | BPS | `economic_output` | `quarterly` | `Milyar Rupiah` |
| `BPS_UNEMPLOYMENT_TPT` | BPS | `labor_market` | `semiannual` | `%` |
| `BPS_NTP_INDEX` | BPS | `purchasing_power_rural` | `monthly` | `Index (2018=100)` |
| `BPS_EXPORT_TOTAL_USD` | BPS | `external_trade` | `monthly` | `Juta US$` |
| `BPS_IMPORT_TOTAL_USD` | BPS | `external_trade` | `monthly` | `Juta US$` |
| `BPS_TRADE_BALANCE_USD` | BPS | `external_trade` | `monthly` | `Juta US$` |
| `BPS_INFLATION_TRANSPORT_YOY` | BPS | `inflation_transport` | `monthly` | `% (YoY)` |
| `BPS_CPI_TRANSPORT_INDEX` | BPS | `inflation_transport` | `monthly` | `Index (2022=100)` |
| `BPS_INDUSTRIAL_PROD_MONTHLY` | BPS | `manufacturing` | `monthly` | `Index (2010=100)` |
| `BPS_INDUSTRIAL_PROD_QUARTERLY` | BPS | `manufacturing` | `quarterly` | `Index (2010=100)` |
| `BI_RATE` | Bank Indonesia (BIS WS_CBPOL + BI SDDS) | `monetary_policy` | `monthly` | `% p.a.` |
| `BI_REER_INDEX` | Bank Indonesia (BIS WS_EER) | `exchange_rate` | `monthly` | `Index (2020=100)` |
| `BI_JISDOR_USD_IDR` | Bank Indonesia | `exchange_rate` | `monthly` | `IDR/USD` |
| `BI_FX_RESERVES_USD` | Bank Indonesia | `external_sector` | `monthly` | `Juta US$` |
| `BI_CONSUMER_CONFIDENCE_IKK` | Bank Indonesia | `sentiment` | `monthly` | `Index` |
| `BI_PMI_MANUFACTURING` | Bank Indonesia | `manufacturing` | `quarterly` | `Index (%)` |
| `KEMENKEU_SBN_10Y_YIELD` | Kemenkeu | `sovereign_yield` | `monthly` | `% p.a.` |
| `KEMENKEU_APBN_REVENUE_IDR` | Kemenkeu | `fiscal_apbn` | `monthly` | `Milyar Rupiah` |
| `KEMENKEU_APBN_EXPENDITURE_IDR` | Kemenkeu | `fiscal_apbn` | `monthly` | `Milyar Rupiah` |
| `KEMENKEU_APBN_BALANCE_IDR` | Kemenkeu | `fiscal_apbn` | `monthly` | `Milyar Rupiah` |
