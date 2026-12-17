"""Bank Indonesia macroeconomic extractor (BI-Rate, JISDOR, Cadangan Devisa, IKK, PMI-BI)."""

from __future__ import annotations

import io
import json
import logging
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import openpyxl
import pandas as pd
from bs4 import BeautifulSoup
from pypdf import PdfReader

from src.extractors.http_utils import build_browser_session, request_with_retry
from src.transformers.normalizer import (
    parse_indonesian_date,
    parse_indonesian_number,
    parse_month_name,
    period_to_end_date,
)

logger = logging.getLogger(__name__)

INDONESIAN_MONTHS: tuple[tuple[int, str], ...] = (
    (1, "Januari"),
    (2, "Februari"),
    (3, "Maret"),
    (4, "April"),
    (5, "Mei"),
    (6, "Juni"),
    (7, "Juli"),
    (8, "Agustus"),
    (9, "September"),
    (10, "Oktober"),
    (11, "November"),
    (12, "Desember"),
)

ROMAN_QUARTER: dict[str, str] = {"I": "Q1", "II": "Q2", "III": "Q3", "IV": "Q4"}


def _fetch_bytes(
    session: Any,
    url: str,
    cache_path: Path,
    refresh_raw: bool,
    *,
    expect_pdf: bool = False,
) -> bytes:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    if cache_path.exists() and not refresh_raw:
        data = cache_path.read_bytes()
        if not expect_pdf or data.startswith(b"%PDF"):
            return data

    try:
        resp = request_with_retry(session, "GET", url, timeout=30, polite_delay=0.35)
        resp.raise_for_status()
        if expect_pdf and not resp.content.startswith(b"%PDF"):
            raise ValueError(f"Expected PDF from {url}, received {resp.content[:24]!r}")
        cache_path.write_bytes(resp.content)
        return resp.content
    except Exception as exc:
        if cache_path.exists():
            cached = cache_path.read_bytes()
            if not expect_pdf or cached.startswith(b"%PDF"):
                logger.warning(
                    "Live fetch failed for %s (%s); falling back to cached file %s.",
                    url,
                    exc,
                    cache_path.name,
                )
                return cached
        raise


