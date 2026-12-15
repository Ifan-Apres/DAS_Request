"""Wide Time-Series, Point-in-Time As-Of Wide, and Feature Lineage builders."""

from __future__ import annotations

import calendar
import logging
import re
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

QUARTER_TO_MONTH: dict[str, str] = {"1": "03", "2": "06", "3": "09", "4": "12"}

# Positive stock/flow indicators where YoY change is expressed as % growth (__yoy_pct);
# rates, indices, growth rates, and signed balances use 12-month point difference (__yoy_diff).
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

MAX_STALENESS_DAYS_BY_FREQ: dict[str, int] = {
    "monthly": 95,
    "quarterly": 185,
    "semiannual": 275,
}


def _to_monthly_period(observation_period: str) -> str:
    m_q = re.match(r"^(\d{4})-Q([1-4])$", observation_period)
    if m_q:
        return f"{m_q.group(1)}-{QUARTER_TO_MONTH[m_q.group(2)]}"
    return observation_period


def _month_end_date(month_str: str) -> date:
    year_s, month_s = month_str.split("-")
    year, month = int(year_s), int(month_s)
    return date(year, month, calendar.monthrange(year, month)[1])


def _compute_derived_block(base_df: pd.DataFrame) -> pd.DataFrame:
    """Compute __delta_3m, __delta_6m, and explicitly named __yoy_pct or __yoy_diff."""
    derived: dict[str, pd.Series] = {}
    for col in base_df.columns:
        series = base_df[col].astype(float)
        derived[f"{col}__delta_3m"] = series.diff(3)
        derived[f"{col}__delta_6m"] = series.diff(6)
        if col in PCT_CHANGE_YOY_CODES:
            yoy = series.pct_change(12, fill_method=None) * 100.0
            derived[f"{col}__yoy_pct"] = yoy.replace([np.inf, -np.inf], np.nan)
        else:
            derived[f"{col}__yoy_diff"] = series.diff(12)
    return pd.DataFrame(derived, index=base_df.index).round(6)


