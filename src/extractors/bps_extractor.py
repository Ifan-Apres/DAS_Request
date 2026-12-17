"""BPS WebAPI v1 historical macroeconomic extractor."""

from __future__ import annotations

import json
import logging
import math
import os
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
    try:
        resp = request_with_retry(
            session,
            "GET",
            url,
            timeout=25,
            polite_delay=0.5,
            redact_token=api_key,
        )
        payload = resp.json()
    except Exception as exc:
        if cache_file.exists():
            safe_err = str(exc).replace(api_key, "***")
            logger.warning(
                "BPS live fetch failed for var=%s th=%s (%s); falling back to cached file.",
                var_id,
                th_id,
                safe_err,
            )
            return json.loads(cache_file.read_text(encoding="utf-8"))
        raise

    if payload.get("status") == "OK":
        cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return payload

    if cache_file.exists():
        logger.warning(
            "BPS response status=%s for var=%s th=%s; falling back to cached file.",
            payload.get("status"),
            var_id,
            th_id,
        )
        return json.loads(cache_file.read_text(encoding="utf-8"))
    return payload


def _reconstruct_yoy_from_mtm(
    mtm_rows: list[dict[str, Any]],
    existing_yoy_periods: set[str],
    min_year: int,
    yoy_cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    """Reconstruct pre-2024 BPS_INFLATION_YOY via rolling 12-month compounding of MtM."""
    mtm_by_period: dict[str, dict[str, Any]] = {
        r["observation_period"]: r for r in mtm_rows
    }
    ordered_periods = sorted(mtm_by_period.keys())
    reconstructed: list[dict[str, Any]] = []

    for idx in range(11, len(ordered_periods)):
        period = ordered_periods[idx]
        yr = int(period[:4])
        if yr < min_year or period in existing_yoy_periods:
            continue

        window_periods = ordered_periods[idx - 11 : idx + 1]
        # Verify strict 12 consecutive calendar months
        first_y, first_m = map(int, window_periods[0].split("-"))
        last_y, last_m = map(int, window_periods[-1].split("-"))
        if (last_y * 12 + last_m) - (first_y * 12 + first_m) != 11:
            continue

        compound = 1.0
        for p in window_periods:
            compound *= 1.0 + (float(mtm_by_period[p]["value"]) / 100.0)
        yoy_val = round((compound - 1.0) * 100.0, 2)
        if not math.isfinite(yoy_val):
            continue

        src_row = mtm_by_period[period]
        reconstructed.append(
            {
                "indicator_code": "BPS_INFLATION_YOY",
                "observation_period": period,
                "period_end_date": src_row["period_end_date"],
                "release_date": src_row["release_date"],
                "value": yoy_val,
                "source_detail": "BPS WebAPI compounded 12M from var_id=1 (MtM)",
                "source_url": yoy_cfg["source_url"],
                "api_endpoint": src_row["api_endpoint"],
            }
        )

    return reconstructed


def extract_bps_indicators(
    indicator_configs: list[dict[str, Any]],
    repo_root: Path,
    *,
    lookback_years: int = 10,
    refresh_raw: bool = False,
    refresh_recent_years: int = 0,
) -> list[dict[str, Any]]:
    """Extract historical time series from BPS WebAPI for all configured BPS indicators."""
    load_dotenv(repo_root / ".env")
    api_key = os.getenv("BPS_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "BPS_API_KEY not found in environment variables (e.g., GitHub Secrets) or .env; cannot run BPS extractor."
        )

    bps_map_path = repo_root / "config" / "bps_indicators.json"
    if not bps_map_path.exists():
        raise FileNotFoundError(f"Missing BPS indicator mapping: {bps_map_path}")
    bps_mapping = json.loads(bps_map_path.read_text(encoding="utf-8"))["indicators"]

    raw_dir = repo_root / "data" / "raw" / "bps"
    session = build_browser_session({"Accept": "application/json"})
    memory_cache: dict[tuple[int, int], dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    mtm_extended_rows: list[dict[str, Any]] = []
    cfg_by_code = {c["indicator_code"]: c for c in indicator_configs}

    # Track reference min_year across BPS indicators (inclusive of lookback_years: e.g. 2016..2026)
    global_min_year: int | None = None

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
        min_year = max_year - max(1, lookback_years)
        recent_min_year = (
            max_year - max(1, refresh_recent_years) + 1
            if refresh_recent_years > 0
            else max_year + 1
        )
        if global_min_year is None or min_year < global_min_year:
            global_min_year = min_year

        # Pull 1 extra prior year for BPS_INFLATION_MTM to compound 12M YoY cleanly from min_year
        fetch_min_year = (min_year - 1) if code == "BPS_INFLATION_MTM" else min_year
        target_ths = [
            t
            for t in th_codes
            if str(t.get("year", "")).isdigit() and fetch_min_year <= int(t["year"]) <= max_year
        ]
        target_ths.sort(key=lambda t: int(t["year"]))

        ind_count = 0
        for th_entry in target_ths:
            th_id = int(th_entry["th_id"])
            year_str = str(th_entry["year"])
            yr_int = int(year_str)
            cache_key = (var_id, th_id)
            should_refresh = refresh_raw or (
                refresh_recent_years > 0 and yr_int >= recent_min_year
            )

            try:
                if cache_key not in memory_cache:
                    memory_cache[cache_key] = _load_or_fetch_bps_year(
                        session, api_key, var_id, th_id, raw_dir, should_refresh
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

                # Upstream BPS bug guard: in var_id=89 (2021), BPS swapped vervar 1 (Index)
                # and vervar 2 (Growth %). Auto-recover the Index when vervar 1 < 50 and vervar 2 >= 80.
                if var_id in (88, 89) and vervar_id == "1" and float(val) < 50.0:
                    alt_key = f"2{var_id}{turvar_id}{th_id}{tt_val}"
                    alt_val = datacontent.get(alt_key)
                    if alt_val is not None and float(alt_val) >= 80.0:
                        logger.warning(
                            "BPS var_id=%s %s had swapped vervar 1/2 (%s vs %s); auto-recovered Index.",
                            var_id,
                            obs_period,
                            val,
                            alt_val,
                        )
                        val = alt_val

                end_dt = period_to_end_date(obs_period)
                rel_dt = None
                if last_update_dt and end_dt <= last_update_dt and (last_update_dt - end_dt).days <= 90:
                    rel_dt = last_update_dt

                row_obj = {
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

                if code == "BPS_INFLATION_MTM":
                    mtm_extended_rows.append(row_obj)
                if yr_int >= min_year:
                    records.append(row_obj)
                    ind_count += 1

        logger.info("BPS %s (var_id=%s): extracted %d observations.", code, var_id, ind_count)

    # Exact Trade Balance fix for <= 2020: compute Export (var_id=196) - Import (var_id=497)
    # to eliminate BPS var_id=498 Billion-USD 1-decimal rounding artifacts (+/- 49.9M USD)
    # and backfill any missing <= 2020 periods (e.g. 2016) where Export & Import exist.
    exports_by_p = {r["observation_period"]: r for r in records if r["indicator_code"] == "BPS_EXPORT_TOTAL_USD"}
    imports_by_p = {r["observation_period"]: r for r in records if r["indicator_code"] == "BPS_IMPORT_TOTAL_USD"}
    tb_periods_seen: set[str] = set()
    exact_tb_fixed = 0
    for r in records:
        if r["indicator_code"] == "BPS_TRADE_BALANCE_USD":
            p = r["observation_period"]
            tb_periods_seen.add(p)
            yr_int = int(p[:4])
            if yr_int <= 2020 and p in exports_by_p and p in imports_by_p:
                th_id = yr_int - 1900
                r["value"] = round(float(exports_by_p[p]["value"]) - float(imports_by_p[p]["value"]), 2)
                r["source_detail"] = "BPS WebAPI derived (var_id=196 - var_id=497; exact Juta US$)"
                r["api_endpoint"] = (
                    f"https://webapi.bps.go.id/v1/api/list/model/data/"
                    f"domain/0000/var/196/th/{th_id}/key/{{BPS_API_KEY}}"
                )
                exact_tb_fixed += 1
            elif yr_int <= 2020:
                r["value"] = round(float(r["value"]) * 1000.0, 2)

    if "BPS_TRADE_BALANCE_USD" in cfg_by_code:
        tb_cfg = cfg_by_code["BPS_TRADE_BALANCE_USD"]
        for p in sorted(exports_by_p.keys()):
            yr_int = int(p[:4])
            if yr_int <= 2020 and p in imports_by_p and p not in tb_periods_seen:
                th_id = yr_int - 1900
                exp_row = exports_by_p[p]
                records.append(
                    {
                        "indicator_code": "BPS_TRADE_BALANCE_USD",
                        "observation_period": p,
                        "period_end_date": exp_row["period_end_date"],
                        "release_date": exp_row["release_date"],
                        "value": round(float(exp_row["value"]) - float(imports_by_p[p]["value"]), 2),
                        "source_detail": "BPS WebAPI derived (var_id=196 - var_id=497; exact Juta US$)",
                        "source_url": tb_cfg["source_url"],
                        "api_endpoint": (
                            f"https://webapi.bps.go.id/v1/api/list/model/data/"
                            f"domain/0000/var/196/th/{th_id}/key/{{BPS_API_KEY}}"
                        ),
                    }
                )
                exact_tb_fixed += 1

    if exact_tb_fixed:
        logger.info(
            "BPS BPS_TRADE_BALANCE_USD: computed %d exact (Export - Import) pre-2021 observations.",
            exact_tb_fixed,
        )

    # Reconstruct pre-2024 BPS_INFLATION_YOY via rolling 12M compounding of BPS_INFLATION_MTM
    if "BPS_INFLATION_YOY" in cfg_by_code and mtm_extended_rows and global_min_year is not None:
        existing_yoy = {r["observation_period"] for r in records if r["indicator_code"] == "BPS_INFLATION_YOY"}
        reconstructed_yoy = _reconstruct_yoy_from_mtm(
            mtm_extended_rows, existing_yoy, global_min_year, cfg_by_code["BPS_INFLATION_YOY"]
        )
        records.extend(reconstructed_yoy)
        logger.info(
            "BPS BPS_INFLATION_YOY: reconstructed %d pre-2024 observations via 12M MtM compounding.",
            len(reconstructed_yoy),
        )

    return records
