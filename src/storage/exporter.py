"""Idempotent atomic exporter for processed Long and Wide macroeconomic datasets."""

from __future__ import annotations

import logging
import re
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
    tmp.replace(target)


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
    wide_df: pd.DataFrame,
    output_dir: Path,
) -> dict[str, Path]:
    """Validate and atomically write Long (CSV + Parquet) and Wide (CSV) datasets."""
    _validate_long_df(long_df)
    if wide_df.empty:
        raise ValueError("Cannot export empty wide_df.")

    output_dir.mkdir(parents=True, exist_ok=True)
    long_csv = output_dir / "macro_indicators_long.csv"
    long_parquet = output_dir / "macro_indicators_long.parquet"
    wide_csv = output_dir / "macro_features_wide.csv"

    _atomic_write_csv(long_df, long_csv)
    _atomic_write_parquet(long_df, long_parquet)
    _atomic_write_csv(wide_df, wide_csv)

    logger.info(
        "Exported datasets -> %s (%d rows), %s, %s (%d rows x %d cols)",
        long_csv.name,
        len(long_df),
        long_parquet.name,
        wide_csv.name,
        len(wide_df),
        len(wide_df.columns),
    )
    return {
        "long_csv": long_csv,
        "long_parquet": long_parquet,
        "wide_csv": wide_csv,
    }
