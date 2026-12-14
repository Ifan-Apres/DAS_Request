"""BPS WebAPI v1 historical macroeconomic extractor."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from src.extractors.http_utils import build_browser_session, request_with_retry
from src.transformers.normalizer import parse_indonesian_date, parse_month_name, period_to_end_date

logger = logging.getLogger(__name__)

BPS_DATA_URL = "https://webapi.bps.go.id/v1/api/list/model/data/domain/0000/var/{var_id}/th/{th_id}/key/{api_key}"

QUARTER_LABEL_MAP: dict[str, str] = {
    "triwulan i": "Q1",
    "triwulan ii": "Q2",
    "triwulan iii": "Q3",
    "triwulan iv": "Q4",
}


def _map_turtahun_to_period(year_str: str, tt_label: str, frequency: str) -> str | None:
    label_norm = tt_label.strip().lower()
    if "tahunan" in label_norm or label_norm in {"tahun", "jumlah"}:
        return None

    if frequency == "quarterly":
        q = QUARTER_LABEL_MAP.get(label_norm)
        return f"{year_str}-{q}" if q else None

    # Monthly or semiannual (e.g. TPT Februari / Agustus -> YYYY-02 / YYYY-08)
    month_num = parse_month_name(label_norm)
    if month_num is not None:
        return f"{year_str}-{month_num:02d}"
    return None


def _load_or_fetch_bps_year(
    session: Any,
    api_key: str,
    var_id: int,
    th_id: int,
    raw_dir: Path,
    refresh_raw: bool,
) -> dict[str, Any]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    cache_file = raw_dir / f"var_{var_id}_th_{th_id}.json"

    if cache_file.exists() and not refresh_raw:
        return json.loads(cache_file.read_text(encoding="utf-8"))

    url = BPS_DATA_URL.format(var_id=var_id, th_id=th_id, api_key=api_key)
    resp = request_with_retry(
        session,
        "GET",
        url,
        timeout=25,
        polite_delay=0.5,
        redact_token=api_key,
    )
    payload = resp.json()
    if payload.get("status") == "OK":
        cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def extract_bps_indicators(
    indicator_configs: list[dict[str, Any]],
    repo_root: Path,
    *,
    lookback_years: int = 10,
    refresh_raw: bool = False,
) -> list[dict[str, Any]]:
    """Extract historical time series from BPS WebAPI for all configured BPS indicators."""
    load_dotenv(repo_root / ".env")
    api_key = os.getenv("BPS_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("BPS_API_KEY missing in .env; cannot run BPS extractor.")

    bps_map_path = repo_root / "config" / "bps_indicators.json"
    if not bps_map_path.exists():
        raise FileNotFoundError(f"Missing BPS indicator mapping: {bps_map_path}")
    bps_mapping = json.loads(bps_map_path.read_text(encoding="utf-8"))["indicators"]

    raw_dir = repo_root / "data" / "raw" / "bps"
    session = build_browser_session({"Accept": "application/json"})
    memory_cache: dict[tuple[int, int], dict[str, Any]] = {}
    records: list[dict[str, Any]] = []

    for cfg in indicator_configs:
        code = cfg["indicator_code"]
        params = cfg["params"]
        bps_domain = params["bps_domain"]
        bps_key = params["bps_key"]
        var_id = int(params["var_id"])
        vervar_id = str(params["vervar_id"])
        turvar_id = str(params["turvar_id"])
        freq = cfg["frequency"]

        var_meta = bps_mapping.get(bps_domain, {}).get(bps_key)
        if not var_meta:
            logger.warning("BPS mapping missing for %s (%s.%s); skipping.", code, bps_domain, bps_key)
            continue

        th_codes = var_meta.get("th_codes", [])
        if not th_codes:
            continue

        max_year = max(int(t["year"]) for t in th_codes if str(t.get("year", "")).isdigit())
        min_year = max_year - max(1, lookback_years) + 1
        target_ths = [
            t for t in th_codes
            if str(t.get("year", "")).isdigit() and min_year <= int(t["year"]) <= max_year
        ]
        target_ths.sort(key=lambda t: int(t["year"]))

        ind_count = 0
        for th_entry in target_ths:
            th_id = int(th_entry["th_id"])
            year_str = str(th_entry["year"])
            cache_key = (var_id, th_id)

            try:
                if cache_key not in memory_cache:
                    memory_cache[cache_key] = _load_or_fetch_bps_year(
                        session, api_key, var_id, th_id, raw_dir, refresh_raw
                    )
                payload = memory_cache[cache_key]
            except Exception as exc:
                logger.warning("BPS fetch failed for %s var=%s th=%s: %s", code, var_id, th_id, exc)
                continue

            if payload.get("data-availability") != "available":
                continue

            datacontent = payload.get("datacontent") or {}
            turtahun_list = payload.get("turtahun") or []
            last_update_raw = payload.get("last_update")
            last_update_dt = None
            if isinstance(last_update_raw, str):
                # e.g. '2026-12-01 11:00:00'
                last_update_dt = parse_indonesian_date(last_update_raw.split(" ")[0])

            for tt in turtahun_list:
                tt_val = str(tt["val"])
                obs_period = _map_turtahun_to_period(year_str, str(tt["label"]), freq)
                if not obs_period:
                    continue

                dc_key = f"{vervar_id}{var_id}{turvar_id}{th_id}{tt_val}"
                if dc_key not in datacontent:
                    continue

                val = datacontent[dc_key]
                if val is None:
                    continue

                # BPS var_id=498 (Neraca Perdagangan) reported in Billion USD (Milyar US$)
                # during 2017-2020 despite 'Juta US$' metadata, switching to Million USD in 2021.
                if var_id == 498 and int(year_str) <= 2020:
                    val = round(float(val) * 1000.0, 2)

                end_dt = period_to_end_date(obs_period)
                # For historical years whose BPS table was re-saved later, use realistic lag
                # unless last_update falls within 60 days of period_end_date.
                rel_dt = None
                if last_update_dt and end_dt <= last_update_dt and (last_update_dt - end_dt).days <= 90:
                    rel_dt = last_update_dt

                records.append(
                    {
                        "indicator_code": code,
                        "observation_period": obs_period,
                        "period_end_date": end_dt,
                        "release_date": rel_dt,
                        "value": val,
                        "source_detail": f"BPS WebAPI var_id={var_id}",
                        "source_url": cfg["source_url"],
                        "api_endpoint": (
                            f"https://webapi.bps.go.id/v1/api/list/model/data/"
                            f"domain/0000/var/{var_id}/th/{th_id}/key/{{BPS_API_KEY}}"
                        ),
                    }
                )
                ind_count += 1

        logger.info("BPS %s (var_id=%s): extracted %d observations.", code, var_id, ind_count)

    return records
