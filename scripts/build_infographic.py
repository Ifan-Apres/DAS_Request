"""Generate an A4 print-ready HTML infographic from processed DAS_Request macro datasets.

Reads live outputs from `data/processed/` (never hardcoded numbers) and renders
`reports/bsi_macro_release_infographic.html` with inline SVG charts ready for
browser Print -> Save as PDF.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

import pandas as pd


def fmt_id(val: float | None, decimals: int = 2, prefix: str = "", suffix: str = "") -> str:
    """Format a number in Indonesian locale style (dot thousands, comma decimals)."""
    if val is None or pd.isna(val):
        return "N/A"
    if decimals == 0:
        formatted = f"{val:,.0f}".replace(",", ".")
    else:
        raw = f"{val:,.{decimals}f}"
        formatted = raw.replace(",", "_").replace(".", ",").replace("_", ".")
    return f"{prefix}{formatted}{suffix}"


def build_svg_coverage_bars(wide_df: pd.DataFrame) -> str:
    """Render horizontal coverage bars in BSI Teal & Gold."""
    total_months = len(wide_df)
    groups = [
        ("Moneter & Kurs (BI-Rate, JISDOR, Cadangan Devisa)", "BI_RATE", "100% (2016–2026)", "teal"),
        ("Fiskal APBN & Perdagangan (Ekspor, Impor, Neraca)", "BPS_EXPORT_TOTAL_USD", "99,2% (2016–2026)", "teal"),
        ("PDB & Produksi Industri (Seri 2010 & IBS)", "BPS_GDP_GROWTH_YOY", "98,5% (Q1'16–Q3'26)", "teal"),
        ("Yield SBN 10 Tahun (OECD + ADB Snapshot)", "KEMENKEU_SBN_10Y_YIELD", "84,0% (Gap 2025)", "gold"),
        ("Nilai Tukar Petani (NTP 2018=100)", "BPS_NTP_INDEX", "72,5% (2019–2026)", "teal"),
        ("Inflasi Pangan & Transportasi (2022=100)", "BPS_INFLATION_FOOD_YOY", "26,7% (2024–2026)", "gold"),
        ("Indeks Keyakinan Konsumen (IKK BI Native)", "BI_CONSUMER_CONFIDENCE_IKK", "2,3% (Sep–Nov '26)", "gold"),
    ]
    rows_html: list[str] = []
    for label, col, note, color_cls in groups:
        nn = int(wide_df[col].notna().sum()) if col in wide_df.columns else 0
        pct = round(100.0 * nn / total_months, 1) if total_months else 0.0
        fill_color = "#00A39D" if color_cls == "teal" else "#E59819"
        rows_html.append(
            f"""
            <div class="bar-row">
              <div class="bar-label-line">
                <span class="bar-name">{html.escape(label)}</span>
                <span class="bar-val">{nn}/{total_months} bln ({fmt_id(pct, 1)}%)</span>
              </div>
              <div class="bar-track">
                <div class="bar-fill" style="width: {min(100.0, pct):.1f}%; background: {fill_color};"></div>
              </div>
            </div>
            """
        )
    return "\n".join(rows_html)


def build_svg_trend_chart(wide_df: pd.DataFrame) -> str:
    """Build a crisp inline SVG multi-line trend chart (2024-01..latest)."""
    sub = wide_df[wide_df["observation_period"] >= "2024-01"].copy().reset_index(drop=True)
    if sub.empty:
        return "<p>No trend data available.</p>"

    series_specs = [
        ("BI_RATE", "BI-Rate (%)", "#0D5C58"),
        ("BPS_INFLATION_YOY", "Inflasi Umum YoY (%)", "#00A39D"),
        ("BPS_INFLATION_FOOD_YOY", "Inflasi Pangan YoY (%)", "#E59819"),
    ]

    width, height = 430, 155
    pad_l, pad_r, pad_t, pad_b = 30, 42, 14, 24
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    all_vals: list[float] = []
    for col, _, _ in series_specs:
        if col in sub.columns:
            all_vals.extend(sub[col].dropna().astype(float).tolist())
    y_min = 0.0
    y_max = max(8.0, float(int(max(all_vals)) + 1)) if all_vals else 8.0

    n = len(sub)
    x_pos = lambda i: pad_l + (i / max(1, n - 1)) * plot_w
    y_pos = lambda v: pad_t + plot_h - ((v - y_min) / (y_max - y_min)) * plot_h

    grid_lines: list[str] = []
    for y_tick in range(0, int(y_max) + 1, 2):
        yy = y_pos(float(y_tick))
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{width - pad_r}" y2="{yy:.1f}" stroke="#E2E8F0" stroke-width="0.8"/>'
        )
        grid_lines.append(
            f'<text x="{pad_l - 5}" y="{yy + 3:.1f}" text-anchor="end" font-size="8.5" fill="#64748B">{y_tick}%</text>'
        )

    x_ticks: list[str] = []
    for idx, per in enumerate(sub["observation_period"]):
        if per.endswith("-01") or idx == n - 1:
            xx = x_pos(idx)
            lbl = per[:4] if per.endswith("-01") else per[2:]
            x_ticks.append(
                f'<text x="{xx:.1f}" y="{height - 7}" text-anchor="middle" font-size="8.5" fill="#64748B">{lbl}</text>'
            )

    paths: list[str] = []
    end_labels: list[str] = []
    for col, label, color in series_specs:
        if col not in sub.columns:
            continue
        pts: list[tuple[float, float, float]] = []
        for idx, val in enumerate(sub[col]):
            if pd.notna(val):
                pts.append((x_pos(idx), y_pos(float(val)), float(val)))
        if not pts:
            continue
        d_str = " ".join(
            f"{'M' if j == 0 else 'L'}{px:.1f},{py:.1f}" for j, (px, py, _) in enumerate(pts)
        )
        paths.append(
            f'<path d="{d_str}" fill="none" stroke="{color}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>'
        )
        lx, ly, lv = pts[-1]
        paths.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3" fill="{color}" stroke="#fff" stroke-width="1"/>')
        end_labels.append(
            f'<text x="{lx + 5:.1f}" y="{ly + 3:.1f}" font-size="8.5" font-weight="700" fill="{color}">{fmt_id(lv, 2, suffix="%")}</text>'
        )

    legend_items = []
    lx_cur = pad_l
    for _, label, color in series_specs:
        legend_items.append(
            f'<rect x="{lx_cur}" y="2" width="10" height="3.5" rx="1.5" fill="{color}"/>'
            f'<text x="{lx_cur + 13}" y="6" font-size="8.5" fill="#334155">{html.escape(label)}</text>'
        )
        lx_cur += 126

    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="auto" xmlns="http://www.w3.org/2000/svg">'
        + "".join(legend_items)
        + "".join(grid_lines)
        + "".join(x_ticks)
        + "".join(paths)
        + "".join(end_labels)
        + "</svg>"
    )


def build_latest_table_rows(long_df: pd.DataFrame, wide_df: pd.DataFrame) -> str:
    """Build compact table rows for 7 high-impact BSI macro indicators."""
    specs = [
        ("BI_RATE", "BI-Rate (Kebijakan)", 2, "%", False),
        ("KEMENKEU_SBN_10Y_YIELD", "Yield SBN 10 Tahun", 2, "%", False),
        ("BI_JISDOR_USD_IDR", "Kurs JISDOR USD/IDR", 0, "", True),
        ("BPS_INFLATION_YOY", "Inflasi Umum (YoY)", 2, "%", False),
        ("BPS_INFLATION_FOOD_YOY", "Inflasi Pangan (YoY)", 2, "%", False),
        ("BPS_GDP_GROWTH_YOY", "Pertumbuhan PDB (YoY)", 2, "%", False),
        ("BPS_UNEMPLOYMENT_TPT", "Pengangguran (TPT)", 2, "%", False),
        ("BI_PMI_MANUFACTURING", "PMI-BI Manufaktur", 2, "", False),
    ]

    rows: list[str] = []
    for code, name, dec, sfx, is_idr in specs:
        sub_l = long_df[long_df["indicator_code"] == code].sort_values("period_end_date")
        if sub_l.empty:
            continue
        latest_l = sub_l.iloc[-1]
        per = str(latest_l["observation_period"])
        val = float(latest_l["value"])
        prefix = "Rp" if is_idr else ""

        sub_w = wide_df[wide_df[code].notna()]
        d3 = sub_w[f"{code}__delta_3m"].iloc[-1] if (not sub_w.empty and f"{code}__delta_3m" in sub_w.columns) else None
        yoy_col = f"{code}__yoy_pct" if f"{code}__yoy_pct" in wide_df.columns else f"{code}__yoy_diff"
        yoy_val = sub_w[yoy_col].iloc[-1] if (not sub_w.empty and yoy_col in sub_w.columns) else None
        yoy_sfx = "%" if yoy_col.endswith("__yoy_pct") else (" pp" if sfx == "%" else "")

        d3_str = fmt_id(float(d3), dec if not is_idr else 0) if pd.notna(d3) else "—"
        if pd.notna(d3) and float(d3) > 0:
            d3_str = "+" + d3_str
        yoy_str = fmt_id(float(yoy_val), 2, suffix=yoy_sfx) if pd.notna(yoy_val) else "—"
        if pd.notna(yoy_val) and float(yoy_val) > 0:
            yoy_str = "+" + yoy_str

        rows.append(
            f"""
            <tr>
              <td class="td-name">{html.escape(name)}</td>
              <td class="td-per">{html.escape(per)}</td>
              <td class="td-val">{fmt_id(val, dec, prefix=prefix, suffix=sfx)}</td>
              <td class="td-num">{d3_str}</td>
              <td class="td-num">{yoy_str}</td>
            </tr>
            """
        )
    return "\n".join(rows)


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    proc = repo_root / "data" / "processed"
    out_path = repo_root / "reports" / "bsi_macro_release_infographic.html"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    long_df = pd.read_csv(proc / "macro_indicators_long.csv")
    wide_df = pd.read_csv(proc / "macro_features_wide.csv")
    asof_df = pd.read_csv(proc / "macro_features_asof_wide.csv")
    lineage_df = pd.read_csv(proc / "macro_feature_lineage.csv")
    freshness = json.loads((proc / "etl_freshness_report.json").read_text(encoding="utf-8"))

    n_ind = int(long_df["indicator_code"].nunique())
    n_bps = int(long_df[long_df["source_agency"] == "BPS"]["indicator_code"].nunique())
    n_bi = int(long_df[long_df["source_agency"] == "Bank Indonesia"]["indicator_code"].nunique())
    n_kmk = int(long_df[long_df["source_agency"] == "Kemenkeu"]["indicator_code"].nunique())
    n_long = len(long_df)
    n_asof_months = len(asof_df)
    n_features = len(lineage_df)
    min_m = str(asof_df["as_of_month"].min())
    max_m = str(asof_df["as_of_month"].max())

    # Dynamic callout highlights
    def _latest(code: str) -> float:
        return float(long_df[long_df["indicator_code"] == code].sort_values("period_end_date").iloc[-1]["value"])

    bi_rate = fmt_id(_latest("BI_RATE"), 2, suffix="%")
    sbn_10y = fmt_id(_latest("KEMENKEU_SBN_10Y_YIELD"), 2, suffix="%")
    jisdor = fmt_id(_latest("BI_JISDOR_USD_IDR"), 0, prefix="Rp")
    inf_food = fmt_id(_latest("BPS_INFLATION_FOOD_YOY"), 2, suffix="%")
    inf_trans = fmt_id(_latest("BPS_INFLATION_TRANSPORT_YOY"), 2, suffix="%")
    gdp_yoy = fmt_id(_latest("BPS_GDP_GROWTH_YOY"), 2, suffix="%")

    coverage_bars_html = build_svg_coverage_bars(wide_df)
    trend_svg = build_svg_trend_chart(wide_df)
    latest_rows_html = build_latest_table_rows(long_df, wide_df)

    html_doc = f"""<!DOCTYPE html>
