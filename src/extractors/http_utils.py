"""Shared HTTP session and retry utilities for macroeconomic extractors."""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

DEFAULT_BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
}

DEFAULT_BACKOFF_SEC: tuple[int, ...] = (3, 8, 20, 45, 65)


def build_browser_session(extra_headers: dict[str, str] | None = None) -> requests.Session:
    """Create a configured `requests.Session` with realistic desktop browser headers."""
    session = requests.Session()
    session.headers.update(DEFAULT_BROWSER_HEADERS)
    if extra_headers:
        session.headers.update(extra_headers)
    return session


def _sanitize_url(url: str, redact_token: str | None) -> str:
    if redact_token:
        return url.replace(redact_token, "***")
    return url


def request_with_retry(
    session: requests.Session,
    method: str,
    url: str,
    *,
    timeout: int = 25,
    backoff: tuple[int, ...] = DEFAULT_BACKOFF_SEC,
    polite_delay: float = 0.35,
    redact_token: str | None = None,
    **kwargs: Any,
) -> requests.Response:
    """Execute an HTTP request with polite pacing and exponential backoff on 429/5xx/timeouts."""
    safe_url = _sanitize_url(url, redact_token)
    last_exc: Exception | None = None
    last_status: int | None = None

    for attempt in range(len(backoff) + 1):
        if polite_delay > 0:
            time.sleep(polite_delay)
        try:
            resp = session.request(method=method.upper(), url=url, timeout=timeout, **kwargs)
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < len(backoff):
                wait_sec = backoff[attempt]
                logger.warning(
                    "Network error (%s) on %s; retrying in %ss",
                    type(exc).__name__,
                    safe_url,
                    wait_sec,
                )
                time.sleep(wait_sec)
                continue
            raise RuntimeError(f"HTTP request failed for {safe_url}: {type(exc).__name__}") from exc

        last_status = resp.status_code
        if resp.status_code == 429 or resp.status_code >= 500:
            if attempt < len(backoff):
                retry_after = resp.headers.get("Retry-After", "")
                wait_sec = int(retry_after) if retry_after.isdigit() else backoff[attempt]
                logger.warning(
                    "HTTP %s on %s; backing off %ss",
                    resp.status_code,
                    safe_url,
                    wait_sec,
                )
                time.sleep(wait_sec)
                continue
            resp.raise_for_status()

        return resp

    raise RuntimeError(f"Exhausted retries for {safe_url} (last status={last_status}, exc={last_exc})")
