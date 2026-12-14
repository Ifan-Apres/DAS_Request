"""Wide Time-Series feature builder and feature-level provenance lineage generator."""

from __future__ import annotations

import calendar
import logging
import re
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

QUARTER_TO_MONTH: dict[str, str] = {"1": "03", "2": "06", "3": "09", "4": "12"}

# Positive stock/flow indicators where YoY change is best expressed as % growth;
# signed balances (trade balance, APBN balance) and rates/indices use point difference.
PCT_CHANGE_YOY_CODES: frozenset[str] = frozenset(
    {
        "BI_JISDOR_USD_IDR",
        "BI_FX_RESERVES_USD",
        "BPS_GDP_CONSTANT_IDR",
        "BPS_EXPORT_TOTAL_USD",
        "BPS_IMPORT_TOTAL_USD",
        "KEMENKEU_APBN_REVENUE_IDR",
        "KEMENKEU_APBN_EXPENDITURE_IDR",
    }
)


def _to_monthly_period(observation_period: str) -> str:
    m_q = re.match(r"^(\d{4})-Q([1-4])$", observation_period)
    if m_q:
        return f"{m_q.group(1)}-{QUARTER_TO_MONTH[m_q.group(2)]}"
    return observation_period


def _month_end_date(month_str: str) -> date:
    year_s, month_s = month_str.split("-")
    year, month = int(year_s), int(month_s)
    return date(year, month, calendar.monthrange(year, month)[1])


def build_wide_features(
    long_df: pd.DataFrame,
    indicator_configs: dict[str, dict[str, Any]] | None = None,
) -> pd.DataFrame:
    """Pivot canonical Long records to a monthly Wide matrix with lag-aware ffill, deltas, and provenance.

    Rules:
    - Quarterly indicators are forward-filled up to 3 months (`limit=3`).
    - Semiannual indicators (e.g. TPT) are forward-filled up to 6 months (`limit=6`).
    - Monthly indicators are kept on their observed monthly timestamps (no look-ahead).
    - Derived features computed per indicator: `__delta_3m`, `__delta_6m`, `__yoy_chg`.
    - Provenance columns `<CODE>__source_url` and `<CODE>__api_endpoint` are appended per indicator.
    """
    if long_df.empty:
        return pd.DataFrame()

    work = long_df.copy()
    work["monthly_period"] = work["observation_period"].astype(str).map(_to_monthly_period)
    work["release_date_dt"] = pd.to_datetime(work["release_date"])

    freq_by_code = work.groupby("indicator_code")["frequency"].first().to_dict()

    min_p = pd.Period(work["monthly_period"].min(), freq="M")
    max_p = pd.Period(work["monthly_period"].max(), freq="M")
    full_months = [str(p) for p in pd.period_range(min_p, max_p, freq="M")]

    pivoted = (
        work.pivot_table(
            index="monthly_period",
            columns="indicator_code",
            values="value",
            aggfunc="last",
        )
        .reindex(full_months)
    )

    url_piv = (
        work.pivot_table(
            index="monthly_period",
            columns="indicator_code",
            values="source_url",
            aggfunc="last",
        )
        .reindex(full_months)
    )
    api_piv = (
        work.pivot_table(
            index="monthly_period",
            columns="indicator_code",
            values="api_endpoint",
            aggfunc="last",
        )
        .reindex(full_months)
    )

    max_rel_by_month = (
        work.groupby("monthly_period")["release_date_dt"]
        .max()
        .reindex(full_months)
        .ffill()
    )

    # Apply frequency-appropriate forward-fill (never backfill!)
    for col in pivoted.columns:
        freq = freq_by_code.get(col, "monthly")
        if freq == "quarterly":
            pivoted[col] = pivoted[col].ffill(limit=3)
            url_piv[col] = url_piv[col].ffill(limit=3)
            api_piv[col] = api_piv[col].ffill(limit=3)
        elif freq == "semiannual":
            pivoted[col] = pivoted[col].ffill(limit=6)
            url_piv[col] = url_piv[col].ffill(limit=6)
            api_piv[col] = api_piv[col].ffill(limit=6)

    indicator_cols = sorted(pivoted.columns.tolist())
    pivoted = pivoted[indicator_cols]

    derived_blocks: dict[str, pd.Series] = {}
    provenance_blocks: dict[str, pd.Series] = {}
    for col in indicator_cols:
        series = pivoted[col].astype(float)
        derived_blocks[f"{col}__delta_3m"] = series.diff(3)
        derived_blocks[f"{col}__delta_6m"] = series.diff(6)
        if col in PCT_CHANGE_YOY_CODES:
            yoy = series.pct_change(12, fill_method=None) * 100.0
            derived_blocks[f"{col}__yoy_chg"] = yoy.replace([np.inf, -np.inf], np.nan)
        else:
            derived_blocks[f"{col}__yoy_chg"] = series.diff(12)

        cfg = (indicator_configs or {}).get(col, {})
        default_url = str(
            cfg.get("source_url")
            or work.loc[work["indicator_code"] == col, "source_url"].iloc[0]
        )
        default_api = str(
            cfg.get("api_endpoint")
            or work.loc[work["indicator_code"] == col, "api_endpoint"].iloc[0]
        )
        provenance_blocks[f"{col}__source_url"] = url_piv[col].fillna(default_url)
        provenance_blocks[f"{col}__api_endpoint"] = api_piv[col].fillna(default_api)

    derived_df = pd.DataFrame(derived_blocks, index=pivoted.index).round(6)
    provenance_df = pd.DataFrame(provenance_blocks, index=pivoted.index)
    wide = pd.concat([pivoted.round(6), derived_df, provenance_df], axis=1)
    wide = wide.replace([np.inf, -np.inf], np.nan)

    wide.insert(0, "as_of_max_release_date", max_rel_by_month.dt.strftime("%Y-%m-%d").values)
    wide.insert(0, "period_end_date", [_month_end_date(m).isoformat() for m in wide.index])
    wide.insert(0, "observation_period", wide.index)
    wide = wide.reset_index(drop=True)

    logger.info(
        "Built wide feature matrix: %d monthly periods x %d columns (%d base indicators + provenance).",
        len(wide),
        len(wide.columns),
        len(indicator_cols),
    )
    return wide