def build_wide_features(
    long_df: pd.DataFrame,
    indicator_configs: dict[str, dict[str, Any]] | None = None,
    *,
    cutoff_month: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Pivot Long records to monthly Wide matrices, separating closed months from live snapshot.

    Returns:
        Tuple of ``(wide_closed_df, wide_live_df)`` where ``wide_closed_df`` strictly
        excludes the current unfinished calendar month (``observation_period < cutoff_month``)
        and ``wide_live_df`` holds the in-progress nowcast/live month(s).
    """
    if long_df.empty:
        return pd.DataFrame(), pd.DataFrame()

    current_month = cutoff_month or date.today().strftime("%Y-%m")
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

    # Forward-fill quarterly (limit=3) and semiannual (limit=6) series cleanly; never backfill!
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
    derived_df = _compute_derived_block(pivoted)

    # Populate provenance URLs ONLY on rows where the indicator value is actually present
    provenance_blocks: dict[str, pd.Series] = {}
    for col in indicator_cols:
        mask = pivoted[col].notna()
        provenance_blocks[f"{col}__source_url"] = url_piv[col].where(mask, "")
        provenance_blocks[f"{col}__api_endpoint"] = api_piv[col].where(mask, "")
    provenance_df = pd.DataFrame(provenance_blocks, index=pivoted.index)

    wide = pd.concat([pivoted.round(6), derived_df, provenance_df], axis=1)
    wide = wide.replace([np.inf, -np.inf], np.nan)

    wide.insert(0, "as_of_max_release_date", max_rel_by_month.dt.strftime("%Y-%m-%d").values)
    wide.insert(0, "period_end_date", [_month_end_date(m).isoformat() for m in wide.index])
    wide.insert(0, "observation_period", wide.index)
    wide = wide.reset_index(drop=True)

    closed_df = wide[wide["observation_period"] < current_month].reset_index(drop=True)
    live_df = wide[wide["observation_period"] >= current_month].reset_index(drop=True)

    logger.info(
        "Built wide matrices: closed=%d months (< %s), live_snapshot=%d months (>= %s), %d cols.",
        len(closed_df),
        current_month,
        len(live_df),
        current_month,
        len(wide.columns),
    )
    return closed_df, live_df


def build_asof_wide_features(
    long_df: pd.DataFrame,
    *,
    cutoff_month: str | None = None,
) -> pd.DataFrame:
    """Build a strict Point-in-Time (As-Of) monthly Wide table for zero-leakage credit scoring.

    For each closed scoring month ``as_of_month`` (``as_of_date = month_end``), every
    indicator column contains ONLY the latest observation whose ``release_date <= as_of_date``
    (and within frequency-appropriate staleness bounds). Joining credit applications or
    collection snapshots by ``as_of_month`` guarantees zero look-ahead bias.
    """
    if long_df.empty:
        return pd.DataFrame()

    current_month = cutoff_month or date.today().strftime("%Y-%m")
    work = long_df.copy()
    work["period_end_dt"] = pd.to_datetime(work["period_end_date"]).dt.date
    work["release_dt"] = pd.to_datetime(work["release_date"]).dt.date
    work["monthly_period"] = work["observation_period"].astype(str).map(_to_monthly_period)

    closed_months_src = work.loc[work["monthly_period"] < current_month, "monthly_period"]
    if closed_months_src.empty:
        return pd.DataFrame()

    min_p = pd.Period(closed_months_src.min(), freq="M")
    max_p = pd.Period(closed_months_src.max(), freq="M")
    asof_months = [str(p) for p in pd.period_range(min_p, max_p, freq="M")]
    asof_dates = [_month_end_date(m) for m in asof_months]

    indicator_cols = sorted(work["indicator_code"].unique().tolist())
    freq_by_code = work.groupby("indicator_code")["frequency"].first().to_dict()

    val_data: dict[str, list[float]] = {c: [] for c in indicator_cols}
    url_data: dict[str, list[str]] = {c: [] for c in indicator_cols}
    api_data: dict[str, list[str]] = {c: [] for c in indicator_cols}

    grouped = {
        code: grp.sort_values(["period_end_dt", "release_dt"])
        for code, grp in work.groupby("indicator_code")
    }

    for asof_dt in asof_dates:
        for code in indicator_cols:
            grp = grouped[code]
            available = grp[grp["release_dt"] <= asof_dt]
            if available.empty:
                val_data[code].append(np.nan)
                url_data[code].append("")
                api_data[code].append("")
                continue

            latest = available.iloc[-1]
            max_stale = MAX_STALENESS_DAYS_BY_FREQ.get(freq_by_code.get(code, "monthly"), 95)
            age_days = (asof_dt - latest["period_end_dt"]).days
            if age_days > max_stale:
                val_data[code].append(np.nan)
                url_data[code].append("")
                api_data[code].append("")
                continue

            val_data[code].append(float(latest["value"]))
            url_data[code].append(str(latest["source_url"]))
            api_data[code].append(str(latest["api_endpoint"]))

    base_df = pd.DataFrame(val_data, index=asof_months)
    derived_df = _compute_derived_block(base_df)
    provenance_blocks: dict[str, list[str]] = {}
    for code in indicator_cols:
        provenance_blocks[f"{code}__source_url"] = url_data[code]
        provenance_blocks[f"{code}__api_endpoint"] = api_data[code]
    provenance_df = pd.DataFrame(provenance_blocks, index=asof_months)

    asof_wide = pd.concat([base_df.round(6), derived_df, provenance_df], axis=1)
    asof_wide = asof_wide.replace([np.inf, -np.inf], np.nan)
    asof_wide.insert(0, "as_of_date", [d.isoformat() for d in asof_dates])
    asof_wide.insert(0, "as_of_month", asof_months)
    asof_wide = asof_wide.reset_index(drop=True)

    logger.info(
        "Built Point-in-Time As-Of Wide matrix: %d closed months x %d columns.",
        len(asof_wide),
        len(asof_wide.columns),
    )
    return asof_wide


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

        unit_label = str(cfg.get("unit", ""))
        if feat_type == "yoy_pct":
            unit_label = "% (YoY)"
        elif feat_type == "yoy_diff":
            unit_label = f"diff 12m ({unit_label})"
        elif feat_type == "delta_3m":
            unit_label = f"diff 3m ({unit_label})"
        elif feat_type == "delta_6m":
            unit_label = f"diff 6m ({unit_label})"

        rows.append(
            {
                "feature_name": feat,
                "base_indicator_code": base_code,
                "indicator_name": cfg.get("indicator_name", base_code),
                "feature_type": feat_type,
                "category": cfg.get("category", ""),
                "unit": unit_label,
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
