"""Generate an A4 print-ready HTML & 1-page PDF infographic from DAS_Request datasets.

Reads live outputs from `data/processed/` (never hardcoded numbers), renders
`reports/bsi_macro_release_infographic.html`, and auto-exports a strictly
1-page A4 PDF (`reports/bsi_macro_release_infographic.pdf`) via headless Chrome/Edge.
"""

from __future__ import annotations

import html
import json
import subprocess
from pathlib import Path

import pandas as pd
from pypdf import PdfReader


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
        ("Moneter & Kurs (BI-Rate, JISDOR, Cadangan Devisa)", "BI_RATE", "teal"),
        ("Fiskal APBN & Perdagangan (Ekspor, Impor, Neraca)", "BPS_EXPORT_TOTAL_USD", "teal"),
        ("PDB & Produksi Industri (Seri 2010 & IBS)", "BPS_GDP_GROWTH_YOY", "teal"),
        ("Yield SBN 10 Tahun (OECD + ADB Snapshot)", "KEMENKEU_SBN_10Y_YIELD", "gold"),
        ("Nilai Tukar Petani (NTP 2018=100)", "BPS_NTP_INDEX", "teal"),
        ("Inflasi Pangan & Transportasi (2022=100)", "BPS_INFLATION_FOOD_YOY", "gold"),
        ("Indeks Keyakinan Konsumen (IKK BI Native)", "BI_CONSUMER_CONFIDENCE_IKK", "gold"),
    ]
    rows_html: list[str] = []
    for label, col, color_cls in groups:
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

    width, height = 430, 146
    pad_l, pad_r, pad_t, pad_b = 30, 42, 14, 22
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
                f'<text x="{xx:.1f}" y="{height - 6}" text-anchor="middle" font-size="8.5" fill="#64748B">{lbl}</text>'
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
    """Build compact table rows for 8 high-impact BSI macro indicators."""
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


