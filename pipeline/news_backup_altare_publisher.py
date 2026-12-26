"""Publish an audited SKYTICAL backup ZIP to Altare U3 + KV + Edge Functions.

Matches the executable contract expected by pipeline/news_backup_runner.py:
    news_backup_altare_publisher.py <utc-slot> <archive.zip> <sha256>

Reuses the exact ZIP safety, private-path, and digest checks from
pipeline/news_backup_static_publisher.py, uploads immutable release files to
an authenticated Altare Edge Function uploader (U3), atomically switches the
KV "current" release pointer, and optionally verifies live HTTP readback.
"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import json
import mimetypes
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Callable, Iterator
from urllib.parse import quote, urlsplit
import zipfile

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import news_backup_producer as backup_producer
import news_backup_readback as readback
import news_backup_static_publisher as static_pub
from news_run_lock import SHA256_RE, slot_id_for_time

PUBLISH_URL_ENV = "SKYTICAL_ALTARE_PUBLISH_URL"
PUBLISH_TOKEN_ENV = "SKYTICAL_ALTARE_PUBLISH_TOKEN"
READBACK_URL_ENV = "SKYTICAL_NEWS_BACKUP_READBACK_URL"

BATCH_MAX_FILES = 25
BATCH_MAX_RAW_BYTES = 1_500_000
SINGLE_UPLOAD_THRESHOLD = 384 * 1024
DEFAULT_WORKERS = 4
DEFAULT_TIMEOUT = 60.0
DEFAULT_RETRIES = 3


class AltarePublishError(RuntimeError):
    """Raised when publishing a backup release to Altare fails."""


def _normalize_url(raw: str, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise AltarePublishError(f"{label} is required")
    parsed = urlsplit(raw.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AltarePublishError(f"{label} must be an HTTP(S) URL")
    if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise AltarePublishError(f"{label} must use HTTPS for non-local hosts")
    if parsed.username or parsed.password:
        raise AltarePublishError(f"{label} must not embed credentials")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"


def _content_type(rel_path: str) -> str:
    guessed, _ = mimetypes.guess_type(rel_path)
    if guessed:
        if guessed.startswith("text/") or guessed in {
            "application/javascript",
            "application/json",
            "application/xml",
        }:
            return f"{guessed}; charset=utf-8"
        return guessed
    if rel_path.endswith(".webmanifest"):
        return "application/manifest+json; charset=utf-8"
    return "application/octet-stream"


def _request_with_retry(
    session: requests.Session,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    data: bytes | None = None,
    json_body: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    sleep: Callable[[float], None] = time.sleep,
) -> requests.Response:
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            response = session.request(
                method, url, headers=headers, data=data, json=json_body, timeout=timeout
            )
            if response.status_code < 500 and response.status_code != 429:
                return response
            last_exc = AltarePublishError(
                f"{method} {url} returned HTTP {response.status_code}: {response.text[:200]}"
            )
        except requests.RequestException as exc:
            last_exc = exc
        if attempt < retries:
            sleep(min(2.0 * attempt, 6.0))
    raise AltarePublishError(f"Altare publisher request failed after {retries} attempts: {last_exc}")


def _upload_batches(entries: list[zipfile.ZipInfo]) -> Iterator[list[zipfile.ZipInfo]]:
    """Plan from ZIP metadata; only in-flight workers inflate file contents."""
    current_batch = []
    current_bytes = 0
    for info in entries:
        if info.is_dir():
            continue
        if info.file_size > SINGLE_UPLOAD_THRESHOLD:
            yield [info]
            continue
        if current_batch and (len(current_batch) >= BATCH_MAX_FILES
                              or current_bytes + info.file_size > BATCH_MAX_RAW_BYTES):
            yield current_batch
            current_batch = []
            current_bytes = 0
        current_batch.append(info)
        current_bytes += info.file_size
    if current_batch:
        yield current_batch


def publish_to_altare(
    slot: str,
    archive_value: str | Path,
    digest: str,
    *,
    publish_url: str | None = None,
    publish_token: str | None = None,
    readback_url: str | None = None,
    require_noindex: bool = False,
    workers: int = DEFAULT_WORKERS,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        raise AltarePublishError("sha256 must be 64 lowercase hexadecimal characters")
    slot_moment, compact_slot = static_pub._slot_parts(slot)
    base_url = _normalize_url(
        publish_url if publish_url is not None else os.environ.get(PUBLISH_URL_ENV, ""),
        PUBLISH_URL_ENV,
    )
    token = publish_token if publish_token is not None else os.environ.get(PUBLISH_TOKEN_ENV, "")
    if not isinstance(token, str) or len(token.strip()) < 32:
        raise AltarePublishError(f"{PUBLISH_TOKEN_ENV} must be set (at least 32 characters)")
    token = token.strip()

    archive_path = Path(archive_value).expanduser()
    if static_pub._is_link(archive_path):
        raise AltarePublishError("source ZIP cannot be a symlink")
    try:
        archive_path = archive_path.resolve(strict=True)
    except OSError as exc:
        raise AltarePublishError("source ZIP does not exist") from exc
    if archive_path.suffix.casefold() != ".zip" or not archive_path.is_file():
        raise AltarePublishError("source archive must be a regular .zip file")
    archive_size = archive_path.stat().st_size
    if static_pub._hash_file(archive_path) != digest:
        raise AltarePublishError("source ZIP SHA-256 does not match the requested digest")

    try:
        entries = static_pub._validate_archive(archive_path)
    except static_pub.PublishError as exc:
        raise AltarePublishError(str(exc)) from exc

    release_name = static_pub._release_name(compact_slot, digest)
    auth_headers = {"Authorization": f"Bearer {token}"}

    own_session = session is None
    if session is None:
        session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=max(workers, 16), pool_maxsize=max(workers * 2, 32)
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)

    target_readback = (
        readback_url
        if readback_url is not None
        else os.environ.get(READBACK_URL_ENV, "").strip()
    )

    try:
        current_resp = _request_with_retry(
            session, "GET", f"{base_url}/current", headers=auth_headers, timeout=timeout, sleep=sleep
        )
        if current_resp.status_code != 200:
            raise AltarePublishError(
                f"GET /current failed (HTTP {current_resp.status_code}): {current_resp.text[:200]}"
            )
        current = (current_resp.json() or {}).get("current")
        if isinstance(current, dict) and isinstance(current.get("slot"), str):
            current_moment, _ = static_pub._slot_parts(current["slot"])
            if slot_moment < current_moment:
                raise AltarePublishError("stale slot cannot replace a newer active release")
            if slot_moment == current_moment:
                if current.get("sha256") != digest:
                    raise AltarePublishError(
                        "a published slot cannot be replaced with different bytes"
                    )
                if target_readback:
                    readback.verify_readback(
                        target_readback,
                        slot,
                        digest,
                        zip_bytes=archive_size,
                        require_noindex=require_noindex,
                        attempts=5,
                        retry_delay=2.0,
                        sleep=sleep,
                    )
                return {
                    "status": "already_published",
                    "slot": slot,
                    "sha256": digest,
                    "release": release_name,
                    "files": len(entries),
                }

        marker = {
            "schema": 1,
            "slot": slot,
            "sha256": digest,
            "zipBytes": archive_size,
        }
        marker_bytes = (
            json.dumps(marker, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")

        def upload_batch(batch: list[zipfile.ZipInfo]) -> int:
            if batch[0].file_size > SINGLE_UPLOAD_THRESHOLD:
                info = batch[0]
                return upload_single(info.filename, _content_type(info.filename), archive.read(info))
            payload = {
                "files": [
                    {
                        "path": info.filename,
                        "contentType": _content_type(info.filename),
                        "base64": base64.b64encode(archive.read(info)).decode("ascii"),
                    }
                    for info in batch
                ]
            }
            resp = _request_with_retry(
                session,
                "POST",
                f"{base_url}/batch/{release_name}",
                headers=auth_headers,
                json_body=payload,
                timeout=timeout,
                sleep=sleep,
            )
            if resp.status_code != 200:
                raise AltarePublishError(
                    f"batch upload failed (HTTP {resp.status_code}): {resp.text[:200]}"
                )
            return len(batch)

        def upload_single(rel_path: str, ctype: str, raw: bytes) -> int:
            encoded = quote(rel_path, safe="/")
            headers = {**auth_headers, "Content-Type": ctype}
            resp = _request_with_retry(
                session,
                "PUT",
                f"{base_url}/object/{release_name}/{encoded}",
                headers=headers,
                data=raw,
                timeout=timeout,
                sleep=sleep,
            )
            if resp.status_code != 200:
                raise AltarePublishError(
                    f"object upload {rel_path} failed (HTTP {resp.status_code}): {resp.text[:200]}"
                )
            return 1

        uploaded_files = 0
        workers = max(1, workers)
        with zipfile.ZipFile(archive_path) as archive, ThreadPoolExecutor(workers) as executor:
            pending = set()
            for batch in _upload_batches(entries):
                pending.add(executor.submit(upload_batch, batch))
                if len(pending) >= workers:
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    uploaded_files += sum(f.result() for f in done)
            uploaded_files += sum(f.result() for f in pending)

        if static_pub._hash_file(archive_path) != digest:
            raise AltarePublishError("source ZIP changed during upload")
        uploaded_files += upload_single(
            static_pub.VERSION_NAME, "application/json; charset=utf-8", marker_bytes)

        activate_payload = {
            "schema": 1,
            "release": release_name,
            "slot": slot,
            "sha256": digest,
            "zipBytes": archive_size,
        }
        activate_resp = _request_with_retry(
            session,
            "POST",
            f"{base_url}/activate",
            headers=auth_headers,
            json_body=activate_payload,
            timeout=timeout,
            sleep=sleep,
        )
        if activate_resp.status_code != 200:
            raise AltarePublishError(
                f"release activation failed (HTTP {activate_resp.status_code}): "
                f"{activate_resp.text[:200]}"
            )
        status = (activate_resp.json() or {}).get("status", "published")

        if target_readback:
            readback.verify_readback(
                target_readback,
                slot,
                digest,
                zip_bytes=archive_size,
                require_noindex=require_noindex,
                attempts=5,
                retry_delay=2.0,
                sleep=sleep,
            )

        return {
            "status": status,
            "slot": slot,
            "sha256": digest,
            "release": release_name,
            "files": uploaded_files,
        }
    finally:
        if own_session:
            session.close()


def publish_site_dir_to_altare(
    site_dir: str | Path,
    slot: str | None = None,
    *,
    staging_noindex: bool = False,
    publish_url: str | None = None,
    publish_token: str | None = None,
    readback_url: str | None = None,
    require_noindex: bool = False,
    workers: int = DEFAULT_WORKERS,
    timeout: float = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    resolved_slot = (
        slot.strip()
        if isinstance(slot, str) and slot.strip()
        else slot_id_for_time(datetime.now(timezone.utc))
    )
    # A paused uploader rejects /current before it can accept any files.
    # Avoid archiving the entire site on that explicit response. Transient
    # errors still go through the ordinary authenticated retry/readback path.
    base = _normalize_url(publish_url if publish_url is not None
                          else os.environ.get(PUBLISH_URL_ENV, ""), PUBLISH_URL_ENV)
    token = publish_token if publish_token is not None else os.environ.get(PUBLISH_TOKEN_ENV, "")
    if isinstance(token, str) and len(token.strip()) >= 32:
        try:
            response = (session or requests).request(
                "GET", f"{base}/current", headers={"Authorization": f"Bearer {token.strip()}"},
                timeout=min(5, timeout), allow_redirects=False)
            if response.status_code == 402:
                raise AltarePublishError("GET /current failed (HTTP 402): mirror paused before packaging")
        except requests.RequestException:
            pass
    with tempfile.TemporaryDirectory(prefix="skytical-altare-mirror-") as tmp:
        archive_path = Path(tmp) / "site.zip"
        digest, _, _ = backup_producer.package_audited_site(
            Path(site_dir), archive_path, staging_noindex=staging_noindex
        )
        return publish_to_altare(
            resolved_slot,
            archive_path,
            digest,
            publish_url=publish_url,
            publish_token=publish_token,
            readback_url=readback_url,
            require_noindex=require_noindex,
            workers=workers,
            timeout=timeout,
            session=session,
            sleep=sleep,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slot", nargs="?", help="UTC :45 publication slot, e.g. 2026-12-10T08:45Z")
    parser.add_argument("path", nargs="?", type=Path, help="audited public ZIP path")
    parser.add_argument("sha256", nargs="?", help="expected lowercase SHA-256 digest")
    parser.add_argument(
        "--from-site",
        type=Path,
        default=None,
        help="package a built site directory and publish it to Altare",
    )
    parser.add_argument(
        "--slot",
        dest="slot_opt",
        default=None,
        help="UTC :45 slot when using --from-site (defaults to current UTC :45 slot)",
    )
    parser.add_argument("--publish-url", default=None, help="override SKYTICAL_ALTARE_PUBLISH_URL")
    parser.add_argument("--readback-url", default=None, help="override SKYTICAL_NEWS_BACKUP_READBACK_URL")
    parser.add_argument(
        "--require-noindex",
        action="store_true",
        help="require staging robots.txt Disallow: / during readback",
    )
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="parallel upload workers")
    options = parser.parse_args(argv)
    try:
        if options.from_site is not None:
            result = publish_site_dir_to_altare(
                options.from_site,
                options.slot_opt or options.slot,
                publish_url=options.publish_url,
                readback_url=options.readback_url,
                require_noindex=options.require_noindex,
                workers=options.workers,
            )
        else:
            if not options.slot or options.path is None or not options.sha256:
                parser.error("slot, path, and sha256 are required unless --from-site is provided")
            result = publish_to_altare(
                options.slot,
                options.path,
                options.sha256,
                publish_url=options.publish_url,
                readback_url=options.readback_url,
                require_noindex=options.require_noindex,
                workers=options.workers,
            )
    except (
        AltarePublishError,
        backup_producer.BackupProductionError,
        readback.ReadbackError,
        ValueError,
        OSError,
        zipfile.BadZipFile,
    ) as exc:
        print(f"altare backup publisher failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"{result['status']} altare release={result['release']} "
        f"slot={result['slot']} sha256={result['sha256']} files={result['files']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
