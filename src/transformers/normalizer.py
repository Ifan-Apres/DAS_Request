"""Schema normalization, Indonesian formatting parser, and Pydantic validation.

Produces the canonical Long Time-Series table `fact_macro_economic_indicators`
with anti-leakage `release_date` enforcement (`release_date >= period_end_date`).
"""

from __future__ import annotations

import calendar
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Literal

import pandas as pd
from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

MONTH_NAME_MAP: dict[str, int] = {
    "januari": 1,
    "january": 1,
    "jan": 1,
    "februari": 2,
    "february": 2,
    "feb": 2,
    "maret": 3,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "mei": 5,
    "may": 5,
    "juni": 6,
    "june": 6,
    "jun": 6,
    "juli": 7,
    "july": 7,
    "jul": 7,
    "agustus": 8,
    "august": 8,
    "agu": 8,
    "ags": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "oktober": 10,
    "october": 10,
    "okt": 10,
    "oct": 10,
    "november": 11,
    "nopember": 11,
    "nov": 11,
    "desember": 12,
    "december": 12,
    "des": 12,
    "dec": 12,
}

QUARTER_END_MONTH: dict[int, int] = {1: 3, 2: 6, 3: 9, 4: 12}

LONG_COLUMNS: tuple[str, ...] = (
    "indicator_code",
    "indicator_name",
    "category",
    "observation_period",
    "period_end_date",
    "release_date",
    "value",
    "unit",
    "measure_type",
    "frequency",
    "source_agency",
    "source_detail",
    "source_url",
    "api_endpoint",
    "ingested_at_utc",
)