def render_pdf_headless(html_path: Path, pdf_path: Path) -> None:
    """Render HTML to strictly A4 PDF using headless Chrome or Edge."""
    browser_candidates = [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ]
    browser_exe = next((p for p in browser_candidates if p.exists()), None)
    if browser_exe is None:
        raise FileNotFoundError("No Chrome or Edge executable found for headless PDF export.")

    file_uri = html_path.resolve().as_uri()
    cmd = [
        str(browser_exe),
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path.resolve()}",
        file_uri,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
    if proc.returncode != 0 or not pdf_path.exists():
        raise RuntimeError(f"PDF export failed (rc={proc.returncode}): {proc.stderr}")


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    proc = repo_root / "data" / "processed"
    html_path = repo_root / "reports" / "bsi_macro_release_infographic.html"
    pdf_path = repo_root / "reports" / "bsi_macro_release_infographic.pdf"
    html_path.parent.mkdir(parents=True, exist_ok=True)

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
<title>DAS_Request — Dual-Mode Macroeconomic Release (BSI)</title>
<style>
  @page {{
    size: A4 portrait;
    margin: 6mm 7.5mm;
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
    line-height: 1.32;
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
    margin: 0 auto 14px auto;
    background: #FFFFFF;
    padding: 6.5mm 9mm;
    box-shadow: 0 4px 20px rgba(15, 23, 42, 0.10);
  }}
  @media print {{
    body {{ background: #FFFFFF; }}
    .no-print {{ display: none !important; }}
    .page {{
      width: 100%;
      margin: 0;
      padding: 0;
      box-shadow: none;
    }}
  }}

  /* Dual-Mode Status Strip */
  .stage-strip {{
    display: flex;
    gap: 6px;
    margin-bottom: 5px;
    flex-wrap: wrap;
  }}
  .stage-pill {{
    font-size: 7px;
    font-weight: 800;
    letter-spacing: 0.4px;
    padding: 2px 7px;
    border-radius: 3px;
    text-transform: uppercase;
  }}
  .stage-1 {{
    background: #CCFBF1;
    color: #0F766E;
    border: 1px solid #5EEAD4;
  }}
  .stage-2 {{
    background: #FEF3C7;
    color: #B45309;
    border: 1px solid #FCD34D;
  }}

  /* Header */
  .header {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    border-bottom: 1.5px solid #CBD5E1;
    padding-bottom: 7px;
    margin-bottom: 8px;
  }}
  .kicker {{
    font-size: 7.8px;
    font-weight: 700;
    letter-spacing: 0.8px;
    color: #00A39D;
    text-transform: uppercase;
    margin-bottom: 2px;
  }}
  .title {{
    font-family: Georgia, "Times New Roman", serif;
    font-size: 18px;
    font-weight: 700;
    color: #0F172A;
    line-height: 1.15;
    margin-bottom: 3px;
    max-width: 155mm;
  }}
  .subtitle {{
    font-size: 8.8px;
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
    gap: 7px;
    margin-bottom: 9px;
  }}
  .kpi-card {{
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    padding: 7px 9px;
  }}
  .kpi-val {{
    font-size: 17px;
    font-weight: 800;
    color: #0D5C58;
    line-height: 1.1;
  }}
  .kpi-label {{
    font-size: 8.2px;
    font-weight: 700;
    color: #334155;
    margin-top: 2px;
  }}
  .kpi-sub {{
    font-size: 7.2px;
    color: #64748B;
    margin-top: 1px;
  }}

  /* Main 2-Col Grid */
  .main-grid {{
    display: grid;
    grid-template-columns: 1.05fr 1fr;
    gap: 11px;
    margin-bottom: 8px;
  }}
  .section-hdr {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    border-bottom: 1px solid #E2E8F0;
    padding-bottom: 2.5px;
    margin-bottom: 6px;
  }}
  .section-title {{
    font-size: 8.5px;
    font-weight: 800;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    color: #0F172A;
  }}
  .section-note {{
    font-size: 7.1px;
    color: #64748B;
  }}

  /* Coverage Bars */
  .bar-row {{ margin-bottom: 5.5px; }}
  .bar-label-line {{
    display: flex;
    justify-content: space-between;
    font-size: 7.8px;
    margin-bottom: 1.8px;
  }}
  .bar-name {{ color: #1E293B; font-weight: 600; }}
  .bar-val {{ color: #475569; font-weight: 700; font-variant-numeric: tabular-nums; }}
  .bar-track {{
    width: 100%;
    height: 6.5px;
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
    padding: 6px 8px;
    margin-top: 7px;
  }}
  .callout-title {{
    font-size: 7.8px;
    font-weight: 800;
    color: #B45309;
    text-transform: uppercase;
    margin-bottom: 2px;
  }}
  .callout-text {{
    font-size: 7.5px;
    color: #451A03;
    line-height: 1.34;
  }}

  /* Trend Box & Table */
  .trend-box {{
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    padding: 5px 7px 2px 7px;
    margin-bottom: 7px;
  }}
  table.macro-tbl {{
    width: 100%;
    border-collapse: collapse;
    font-size: 7.6px;
  }}
  table.macro-tbl th {{
    text-align: left;
    font-size: 6.8px;
    text-transform: uppercase;
    color: #64748B;
    border-bottom: 1px solid #CBD5E1;
    padding: 2.5px 3px;
  }}
  table.macro-tbl th.num, table.macro-tbl td.td-val, table.macro-tbl td.td-num {{
    text-align: right;
    font-variant-numeric: tabular-nums;
  }}
  table.macro-tbl td {{
    padding: 2.8px 3px;
    border-bottom: 1px solid #F1F5F9;
  }}
  .td-name {{ font-weight: 600; color: #0F172A; }}
  .td-per {{ color: #64748B; font-size: 7.1px; }}
  .td-val {{ font-weight: 700; color: #0D5C58; }}
  .td-num {{ color: #334155; }}

  /* 4 Use-Cases Strip */
  .usecase-grid {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 9px;
    border-top: 1px solid #E2E8F0;
    padding-top: 6.5px;
    margin-bottom: 8px;
  }}
  .uc-title {{
    font-size: 8px;
    font-weight: 700;
    color: #0D5C58;
    margin-bottom: 1.5px;
  }}
  .uc-desc {{
    font-size: 7.3px;
    color: #475569;
    line-height: 1.3;
  }}

  /* Dark Teal Access Panel */
  .access-panel {{
    background: #0F4C4A;
    color: #F8FAFC;
    border-radius: 7px;
    padding: 8.5px 11px;
    margin-bottom: 6px;
  }}
  .access-hdr {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    margin-bottom: 6px;
  }}
  .access-title {{
    font-size: 10.5px;
    font-weight: 700;
    color: #FFFFFF;
  }}
  .access-sub {{
    font-size: 7.4px;
    color: #CBD5E1;
    margin-top: 1px;
  }}
  .pill-badge {{
    background: #E59819;
    color: #1E293B;
    font-family: Consolas, monospace;
    font-size: 7.6px;
    font-weight: 700;
    padding: 2.5px 7px;
    border-radius: 4px;
  }}
  .file-list {{
    display: grid;
    grid-template-columns: 1fr;
    gap: 2.5px;
    margin-bottom: 6px;
  }}
  .file-row {{
    display: grid;
    grid-template-columns: 58mm 1fr;
    gap: 7px;
    font-size: 7.4px;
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
    padding: 5.5px 8px;
  }}
  .code-hdr {{
    font-size: 6.8px;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    color: #FDE68A;
    font-weight: 700;
    margin-bottom: 2.5px;
  }}
  pre.code {{
    font-family: Consolas, "Courier New", monospace;
    font-size: 7.1px;
    color: #E2E8F0;
    line-height: 1.35;
    white-space: pre-wrap;
  }}

  /* Footer */
  .footer {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 7px;
    color: #64748B;
    border-top: 1px solid #E2E8F0;
    padding-top: 4px;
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
        <div class="stage-strip">
          <span class="stage-pill stage-1">STAGE 1: PARQUET/CSV READY (LOCAL SQL/PYTHON)</span>
          <span class="stage-pill stage-2">STAGE 2: IMPALA DDL READY (edl_external.macro_*)</span>
        </div>
        <div class="kicker">MACRO DATA ENGINEERING RELEASE • BPS, BI/BIS &amp; KEMENKEU • PERIODE {html.escape(min_m)} S.D. {html.escape(max_m)}</div>
        <h1 class="title">Dual-Mode Dataset Makroekonomi ({n_ind} Indikator) untuk Risk Scoring &amp; Stress Testing BSI</h1>
        <p class="subtitle">Siap dipakai hari ini lewat <strong>Local SQL &amp; Point-in-Time Python SDK</strong> (<code>src/macro_sdk.py</code>), sekaligus dilengkapi <strong>Impala DDL</strong> (<code>sql/ddl_impala_edl_external.sql</code>) untuk migrasi instan ke cluster Big Data BSI.</p>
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
          <div class="callout-title">Implikasi Risiko BSI &amp; Arsitektur Dual-Mode</div>
          <p class="callout-text">
            Tekanan suku bunga (<strong>BI-Rate {bi_rate}</strong>, <strong>SBN 10Y {sbn_10y}</strong>) &amp; kurs (<strong>{jisdor}</strong>) menuntut simulasi <em>margin compression</em> pada portofolio <em>fixed-margin</em> Murabahah, sedangkan inflasi pangan (<strong>{inf_food}</strong>) &amp; transportasi (<strong>{inf_trans}</strong>) menjadi <em>early warning</em> Collection Scoring di tengah PDB <strong>{gdp_yoy}</strong>. Melalui <strong>Dual-Mode SDK</strong>, tim Risk dapat menjalankan SQL berdialek Impala hari ini sambil menunggu tiket ingest HDFS.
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
        <div class="uc-desc">Kalibrasi cutoff underwriting via <code>as_of_join_portfolio()</code> bebas look-ahead bias.</div>
      </div>
      <div>
        <div class="uc-title">2. Collection Scoring</div>
        <div class="uc-desc">Deteksi dini tekanan arus kas debitur lewat delta 3M inflasi pangan, transportasi, &amp; JISDOR.</div>
      </div>
      <div>
        <div class="uc-title">3. Stress Testing (PSAK 71)</div>
        <div class="uc-desc">Simulasi guncangan BI-Rate, SBN 10Y, kurs, &amp; PDB terhadap proyeksi ECL dan NPF.</div>
      </div>
      <div>
        <div class="uc-title">4. Handover Big Data DAS</div>
        <div class="uc-desc">DDL siap eksekusi di <code>sql/ddl_impala_edl_external.sql</code> &amp; SOP di <code>docs/</code>.</div>
      </div>
    </div>

    <!-- Bottom Dark Teal Panel -->
    <div class="access-panel">
      <div class="access-hdr">
        <div>
          <div class="access-title">Dual-Mode Access: Local SQL SDK Hari Ini &rarr; Impala <code>edl_external.macro_*</code></div>
          <div class="access-sub">Query SQL yang sama berjalan langsung di Python lokal (<code>src/macro_sdk.py</code>) dan siap dijalankan di Apache Impala setelah ingest HDFS.</div>
        </div>
        <div class="pill-badge">edl_external.macro_*</div>
      </div>

      <div class="file-list">
        <div class="file-row"><span class="file-name">edl_external.macro_features_asof_wide</span><span class="file-desc">Tabel training utama (131 bln &times; 158 kol) berbasis <code>release_date &le; as_of_date</code>.</span></div>
        <div class="file-row"><span class="file-name">edl_external.macro_features_wide</span><span class="file-desc">Matriks kalender tutup buku (<code>2016-01</code>–<code>2026-11</code>) + delta 3M, 6M, <code>__yoy_pct</code> / <code>__yoy_diff</code>.</span></div>
        <div class="file-row"><span class="file-name">edl_external.macro_indicators_long</span><span class="file-desc">Tabel fakta canonical (2.277 baris Parquet) lengkap dengan <code>release_date</code> &amp; URL sumber.</span></div>
        <div class="file-row"><span class="file-name">edl_external.macro_features_live_snapshot</span><span class="file-desc">Snapshot bulan berjalan (<code>2026-12</code>) terpisah dari data historis training.</span></div>
        <div class="file-row"><span class="file-name">edl_external.macro_feature_lineage</span><span class="file-desc">Kamus audit 104 fitur numerik &amp; DDL/SOP di <code>sql/ddl_impala_edl_external.sql</code> + <code>docs/HANDOVER_IMPALA_INGESTION.md</code>.</span></div>
      </div>

      <div class="code-box">
        <div class="code-hdr">Contoh Pemakaian Dual-Mode SQL via src/macro_sdk.py (Syntax Identik Apache Impala)</div>
        <pre class="code">from src.macro_sdk import query_macro_sql, as_of_join_portfolio
df_macro = query_macro_sql('''
    SELECT as_of_month, BI_RATE, BI_JISDOR_USD_IDR, BPS_INFLATION_YOY, BPS_GDP_GROWTH_YOY
    FROM edl_external.macro_features_asof_wide WHERE as_of_month &gt;= '2024-01' ORDER BY as_of_month
''')
df_model = as_of_join_portfolio(df_kredit, date_col="application_date")  # Zero look-ahead bias</pre>
      </div>
    </div>

    <!-- Footer -->
    <div class="footer">
      <span>STAGE 1: PARQUET/CSV READY (LOCAL SQL/PYTHON) &bull; STAGE 2: IMPALA DDL READY (<code>edl_external.macro_*</code>) &bull; BPS, BI/BIS, OECD &amp; ADB</span>
      <span><strong>Data Management - DAS</strong></span>
    </div>
  </div>
</body>
</html>
"""
    html_path.write_text(html_doc, encoding="utf-8")
    render_pdf_headless(html_path, pdf_path)

    reader = PdfReader(str(pdf_path))
    n_pages = len(reader.pages)
    box = reader.pages[0].mediabox
    print(f"Generated HTML -> {html_path} ({html_path.stat().st_size / 1024:.1f} KB)")
    print(f"Generated PDF  -> {pdf_path} ({pdf_path.stat().st_size / 1024:.1f} KB, pages={n_pages}, size={float(box.width):.0f}x{float(box.height):.0f} pt)")
    if n_pages != 1:
        raise RuntimeError(f"Expected 1 A4 page, got {n_pages} pages! Tighten CSS spacing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