def _extract_bi_rate(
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

    # 1) Primary non-scraping REST API: BIS Statistical API v2 (WS_CBPOL — Indonesia Policy Rate)
    bis_url = params.get("bis_url")
    if bis_url:
        try:
            csv_bytes = _fetch_bytes(
                session, bis_url, raw_dir / "bis_cbpol_id.csv", refresh_raw
            )
            df_bis = pd.read_csv(io.BytesIO(csv_bytes))
            for _, row in df_bis.iterrows():
                period = str(row.get("TIME_PERIOD", "")).strip()
                val = row.get("OBS_VALUE")
                if re.match(r"^\d{4}-(0[1-9]|1[0-2])$", period) and int(period[:4]) >= min_year and pd.notna(val):
                    end_dt = period_to_end_date(period)
                    records.append(
                        {
                            "indicator_code": code,
                            "observation_period": period,
                            "period_end_date": end_dt,
                            "release_date": end_dt,
                            "value": float(val),
                            "source_detail": "BIS Statistical API v2 WS_CBPOL (Policy Rate ID)",
                            "source_url": cfg["source_url"],
                            "api_endpoint": bis_url,
                        }
                    )
        except Exception as exc:
            logger.warning("BIS WS_CBPOL primary fetch failed, falling back to BI SDDS: %s", exc)

    # 2) Backup historical monthly series from BI SDDS 14-010 (fills any gap if BIS unavailable)
    try:
        xlsx_bytes = _fetch_bytes(
            session, params["sdds_url"], raw_dir / "sdds_14_010_interest_rates.xlsx", refresh_raw
        )
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True, read_only=True)
        ws = wb[wb.sheetnames[0]]
        rows = list(ws.iter_rows(values_only=True))

        last_updated: date | None = None
        period_col = 3
        bi_rate_col: int | None = None
        bi_7drr_col: int | None = None
        current_year: int | None = None

        for row in rows:
            row_str = " ".join(str(c) for c in row if c is not None)
            if "last update" in row_str.lower():
                for cell in row:
                    dt = parse_indonesian_date(cell)
                    if dt:
                        last_updated = dt
                continue

            # Detect dynamic header rows (2016 added BI 7-day Reverse Repo Rate column)
            if any(isinstance(c, str) and "end of period" in c.lower() for c in row):
                for j, hcell in enumerate(row):
                    if not isinstance(hcell, str):
                        continue
                    hl = re.sub(r"\s+", " ", hcell.strip().lower())
                    if "end of period" in hl:
                        period_col = j
                    elif hl == "bi rate":
                        bi_rate_col = j
                    elif "7-day" in hl or "reverse" in hl:
                        bi_7drr_col = j
                continue

            if period_col >= len(row):
                continue
            p_cell = row[period_col]
            if p_cell is None:
                continue

            if isinstance(p_cell, (int, float)) and 1990 <= int(p_cell) <= 2050:
                current_year = int(p_cell)
                continue
            p_str = str(p_cell).strip()
            if p_str.isdigit() and 1990 <= int(p_str) <= 2050:
                current_year = int(p_str)
                continue

            month_num = parse_month_name(p_str)
            if month_num is None or current_year is None or current_year < min_year:
                continue

            # Prefer BI 7-day Reverse Repo Rate when populated, otherwise BI Rate
            val: float | None = None
            for candidate_col in (bi_7drr_col, bi_rate_col):
                if candidate_col is not None and candidate_col < len(row):
                    parsed = parse_indonesian_number(row[candidate_col])
                    if parsed is not None:
                        val = parsed
                        break
            if val is None:
                continue

            obs_period = f"{current_year}-{month_num:02d}"
            end_dt = period_to_end_date(obs_period)
            rel_dt = (
                last_updated
                if (last_updated and end_dt <= last_updated and (last_updated - end_dt).days <= 35)
                else None
            )
            records.append(
                {
                    "indicator_code": code,
                    "observation_period": obs_period,
                    "period_end_date": end_dt,
                    "release_date": rel_dt,
                    "value": val,
                    "source_detail": "BI SDDS 14-010 (Interest Rates)",
                    "source_url": cfg["source_url"],
                    "api_endpoint": params["sdds_url"],
                }
            )
    except Exception as exc:
        logger.warning("BI SDDS 14-010 failed: %s", exc)

    # 2) Live web overlay from bi-rate.aspx
    try:
        html_bytes = _fetch_bytes(session, params["web_url"], raw_dir / "bi_rate_live.html", refresh_raw)
        soup = BeautifulSoup(html_bytes.decode("utf-8", errors="replace"), "lxml")
        table = soup.find("table")
        if table:
            for tr in table.find_all("tr")[1:]:
                cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
                if len(cells) < 3:
                    continue
                dt = parse_indonesian_date(cells[1])
                val = parse_indonesian_number(cells[2])
                if dt and val is not None and dt.year >= min_year:
                    obs_period = f"{dt.year}-{dt.month:02d}"
                    end_dt = period_to_end_date(obs_period)
                    records.append(
                        {
                            "indicator_code": code,
                            "observation_period": obs_period,
                            "period_end_date": end_dt,
                            "release_date": max(dt, end_dt),
                            "value": val,
                            "source_detail": "BI live table (bi-rate.aspx)",
                            "source_url": params["web_url"],
                            "api_endpoint": params["web_url"],
                        }
                    )
    except Exception as exc:
        logger.warning("BI live bi-rate.aspx scrape failed: %s", exc)

    logger.info("BI %s: extracted %d raw observations.", code, len(records))
    return records


