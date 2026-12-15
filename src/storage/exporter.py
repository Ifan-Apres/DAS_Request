"""Idempotent atomic exporter for Long, Closed Wide, As-Of Wide, Live Snapshot, and Lineage datasets."""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def _validate_long_df(long_df: pd.DataFrame) -> None:
    if long_df.empty:
        raise ValueError("Cannot export empty long_df.")
    if long_df["value"].isna().any():
        raise ValueError("long_df contains NaN in 'value' column.")
    vals = long_df["value"].to_numpy(dtype=float)
    if not np.isfinite(vals).all():
        raise ValueError("long_df contains non-finite (+/-inf) values.")
    if long_df.duplicated(subset=["indicator_code", "observation_period"]).any():
        raise ValueError("long_df contains duplicate (indicator_code, observation_period) rows.")

    for url_col in ("source_url", "api_endpoint"):
        if url_col not in long_df.columns or long_df[url_col].isna().any():
            raise ValueError(f"long_df contains missing values in '{url_col}'.")
        bad_urls = long_df[~long_df[url_col].astype(str).str.startswith(("http://", "https://"))]
        if not bad_urls.empty:
            raise ValueError(f"Invalid URL(s) in '{url_col}': {bad_urls[url_col].head(3).tolist()}")

    periods = long_df["observation_period"].astype(str)
    bad_periods = periods[~periods.str.match(r"^\d{4}-(0[1-9]|1[0-2]|Q[1-4])$")]
    if not bad_periods.empty:
        raise ValueError(f"Invalid observation_period values found: {bad_periods.head(3).tolist()}")

    p_end = pd.to_datetime(long_df["period_end_date"])
    r_date = pd.to_datetime(long_df["release_date"])
    if (r_date < p_end).any():
        raise ValueError("Anti-leakage check failed: release_date < period_end_date.")


def _atomic_write_csv(df: pd.DataFrame, target: Path) -> None:
    tmp = target.with_suffix(target.suffix + ".tmp")
    df.to_csv(tmp, index=False, encoding="utf-8")
    try:
        tmp.replace(target)
    except PermissionError as exc:
        tmp.unlink(missing_ok=True)
        raise PermissionError(
            f"Cannot overwrite '{target}' because it is locked by another program "
            f"(e.g., Microsoft Excel). Close the file and re-run."
        ) from exc


def _atomic_write_parquet(df: pd.DataFrame, target: Path) -> None:
    tmp = target.with_suffix(target.suffix + ".tmp")
    out = df.copy()
    out["period_end_date"] = pd.to_datetime(out["period_end_date"]).dt.date
    out["release_date"] = pd.to_datetime(out["release_date"]).dt.date
    out["ingested_at_utc"] = pd.to_datetime(out["ingested_at_utc"], utc=True)
    out.to_parquet(tmp, index=False, engine="pyarrow")
    tmp.replace(target)


def export_datasets(
    long_df: pd.DataFrame,
    wide_closed_df: pd.DataFrame,
    asof_wide_df: pd.DataFrame,
    wide_live_df: pd.DataFrame,
    lineage_df: pd.DataFrame,
    output_dir: Path,
) -> dict[str, Path]:
    """Validate and atomically write all processed macroeconomic datasets."""
    _validate_long_df(long_df)
    if wide_closed_df.empty:
        raise ValueError("Cannot export empty wide_closed_df.")
    if asof_wide_df.empty:
        raise ValueError("Cannot export empty asof_wide_df.")
    if lineage_df.empty:
        raise ValueError("Cannot export empty lineage_df.")

    output_dir.mkdir(parents=True, exist_ok=True)
    long_csv = output_dir / "macro_indicators_long.csv"
    long_parquet = output_dir / "macro_indicators_long.parquet"
    wide_csv = output_dir / "macro_features_wide.csv"
    asof_csv = output_dir / "macro_features_asof_wide.csv"
    live_csv = output_dir / "macro_features_live_snapshot.csv"
    lineage_csv = output_dir / "macro_feature_lineage.csv"

    _atomic_write_csv(long_df, long_csv)
    _atomic_write_parquet(long_df, long_parquet)
    _atomic_write_csv(wide_closed_df, wide_csv)
    _atomic_write_csv(asof_wide_df, asof_csv)
    _atomic_write_csv(lineage_df, lineage_csv)

    exported: dict[str, Path] = {
        "long_csv": long_csv,
        "long_parquet": long_parquet,
        "wide_csv": wide_csv,
        "asof_wide_csv": asof_csv,
        "lineage_csv": lineage_csv,
    }
    if not wide_live_df.empty:
        _atomic_write_csv(wide_live_df, live_csv)
        exported["live_snapshot_csv"] = live_csv

    logger.info(
        "Exported datasets -> long=%d rows, wide_closed=%dx%d, asof_wide=%dx%d, live=%d rows, lineage=%d features",
        len(long_df),
        len(wide_closed_df),
        len(wide_closed_df.columns),
        len(asof_wide_df),
        len(asof_wide_df.columns),
        len(wide_live_df),
        len(lineage_df),
    )
    return exported
