"""Kemenkeu / Sovereign Yield & Realisasi APBN extractor."""

from __future__ import annotations

import io
import json
import logging
import re
from datetime import date
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd

from src.extractors.http_utils import build_browser_session, request_with_retry
from src.transformers.normalizer import parse_indonesian_date, parse_month_name, period_to_end_date

logger = logging.getLogger(__name__)


def _fetch_bytes(
    session: Any,
    url: str,
    cache_path: Path,
    refresh_raw: bool,
) -> bytes:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    if cache_path.exists() and not refresh_raw:
        return cache_path.read_bytes()
    try:
        resp = request_with_retry(session, "GET", url, timeout=30, polite_delay=0.3)
        resp.raise_for_status()
        cache_path.write_bytes(resp.content)
        return resp.content
    except Exception as exc:
        if cache_path.exists():
            logger.warning(
                "Live fetch failed for %s (%s); falling back to cached file %s.",
                url,
                exc,
                cache_path.name,
            )
            return cache_path.read_bytes()
        raise


def _extract_sbn_10y_yield(
    session: Any,
    cfg: dict[str, Any],
    raw_dir: Path,
    *,
    lookback_years: int,
    refresh_raw: bool,
) -> list[dict[str, Any]]:
    code = cfg["indicator_code"]
    params = cfg["params"]
    records: list[dict[str, Any]] = []
    min_year = date.today().year - max(1, lookback_years)

    # 1) Historical monthly series via OECD SDMX (fallback DBnomics)
    oecd_url = params.get("oecd_url")
    if oecd_url:
        try:
            raw_csv = _fetch_bytes(session, oecd_url, raw_dir / "oecd_idn_10y_yield.csv", refresh_raw)
            df = pd.read_csv(io.BytesIO(raw_csv))
            for _, row in df.iterrows():
                period = str(row.get("TIME_PERIOD", "")).strip()
                val = row.get("OBS_VALUE")
                if re.match(r"^\d{4}-(0[1-9]|1[0-2])$", period) and int(period[:4]) >= min_year and pd.notna(val):
                    records.append(
                        {
                            "indicator_code": code,
                            "observation_period": period,
                            "value": float(val),
                            "source_detail": "OECD SDMX (IDN 10Y Govt Bond Yield)",
                            "source_url": cfg["source_url"],
                            "api_endpoint": oecd_url,
                        }
                    )
        except Exception as exc:
            logger.warning("OECD SBN 10Y fetch failed, trying DBnomics fallback: %s", exc)
            dbn_url = params.get("dbnomics_url")
            if dbn_url:
                try:
                    raw_json = _fetch_bytes(session, dbn_url, raw_dir / "dbnomics_idn_10y.json", refresh_raw)
                    payload = json.loads(raw_json.decode("utf-8"))
                    docs = payload.get("series", {}).get("docs", [])
                    if docs:
                        for period, val in zip(docs[0].get("period", []), docs[0].get("value", [])):
                            if re.match(r"^\d{4}-(0[1-9]|1[0-2])$", str(period)) and int(str(period)[:4]) >= min_year and val is not None:
                                records.append(
                                    {
                                        "indicator_code": code,
                                        "observation_period": str(period),
                                        "value": float(val),
                                        "source_detail": "DBnomics OECD MEI (IDN 10Y Yield)",
                                        "source_url": "https://db.nomics.world/OECD/MEI/IDN.IRLTLT01.ST.M",
                                        "api_endpoint": dbn_url,
                                    }
                                )
                except Exception as exc2:
                    logger.warning("DBnomics SBN 10Y fallback failed: %s", exc2)

    # 2) Recent snapshots (2025-12, 2026-11, 2026-12) via ADB AsianBondsOnline chart payload
    adb_url = params.get("adb_url")
    if adb_url:
        try:
            html_bytes = _fetch_bytes(session, adb_url, raw_dir / "adb_idn_yield_curve.html", refresh_raw)
            html_text = html_bytes.decode("utf-8", errors="replace")
            pattern = re.compile(
                r"name:\s*'([^']+)'[\s\S]{0,140}?data:\s*(\[\[[^\]]*(?:\],\[[^\]]*)*\]\])"
            )
            for match in pattern.finditer(html_text):
                series_label = match.group(1).strip()
                pairs = re.findall(r"\[(\d+),([0-9.]+)\]", match.group(2))
                ten_y = next((float(val) for tenor, val in pairs if tenor == "10"), None)
                if ten_y is None:
                    continue

                obs_period: str | None = None
                rel_date: date | None = None
                lower = series_label.lower()
                if lower.startswith("end of 20") and len(lower.split()[-1]) == 4:
                    yr = lower.split()[-1]
                    obs_period = f"{yr}-12"
                elif lower.startswith("end of "):
                    # e.g. "End of Nov" -> infer year from the latest dated series or current year
                    m_num = parse_month_name(lower.replace("end of", "").strip())
                    if m_num:
                        obs_period = f"{date.today().year}-{m_num:02d}"
                else:
                    # e.g. "10-Dec-26"
                    m_dt = re.match(r"^(\d{1,2})-([A-Za-z]+)-(\d{2})$", series_label)
                    if m_dt:
                        m_num = parse_month_name(m_dt.group(2))
                        if m_num:
                            yr = 2000 + int(m_dt.group(3))
                            obs_period = f"{yr}-{m_num:02d}"
                            rel_date = date(yr, m_num, int(m_dt.group(1)))

                if obs_period:
                    end_dt = period_to_end_date(obs_period)
                    # If snapshot date is mid-month (e.g. 10-Dec-26), cap release_date >= end_dt only
                    # when full month finished; for intra-month latest snapshot, record rel_date = end_dt
                    # to preserve monthly alignment rule release_date >= period_end_date.
                    if rel_date is not None and rel_date < end_dt:
                        rel_date = end_dt
                    records.append(
                        {
                            "indicator_code": code,
                            "observation_period": obs_period,
                            "period_end_date": end_dt,
                            "release_date": rel_date,
                            "value": ten_y,
                            "source_detail": "ADB AsianBondsOnline live (IDN 10Y SBN)",
                            "source_url": "https://asianbondsonline.adb.org/indonesia/data/bondmarket.php?code=LCY_Bond_Yields",
                            "api_endpoint": adb_url,
                        }
                    )
        except Exception as exc:
            logger.warning("ADB AsianBondsOnline SBN 10Y overlay failed: %s", exc)

    logger.info("Kemenkeu %s: extracted %d observations.", code, len(records))
    return records