def build_feature_lineage(
    long_df: pd.DataFrame,
    wide_df: pd.DataFrame,
    indicator_configs: dict[str, dict[str, Any]],
) -> pd.DataFrame:
    """Build a feature-level lineage CSV mapping every numeric feature to its source URL & API."""
    if long_df.empty or wide_df.empty:
        return pd.DataFrame()

    meta_cols = {"observation_period", "period_end_date", "as_of_max_release_date"}
    numeric_features = [
        col
        for col in wide_df.columns
        if col not in meta_cols
        and not col.endswith("__source_url")
        and not col.endswith("__api_endpoint")
    ]

    rows: list[dict[str, Any]] = []
    for feat in numeric_features:
        if "__" in feat:
            base_code, feat_type = feat.split("__", 1)
        else:
            base_code, feat_type = feat, "base"

        cfg = indicator_configs.get(base_code, {})
        sub = long_df[long_df["indicator_code"] == base_code]
        observed_urls = " | ".join(dict.fromkeys(sub["source_url"].astype(str).tolist()))
        observed_apis = " | ".join(dict.fromkeys(sub["api_endpoint"].astype(str).tolist()))
        valid_mask = wide_df[feat].notna()
        valid_periods = wide_df.loc[valid_mask, "observation_period"]

        rows.append(
            {
                "feature_name": feat,
                "base_indicator_code": base_code,
                "indicator_name": cfg.get("indicator_name", base_code),
                "feature_type": feat_type,
                "category": cfg.get("category", ""),
                "unit": cfg.get("unit", ""),
                "frequency": cfg.get("frequency", ""),
                "release_lag_days": cfg.get("release_lag_days", 0),
                "source_agency": cfg.get("source_agency", ""),
                "source_url": cfg.get("source_url") or observed_urls.split(" | ")[0],
                "api_endpoint": cfg.get("api_endpoint") or observed_apis.split(" | ")[0],
                "observed_source_urls": observed_urls,
                "observed_api_endpoints": observed_apis,
                "min_period": str(valid_periods.min()) if not valid_periods.empty else "",
                "max_period": str(valid_periods.max()) if not valid_periods.empty else "",
                "non_null_obs": int(valid_mask.sum()),
            }
        )

    lineage_df = pd.DataFrame(rows)
    logger.info("Built feature lineage catalog: %d numeric features documented.", len(lineage_df))
    return lineage_df