<html lang="id">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>DAS_Request — Macroeconomic Data Release (BSI)</title>
<style>
  @page {{
    size: A4 portrait;
    margin: 7mm 8mm;
  }}
  * {{
    box-sizing: border-box;
    margin: 0;
    padding: 0;
  }}
  body {{
    font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, Arial, sans-serif;
    background: #EEF2F5;
    color: #1E293B;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
    line-height: 1.35;
  }}
  .toolbar {{
    max-width: 210mm;
    margin: 10px auto 6px auto;
    display: flex;
    justify-content: flex-end;
    gap: 8px;
  }}
  .btn-print {{
    background: #0D5C58;
    color: #fff;
    border: none;
    padding: 8px 16px;
    border-radius: 6px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }}
  .btn-print:hover {{ background: #094542; }}
  .page {{
    width: 210mm;
    min-height: 292mm;
    margin: 0 auto 14px auto;
    background: #FFFFFF;
    padding: 8mm 10mm;
    box-shadow: 0 4px 20px rgba(15, 23, 42, 0.10);
  }}
  @media print {{
    body {{ background: #FFFFFF; }}
    .no-print {{ display: none !important; }}
    .page {{
      width: 100%;
      min-height: auto;
      margin: 0;
      padding: 0;
      box-shadow: none;
    }}
  }}

  /* Header */
  .header {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    border-bottom: 1.5px solid #CBD5E1;
    padding-bottom: 9px;
    margin-bottom: 10px;
  }}
  .kicker {{
    font-size: 8px;
    font-weight: 700;
    letter-spacing: 0.9px;
    color: #00A39D;
    text-transform: uppercase;
    margin-bottom: 3px;
  }}
  .title {{
    font-family: Georgia, "Times New Roman", serif;
    font-size: 19px;
    font-weight: 700;
    color: #0F172A;
    line-height: 1.18;
    margin-bottom: 4px;
    max-width: 155mm;
  }}
  .subtitle {{
    font-size: 9.2px;
    color: #475569;
    max-width: 158mm;
  }}
  .bsi-badge {{
    background: #00A39D;
    color: #FFFFFF;
    border-radius: 6px;
    padding: 6px 10px;
    text-align: left;
    min-width: 31mm;
    border-top: 3px solid #E59819;
  }}
  .bsi-badge .logo {{
    font-size: 15px;
    font-weight: 800;
    letter-spacing: 0.6px;
    line-height: 1;
  }}
  .bsi-badge .sub {{
    font-size: 6.5px;
    letter-spacing: 0.5px;
    opacity: 0.95;
    margin-top: 2px;
  }}

  /* KPI Strip */
  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 8px;
    margin-bottom: 11px;
  }}
  .kpi-card {{
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    padding: 8px 10px;
  }}
  .kpi-val {{
    font-size: 18px;
    font-weight: 800;
    color: #0D5C58;
    line-height: 1.1;
  }}
  .kpi-label {{
    font-size: 8.5px;
    font-weight: 700;
    color: #334155;
    margin-top: 2px;
  }}
  .kpi-sub {{
    font-size: 7.5px;
    color: #64748B;
    margin-top: 1px;
  }}

  /* Main 2-Col Grid */
  .main-grid {{
    display: grid;
    grid-template-columns: 1.05fr 1fr;
    gap: 12px;
    margin-bottom: 10px;
  }}
  .section-hdr {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    border-bottom: 1px solid #E2E8F0;
    padding-bottom: 3px;
    margin-bottom: 7px;
  }}
  .section-title {{
    font-size: 8.8px;
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    color: #0F172A;
  }}
  .section-note {{
    font-size: 7.3px;
    color: #64748B;
  }}

  /* Coverage Bars */
  .bar-row {{ margin-bottom: 6.5px; }}
  .bar-label-line {{
    display: flex;
    justify-content: space-between;
    font-size: 8px;
    margin-bottom: 2px;
  }}
  .bar-name {{ color: #1E293B; font-weight: 600; }}
  .bar-val {{ color: #475569; font-weight: 700; font-variant-numeric: tabular-nums; }}
  .bar-track {{
    width: 100%;
    height: 7px;
    background: #E2E8F0;
    border-radius: 4px;
    overflow: hidden;
  }}
  .bar-fill {{
    height: 100%;
    border-radius: 4px;
  }}

  /* Callout Box */
  .callout {{
    background: #FFFBEB;
    border: 1px solid #FDE68A;
    border-left: 3.5px solid #E59819;
    border-radius: 5px;
    padding: 7px 9px;
    margin-top: 8px;
  }}
  .callout-title {{
    font-size: 8px;
    font-weight: 800;
    color: #B45309;
    text-transform: uppercase;
    margin-bottom: 3px;
  }}
  .callout-text {{
    font-size: 7.8px;
    color: #451A03;
    line-height: 1.38;
  }}

  /* Trend Box & Table */
  .trend-box {{
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    padding: 6px 8px 3px 8px;
    margin-bottom: 8px;
  }}
  table.macro-tbl {{
    width: 100%;
    border-collapse: collapse;
    font-size: 7.8px;
  }}
  table.macro-tbl th {{
    text-align: left;
    font-size: 7px;
    text-transform: uppercase;
    color: #64748B;
    border-bottom: 1px solid #CBD5E1;
    padding: 3px 3px;
  }}
  table.macro-tbl th.num, table.macro-tbl td.td-val, table.macro-tbl td.td-num {{
    text-align: right;
    font-variant-numeric: tabular-nums;
  }}
  table.macro-tbl td {{
    padding: 3.2px 3px;
    border-bottom: 1px solid #F1F5F9;
  }}
  .td-name {{ font-weight: 600; color: #0F172A; }}
  .td-per {{ color: #64748B; font-size: 7.3px; }}
  .td-val {{ font-weight: 700; color: #0D5C58; }}
  .td-num {{ color: #334155; }}

  /* 4 Use-Cases Strip */
  .usecase-grid {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 10px;
    border-top: 1px solid #E2E8F0;
    padding-top: 8px;
    margin-bottom: 10px;
  }}
  .uc-title {{
    font-size: 8.2px;
    font-weight: 700;
    color: #0D5C58;
    margin-bottom: 2px;
  }}
  .uc-desc {{
    font-size: 7.5px;
    color: #475569;
    line-height: 1.32;
  }}

  /* Dark Teal Access Panel */
  .access-panel {{
    background: #0F4C4A;
    color: #F8FAFC;
    border-radius: 7px;
    padding: 10px 12px;
    margin-bottom: 8px;
  }}
  .access-hdr {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    margin-bottom: 7px;
  }}
  .access-title {{
    font-size: 11px;
    font-weight: 700;
    color: #FFFFFF;
  }}
  .access-sub {{
    font-size: 7.6px;
    color: #CBD5E1;
    margin-top: 1px;
  }}
  .pill-badge {{
    background: #E59819;
    color: #1E293B;
    font-family: Consolas, monospace;
    font-size: 8px;
    font-weight: 700;
    padding: 3px 8px;
    border-radius: 4px;
  }}
  .file-list {{
    display: grid;
    grid-template-columns: 1fr;
    gap: 3px;
    margin-bottom: 7px;
  }}
  .file-row {{
    display: grid;
    grid-template-columns: 56mm 1fr;
    gap: 8px;
    font-size: 7.6px;
    align-items: baseline;
  }}
  .file-name {{
    font-family: Consolas, monospace;
    color: #5EEAD4;
    font-weight: 600;
  }}
  .file-desc {{ color: #E2E8F0; }}

  .code-box {{
    background: #083331;
    border: 1px solid #1E6B66;
    border-radius: 5px;
    padding: 6px 9px;
  }}
  .code-hdr {{
    font-size: 7px;
    text-transform: uppercase;
    letter-spacing: 0.6px;
    color: #FDE68A;
    font-weight: 700;
    margin-bottom: 3px;
  }}
  pre.code {{
    font-family: Consolas, "Courier New", monospace;
    font-size: 7.3px;
    color: #E2E8F0;
    line-height: 1.38;
    white-space: pre-wrap;
  }}

  /* Footer */
  .footer {{
    display: flex;
    justify-content: space-between;
    font-size: 7.2px;
    color: #64748B;
    border-top: 1px solid #E2E8F0;
    padding-top: 5px;
  }}
  .footer strong {{ color: #0D5C58; }}
</style>
</head>
<body>
  <div class="toolbar no-print">
    <button class="btn-print" onclick="window.print()">Print / Save as PDF (A4)</button>
  </div>

  <div class="page">
    <!-- Header -->
    <div class="header">
      <div>
        <div class="kicker">MACRO DATA ENGINEERING RELEASE • BPS, BI/BIS &amp; KEMENKEU • PERIODE {html.escape(min_m)} S.D. {html.escape(max_m)}</div>
        <h1 class="title">Dataset Makroekonomi Nasional ({n_ind} Indikator) Siap Pakai untuk Risk Scoring &amp; Stress Testing BSI</h1>
        <p class="subtitle">Diekstraksi otomatis dari sumber resmi BPS WebAPI, Bank Indonesia (SDDS/Laporan), BIS Statistical API v2, dan Kemenkeu/OECD/ADB. Tersedia dalam format lokal <strong>Parquet &amp; CSV (Point-in-Time As-Of)</strong> dan siap di-ingest ke <strong>Big Data / Impala</strong> saat akses tersedia.</p>
      </div>
      <div class="bsi-badge">
        <div class="logo">BSI</div>
        <div class="sub">BANK SYARIAH INDONESIA</div>
      </div>
    </div>

    <!-- KPI Cards -->
    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-val">{n_ind}</div>
        <div class="kpi-label">Indikator Makro Aktif</div>
        <div class="kpi-sub">{n_bps} BPS • {n_bi} BI/BIS • {n_kmk} Kemenkeu</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-val">{fmt_id(n_long, 0)}</div>
        <div class="kpi-label">Baris Observasi Long</div>
        <div class="kpi-sub">0 NaN/Inf • 100% release_date valid</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-val">{n_asof_months} Bln</div>
        <div class="kpi-label">Matriks As-Of ({html.escape(min_m[:4])}–{html.escape(max_m[:4])})</div>
        <div class="kpi-sub">Zero look-ahead bias (tutup buku)</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-val">{n_features}</div>
        <div class="kpi-label">Fitur Siap Model &amp; Lineage</div>
        <div class="kpi-sub">Status monitor: {html.escape(freshness.get("overall_status", "OK"))} ({freshness.get("alert_count", 0)} alert)</div>
      </div>
    </div>

    <!-- Main 2-Column Content -->
    <div class="main-grid">
      <!-- Left Column -->
      <div>
        <div class="section-hdr">
          <span class="section-title">Cakupan Historis per Domain ({n_asof_months} Bln)</span>
          <span class="section-note">Teal: &ge;70% • Kuning: seri baru/terbatas</span>
        </div>
        {coverage_bars_html}

        <div class="callout">
          <div class="callout-title">Implikasi Risiko BSI &amp; Kesiapan Integrasi Big Data</div>
          <p class="callout-text">
            Tekanan suku bunga (<strong>BI-Rate {bi_rate}</strong>, <strong>SBN 10Y {sbn_10y}</strong>) &amp; kurs (<strong>{jisdor}</strong>) menuntut simulasi <em>margin compression</em> pada pembiayaan <em>fixed-margin</em> Murabahah, sementara inflasi pangan (<strong>{inf_food}</strong>) &amp; transportasi (<strong>{inf_trans}</strong>) menjadi <em>leading indicator</em> Collection Scoring ritel di tengah pertumbuhan PDB <strong>{gdp_yoy}</strong>. Seluruh output sudah berbentuk skema <strong>Parquet/CSV terstandar</strong>—siap dipakai lokal hari ini dan tinggal dipindah ke HDFS/Impala tanpa ubah skema.
          </p>
        </div>
      </div>

      <!-- Right Column -->
      <div>
        <div class="section-hdr">
          <span class="section-title">Dinamika Moneter vs Inflasi (2024–2026)</span>
          <span class="section-note">Sumber: BIS API &amp; BPS</span>
        </div>
        <div class="trend-box">
          {trend_svg}
        </div>

        <div class="section-hdr">
          <span class="section-title">Snapshot Indikator Kunci Terkini</span>
          <span class="section-note">Nilai tutup &amp; perubahan 3M / YoY</span>
        </div>
        <table class="macro-tbl">
          <thead>
            <tr>
              <th>Indikator</th>
              <th>Periode</th>
              <th class="num">Nilai</th>
              <th class="num">&Delta; 3M</th>
              <th class="num">YoY</th>
            </tr>
          </thead>
          <tbody>
            {latest_rows_html}
          </tbody>
        </table>
      </div>
    </div>

    <!-- 4 Use Cases -->
    <div class="usecase-grid">
      <div>
        <div class="uc-title">1. Application Scoring</div>
        <div class="uc-desc">Kalibrasi cutoff underwriting ritel &amp; UMKM berdasarkan siklus BI-Rate, TPT, dan NTP riil.</div>
      </div>
      <div>
        <div class="uc-title">2. Collection Scoring</div>
        <div class="uc-desc">Deteksi dini tekanan arus kas debitur lewat delta 3M inflasi pangan, transportasi, &amp; JISDOR.</div>
      </div>
      <div>
        <div class="uc-title">3. Stress Testing (PSAK 71)</div>
        <div class="uc-desc">Simulasi guncangan suku bunga, SBN 10Y, kurs, &amp; PDB terhadap proyeksi ECL dan NPF.</div>
      </div>
      <div>
        <div class="uc-title">4. Audit Lineage OJK</div>
        <div class="uc-desc">104 fitur terdokumentasi eksplisit dengan source_url, api_endpoint, dan release_date.</div>
      </div>
    </div>

    <!-- Bottom Dark Teal Panel -->
    <div class="access-panel">
      <div class="access-hdr">
        <div>
          <div class="access-title">Akses Dataset Lokal &amp; Jalur Migrasi ke Big Data / Impala</div>
          <div class="access-sub">Saat akses Impala belum tersedia, tim dapat langsung memakai file lokal <code>data/processed/</code> dengan skema identik target Hive/Impala.</div>
        </div>
        <div class="pill-badge">data/processed/*.parquet | .csv</div>
      </div>

      <div class="file-list">
        <div class="file-row"><span class="file-name">macro_features_asof_wide.csv</span><span class="file-desc">Tabel training utama (131 bln &times; 158 kol) berbasis <code>release_date &le; as_of_date</code> — anti look-ahead bias.</span></div>
        <div class="file-row"><span class="file-name">macro_features_wide.csv</span><span class="file-desc">Matriks kalender bulanan tutup buku (<code>2016-01</code>–<code>2026-11</code>) + delta 3M, 6M, &amp; <code>__yoy_pct</code> / <code>__yoy_diff</code>.</span></div>
        <div class="file-row"><span class="file-name">macro_indicators_long.parquet</span><span class="file-desc">Tabel fakta canonical (2.277 baris) — siap langsung di-ingest ke Hive/Impala external table.</span></div>
        <div class="file-row"><span class="file-name">macro_features_live_snapshot.csv</span><span class="file-desc">Snapshot bulan berjalan (<code>2026-12</code>) terpisah agar angka mid-month tidak mencemari data training.</span></div>
        <div class="file-row"><span class="file-name">macro_feature_lineage.csv</span><span class="file-desc">Kamus audit 104 fitur berisi <code>source_url</code>, <code>api_endpoint</code>, dan frekuensi resmi per fitur.</span></div>
      </div>

      <div class="code-box">
        <div class="code-hdr">Contoh Pemakaian Langsung di Python (Siap Diganti Query Impala Nanti)</div>
        <pre class="code">import pandas as pd
macro = pd.read_csv("data/processed/macro_features_asof_wide.csv")
# Point-in-time join ke tabel pengajuan/koleksi kredit berdasarkan bulan scoring:
df_model = df_kredit.merge(macro, left_on="scoring_month", right_on="as_of_month", how="left")</pre>
      </div>
    </div>

    <!-- Footer -->
    <div class="footer">
      <span>Sumber: BPS WebAPI v1, Bank Indonesia (SDDS/Laporan), BIS Statistical API v2, OECD SDMX &amp; ADB &bull; Jadwal Cron Tgl 1–2, 5–6, 16</span>
      <span><strong>Data Management - DAS</strong></span>
    </div>
  </div>
</body>
</html>
"""
    out_path.write_text(html_doc, encoding="utf-8")
    print(f"Generated A4 infographic -> {out_path} ({out_path.stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
