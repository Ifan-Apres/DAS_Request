"""Lightweight Dual-Mode Analytics SDK for BSI Macroeconomic Datasets.

Enables Risk, Data Science, and BI teams to run Impala-style SQL queries and
zero-leakage Point-in-Time (As-Of) joins directly over local Parquet/CSV files
in `data/processed/` today—with seamless parity when migrated to Apache Impala
(`edl_external.macro_*`).
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path
from typing import Iterable

import pandas as pd

logger = logging.getLogger(__name__)

DEFAULT_DATA_DIR: Path = Path(__file__).resolve().parents[1] / "data" / "processed"

TABLE_FILES: dict[str, str] = {
    "macro_indicators_long": "macro_indicators_long.parquet",
    "macro_features_wide": "macro_features_wide.csv",
    "macro_features_asof_wide": "macro_features_asof_wide.csv",
    "macro_features_live_snapshot": "macro_features_live_snapshot.csv",
    "macro_feature_lineage": "macro_feature_lineage.csv",
}


def load_macro_table(
    table_name: str,
    data_dir: Path | str | None = None,
) -> pd.DataFrame:
    """Load one processed macroeconomic table by logical name (with or without `edl_external.`)."""
    clean_name = table_name.strip().lower().removeprefix("edl_external.")
    if clean_name not in TABLE_FILES:
        valid = ", ".join(sorted(TABLE_FILES.keys()))
        raise ValueError(f"Unknown macro table '{table_name}'. Valid tables: {valid}")

    base = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    file_path = base / TABLE_FILES[clean_name]
    if not file_path.exists():
        csv_fallback = file_path.with_suffix(".csv")
        if csv_fallback.exists():
            file_path = csv_fallback
        else:
            raise FileNotFoundError(f"Macro dataset not found: {file_path}")

    if file_path.suffix == ".parquet":
        return pd.read_parquet(file_path)
    return pd.read_csv(file_path)


def _normalize_impala_schema_prefix(sql: str) -> str:
    """Strip `edl_external.` prefix so Impala-dialect queries run cleanly in local SQL engines."""
    return re.sub(r"(?i)\bedl_external\.(macro_[a-z0-9_]+)\b", r"\1", sql)


def query_macro_sql(
    sql: str,
    data_dir: Path | str | None = None,
) -> pd.DataFrame:
    """Execute Impala-dialect SQL over local processed macro tables.

    Uses `duckdb` when installed, with automatic fallback to built-in `sqlite3`
    in-memory so analysts can run SQL immediately with zero server setup.

    Args:
        sql: SQL SELECT query referencing any of `macro_indicators_long`,
            `macro_features_wide`, `macro_features_asof_wide`,
            `macro_features_live_snapshot`, or `macro_feature_lineage`
            (with or without the `edl_external.` prefix).
        data_dir: Optional override path to `data/processed/`.

    Returns:
        Query result as a `pandas.DataFrame`.
    """
    normalized_sql = _normalize_impala_schema_prefix(sql)
    base = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR

    referenced = [
        tbl for tbl in TABLE_FILES if re.search(rf"(?i)\b{re.escape(tbl)}\b", normalized_sql)
    ]
    tables_to_load = referenced or list(TABLE_FILES.keys())

    try:
        import duckdb  # type: ignore[import-not-found]

        con = duckdb.connect(database=":memory:")
        try:
            for tbl in tables_to_load:
                df = load_macro_table(tbl, data_dir=base)
                con.register(tbl, df)
            return con.execute(normalized_sql).fetchdf()
        finally:
            con.close()
    except ImportError:
        logger.debug("duckdb not installed; using built-in sqlite3 in-memory engine.")

    con_sq = sqlite3.connect(":memory:")
    try:
        for tbl in tables_to_load:
            df = load_macro_table(tbl, data_dir=base).copy()
            for col in df.columns:
                if pd.api.types.is_datetime64_any_dtype(df[col]):
                    df[col] = df[col].dt.strftime("%Y-%m-%d %H:%M:%S")
                elif df[col].dtype == object:
                    df[col] = df[col].astype(str)
            df.to_sql(tbl, con_sq, index=False, if_exists="replace")
        return pd.read_sql_query(normalized_sql, con_sq)
    finally:
        con_sq.close()


def as_of_join_portfolio(
    df_portfolio: pd.DataFrame,
    date_col: str,
    features: Iterable[str] | None = None,
    data_dir: Path | str | None = None,
) -> pd.DataFrame:
    """Point-in-time join a credit portfolio DataFrame with `macro_features_asof_wide`.

    Maps `df_portfolio[date_col]` to `as_of_month` (`YYYY-MM`) and joins strictly
    against `macro_features_asof_wide` (where every macro value satisfies
    `release_date <= as_of_date`), preventing look-ahead bias during backtesting.

    Args:
        df_portfolio: Credit application, collection, or stress-testing portfolio table.
        date_col: Column name in `df_portfolio` containing dates (e.g. `application_date`,
            `snapshot_date`, or `YYYY-MM` strings).
        features: Optional list of macro feature columns to attach. If `None`, attaches
            all numeric macro columns (excluding `__source_url` / `__api_endpoint`).
        data_dir: Optional override path to `data/processed/`.

    Returns:
        A copy of `df_portfolio` enriched with point-in-time macroeconomic features.
    """
    if date_col not in df_portfolio.columns:
        raise ValueError(f"Column '{date_col}' not found in df_portfolio.")

    asof_df = load_macro_table("macro_features_asof_wide", data_dir=data_dir)
    meta_cols = {"as_of_month", "as_of_date"}

    if features is not None:
        feat_list = list(features)
        missing = [f for f in feat_list if f not in asof_df.columns]
        if missing:
            raise ValueError(f"Requested macro feature(s) not found: {missing}")
        selected_cols = ["as_of_month", "as_of_date"] + [f for f in feat_list if f not in meta_cols]
    else:
        numeric_cols = [
            c
            for c in asof_df.columns
            if c not in meta_cols
            and not c.endswith("__source_url")
            and not c.endswith("__api_endpoint")
        ]
        selected_cols = ["as_of_month", "as_of_date"] + numeric_cols

    out = df_portfolio.copy()
    parsed_dates = pd.to_datetime(out[date_col], errors="coerce")
    if parsed_dates.isna().any():
        bad_cnt = int(parsed_dates.isna().sum())
        raise ValueError(f"{bad_cnt} rows in '{date_col}' could not be parsed as valid dates.")

    out["_join_as_of_month"] = parsed_dates.dt.strftime("%Y-%m")
    merged = out.merge(
        asof_df[selected_cols],
        left_on="_join_as_of_month",
        right_on="as_of_month",
        how="left",
    ).drop(columns=["_join_as_of_month"])

    return merged