class MacroIndicatorRecord(BaseModel):
    """Canonical schema for one row in `fact_macro_economic_indicators`."""

    indicator_code: str = Field(min_length=2)
    indicator_name: str = Field(min_length=2)
    category: str = Field(min_length=2)
    observation_period: str
    period_end_date: date
    release_date: date
    value: float
    unit: str = Field(min_length=1)
    measure_type: str = Field(min_length=1)
    frequency: Literal["monthly", "quarterly", "semiannual"]
    source_agency: str = Field(min_length=2)
    source_detail: str = Field(min_length=2)
    source_url: str = Field(min_length=8)
    api_endpoint: str = Field(min_length=8)
    ingested_at_utc: datetime

    @field_validator("source_url", "api_endpoint")
    @classmethod
    def _validate_http_url(cls, v: str) -> str:
        if not (v.startswith("http://") or v.startswith("https://")):
            raise ValueError(f"Invalid URL '{v}'; must start with http:// or https://")
        return v

    @field_validator("observation_period")
    @classmethod
    def _validate_period(cls, v: str) -> str:
        if not re.match(r"^\d{4}-(0[1-9]|1[0-2]|Q[1-4])$", v):
            raise ValueError(f"Invalid observation_period '{v}'; expected YYYY-MM or YYYY-QX")
        return v

    @field_validator("value")
    @classmethod
    def _validate_finite_value(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError(f"Non-finite numeric value: {v}")
        return float(v)

    @model_validator(mode="after")
    def _enforce_no_leakage(self) -> "MacroIndicatorRecord":
        if self.release_date < self.period_end_date:
            raise ValueError(
                f"Anti-leakage violation for {self.indicator_code} {self.observation_period}: "
                f"release_date ({self.release_date}) < period_end_date ({self.period_end_date})"
            )
        return self


def parse_indonesian_number(raw: Any, *, allow_dot_thousands: bool = False) -> float | None:
    """Parse Indonesian or standard numbers (currency, `%`, dot thousands, comma decimals).

    Args:
        raw: Raw numeric cell or formatted string (e.g. ``'Rp 18.423,00'``, ``'6,00 %'``).
        allow_dot_thousands: Set True only for tables known to use ``.`` solely as a
            thousands separator without decimal commas (e.g. BI ``cadangan-devisa.aspx``).
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) else None

    s = str(raw).strip().replace("\xa0", " ")
    if not s or s.lower() in {"-", "--", "n/a", "na", "null", "nan", "...", "t/a"}:
        return None

    # Handle parentheses accounting negatives e.g. "(123,45)"
    is_neg = False
    if s.startswith("(") and s.endswith(")"):
        is_neg = True
        s = s[1:-1].strip()

    s = re.sub(r"(?i)\b(rp|idr|usd|us\$)\b", "", s)
    s = s.replace("$", "").replace("%", "").replace(" ", "").strip()
    if not s or s == "-":
        return None

    # Normalize mixed separators
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            # Indonesian format: 18.423,00
            s = s.replace(".", "").replace(",", ".")
        else:
            # US format: 18,423.00
            s = s.replace(",", "")
    elif "," in s:
        # Either Indonesian decimal (6,00) or US thousands (147,923)
        if re.match(r"^-?\d{1,3}(,\d{3})+$", s):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    elif "." in s and allow_dot_thousands:
        if re.match(r"^-?\d{1,3}(\.\d{3})+$", s):
            s = s.replace(".", "")

    try:
        val = float(s)
    except ValueError:
        return None

    if not math.isfinite(val):
        return None
    return -abs(val) if is_neg else val


def parse_month_name(name: str) -> int | None:
    """Convert Indonesian or English month name/abbreviation to month integer 1..12."""
    cleaned = re.sub(r"[^a-z]", "", name.strip().lower())
    return MONTH_NAME_MAP.get(cleaned)


def parse_indonesian_date(raw: Any) -> date | None:
    """Parse dates like ``'18 November 2026'``, ``'5-November-2026'``, ``'30/11/2026'``, or datetime."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw

    s = re.sub(r"\s+", " ", str(raw).strip())
    if not s:
        return None

    # ISO YYYY-MM-DD
    m_iso = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m_iso:
        return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))

    # DD/MM/YYYY
    m_slash = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)
    if m_slash:
        return date(int(m_slash.group(3)), int(m_slash.group(2)), int(m_slash.group(1)))

    # DD Month YYYY or DD-Month-YYYY (4-digit or 2-digit year e.g. '4-JAN-16')
    m_dmy = re.match(r"^(\d{1,2})[\s\-]+([A-Za-z]+)[\s\-]+(\d{2,4})$", s)
    if m_dmy:
        month_num = parse_month_name(m_dmy.group(2))
        if month_num:
            yr_raw = int(m_dmy.group(3))
            if len(m_dmy.group(3)) == 2:
                yr_raw = (2000 + yr_raw) if yr_raw <= 50 else (1900 + yr_raw)
            return date(yr_raw, month_num, int(m_dmy.group(1)))

    # Month DD, YYYY
    m_mdy = re.match(r"^([A-Za-z]+)[\s,]+(\d{1,2})[\s,]+(\d{4})$", s)
    if m_mdy:
        month_num = parse_month_name(m_mdy.group(1))
        if month_num:
            return date(int(m_mdy.group(3)), month_num, int(m_mdy.group(2)))

    return None


def period_to_end_date(observation_period: str) -> date:
    """Return the calendar end date for ``YYYY-MM`` or ``YYYY-QX``."""
    m_month = re.match(r"^(\d{4})-(0[1-9]|1[0-2])$", observation_period)
    if m_month:
        year = int(m_month.group(1))
        month = int(m_month.group(2))
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, last_day)

    m_quarter = re.match(r"^(\d{4})-Q([1-4])$", observation_period)
    if m_quarter:
        year = int(m_quarter.group(1))
        quarter = int(m_quarter.group(2))
        month = QUARTER_END_MONTH[quarter]
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, last_day)

    raise ValueError(f"Unsupported observation_period format: {observation_period}")


