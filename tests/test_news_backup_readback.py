"""Verify live HTTP readback checks for published backup releases."""
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import news_backup_readback as readback
import news_backup_static_publisher as publisher

SLOT = "2026-12-10T06:45Z"


def _make_archive(path: Path, files: dict[str, bytes]) -> tuple[str, int]:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    raw = path.read_bytes()
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _serve_directory(directory: Path):
    handler = partial(SimpleHTTPRequestHandler, directory=str(directory))

    class QuietHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(directory), **kwargs)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _valid_site_files(*, noindex: bool = True) -> dict[str, bytes]:
    robots = b"User-agent: *\nDisallow: /\n" if noindex else b"User-agent: *\nAllow: /\n"
    return {
        "index.html": b"<!doctype html><html lang=\"zh-Hant\"><title>SKYTICAL</title></html>",
        "news/index.html": b"<!doctype html><html lang=\"zh-Hant\"><title>News</title></html>",
        "en/index.html": b"<!doctype html><html lang=\"en\"><title>SKYTICAL</title></html>",
        "en/news/index.html": b"<!doctype html><html lang=\"en\"><title>News</title></html>",
        "robots.txt": robots,
    }


def test_readback_verifies_real_published_static_root(tmp_path, monkeypatch):
    static_root = tmp_path / "www"
    static_root.mkdir()
    monkeypatch.setenv(publisher.STATIC_ROOT_ENV, str(static_root))

    archive = tmp_path / "20261210T0645Z.zip"
    digest, size = _make_archive(archive, _valid_site_files(noindex=True))
    result = publisher.publish(SLOT, archive, digest)
    assert result["status"] == "published"

    server, base_url = _serve_directory(static_root / "current")
    try:
        verified = readback.verify_readback(
            base_url,
            SLOT,
            digest,
            zip_bytes=size,
            require_noindex=True,
            attempts=1,
        )
        assert verified.slot == SLOT
        assert verified.sha256 == digest
        assert verified.zip_bytes == size
        assert verified.pages_checked == 4
        assert verified.noindex_verified is True
        assert verified.private_denied is True
    finally:
        server.shutdown()
        server.server_close()


def test_readback_rejects_mismatched_digest():
    good_digest = "a" * 64
    wrong_digest = "b" * 64
    marker = (
        f'{{"schema":1,"slot":"{SLOT}","sha256":"{wrong_digest}","zipBytes":123}}'
    ).encode("utf-8")

    def fetcher(url, timeout, max_bytes):
        if url.endswith("/news-backup-version.json"):
            return 200, marker
        return 404, b""

    with pytest.raises(readback.ReadbackError, match="live sha256 mismatch"):
        readback.verify_readback(
            "https://staging.example.invalid",
            SLOT,
            good_digest,
            attempts=1,
            fetcher=fetcher,
        )


def test_readback_retries_until_edge_catches_up():
    digest = "c" * 64
    stale_digest = "d" * 64
    calls = {"marker": 0}
    sleeps = []

    def fetcher(url, timeout, max_bytes):
        if url.endswith("/news-backup-version.json"):
            calls["marker"] += 1
            active = stale_digest if calls["marker"] == 1 else digest
            return 200, (
                f'{{"schema":1,"slot":"{SLOT}","sha256":"{active}","zipBytes":500}}'
            ).encode("utf-8")
        if url.endswith("/admin/") or url.endswith("/data/paid-budget.json"):
            return 404, b""
        if url.endswith("/en/") or url.endswith("/en/news/"):
            return 200, b'<html lang="en">SKYTICAL</html>'
        if url.endswith("/") or url.endswith("/news/"):
            return 200, b'<html lang="zh-Hant">SKYTICAL</html>'
        return 404, b""

    verified = readback.verify_readback(
        "https://staging.example.invalid/",
        SLOT,
        digest,
        zip_bytes=500,
        attempts=2,
        retry_delay=0.5,
        fetcher=fetcher,
        sleep=sleeps.append,
    )
    assert verified.sha256 == digest
    assert calls["marker"] == 2
    assert sleeps == [0.5]


def test_readback_rejects_exposed_private_path_or_secret_leak():
    digest = "e" * 64
    marker = (
        f'{{"schema":1,"slot":"{SLOT}","sha256":"{digest}","zipBytes":100}}'
    ).encode("utf-8")

    def exposed_private(url, timeout, max_bytes):
        if url.endswith("/news-backup-version.json"):
            return 200, marker
        if url.endswith("/en/") or url.endswith("/en/news/"):
            return 200, b'<html lang="en">SKYTICAL</html>'
        if url.endswith("/") or url.endswith("/news/"):
            return 200, b'<html lang="zh-Hant">SKYTICAL</html>'
        if url.endswith("/admin/"):
            return 200, b"admin panel"
        return 404, b""

    with pytest.raises(readback.ReadbackError, match="private path /admin/"):
        readback.verify_readback(
            "https://staging.example.invalid",
            SLOT,
            digest,
            attempts=1,
            fetcher=exposed_private,
        )

    def leaked_reasoning(url, timeout, max_bytes):
        if url.endswith("/news-backup-version.json"):
            return 200, marker
        if url.endswith("/"):
            return 200, b'<html lang="zh-Hant"><think>internal</think></html>'
        return 404, b""

    with pytest.raises(readback.ReadbackError, match="sensitive or reasoning"):
        readback.verify_readback(
            "https://staging.example.invalid",
            SLOT,
            digest,
            attempts=1,
            fetcher=leaked_reasoning,
        )


def test_readback_rejects_missing_noindex_on_staging():
    digest = "f" * 64
    marker = (
        f'{{"schema":1,"slot":"{SLOT}","sha256":"{digest}","zipBytes":100}}'
    ).encode("utf-8")

    def fetcher(url, timeout, max_bytes):
        if url.endswith("/news-backup-version.json"):
            return 200, marker
        if url.endswith("/robots.txt"):
            return 200, b"User-agent: *\nAllow: /\n"
        if url.endswith("/en/") or url.endswith("/en/news/"):
            return 200, b'<html lang="en">SKYTICAL</html>'
        if url.endswith("/") or url.endswith("/news/"):
            return 200, b'<html lang="zh-Hant">SKYTICAL</html>'
        return 404, b""

    with pytest.raises(readback.ReadbackError, match="disallow all crawling"):
        readback.verify_readback(
            "https://staging.example.invalid",
            SLOT,
            digest,
            require_noindex=True,
            attempts=1,
            fetcher=fetcher,
        )


def test_readback_rejects_credentials_in_url():
    with pytest.raises(readback.ReadbackError, match="embed credentials"):
        readback.normalize_base_url("https://user:pass@staging.example.invalid")
