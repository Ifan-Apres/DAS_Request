"""Discover and map core Indonesian macroeconomic indicators from BPS WebAPI v1.

Queries the BPS WebAPI (`model/subject`, `model/var`, `model/th`, `model/data`)
for domain `0000` (Nasional), selects the best candidate variables across
Inflation, GDP/PDB, Unemployment (TPT), Farmer Terms of Trade (NTP), and
International Trade, verifies live JSON parsing, and writes structured metadata
to `config/bps_indicators.json`.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

BASE_URL = "https://webapi.bps.go.id/v1/api/list"
DOMAIN = "0000"
REQUEST_TIMEOUT_SEC = 25
POLITE_DELAY_SEC = 0.45
BACKOFF_SCHEDULE_SEC = (5, 12, 25, 45, 65)

TARGET_SUBJECT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "inflasi": ("inflasi",),
    "pdb_lapangan_usaha": ("produk domestik bruto (lapangan usaha)",),
    "pdb_pengeluaran": ("produk domestik bruto (pengeluaran)",),
    "tenaga_kerja": ("tenaga kerja",),
    "ntp": ("nilai tukar petani",),
    "ekspor_impor": ("ekspor-impor",),
    "industri_besar_sedang": ("industri besar dan sedang",),
}


@dataclass(frozen=True)
class IndicatorSpec:
    """Selection and matching rules for one macroeconomic indicator."""

    domain_key: str
    indicator_key: str
    description: str
    subject_keys: tuple[str, ...]
    title_patterns: tuple[str, ...]
    exclude_patterns: tuple[str, ...] = ()
    vervar_match_patterns: tuple[str, ...] = ("indonesia",)
    turvar_match_patterns: tuple[str, ...] = ()
    preferred_turtahun: str = "all"


INDICATOR_SPECS: tuple[IndicatorSpec, ...] = (
    # --- 1. Inflasi (IHK YoY, MtM, & Kelompok Makanan/Pangan) ---
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="inflasi_mtm_umum",
        description="Inflasi Bulanan Umum (Month-to-Month, M-to-M) Nasional",
        subject_keys=("inflasi",),
        title_patterns=(r"^inflasi bulanan \(m-to-m\)$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="inflasi_mtm_provinsi",
        description="Inflasi Bulanan Umum (M-to-M) 38 Provinsi & Indonesia (2022=100)",
        subject_keys=("inflasi",),
        title_patterns=(r"^inflasi bulanan \(m-to-m\) 38 provinsi \(2022=100\)$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="inflasi_yoy_umum",
        description="Inflasi Tahunan Umum (Year-on-Year, Y-on-Y) 150 Kab/Kota & Nasional (2022=100)",
        subject_keys=("inflasi",),
        title_patterns=(r"^inflasi tahunan \(y-on-y\) 150 kabupaten/kota \(2022=100\)$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="inflasi_yoy_provinsi",
        description="Inflasi Tahunan Umum (Y-on-Y) 38 Provinsi & Nasional (2022=100)",
        subject_keys=("inflasi",),
        title_patterns=(r"^inflasi tahunan \(y-on-y\) 38 provinsi \(2022=100\)$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="ihk_umum",
        description="Indeks Harga Konsumen (IHK) Umum Nasional (2022=100)",
        subject_keys=("inflasi",),
        title_patterns=(r"^indeks harga konsumen 150 kabupaten/kota \(2022=100\)$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="inflasi_pangan_yoy",
        description="Inflasi Tahunan (Y-on-Y) Kelompok 01 Makanan, Minuman dan Tembakau (2022=100)",
        subject_keys=("inflasi",),
        title_patterns=(
            r"^inflasi tahunan \(y-on-y\) \(2022=100\) menurut kelompok dan sub kelompok 01 makanan, minuman dan tembakau$",
        ),
        vervar_match_patterns=(r"^indonesia$",),
        turvar_match_patterns=(r"^makanan, minuman dan tembakau$", r"^makanan$"),
    ),
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="inflasi_pangan_mtm",
        description="Inflasi Bulanan (M-to-M) Kelompok 01 Makanan, Minuman dan Tembakau (2022=100)",
        subject_keys=("inflasi",),
        title_patterns=(
            r"^inflasi bulanan \(m-to-m\) \(2022=100\) menurut kelompok dan sub kelompok 01 makanan, minuman dan tembakau$",
        ),
        vervar_match_patterns=(r"^indonesia$",),
        turvar_match_patterns=(r"^makanan, minuman dan tembakau$", r"^makanan$"),
    ),
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="inflasi_transportasi_yoy",
        description="Inflasi Tahunan (Y-on-Y) Kelompok 06 Transportasi (2022=100)",
        subject_keys=("inflasi",),
        title_patterns=(
            r"^inflasi tahunan \(y-on-y\) \(2022=100\) menurut kelompok dan sub kelompok 06 transportasi$",
        ),
        vervar_match_patterns=(r"^indonesia$",),
        turvar_match_patterns=(r"^transportasi$",),
    ),
    IndicatorSpec(
        domain_key="inflasi",
        indicator_key="ihk_transportasi",
        description="Indeks Harga Konsumen (IHK) Kelompok 06 Transportasi (2022=100)",
        subject_keys=("inflasi",),
        title_patterns=(
            r"^indeks harga konsumen \(2022=100\) menurut kelompok dan sub kelompok 06 transportasi$",
        ),
        vervar_match_patterns=(r"^indonesia$",),
        turvar_match_patterns=(r"^transportasi$",),
    ),
    # --- 1b. Sektor Riil: Indeks Produksi Industri Besar & Sedang (IBS) ---
    IndicatorSpec(
        domain_key="sektor_riil",
        indicator_key="ibs_bulanan",
        description="Indeks Produksi Industri Besar dan Sedang (IBS) Bulanan (2010=100)",
        subject_keys=("industri_besar_sedang",),
        title_patterns=(r"^ibs bulanan \(2010=100\)$",),
        vervar_match_patterns=(r"^indeks produksi$",),
    ),
    IndicatorSpec(
        domain_key="sektor_riil",
        indicator_key="ibs_triwulanan",
        description="Indeks Produksi Industri Besar dan Sedang (IBS) Triwulanan (2010=100)",
        subject_keys=("industri_besar_sedang",),
        title_patterns=(r"^ibs triwulanan \(2010=100\)$",),
        vervar_match_patterns=(r"^indeks produksi$",),
    ),
    # --- 2. Pertumbuhan Ekonomi / PDB (YoY, QoQ, Lapangan Usaha, Pengeluaran) ---
    IndicatorSpec(
        domain_key="pdb",
        indicator_key="pdb_pertumbuhan_lapangan_usaha",
        description="Laju Pertumbuhan PDB Seri 2010 Menurut Lapangan Usaha (YoY, QoQ, C-to-C)",
        subject_keys=("pdb_lapangan_usaha",),
        title_patterns=(r"^\[seri 2010\] laju pertumbuhan pdb seri 2010$",),
        vervar_match_patterns=(r"produk domestik bruto",),
        turvar_match_patterns=(r"y-on-y", r"q-to-q", r"c-to-c"),
    ),
    IndicatorSpec(
        domain_key="pdb",
        indicator_key="pdb_nilai_lapangan_usaha",
        description="PDB Menurut Lapangan Usaha Seri 2010 (Harga Konstan 2010 & Harga Berlaku)",
        subject_keys=("pdb_lapangan_usaha",),
        title_patterns=(r"^\[seri 2010\] pdb menurut lapangan usaha seri 2010$",),
        vervar_match_patterns=(r"produk domestik bruto",),
        turvar_match_patterns=(r"harga konstan 2010", r"harga berlaku"),
    ),
    IndicatorSpec(
        domain_key="pdb",
        indicator_key="pdb_pertumbuhan_pengeluaran",
        description="Laju Pertumbuhan PDB Seri 2010 Menurut Pengeluaran (YoY, QoQ, C-to-C)",
        subject_keys=("pdb_pengeluaran",),
        title_patterns=(r"^\[seri 2010\] 4\. laju pertumbuhan pdb menurut pengeluaran$",),
        vervar_match_patterns=(r"produk domestik bruto",),
        turvar_match_patterns=(r"y-on-y", r"q-to-q", r"c-to-c"),
    ),
    # --- 3. Tingkat Pengangguran Terbuka (TPT) ---
    IndicatorSpec(
        domain_key="tpt",
        indicator_key="tpt_provinsi",
        description="Tingkat Pengangguran Terbuka (TPT) Menurut Provinsi & Indonesia (Februari/Agustus/Tahunan)",
        subject_keys=("tenaga_kerja",),
        title_patterns=(r"^tingkat pengangguran terbuka menurut provinsi$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    IndicatorSpec(
        domain_key="tpt",
        indicator_key="tpt_triwulanan",
        description="Tingkat Pengangguran Terbuka (TPT) Menurut Provinsi & Indonesia (Triwulanan)",
        subject_keys=("tenaga_kerja",),
        title_patterns=(r"^tingkat pengangguran terbuka menurut provinsi \(triwulanan\)$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    # --- 4. Nilai Tukar Petani (NTP) ---
    IndicatorSpec(
        domain_key="ntp",
        indicator_key="ntp_nasional",
        description="Indeks Harga Diterima/Dibayar Petani dan Nilai Tukar Petani (NTP) Nasional (2018=100)",
        subject_keys=("ntp",),
        title_patterns=(
            r"^indeks harga yang diterima petani \(it\), indeks harga yang dibayar petani \(ib\), dan nilai tukar petani \(ntp\) serta perubahannya \(2018=100\)$",
        ),
        vervar_match_patterns=(r"^3\. nilai tukar petani$", r"nilai tukar petani"),
        turvar_match_patterns=(r"^indeks$", r"perubahan indeks"),
    ),
    IndicatorSpec(
        domain_key="ntp",
        indicator_key="ntp_provinsi_subsektor",
        description="Nilai Tukar Petani (NTP) Menurut Provinsi & Subsektor (2018=100)",
        subject_keys=("ntp",),
        title_patterns=(r"^ntp \(nilai tukar petani\) menurut provinsi \(2018=100\)$",),
        vervar_match_patterns=(r"^indonesia$",),
        turvar_match_patterns=(r"^petani$", r"tanaman pangan"),
    ),
    IndicatorSpec(
        domain_key="ntp",
        indicator_key="ntp_tanaman_pangan",
        description="Nilai Tukar Petani Subsektor Tanaman Pangan (NTPP) Nasional (2018=100)",
        subject_keys=("ntp",),
        title_patterns=(
            r"^indeks harga yang diterima petani \(it\), indeks harga yang dibayar petani \(ib\), dan nilai tukar petani subsektor tanaman pangan \(ntpp\) serta perubahannya \(2018=100\)$",
        ),
        vervar_match_patterns=(r"nilai tukar petani tanaman pangan",),
        turvar_match_patterns=(r"^indeks$",),
    ),
    # --- 5. Ekspor, Impor, dan Neraca Perdagangan ---
    IndicatorSpec(
        domain_key="perdagangan_luar_negeri",
        indicator_key="ekspor_total",
        description="Nilai Ekspor Total Indonesia (Juta US$)",
        subject_keys=("ekspor_impor",),
        title_patterns=(r"^nilai ekspor$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    IndicatorSpec(
        domain_key="perdagangan_luar_negeri",
        indicator_key="ekspor_migas_nonmigas",
        description="Nilai Ekspor Migas dan Non-Migas Indonesia (Juta US$)",
        subject_keys=("ekspor_impor",),
        title_patterns=(r"^nilai ekspor migas-nonmigas$",),
        vervar_match_patterns=(r"^jumlah$", r"non migas"),
    ),
    IndicatorSpec(
        domain_key="perdagangan_luar_negeri",
        indicator_key="impor_total",
        description="Nilai Impor Total Indonesia (Juta US$)",
        subject_keys=("ekspor_impor",),
        title_patterns=(r"^nilai impor$",),
        vervar_match_patterns=(r"^indonesia$",),
    ),
    IndicatorSpec(
        domain_key="perdagangan_luar_negeri",
        indicator_key="impor_migas_nonmigas",
        description="Nilai Impor Migas dan Non-Migas Indonesia (Juta US$)",
        subject_keys=("ekspor_impor",),
        title_patterns=(r"^nilai impor migas-nonmigas$",),
        vervar_match_patterns=(r"^jumlah$", r"non migas"),
    ),
    IndicatorSpec(
        domain_key="perdagangan_luar_negeri",
        indicator_key="neraca_perdagangan",
        description="Nilai Neraca Perdagangan Indonesia (Juta US$)",
        subject_keys=("ekspor_impor",),
        title_patterns=(r"^nilai neraca perdagangan$",),
        vervar_match_patterns=(r"^indonesia$", r"neraca"),
    ),
)


def clean_label(text: Any) -> str:
    """Strip HTML tags, decode entities, and collapse whitespace."""
    if text is None:
        return ""
    unescaped = html.unescape(str(text))
    no_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return re.sub(r"\s+", " ", no_tags).strip()


class BPSClient:
    """Resilient HTTP client for BPS WebAPI v1 with rate-limit backoff."""

    def __init__(self, api_key: str, domain: str = DOMAIN) -> None:
        self._api_key = api_key
        self.domain = domain
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "AlphaTech-DAS-Request/1.0"})
        self._last_request_ts = 0.0

    def _sanitize(self, message: str) -> str:
        return message.replace(self._api_key, "***")

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < POLITE_DELAY_SEC:
            time.sleep(POLITE_DELAY_SEC - elapsed)

    def get_json(self, path_segment: str) -> dict[str, Any]:
        """Fetch a BPS WebAPI endpoint with retries and 429 exponential backoff."""
        url = f"{BASE_URL}/{path_segment}/key/{self._api_key}"
        safe_path = path_segment
        last_error = "unknown error"

        for attempt in range(len(BACKOFF_SCHEDULE_SEC) + 1):
            self._throttle()
            try:
                self._last_request_ts = time.monotonic()
                resp = self._session.get(url, timeout=REQUEST_TIMEOUT_SEC)
            except requests.RequestException as exc:
                last_error = self._sanitize(f"{type(exc).__name__}: {exc}")
                if attempt < len(BACKOFF_SCHEDULE_SEC):
                    wait_sec = BACKOFF_SCHEDULE_SEC[attempt]
                    print(
                        f"  [WARN] Network error on {safe_path} ({last_error}); retrying in {wait_sec}s",
                        file=sys.stderr,
                    )
                    time.sleep(wait_sec)
                    continue
                break

            if resp.status_code == 429 or resp.status_code >= 500:
                retry_after = resp.headers.get("Retry-After", "")
                wait_sec = (
                    int(retry_after)
                    if retry_after.isdigit()
                    else BACKOFF_SCHEDULE_SEC[min(attempt, len(BACKOFF_SCHEDULE_SEC) - 1)]
                )
                last_error = f"HTTP {resp.status_code}"
                if attempt < len(BACKOFF_SCHEDULE_SEC):
                    print(
                        f"  [RATE-LIMIT] HTTP {resp.status_code} on {safe_path}; backing off {wait_sec}s",
                        file=sys.stderr,
                    )
                    time.sleep(wait_sec)
                    continue
                break

            try:
                payload = resp.json()
            except ValueError as exc:
                last_error = f"Invalid JSON (HTTP {resp.status_code}): {exc}"
                if attempt < len(BACKOFF_SCHEDULE_SEC):
                    time.sleep(BACKOFF_SCHEDULE_SEC[attempt])
                    continue
                break

            msg = str(payload.get("message", "")).lower()
            if payload.get("status") == "Error" and ("limit" in msg or "too many" in msg):
                last_error = str(payload.get("message", "API limit"))
                if attempt < len(BACKOFF_SCHEDULE_SEC):
                    wait_sec = BACKOFF_SCHEDULE_SEC[attempt]
                    print(
                        f"  [RATE-LIMIT] API limit on {safe_path}; backing off {wait_sec}s",
                        file=sys.stderr,
                    )
                    time.sleep(wait_sec)
                    continue
                break

            return payload

        raise RuntimeError(f"Failed BPS WebAPI request for {safe_path}: {last_error}")

    def fetch_list(self, model: str, **params: str | int) -> list[dict[str, Any]]:
        """Paginate through a BPS `model/*` list endpoint and return all items."""
        items: list[dict[str, Any]] = []
        page = 1
        extra = "/".join(f"{k}/{v}" for k, v in params.items())
        prefix = f"model/{model}/domain/{self.domain}"
        if extra:
            prefix = f"{prefix}/{extra}"

        while True:
            payload = self.get_json(f"{prefix}/page/{page}")
            if payload.get("data-availability") != "available":
                break
            data = payload.get("data")
            if not isinstance(data, list) or len(data) < 2:
                break
            meta, page_items = data[0], data[1]
            if isinstance(page_items, list):
                items.extend(page_items)
            total_pages = int(meta.get("pages", page))
            if page >= total_pages:
                break
            page += 1
        return items

    def fetch_data(self, var_id: int, th_id: int) -> dict[str, Any]:
        """Fetch raw `model/data` payload for a variable and year code."""
        return self.get_json(f"model/data/domain/{self.domain}/var/{var_id}/th/{th_id}")


def discover_target_subjects(client: BPSClient) -> dict[str, dict[str, Any]]:
    """Resolve target macroeconomic subject IDs dynamically from BPS `model/subject`."""
    all_subjects = client.fetch_list("subject")
    matched: dict[str, dict[str, Any]] = {}
    for item in all_subjects:
        title_norm = clean_label(item.get("title")).lower()
        for key, patterns in TARGET_SUBJECT_KEYWORDS.items():
            if any(pat in title_norm for pat in patterns) and key not in matched:
                matched[key] = {
                    "sub_id": int(item["sub_id"]),
                    "title": clean_label(item.get("title")),
                    "subcat": clean_label(item.get("subcat")),
                }
    return matched


def collect_variables(
    client: BPSClient,
    subjects: dict[str, dict[str, Any]],
    scan_all: bool = False,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Collect BPS variables from matched subjects (or full domain catalog)."""
    by_subject_key: dict[str, list[dict[str, Any]]] = {}
    if scan_all:
        all_vars = client.fetch_list("var")
        sub_id_to_key = {info["sub_id"]: key for key, info in subjects.items()}
        for item in all_vars:
            skey = sub_id_to_key.get(int(item.get("sub_id", -1)))
            if skey:
                by_subject_key.setdefault(skey, []).append(item)
        return by_subject_key, all_vars

    combined: list[dict[str, Any]] = []
    for skey, info in subjects.items():
        vars_list = client.fetch_list("var", subject=info["sub_id"])
        by_subject_key[skey] = vars_list
        combined.extend(vars_list)
    return by_subject_key, combined