def _extract_jisdor(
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

    # 1) Daily Spot USD/IDR from BI SDDS 24-010 -> aggregate to month-end
    try:
        xlsx_bytes = _fetch_bytes(
            session, params["sdds_url"], raw_dir / "sdds_24_010_exchange_rates.xlsx", refresh_raw
        )
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True, read_only=True)
        ws = wb[wb.sheetnames[0]]
        monthly_last: dict[str, tuple[date, float]] = {}

        for row in ws.iter_rows(values_only=True):
            if len(row) < 6:
                continue
            dt = parse_indonesian_date(row[3])
            if dt is None or dt.year < min_year:
                continue
            bid = parse_indonesian_number(row[4])
            offer = parse_indonesian_number(row[5])
            if bid is not None and offer is not None:
                mid = round((bid + offer) / 2.0, 2)
            elif bid is not None:
                mid = bid
            elif offer is not None:
                mid = offer
            else:
                continue

            obs_period = f"{dt.year}-{dt.month:02d}"
            prev = monthly_last.get(obs_period)
            if prev is None or dt >= prev[0]:
                monthly_last[obs_period] = (dt, mid)

        for obs_period, (trade_dt, val) in monthly_last.items():
            end_dt = period_to_end_date(obs_period)
            records.append(
                {
                    "indicator_code": code,
                    "observation_period": obs_period,
                    "period_end_date": end_dt,
                    "release_date": max(trade_dt, end_dt),
                    "value": val,
                    "source_detail": "BI SDDS 24-010 (Month-End USD/IDR Mid)",
                    "source_url": cfg["source_url"],
                    "api_endpoint": params["sdds_url"],
                }
            )
    except Exception as exc:
        logger.warning("BI SDDS 24-010 failed: %s", exc)

    # 2) Live JISDOR table overlay for current month
    try:
        html_bytes = _fetch_bytes(session, params["web_url"], raw_dir / "bi_jisdor_live.html", refresh_raw)
        soup = BeautifulSoup(html_bytes.decode("utf-8", errors="replace"), "lxml")
        table = soup.find("table")
        monthly_live: dict[str, tuple[date, float]] = {}
        if table:
            for tr in table.find_all("tr")[1:]:
                cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
                if len(cells) < 2:
                    continue
                dt = parse_indonesian_date(cells[0])
                val = parse_indonesian_number(cells[1])
                if dt and val is not None and dt.year >= min_year:
                    obs_period = f"{dt.year}-{dt.month:02d}"
                    prev = monthly_live.get(obs_period)
                    if prev is None or dt >= prev[0]:
                        monthly_live[obs_period] = (dt, val)
        for obs_period, (trade_dt, val) in monthly_live.items():
            end_dt = period_to_end_date(obs_period)
            records.append(
                {
                    "indicator_code": code,
                    "observation_period": obs_period,
                    "period_end_date": end_dt,
                    "release_date": max(trade_dt, end_dt),
                    "value": val,
                    "source_detail": "BI live JISDOR (jisdor/default.aspx)",
                    "source_url": params["web_url"],
                    "api_endpoint": params["web_url"],
                }
            )
    except Exception as exc:
        logger.warning("BI live jisdor scrape failed: %s", exc)

    logger.info("BI %s: extracted %d raw observations.", code, len(records))
    return records


