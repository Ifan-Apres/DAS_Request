"""Freshness and silent-drop regression monitor for scheduled ETL runs."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from src.transformers.feature_builder import MAX_STALENESS_DAYS_BY_FREQ

logger = logging.getLogger(__name__)


def write_freshness_report(
    long_df: pd.DataFrame,
    indicator_configs: dict[str, dict[str, Any]],
    output_dir: Path,
) -> Path:
    """Compare current run stats against previous report and flag silent drops or stale series."""
    report_path = output_dir / "etl_freshness_report.json"
    prev_stats: dict[str, dict[str, Any]] = {}
    if report_path.exists():
        try:
            prev_payload = json.loads(report_path.read_text(encoding="utf-8"))
            prev_stats = prev_payload.get("indicators", {})
        except Exception:
            prev_stats = {}

    today = date.today()
    alerts: list[dict[str, Any]] = []
    current_stats: dict[str, dict[str, Any]] = {}

    grouped = {code: grp for code, grp in long_df.groupby("indicator_code")}
    for code, cfg in sorted(indicator_configs.items()):
        freq = str(cfg.get("frequency", "monthly"))
        max_stale_days = MAX_STALENESS_DAYS_BY_FREQ.get(freq, 95)

        if code not in grouped or grouped[code].empty:
            alerts.append(
                {
                    "type": "MISSING_INDICATOR",
                    "indicator_code": code,
                    "message": f"{code} returned 0 observations (possible scraper/API breakage).",
                }
            )
            current_stats[code] = {
                "count": 0,
                "min_period": None,
                "max_period": None,
                "latest_release_date": None,
                "age_days": None,
                "status": "MISSING",
            }
            continue

        grp = grouped[code].sort_values("period_end_date")
        count = int(len(grp))
        min_period = str(grp["observation_period"].iloc[0])
        max_period = str(grp["observation_period"].iloc[-1])
        latest_end = pd.to_datetime(grp["period_end_date"].iloc[-1]).date()
        latest_rel = str(grp["release_date"].iloc[-1])
        age_days = int((today - latest_end).days)
        status = "OK"

        prev_cnt = int(prev_stats.get(code, {}).get("count", 0))
        if prev_cnt > 0 and count < prev_cnt:
            status = "WARN"
            alerts.append(
                {
                    "type": "ROW_COUNT_DROP",
                    "indicator_code": code,
                    "prev_count": prev_cnt,
                    "current_count": count,
                    "message": (
                        f"Silent-drop warning for {code}: observation count fell from "
                        f"{prev_cnt} to {count}."
                    ),
                }
            )

        if age_days > max_stale_days:
            status = "STALE"
            alerts.append(
                {
                    "type": "STALE_INDICATOR",
                    "indicator_code": code,
                    "max_period": max_period,
                    "age_days": age_days,
                    "threshold_days": max_stale_days,
                    "message": (
                        f"Stale warning for {code}: latest period {max_period} is "
                        f"{age_days}d old (> {max_stale_days}d threshold)."
                    ),
                }
            )

        current_stats[code] = {
            "count": count,
            "min_period": min_period,
            "max_period": max_period,
            "latest_release_date": latest_rel,
            "age_days": age_days,
            "source_agency": str(cfg.get("source_agency", "")),
            "status": status,
        }

    for alert in alerts:
        logger.warning("[ETL-MONITOR][%s] %s", alert["type"], alert["message"])

    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "as_of_date": today.isoformat(),
        "overall_status": "WARN" if alerts else "OK",
        "total_configured_indicators": len(indicator_configs),
        "total_long_rows": int(len(long_df)),
        "alert_count": len(alerts),
        "alerts": alerts,
        "indicators": current_stats,
    }
    tmp = report_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(report_path)
    logger.info(
        "Freshness monitor -> %s (status=%s, alerts=%d)",
        report_path.name,
        payload["overall_status"],
        len(alerts),
    )
    return report_path
