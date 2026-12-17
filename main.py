"""CLI orchestrator for Indonesian Macroeconomic ETL Pipeline (BPS, BI, Kemenkeu)."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from src.extractors.bi_extractor import extract_bi_indicators
from src.extractors.bps_extractor import extract_bps_indicators
from src.extractors.kemenkeu_extractor import extract_kemenkeu_indicators
from src.storage.exporter import export_datasets
from src.storage.monitor import write_freshness_report
from src.transformers.feature_builder import (
    build_asof_wide_features,
    build_feature_lineage,
    build_wide_features,
)
from src.transformers.normalizer import normalize_records

SOURCE_AGENCY_MAP: dict[str, str] = {
    "bps": "BPS",
    "bi": "Bank Indonesia",
    "kemenkeu": "Kemenkeu",
}


def setup_logging(level: str) -> None:
    """Configure structured logging to stdout."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )


def load_indicator_configs(config_path: Path) -> list[dict[str, Any]]:
    """Load indicator definitions from centralized YAML configuration."""
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    indicators = payload.get("indicators", [])
    if not isinstance(indicators, list) or not indicators:
        raise ValueError(f"No indicators configured in {config_path}")
    return indicators


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Modular Indonesian Macroeconomic ETL Pipeline (BPS, BI, Kemenkeu)."
    )
    parser.add_argument(
        "--source",
        choices=("all", "bps", "bi", "kemenkeu"),
        default="all",
        help="Target agency source to extract (default: all).",
    )
    parser.add_argument(
        "--lookback-years",
        type=int,
        default=10,
        help="Historical lookback window in years (default: 10).",
    )
    parser.add_argument(
        "--refresh-raw",
        action="store_true",
        help="Bypass all cached files in data/raw/ and re-fetch all historical periods from remote sources.",
    )
    parser.add_argument(
        "--refresh-recent",
        action="store_true",
        help=(
            "Refresh only recent BPS years (latest 2 years) plus BI/Kemenkeu live endpoints "
            "with cache-safe fallback; preserves historical BPS cache."
        ),
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="Logging verbosity level (default: INFO).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(args.log_level)
    logger = logging.getLogger("main")

    repo_root = Path(__file__).resolve().parent
    config_path = repo_root / "config" / "indicators.yaml"
    processed_dir = repo_root / "data" / "processed"

    all_configs = load_indicator_configs(config_path)
    cfg_by_code = {c["indicator_code"]: c for c in all_configs}

    selected_sources = (
        ["bps", "bi", "kemenkeu"] if args.source == "all" else [args.source]
    )

    bps_recent_years = 2 if (args.refresh_recent and not args.refresh_raw) else 0
    non_bps_refresh = bool(args.refresh_raw or args.refresh_recent)

    raw_rows: list[dict[str, Any]] = []
    for src in selected_sources:
        agency_name = SOURCE_AGENCY_MAP[src]
        src_configs = [c for c in all_configs if c["source_agency"] == agency_name]
        logger.info(
            "Running extractor for source=%s (%d configured indicators, lookback=%dy)...",
            agency_name,
            len(src_configs),
            args.lookback_years,
        )
        if src == "bps":
            raw_rows.extend(
                extract_bps_indicators(
                    src_configs,
                    repo_root,
                    lookback_years=args.lookback_years,
                    refresh_raw=args.refresh_raw,
                    refresh_recent_years=bps_recent_years,
                )
            )
        elif src == "bi":
            raw_rows.extend(
                extract_bi_indicators(
                    src_configs,
                    repo_root,
                    lookback_years=args.lookback_years,
                    refresh_raw=non_bps_refresh,
                )
            )
        elif src == "kemenkeu":
            raw_rows.extend(
                extract_kemenkeu_indicators(
                    src_configs,
                    repo_root,
                    lookback_years=args.lookback_years,
                    refresh_raw=non_bps_refresh,
                )
            )

    long_df = normalize_records(raw_rows, cfg_by_code)
    if long_df.empty:
        logger.error("No valid macroeconomic observations were normalized; aborting export.")
        return 1

    # When running a single source and an existing combined file exists, merge cleanly
    long_csv_path = processed_dir / "macro_indicators_long.csv"
    if args.source != "all" and long_csv_path.exists():
        existing = pd.read_csv(long_csv_path)
        target_agency = SOURCE_AGENCY_MAP[args.source]
        kept_existing = existing[existing["source_agency"] != target_agency]
        if not kept_existing.empty:
            long_df = (
                pd.concat([kept_existing, long_df], ignore_index=True)
                .drop_duplicates(subset=["indicator_code", "observation_period"], keep="last")
                .sort_values(["indicator_code", "period_end_date", "observation_period"])
                .reset_index(drop=True)
            )
            logger.info(
                "Merged updated source=%s with existing processed records (%d total rows).",
                target_agency,
                len(long_df),
            )

    wide_closed_df, wide_live_df = build_wide_features(long_df, cfg_by_code)
    asof_wide_df = build_asof_wide_features(long_df)
    lineage_df = build_feature_lineage(long_df, wide_closed_df, cfg_by_code)
    paths = export_datasets(
        long_df,
        wide_closed_df,
        asof_wide_df,
        wide_live_df,
        lineage_df,
        processed_dir,
    )
    paths["freshness_report_json"] = write_freshness_report(long_df, cfg_by_code, processed_dir)

    logger.info("Pipeline completed successfully.")
    for label, path in paths.items():
        logger.info("  - %s: %s", label, path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