def _extract_apbn_sdds(
    session: Any,
    apbn_configs: list[dict[str, Any]],
    raw_dir: Path,
    *,
    lookback_years: int,
    refresh_raw: bool,
) -> list[dict[str, Any]]:
    if not apbn_configs:
        return []

    sdds_url = apbn_configs[0]["params"]["sdds_url"]
    records: list[dict[str, Any]] = []
    min_year = date.today().year - max(1, lookback_years)

    try:
        xlsx_bytes = _fetch_bytes(session, sdds_url, raw_dir / "sdds_09_005_apbn.xlsx", refresh_raw)
    except Exception as exc:
        logger.warning("Failed to fetch Kemenkeu APBN SDDS 09-005: %s", exc)
        return []

    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True, read_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))

    # Locate header row and last updated date
    header_row_idx: int | None = None
    col_map: dict[str, int] = {}
    last_updated: date | None = None

    for idx, row in enumerate(rows):
        row_text = " ".join(str(c) for c in row if c is not None)
        if "last updated" in row_text.lower():
            for cell in row:
                dt = parse_indonesian_date(cell)
                if dt:
                    last_updated = dt
        if header_row_idx is None:
            for c_idx, cell in enumerate(row):
                if isinstance(cell, str) and "end of period" in cell.lower():
                    header_row_idx = idx
                    for j, hcell in enumerate(row):
                        if isinstance(hcell, str):
                            hl = hcell.strip().lower()
                            if hl == "revenue":
                                col_map["Revenue"] = j
                            elif hl == "expenditure":
                                col_map["Expenditure"] = j
                            elif "balance" in hl:
                                col_map["Balance"] = j
                    break

    if header_row_idx is None or not col_map:
        logger.warning("Could not locate APBN headers in SDDS 09-005 workbook.")
        return []

    period_col = 3
    for j, hcell in enumerate(rows[header_row_idx]):
        if isinstance(hcell, str) and "end of period" in hcell.lower():
            period_col = j
            break

    current_year: int | None = None
    for row in rows[header_row_idx + 1 :]:
        if period_col >= len(row):
            continue
        p_cell = row[period_col]
        if p_cell is None:
            continue

        if isinstance(p_cell, (int, float)) and 1990 <= int(p_cell) <= 2050:
            current_year = int(p_cell)
            continue

        p_str = str(p_cell).strip()
        m_yr = re.match(r"^(19\d{2}|20\d{2})\b", p_str)
        if m_yr:
            current_year = int(m_yr.group(1))
            continue

        month_num = parse_month_name(p_str)
        if month_num is None or current_year is None or current_year < min_year:
            continue

        obs_period = f"{current_year}-{month_num:02d}"
        end_dt = period_to_end_date(obs_period)
        rel_dt = last_updated if (last_updated and end_dt <= last_updated and (last_updated - end_dt).days <= 45) else None

        for cfg in apbn_configs:
            col_name = cfg["params"]["column"]
            c_idx = col_map.get(col_name)
            if c_idx is None or c_idx >= len(row):
                continue
            val = row[c_idx]
            if isinstance(val, (int, float)):
                records.append(
                    {
                        "indicator_code": cfg["indicator_code"],
                        "observation_period": obs_period,
                        "period_end_date": end_dt,
                        "release_date": rel_dt,
                        "value": float(val),
                        "source_detail": "Kemenkeu via BI SDDS 09-005 (APBN)",
                        "source_url": cfg["source_url"],
                        "api_endpoint": sdds_url,
                    }
                )

    for cfg in apbn_configs:
        cnt = sum(1 for r in records if r["indicator_code"] == cfg["indicator_code"])
        logger.info("Kemenkeu %s: extracted %d observations.", cfg["indicator_code"], cnt)

    return records


def extract_kemenkeu_indicators(
    indicator_configs: list[dict[str, Any]],
    repo_root: Path,
    *,
    lookback_years: int = 10,
    refresh_raw: bool = False,
) -> list[dict[str, Any]]:
    """Extract SBN 10Y yield and APBN realization indicators."""
    raw_dir = repo_root / "data" / "raw" / "kemenkeu"
    session = build_browser_session()
    records: list[dict[str, Any]] = []

    apbn_configs: list[dict[str, Any]] = []
    for cfg in indicator_configs:
        code = cfg["indicator_code"]
        if code == "KEMENKEU_SBN_10Y_YIELD":
            records.extend(
                _extract_sbn_10y_yield(
                    session, cfg, raw_dir, lookback_years=lookback_years, refresh_raw=refresh_raw
                )
            )
        elif code.startswith("KEMENKEU_APBN_"):
            apbn_configs.append(cfg)

    records.extend(
        _extract_apbn_sdds(
            session, apbn_configs, raw_dir, lookback_years=lookback_years, refresh_raw=refresh_raw
        )
    )
    return records