def compute_release_date(
    period_end_date: date,
    explicit_release_date: date | None,
    release_lag_days: int,
) -> date:
    """Ensure ``release_date`` is never earlier than ``period_end_date`` (anti-leakage)."""
    if explicit_release_date is not None and explicit_release_date >= period_end_date:
        return explicit_release_date
    lag = max(0, int(release_lag_days))
    return period_end_date + timedelta(days=lag)


def normalize_records(
    raw_rows: Iterable[dict[str, Any]],
    indicator_configs: dict[str, dict[str, Any]],
) -> pd.DataFrame:
    """Validate, clean, deduplicate, and format raw observations into canonical Long schema."""
    now_utc = datetime.now(timezone.utc)
    validated: list[dict[str, Any]] = []
    skipped = 0

    for row in raw_rows:
        code = row.get("indicator_code")
        if code not in indicator_configs:
            skipped += 1
            continue
        cfg = indicator_configs[code]

        raw_val = row.get("value")
        val = (
            float(raw_val)
            if isinstance(raw_val, (int, float))
            else parse_indonesian_number(raw_val, allow_dot_thousands=bool(row.get("allow_dot_thousands", False)))
        )
        if val is None:
            skipped += 1
            continue

        obs_period = str(row.get("observation_period", "")).strip()
        try:
            end_dt = row.get("period_end_date") or period_to_end_date(obs_period)
            if isinstance(end_dt, datetime):
                end_dt = end_dt.date()
            elif isinstance(end_dt, str):
                end_dt = parse_indonesian_date(end_dt) or period_to_end_date(obs_period)
            if end_dt.year > date.today().year:
                skipped += 1
                continue
            explicit_rel = row.get("release_date")
            if isinstance(explicit_rel, datetime):
                explicit_rel = explicit_rel.date()
            elif isinstance(explicit_rel, str):
                explicit_rel = parse_indonesian_date(explicit_rel)
            rel_dt = compute_release_date(
                end_dt,
                explicit_rel,
                int(cfg.get("release_lag_days", 0)),
            )

            record = MacroIndicatorRecord(
                indicator_code=code,
                indicator_name=str(cfg["indicator_name"]),
                category=str(cfg["category"]),
                observation_period=obs_period,
                period_end_date=end_dt,
                release_date=rel_dt,
                value=round(val, 6),
                unit=str(cfg["unit"]),
                measure_type=str(cfg["measure_type"]),
                frequency=cfg["frequency"],
                source_agency=str(cfg["source_agency"]),
                source_detail=str(row.get("source_detail") or cfg["source_agency"]),
                source_url=str(row.get("source_url") or cfg["source_url"]),
                api_endpoint=str(row.get("api_endpoint") or cfg["api_endpoint"]),
                ingested_at_utc=now_utc,
            )
            validated.append(record.model_dump())
        except Exception as exc:
            skipped += 1
            logger.debug("Skipped invalid record for %s (%s): %s", code, obs_period, exc)

    if not validated:
        return pd.DataFrame(columns=list(LONG_COLUMNS))

    df = pd.DataFrame(validated, columns=list(LONG_COLUMNS))
    # Priority order on duplicate (indicator_code, observation_period):
    # 0 = SDDS/secondary fallback, 1 = structured REST API (BIS/OECD), 2 = live overlay (BI/ADB)
    sd = df["source_detail"].astype(str)
    df["_priority"] = 0
    df.loc[sd.str.contains("bis statistical api|oecd sdmx", case=False), "_priority"] = 1
    df.loc[sd.str.contains("live|overlay|adb", case=False), "_priority"] = 2
    df = (
        df.sort_values(["indicator_code", "observation_period", "_priority", "release_date"])
        .drop_duplicates(subset=["indicator_code", "observation_period"], keep="last")
        .drop(columns=["_priority"])
        .sort_values(["indicator_code", "period_end_date", "observation_period"])
        .reset_index(drop=True)
    )
    if skipped:
        logger.info("Normalizer kept %d valid records (skipped %d empty/invalid cells).", len(df), skipped)
    return df
