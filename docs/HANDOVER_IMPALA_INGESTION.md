# Handover Ingestion Guide — `edl_external.macro_*` (Big Data / Impala)

Panduan ringkas bagi tim **Data Engineering / DAS** untuk memindahkan dataset makroekonomi terproses dari staging lokal (`data/processed/`) ke cluster **HDFS / Apache Impala** (`edl_external.macro_*`) dengan kepastian skema, jadwal refresh, dan validasi pasca-ingest.

---

## 1. Arsitektur Folder & Pemetaan 5 Tabel ke `edl_external.macro_*`

| File Sumber Lokal (`data/processed/`) | Tabel Target Impala | HDFS Location | Fungsi Utama |
| :--- | :--- | :--- | :--- |
| `macro_indicators_long.parquet` | `edl_external.macro_indicators_long` | `/data/edl_external/macro/macro_indicators_long` | Tabel fakta canonical (26 indikator, `release_date >= period_end_date`, URL & API provenance) |
| `macro_features_wide.csv` | `edl_external.macro_features_wide` | `/data/edl_external/macro/macro_features_wide` | Matriks kalender bulanan tutup buku (`< current_month`), *ffill* & delta 3M/6M/`__yoy_pct`/`__yoy_diff` |
| `macro_features_asof_wide.csv` | `edl_external.macro_features_asof_wide` | `/data/edl_external/macro/macro_features_asof_wide` | **Tabel training utama** (*Point-in-Time* `release_date <= as_of_date`, bebas *look-ahead bias*) |
| `macro_features_live_snapshot.csv` | `edl_external.macro_features_live_snapshot` | `/data/edl_external/macro/macro_features_live_snapshot` | Snapshot bulan berjalan (`>= current_month`) terpisah dari data historis *training* |
| `macro_feature_lineage.csv` | `edl_external.macro_feature_lineage` | `/data/edl_external/macro/macro_feature_lineage` | Kamus audit & tata kelola 104 fitur numerik (`source_url`, `api_endpoint`, `release_lag_days`) |

> **Catatan Konversi Parquet Sebelum Upload HDFS:** `macro_indicators_long.parquet` sudah berformat Parquet. Untuk 4 tabel CSV lainnya (karena DDL di [`sql/ddl_impala_edl_external.sql`](../sql/ddl_impala_edl_external.sql) menggunakan `STORED AS PARQUET`), konversi sebelum `hdfs dfs -put`:
> ```python
> import pandas as pd
> for name in ["macro_features_wide", "macro_features_asof_wide", "macro_features_live_snapshot", "macro_feature_lineage"]:
>     pd.read_csv(f"data/processed/{name}.csv").to_parquet(f"/tmp/{name}.parquet", index=False)
> ```

---

## 2. Jadwal Rilis & Refresh Pipeline (`main.py`)

Pipeline diorkestrasi via `main.py` / `scripts/run_scheduled_etl.ps1` / `.github/workflows/scheduled_etl.yml` mengikuti kalender publikasi resmi:
- **Tgl 1–2 (`12:30 WIB`)**: Inflasi Umum/Pangan/Transportasi, NTP (BPS), BI-Rate (BIS `WS_CBPOL`), JISDOR, Cadangan Devisa, IKK, SBN 10Y (`--source all --refresh-raw`).
- **Tgl 5–6 Feb/Mei/Agu/Nov (`13:00 WIB`)**: PDB Lapangan Usaha & Pengangguran Terbuka TPT (`--source bps --refresh-raw`), diikuti PMI-BI triwulanan.
- **Tgl 16 (`14:00 WIB`)**: Ekspor, Impor, Neraca Perdagangan, Indeks Produksi Industri IBS (BPS), Realisasi APBN (Kemenkeu SDDS `09-005`), & REER (BIS `WS_EER`).

---

## 3. Prosedur Eksekusi HDFS & Impala

1. **Siapkan direktori HDFS & upload file Parquet:**
   ```bash
   for tbl in macro_indicators_long macro_features_wide macro_features_asof_wide macro_features_live_snapshot macro_feature_lineage; do
     hdfs dfs -mkdir -p /data/edl_external/macro/${tbl}
     hdfs dfs -put -f /tmp/${tbl}.parquet /data/edl_external/macro/${tbl}/
   done
   ```
2. **Jalankan DDL & Refresh Metadata Impala:**
   ```bash
   impala-shell -i <impala-host>:21000 -f sql/ddl_impala_edl_external.sql
   ```
   *(Skrip sudah mencakup `CREATE EXTERNAL TABLE IF NOT EXISTS`, `INVALIDATE METADATA`, `COMPUTE STATS`, serta query validasi).*

---

## 4. Checklist Validasi Pasca-Upload

- [ ] **Row & Period Parity**: Pastikan `COUNT(*)` dan `MIN/MAX` periode pada ke-5 tabel di Impala sama persis dengan `data/processed/etl_freshness_report.json` (saat ini: `macro_indicators_long = 2.277`, `wide/asof = 131`, `live = 1`, `lineage = 104`).
- [ ] **Zero-Leakage & Provenance Gate**: Query validasi #2 di `ddl_impala_edl_external.sql` (`WHERE release_date < period_end_date OR source_url IS NULL`) wajib mengembalikan **0 baris**.
- [ ] **Freshness Check**: Pastikan `etl_freshness_report.json` berstatus `"overall_status": "OK"` dengan `"alert_count": 0` sebelum jadwal *ingest* berjalan.
- [ ] **Permission & Security**: Pastikan `.env` / `BPS_API_KEY` **tidak pernah** di-upload ke HDFS maupun repository cluster.