def _extract_fx_reserves(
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

    # 1) BI SDDS 19-010 (Sheet 'O R A 2005 - 2026', col 3 = Official Reserve Assets)
    try:
        xlsx_bytes = _fetch_bytes(
            session, params["sdds_url"], raw_dir / "sdds_19_010_irfcl.xlsx", refresh_raw
        )
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True, read_only=True)
        target_sheet = next((s for s in wb.sheetnames if "2005" in s), wb.sheetnames[-1])
        ws = wb[target_sheet]
        rows = list(ws.iter_rows(values_only=True))

        last_updated: date | None = None
        current_year: int | None = None
        monthly_obs: dict[str, tuple[date, float]] = {}

        for row in rows:
            row_str = " ".join(str(c) for c in row if c is not None)
            if "last update" in row_str.lower():
                for cell in row:
                    dt = parse_indonesian_date(cell)
                    if dt:
                        last_updated = dt
                continue

            if len(row) < 4:
                continue
            p_cell = row[2]
            val = parse_indonesian_number(row[3])

            if isinstance(p_cell, (int, float)) and 1990 <= int(p_cell) <= 2050:
                current_year = int(p_cell)
                continue
            if isinstance(p_cell, (datetime, date)):
                dt = p_cell.date() if isinstance(p_cell, datetime) else p_cell
                if min_year <= dt.year <= date.today().year and val is not None:
                    current_year = dt.year
                    obs_period = f"{dt.year}-{dt.month:02d}"
                    prev = monthly_obs.get(obs_period)
                    if prev is None or dt >= prev[0]:
                        monthly_obs[obs_period] = (dt, val)
                continue

            p_str = str(p_cell).strip() if p_cell is not None else ""
            if p_str.isdigit() and 1990 <= int(p_str) <= 2050:
                current_year = int(p_str)
                continue

            month_num = parse_month_name(p_str)
            if month_num is not None and current_year is not None and current_year >= min_year and val is not None:
                obs_period = f"{current_year}-{month_num:02d}"
                end_dt = period_to_end_date(obs_period)
                monthly_obs[obs_period] = (end_dt, val)

        for obs_period, (_, val) in monthly_obs.items():
            end_dt = period_to_end_date(obs_period)
            rel_dt = (
                last_updated
                if (last_updated and end_dt <= last_updated and (last_updated - end_dt).days <= 20)
                else None
            )
            records.append(
                {
                    "indicator_code": code,
                    "observation_period": obs_period,
                    "period_end_date": end_dt,
                    "release_date": rel_dt,
                    "value": val,
                    "source_detail": "BI SDDS 19-010 (Official Reserve Assets)",
                    "source_url": cfg["source_url"],
                    "api_endpoint": params["sdds_url"],
                }
            )
    except Exception as exc:
        logger.warning("BI SDDS 19-010 failed: %s", exc)

    # 2) Live ASP.NET postback overlay on cadangan-devisa.aspx
    try:
        cache_html = raw_dir / "bi_cadev_postback.html"
        if cache_html.exists() and not refresh_raw:
            html_text = cache_html.read_text(encoding="utf-8")
        else:
            r0 = request_with_retry(session, "GET", params["web_url"], timeout=25)
            sp0 = BeautifulSoup(r0.text, "lxml")
            form_data = {
                inp.get("name"): inp.get("value", "")
                for inp in sp0.find_all("input")
                if inp.get("name") and inp.get("type") not in ("submit", "button", "image")
            }
            today = date.today()
            from_str = f"01/{max(2016, today.year - lookback_years)}"
            to_str = f"{today.month:02d}/{today.year}"
            form_data["ctl00$ctl51$g_5bd7eaff_6bb1_4300_9716_beee3e086265$ctl00$txtFrom"] = from_str
            form_data["ctl00$ctl51$g_5bd7eaff_6bb1_4300_9716_beee3e086265$ctl00$txtTo"] = to_str
            form_data["ctl00$ctl51$g_5bd7eaff_6bb1_4300_9716_beee3e086265$ctl00$btnFilter"] = "Cari"
            r1 = request_with_retry(session, "POST", params["web_url"], data=form_data, timeout=25)
            html_text = r1.text
            cache_html.parent.mkdir(parents=True, exist_ok=True)
            cache_html.write_text(html_text, encoding="utf-8")

        sp1 = BeautifulSoup(html_text, "lxml")
        table = sp1.find("table")
        if table:
            for tr in table.find_all("tr")[1:]:
                cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
                if len(cells) < 3:
                    continue
                dt = parse_indonesian_date(cells[1])
                val = parse_indonesian_number(cells[2], allow_dot_thousands=True)
                if dt and val is not None and dt.year >= min_year:
                    obs_period = f"{dt.year}-{dt.month:02d}"
                    end_dt = period_to_end_date(obs_period)
                    records.append(
                        {
                            "indicator_code": code,
                            "observation_period": obs_period,
                            "period_end_date": end_dt,
                            "release_date": max(dt, end_dt),
                            "value": val,
                            "source_detail": "BI live table (cadangan-devisa.aspx)",
                            "source_url": params["web_url"],
                            "api_endpoint": params["web_url"],
                        }
                    )
    except Exception as exc:
        logger.warning("BI cadangan-devisa.aspx postback overlay failed: %s", exc)

    logger.info("BI %s: extracted %d raw observations.", code, len(records))
    return records