def match_candidate(
    spec: IndicatorSpec,
    by_subject_key: dict[str, list[dict[str, Any]]],
    all_vars: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Match the best candidate variable from the live BPS catalog for `spec`."""
    pool: list[dict[str, Any]] = []
    for skey in spec.subject_keys:
        pool.extend(by_subject_key.get(skey, []))
    if not pool:
        pool = all_vars

    candidates: list[dict[str, Any]] = []
    for item in pool:
        title_norm = clean_label(item.get("title")).lower()
        if any(re.search(pat, title_norm) for pat in spec.exclude_patterns):
            continue
        if any(re.search(pat, title_norm) for pat in spec.title_patterns):
            candidates.append(item)

    if not candidates:
        return None

    # Prefer highest var_id (newest BPS series) if multiple match.
    candidates.sort(key=lambda x: int(x["var_id"]), reverse=True)
    return candidates[0]


def pick_recommended_codes(
    entries: list[dict[str, Any]],
    patterns: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Select matching `vervar`/`turvar` entries using regex patterns, ordered by priority."""
    selected: list[dict[str, Any]] = []
    seen_vals: set[str] = set()
    for pat in patterns:
        for entry in entries:
            label_norm = entry["label"].lower()
            val_key = str(entry["val"])
            if val_key not in seen_vals and re.search(pat, label_norm):
                selected.append(entry)
                seen_vals.add(val_key)
    return selected


def enrich_indicator(client: BPSClient, spec: IndicatorSpec, var_item: dict[str, Any]) -> dict[str, Any]:
    """Fetch `th` codes and verify live `model/data` JSON parsing for one indicator."""
    var_id = int(var_item["var_id"])
    th_items = client.fetch_list("th", var=var_id)
    th_codes = [
        {"th_id": int(t["th_id"]), "year": clean_label(t.get("th"))}
        for t in th_items
        if t.get("th_id") is not None
    ]
    th_codes.sort(key=lambda x: x["th_id"], reverse=True)

    verified_th: dict[str, Any] | None = None
    data_payload: dict[str, Any] = {}
    datacontent: dict[str, Any] = {}

    # Try up to 4 most recent years to find a populated datacontent payload.
    for th_entry in th_codes[:4]:
        payload = client.fetch_data(var_id, th_entry["th_id"])
        dc = payload.get("datacontent") if payload.get("data-availability") == "available" else None
        if isinstance(dc, dict) and len(dc) > 0:
            verified_th = th_entry
            data_payload = payload
            datacontent = dc
            break
        if verified_th is None and payload.get("data-availability") == "available":
            # Keep metadata even if datacontent is empty, continue searching older year.
            data_payload = payload

    turvar_list = [
        {"val": str(t["val"]), "label": clean_label(t.get("label"))}
        for t in data_payload.get("turvar", [])
    ]
    vervar_list = [
        {
            "val": int(v["val"]) if str(v["val"]).lstrip("-").isdigit() else str(v["val"]),
            "label": clean_label(v.get("label")),
            "raw_label": str(v.get("label", "")),
        }
        for v in data_payload.get("vervar", [])
    ]
    turtahun_list = [
        {"val": int(tt["val"]) if str(tt["val"]).lstrip("-").isdigit() else str(tt["val"]), "label": clean_label(tt.get("label"))}
        for tt in data_payload.get("turtahun", [])
    ]

    rec_vervar = pick_recommended_codes(vervar_list, spec.vervar_match_patterns)
    if not rec_vervar and vervar_list:
        rec_vervar = [vervar_list[-1]]

    if spec.turvar_match_patterns:
        rec_turvar = pick_recommended_codes(turvar_list, spec.turvar_match_patterns)
    else:
        rec_turvar = turvar_list[:1]

    sample_key, sample_val = next(iter(datacontent.items()), (None, None))
    var_meta = (data_payload.get("var") or [{}])[0]
    years = [t["year"] for t in th_codes if t["year"]]

    return {
        "var_id": var_id,
        "title": clean_label(var_item.get("title")),
        "description": spec.description,
        "subject_id": int(var_item["sub_id"]) if var_item.get("sub_id") is not None else None,
        "subject_name": clean_label(var_item.get("sub_name")),
        "unit": clean_label(var_meta.get("unit") or var_item.get("unit")) or None,
        "decimal": var_meta.get("decimal"),
        "label_vervar": clean_label(data_payload.get("labelvervar")) or None,
        "last_update": data_payload.get("last_update"),
        "recommended_vervar": rec_vervar,
        "recommended_turvar": rec_turvar,
        "turvar": turvar_list,
        "vervar_count": len(vervar_list),
        "vervar": vervar_list,
        "turtahun": turtahun_list,
        "year_range": {
            "min_year": years[-1] if years else None,
            "max_year": years[0] if years else None,
            "total_years": len(th_codes),
        },
        "latest_th": th_codes[0] if th_codes else None,
        "th_codes": th_codes,
        "verification": {
            "verified": len(datacontent) > 0,
            "verified_th": verified_th,
            "datacontent_count": len(datacontent),
            "sample_key": sample_key,
            "sample_value": sample_val,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Discover and map BPS WebAPI indicators.")
    parser.add_argument(
        "--scan-all",
        action="store_true",
        help="Scan all pages of model/var instead of filtering by matched target subjects.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output path (defaults to config/bps_indicators.json).",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    load_dotenv(repo_root / ".env")
    api_key = os.getenv("BPS_API_KEY", "").strip()
    if not api_key:
        print(
            "ERROR: BPS_API_KEY not found. Copy .env.example to .env and set your BPS WebAPI key.",
            file=sys.stderr,
        )
        return 1

    output_path = args.output or (repo_root / "config" / "bps_indicators.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    client = BPSClient(api_key=api_key, domain=DOMAIN)

    print("[1/4] Discovering BPS target subjects (domain=0000)...")
    subjects = discover_target_subjects(client)
    for skey, info in subjects.items():
        print(f"  - {skey}: sub_id={info['sub_id']} ({info['title']})")

    print(f"[2/4] Fetching BPS variables ({'full scan' if args.scan_all else 'subject-filtered'})...")
    by_subject_key, all_vars = collect_variables(client, subjects, scan_all=args.scan_all)
    print(f"  Collected {len(all_vars)} variable definitions across {len(by_subject_key)} subject groups.")

    print("[3/4] Matching and verifying indicator metadata & live JSON responses...")
    indicators_by_domain: dict[str, dict[str, Any]] = {}
    unmatched: list[str] = []
    verified_ok = 0
    total_specs = len(INDICATOR_SPECS)

    for spec in INDICATOR_SPECS:
        matched_var = match_candidate(spec, by_subject_key, all_vars)
        if not matched_var:
            unmatched.append(f"{spec.domain_key}.{spec.indicator_key}")
            print(f"  [MISS] {spec.domain_key}.{spec.indicator_key}")
            continue

        enriched = enrich_indicator(client, spec, matched_var)
        indicators_by_domain.setdefault(spec.domain_key, {})[spec.indicator_key] = enriched
        ver = enriched["verification"]
        status_tag = "OK" if ver["verified"] else "EMPTY"
        if ver["verified"]:
            verified_ok += 1
        vth = ver["verified_th"] or {}
        print(
            f"  [{status_tag}] {spec.domain_key}.{spec.indicator_key}: "
            f"var_id={enriched['var_id']} | yr={vth.get('year')} (th={vth.get('th_id')}) | "
            f"dc={ver['datacontent_count']} | sample={ver['sample_key']}:{ver['sample_value']}"
        )

    payload = {
        "metadata": {
            "source": "BPS WebAPI v1",
            "base_url": BASE_URL,
            "domain": DOMAIN,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "subjects_discovered": subjects,
            "total_variables_scanned": len(all_vars),
            "indicators_mapped": total_specs - len(unmatched),
            "indicators_verified": verified_ok,
            "unmatched_specs": unmatched,
        },
        "indicators": indicators_by_domain,
    }

    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[4/4] Saved indicator mapping to {output_path} ({verified_ok}/{total_specs} verified).")
    return 0 if verified_ok == total_specs and not unmatched else 2


if __name__ == "__main__":
    raise SystemExit(main())
