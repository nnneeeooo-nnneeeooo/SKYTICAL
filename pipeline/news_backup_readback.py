"""Verify a published SKYTICAL backup site by reading back its live HTTP endpoints.

Checks the immutable release marker written by news_backup_static_publisher.py
along with bilingual ZH/EN public pages, optional staging noindex robots.txt,
and private-path denial. Fails closed on any mismatch.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from news_run_lock import SHA256_RE, validate_slot

VERSION_PATH = "news-backup-version.json"
REQUIRED_PAGES = (
    ("", "zh"),
    ("news/", "zh"),
    ("en/", "en"),
    ("en/news/", "en"),
)
PRIVATE_PROBE_PATHS = (
    "admin/",
    "data/paid-budget.json",
)
DENIED_STATUSES = frozenset({403, 404, 410})
MAX_MARKER_BYTES = 4096
MAX_PAGE_BYTES = 8 * 1024 * 1024
LANG_ATTR_RE = re.compile(r"<html\b[^>]*\blang=[\"']([^\"']+)", re.I)
LEAK_PATTERNS = (
    re.compile(rb"\b(?:sk|rk)-(?:proj-)?[A-Za-z0-9_-]{24,}\b"),
    re.compile(rb"\bgh[pousr]_[A-Za-z0-9_]{30,}\b"),
    re.compile(rb"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(rb"\bnvapi-[A-Za-z0-9_-]{16,}\b"),
    re.compile(rb"\bsk-ant-[A-Za-z0-9_-]{16,}\b"),
    re.compile(rb"\bsk-or-v1-[A-Za-z0-9_-]{16,}\b"),
    re.compile(rb"\boc_sk_[A-Za-z0-9_-]{16,}\b"),
    re.compile(rb"\bgsk_[A-Za-z0-9_-]{16,}\b"),
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    re.compile(rb"reasoning_content|<think>"),
)


class ReadbackError(RuntimeError):
    """Raised when live readback verification fails."""


@dataclass(frozen=True)
class ReadbackResult:
    base_url: str
    slot: str
    sha256: str
    zip_bytes: int
    pages_checked: int
    noindex_verified: bool
    private_denied: bool


def normalize_base_url(raw_url: str) -> str:
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ReadbackError("base URL must be a non-empty HTTP(S) URL")
    parsed = urlsplit(raw_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ReadbackError("base URL must use http or https with a host")
    if parsed.username or parsed.password:
        raise ReadbackError("base URL must not embed credentials")
    if parsed.query or parsed.fragment:
        raise ReadbackError("base URL must not include a query string or fragment")
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _default_fetch(url: str, timeout: float, max_bytes: int) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "SKYTICAL-Backup-Readback/1",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ReadbackError(f"response from {url} exceeded {max_bytes} bytes")
            return int(response.status), body
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ReadbackError(f"network error fetching {url}: {exc}") from exc


def _check_version_marker(
    body: bytes, expected_slot: str, expected_sha256: str,
    expected_zip_bytes: int | None,
) -> int:
    try:
        marker = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ReadbackError("news-backup-version.json is not valid UTF-8 JSON") from exc
    if (not isinstance(marker, dict)
            or set(marker) != {"schema", "slot", "sha256", "zipBytes"}
            or marker.get("schema") != 1
            or type(marker.get("zipBytes")) is not int
            or marker["zipBytes"] <= 0):
        raise ReadbackError("news-backup-version.json has an invalid schema")
    if marker.get("slot") != expected_slot:
        raise ReadbackError(
            f"live slot mismatch: expected {expected_slot}, got {marker.get('slot')}"
        )
    if marker.get("sha256") != expected_sha256:
        raise ReadbackError(
            f"live sha256 mismatch: expected {expected_sha256}, got {marker.get('sha256')}"
        )
    if expected_zip_bytes is not None and marker["zipBytes"] != expected_zip_bytes:
        raise ReadbackError(
            f"live zipBytes mismatch: expected {expected_zip_bytes}, got {marker['zipBytes']}"
        )
    return marker["zipBytes"]


def _check_public_page(rel: str, body: bytes, expected_lang: str) -> None:
    if not body:
        raise ReadbackError(f"public page is empty: /{rel}")
    for pattern in LEAK_PATTERNS:
        if pattern.search(body):
            raise ReadbackError(f"sensitive or reasoning token detected in /{rel}")
    html = body.decode("utf-8", errors="replace")
    match = LANG_ATTR_RE.search(html)
    if not match or not match.group(1).lower().startswith(expected_lang):
        raise ReadbackError(f"public page /{rel} has missing or wrong html lang attribute")


def verify_once(
    base_url: str,
    slot: str,
    sha256: str,
    *,
    zip_bytes: int | None = None,
    require_noindex: bool = False,
    check_private_denied: bool = True,
    timeout: float = 15.0,
    fetcher: Callable[[str, float, int], tuple[int, bytes]] = _default_fetch,
) -> ReadbackResult:
    normalized = normalize_base_url(base_url)
    validate_slot(slot)
    if not isinstance(sha256, str) or not SHA256_RE.fullmatch(sha256):
        raise ReadbackError("sha256 must be 64 lowercase hexadecimal characters")
    if zip_bytes is not None and (type(zip_bytes) is not int or zip_bytes <= 0):
        raise ReadbackError("zip_bytes must be a positive integer")

    marker_url = f"{normalized}/{VERSION_PATH}"
    status, body = fetcher(marker_url, timeout, MAX_MARKER_BYTES)
    if status != 200:
        raise ReadbackError(f"{VERSION_PATH} returned HTTP {status}")
    observed_bytes = _check_version_marker(body, slot, sha256, zip_bytes)

    for rel, expected_lang in REQUIRED_PAGES:
        page_url = f"{normalized}/{rel}"
        status, body = fetcher(page_url, timeout, MAX_PAGE_BYTES)
        if status != 200:
            raise ReadbackError(f"public page /{rel} returned HTTP {status}")
        _check_public_page(rel, body, expected_lang)

    if require_noindex:
        robots_url = f"{normalized}/robots.txt"
        status, body = fetcher(robots_url, timeout, MAX_MARKER_BYTES)
        if status != 200:
            raise ReadbackError(f"robots.txt returned HTTP {status}")
        robots_text = body.decode("utf-8", errors="replace")
        if "Disallow: /" not in robots_text:
            raise ReadbackError("staging robots.txt does not disallow all crawling")

    if check_private_denied:
        for rel in PRIVATE_PROBE_PATHS:
            probe_url = f"{normalized}/{rel}"
            status, _ = fetcher(probe_url, timeout, MAX_MARKER_BYTES)
            if status not in DENIED_STATUSES:
                raise ReadbackError(
                    f"private path /{rel} must be denied, got HTTP {status}"
                )

    return ReadbackResult(
        base_url=normalized,
        slot=slot,
        sha256=sha256,
        zip_bytes=observed_bytes,
        pages_checked=len(REQUIRED_PAGES),
        noindex_verified=require_noindex,
        private_denied=check_private_denied,
    )


def verify_readback(
    base_url: str,
    slot: str,
    sha256: str,
    *,
    zip_bytes: int | None = None,
    require_noindex: bool = False,
    check_private_denied: bool = True,
    attempts: int = 3,
    retry_delay: float = 2.0,
    timeout: float = 15.0,
    fetcher: Callable[[str, float, int], tuple[int, bytes]] = _default_fetch,
    sleep: Callable[[float], None] = time.sleep,
) -> ReadbackResult:
    if attempts < 1:
        raise ReadbackError("attempts must be at least 1")
    last_error: ReadbackError | None = None
    for attempt in range(1, attempts + 1):
        try:
            return verify_once(
                base_url,
                slot,
                sha256,
                zip_bytes=zip_bytes,
                require_noindex=require_noindex,
                check_private_denied=check_private_denied,
                timeout=timeout,
                fetcher=fetcher,
            )
        except ReadbackError as exc:
            last_error = exc
            if attempt < attempts and retry_delay > 0:
                sleep(retry_delay)
    assert last_error is not None
    raise last_error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url",
        default=os.environ.get("SKYTICAL_NEWS_BACKUP_READBACK_URL", ""),
        help="published backup site base URL (or set SKYTICAL_NEWS_BACKUP_READBACK_URL)",
    )
    parser.add_argument("--slot", required=True, help="expected UTC :45 slot")
    parser.add_argument("--sha256", required=True, help="expected lowercase SHA-256 digest")
    parser.add_argument("--zip-bytes", type=int, default=None, help="expected ZIP size in bytes")
    parser.add_argument(
        "--require-noindex",
        action="store_true",
        help="require robots.txt to contain Disallow: / (for staging endpoints)",
    )
    parser.add_argument(
        "--skip-private-check",
        action="store_true",
        help="skip probing private paths for 403/404/410 denial",
    )
    parser.add_argument("--attempts", type=int, default=3, help="readback attempts (default: 3)")
    parser.add_argument("--retry-delay", type=float, default=2.0, help="seconds between retries")
    parser.add_argument("--timeout", type=float, default=15.0, help="HTTP request timeout seconds")
    options = parser.parse_args(argv)
    try:
        result = verify_readback(
            options.url,
            options.slot,
            options.sha256,
            zip_bytes=options.zip_bytes,
            require_noindex=options.require_noindex,
            check_private_denied=not options.skip_private_check,
            attempts=options.attempts,
            retry_delay=options.retry_delay,
            timeout=options.timeout,
        )
    except (ReadbackError, ValueError) as exc:
        print(f"news backup readback failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"readback verified {result.base_url} slot={result.slot} "
        f"sha256={result.sha256} zipBytes={result.zip_bytes} "
        f"pages={result.pages_checked}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