def _parse_ikk_from_pdf_bytes(pdf_bytes: bytes) -> float | None:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    if not reader.pages:
        return None
    raw_text = reader.pages[0].extract_text() or ""
    # Rejoin PDF kerning-split numbers (e.g. "1 19 , 7" -> "119,7")
    cleaned = re.sub(r"\s*,\s*", ",", raw_text)
    cleaned = re.sub(r"(?<=\d)\s+(?=\d)", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    match = re.search(
        r"(?i)(?:indeks keyakinan konsumen|\(ikk\)).{0,160}?sebesar\s*(\d{2,3}(?:,\d+)?)",
        cleaned,
    )
    if not match:
        return None
    return parse_indonesian_number(match.group(1))


def _extract_ikk(
    session: Any,
    cfg: dict[str, Any],
    raw_dir: Path,
    *,
    lookback_years: int,
    refresh_raw: bool,
) -> list[dict[str, Any]]:
    code = cfg["indicator_code"]
    cache_json = raw_dir / "bi_ikk_history.json"
    existing_cached: list[dict[str, Any]] = []
    if cache_json.exists():
        try:
            loaded = json.loads(cache_json.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                existing_cached = loaded
        except Exception as exc:
            logger.warning("Failed to read cached %s (%s); ignoring.", cache_json.name, exc)

    if existing_cached and not refresh_raw:
        logger.info("BI %s: loaded %d cached observations.", code, len(existing_cached))
        return existing_cached

    records: list[dict[str, Any]] = []
    seen_periods: set[str] = set()

    # 1) Fast HTML extraction from TradingEconomics Indonesia Consumer Confidence calendar
    #    (mirrors BI native IKK scale: ~100-130, includes Actual & Previous months).
    try:
        te_url = "https://tradingeconomics.com/indonesia/consumer-confidence"
        te_html = _fetch_bytes(session, te_url, raw_dir / "te_cci.html", refresh_raw)
        sp_te = BeautifulSoup(te_html.decode("utf-8", errors="replace"), "lxml")
        cal_table = sp_te.find("table")
        if cal_table:
            prev_rows: list[tuple[str, date, float]] = []
            for tr in cal_table.find_all("tr")[1:]:
                cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
                if len(cells) < 5:
                    continue
                rel_dt = parse_indonesian_date(cells[0])
                m_num = parse_month_name(cells[3])
                actual_val = parse_indonesian_number(cells[4])
                prev_val = parse_indonesian_number(cells[5]) if len(cells) > 5 else None
                if rel_dt and m_num:
                    obs_yr = rel_dt.year - 1 if m_num > rel_dt.month else rel_dt.year
                    obs_period = f"{obs_yr}-{m_num:02d}"
                    end_dt = period_to_end_date(obs_period)
                    if actual_val is not None and obs_period not in seen_periods:
                        records.append(
                            {
                                "indicator_code": code,
                                "observation_period": obs_period,
                                "period_end_date": end_dt.isoformat(),
                                "release_date": max(rel_dt, end_dt).isoformat(),
                                "value": actual_val,
                                "source_detail": "TradingEconomics BI Consumer Confidence",
                                "source_url": te_url,
                                "api_endpoint": te_url,
                            }
                        )
                        seen_periods.add(obs_period)
                    if prev_val is not None:
                        pm = m_num - 1 if m_num > 1 else 12
                        py = obs_yr if m_num > 1 else obs_yr - 1
                        prev_rows.append((f"{py}-{pm:02d}", end_dt, prev_val))

            for p_period, _, p_val in prev_rows:
                if p_period not in seen_periods:
                    records.append(
                        {
                            "indicator_code": code,
                            "observation_period": p_period,
                            "value": p_val,
                            "source_detail": "TradingEconomics BI Consumer Confidence (prev)",
                            "source_url": te_url,
                            "api_endpoint": te_url,
                        }
                    )
                    seen_periods.add(p_period)
    except Exception as exc:
        logger.warning("TE Consumer Confidence fallback failed: %s", exc)

    # 2) Official BI News Release HTML overlay (authoritative BI Siaran Pers)
    try:
        nr_url = "https://www.bi.go.id/id/publikasi/ruang-media/news-release/default.aspx"
        nr_html = _fetch_bytes(session, nr_url, raw_dir / "bi_news_release.html", refresh_raw)
        sp_nr = BeautifulSoup(nr_html.decode("utf-8", errors="replace"), "lxml")
        nr_text = re.sub(r"\s+", " ", sp_nr.get_text(" ", strip=True))
        for m in re.finditer(
            r"(?i)Indeks Keyakinan Konsumen\s*\(IKK\)\s*([A-Za-z]+)\s+(\d{4})[^.]{0,120}?sebesar\s*(\d{2,3}(?:,\d+)?)",
            nr_text,
        ):
            m_num = parse_month_name(m.group(1))
            yr = int(m.group(2))
            val = parse_indonesian_number(m.group(3))
            if m_num and val is not None:
                obs_period = f"{yr}-{m_num:02d}"
                records.append(
                    {
                        "indicator_code": code,
                        "observation_period": obs_period,
                        "value": val,
                        "source_detail": "BI Siaran Pers live (Survei Konsumen)",
                        "source_url": nr_url,
                        "api_endpoint": nr_url,
                    }
                )
                seen_periods.add(obs_period)
    except Exception as exc:
        logger.warning("BI news-release IKK overlay failed: %s", exc)

    # 3) Fallback to latest SK PDF only if HTML sources returned nothing
    if not records:
        today = date.today()
        month_name_map = dict(INDONESIAN_MONTHS)
        year, month = today.year, today.month
        for _ in range(3):
            month_id = month_name_map[month]
            pdf_url = f"https://www.bi.go.id/id/publikasi/laporan/Documents/SK-{month_id}-{year}.pdf"
            obs_period = f"{year}-{month:02d}"
            try:
                resp = request_with_retry(session, "GET", pdf_url, timeout=30, backoff=(2,), polite_delay=0.2)
                if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
                    val = _parse_ikk_from_pdf_bytes(resp.content)
                    if val is not None:
                        records.append(
                            {
                                "indicator_code": code,
                                "observation_period": obs_period,
                                "value": val,
                                "source_detail": f"BI Survei Konsumen PDF (SK-{month_id}-{year}.pdf)",
                                "source_url": cfg["source_url"],
                                "api_endpoint": pdf_url,
                            }
                        )
                        break
            except Exception as exc:
                logger.debug("BI IKK PDF fallback skipped %s: %s", obs_period, exc)
            month -= 1
            if month == 0:
                month = 12
                year -= 1

    if not records:
        if existing_cached:
            logger.warning(
                "BI %s live fetch returned 0 observations; falling back to %d cached records.",
                code,
                len(existing_cached),
            )
            return existing_cached
        logger.info("BI %s: extracted 0 native BI IKK observations.", code)
        return []

    merged_by_period: dict[str, dict[str, Any]] = {
        str(r["observation_period"]): r for r in existing_cached if r.get("observation_period")
    }
    for r in records:
        merged_by_period[str(r["observation_period"])] = r
    merged = [merged_by_period[k] for k in sorted(merged_by_period.keys())]

    cache_json.parent.mkdir(parents=True, exist_ok=True)
    cache_json.write_text(json.dumps(merged, indent=2), encoding="utf-8")

    logger.info("BI %s: extracted %d native BI IKK observations (%d live).", code, len(merged), len(records))
    return merged


def _extract_pmi_bi(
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

    cache_json = raw_dir / "bi_pmi_history.json"
    existing_cached: list[dict[str, Any]] = []
    if cache_json.exists():
        try:
            loaded = json.loads(cache_json.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                existing_cached = loaded
        except Exception as exc:
            logger.warning("Failed to read cached %s (%s); ignoring.", cache_json.name, exc)

    if existing_cached and not refresh_raw:
        filtered = [
            r for r in existing_cached if int(str(r["observation_period"])[:4]) >= min_year
        ]
        logger.info("BI %s: loaded %d cached observations.", code, len(filtered))
        return filtered

    try:
        listing_bytes = _fetch_bytes(
            session, params["web_url"], raw_dir / "bi_pmi_listing.html", refresh_raw
        )
        soup = BeautifulSoup(listing_bytes.decode("utf-8", errors="replace"), "lxml")
        report_pages = [
            urljoin("https://www.bi.go.id", a["href"])
            for a in soup.find_all("a", href=True)
            if "/publikasi/laporan/pages/pmi-" in a["href"].lower()
        ]
        if not report_pages:
            logger.warning("No PMI-BI report page links found on listing page.")
        else:
            latest_page_bytes = _fetch_bytes(
                session, report_pages[0], raw_dir / "bi_pmi_latest_page.html", refresh_raw
            )
            sp_page = BeautifulSoup(latest_page_bytes.decode("utf-8", errors="replace"), "lxml")
            pdf_href = next(
                (a["href"] for a in sp_page.find_all("a", href=True) if "pmi-" in a["href"].lower() and a["href"].lower().endswith(".pdf")),
                None,
            )
            if not pdf_href:
                logger.warning("No PMI-BI PDF link found on %s", report_pages[0])
            else:
                pdf_url = urljoin("https://www.bi.go.id", pdf_href)
                pdf_bytes = _fetch_bytes(
                    session, pdf_url, raw_dir / "bi_pmi_latest.pdf", refresh_raw, expect_pdf=True
                )
                reader = PdfReader(io.BytesIO(pdf_bytes))

                # Parse Lampiran Table 1 ("Prompt Manufacturing Index - BI")
                current_year: int | None = None
                for page in reader.pages:
                    txt = page.extract_text() or ""
                    if "tabel 1" not in txt.lower() or "prompt manufacturing index" not in txt.lower():
                        continue
                    for line in txt.splitlines():
                        line_s = line.strip()
                        # Skip forecast rows marked with '*' (e.g. "IV* 54,24 ...")
                        if "*" in line_s:
                            continue
                        m = re.match(
                            r"^(?:(\d{4})\s+)?(I|II|III|IV)\s+"
                            r"(\d{2},\d{2})\s+(\d{2},\d{2})\s+(\d{2},\d{2})\s+(\d{2},\d{2})\s+(\d{2},\d{2})\s+(\d{2},\d{2})$",
                            line_s,
                        )
                        if not m:
                            continue
                        if m.group(1):
                            current_year = int(m.group(1))
                        if current_year is None or current_year < min_year:
                            continue
                        q_code = ROMAN_QUARTER[m.group(2)]
                        pmi_val = parse_indonesian_number(m.group(8))
                        if pmi_val is not None:
                            records.append(
                                {
                                    "indicator_code": code,
                                    "observation_period": f"{current_year}-{q_code}",
                                    "value": pmi_val,
                                    "source_detail": f"BI PMI Report PDF ({Path(pdf_url).name})",
                                    "source_url": report_pages[0],
                                    "api_endpoint": pdf_url,
                                }
                            )
    except Exception as exc:
        logger.warning("BI PMI-BI extraction failed: %s", exc)

    if not records:
        if existing_cached:
            filtered = [
                r for r in existing_cached if int(str(r["observation_period"])[:4]) >= min_year
            ]
            logger.warning(
                "BI %s live extraction returned 0 observations; falling back to %d cached records.",
                code,
                len(filtered),
            )
            return filtered
        logger.info("BI %s: extracted 0 observations.", code)
        return []

    merged_by_period: dict[str, dict[str, Any]] = {
        str(r["observation_period"]): r for r in existing_cached if r.get("observation_period")
    }
    for r in records:
        merged_by_period[str(r["observation_period"])] = r
    merged = [merged_by_period[k] for k in sorted(merged_by_period.keys())]

    cache_json.parent.mkdir(parents=True, exist_ok=True)
    cache_json.write_text(json.dumps(merged, indent=2), encoding="utf-8")

    filtered_out = [
        r for r in merged if int(str(r["observation_period"])[:4]) >= min_year
    ]
    logger.info("BI %s: extracted %d observations (%d live).", code, len(filtered_out), len(records))
    return filtered_out


def _extract_reer(
    session: Any,
    cfg: dict[str, Any],
    raw_dir: Path,
    *,
    lookback_years: int,
    refresh_raw: bool,
) -> list[dict[str, Any]]:
    """Extract Indonesia Broad Real Effective Exchange Rate (REER) via BIS Statistical API v2."""
    code = cfg["indicator_code"]
    bis_url = cfg["params"]["bis_url"]
    records: list[dict[str, Any]] = []
    min_year = date.today().year - max(1, lookback_years)

    try:
        csv_bytes = _fetch_bytes(session, bis_url, raw_dir / "bis_eer_id.csv", refresh_raw)
        df_bis = pd.read_csv(io.BytesIO(csv_bytes))
        for _, row in df_bis.iterrows():
            period = str(row.get("TIME_PERIOD", "")).strip()
            val = row.get("OBS_VALUE")
            if re.match(r"^\d{4}-(0[1-9]|1[0-2])$", period) and int(period[:4]) >= min_year and pd.notna(val):
                records.append(
                    {
                        "indicator_code": code,
                        "observation_period": period,
                        "value": float(val),
                        "source_detail": "BIS Statistical API v2 WS_EER (REER Broad ID)",
                        "source_url": cfg["source_url"],
                        "api_endpoint": bis_url,
                    }
                )
    except Exception as exc:
        logger.warning("BIS WS_EER fetch failed: %s", exc)

    logger.info("BI %s: extracted %d observations.", code, len(records))
    return records


def extract_bi_indicators(
    indicator_configs: list[dict[str, Any]],
    repo_root: Path,
    *,
    lookback_years: int = 10,
    refresh_raw: bool = False,
) -> list[dict[str, Any]]:
    """Extract all configured Bank Indonesia indicators gracefully."""
    raw_dir = repo_root / "data" / "raw" / "bi"
    session = build_browser_session()
    records: list[dict[str, Any]] = []

    dispatch = {
        "BI_RATE": _extract_bi_rate,
        "BI_REER_INDEX": _extract_reer,
        "BI_JISDOR_USD_IDR": _extract_jisdor,
        "BI_FX_RESERVES_USD": _extract_fx_reserves,
        "BI_CONSUMER_CONFIDENCE_IKK": _extract_ikk,
        "BI_PMI_MANUFACTURING": _extract_pmi_bi,
    }

    for cfg in indicator_configs:
        code = cfg["indicator_code"]
        handler = dispatch.get(code)
        if not handler:
            logger.warning("No BI extractor handler registered for %s", code)
            continue
        records.extend(
            handler(session, cfg, raw_dir, lookback_years=lookback_years, refresh_raw=refresh_raw)
        )

    return records
