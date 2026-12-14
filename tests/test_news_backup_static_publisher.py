"""Offline and local-HTTP tests for the static news release publisher."""
from __future__ import annotations

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import urllib.request
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "pipeline" / "news_backup_static_publisher.py"
sys.path.insert(0, str(ROOT / "pipeline"))
import news_backup_static_publisher as publisher


def make_zip(path: Path, entries: dict[str, bytes] | None = None) -> Path:
    entries = entries or {
        "index.html": b"<!doctype html><title>Reviewed preview</title>",
        "en/index.html": b"<html lang='en'>preview</html>",
        "zh/index.html": "<html lang='zh-Hant-TW'>預覽</html>".encode("utf-8"),
        "feed.xml": b"<rss><channel><title>ZH feed</title></channel></rss>",
        "en/feed.xml": b"<rss><channel><title>EN feed</title></channel></rss>",
        "assets/site.css": b"body{color:#123}",
        "assets/site.woff2": b"font-data",
        "site.webmanifest": b'{"name":"SKYTICAL"}',
        ".nojekyll": b"",
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return path


def archive_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def invoke(root: Path, slot: str, archive: Path, digest: str | None = None):
    env = os.environ.copy()
    env[publisher.STATIC_ROOT_ENV] = str(root)
    return subprocess.run(
        [sys.executable, str(SCRIPT), slot, str(archive), digest or archive_digest(archive)],
        capture_output=True, text=True, env=env, timeout=30,
    )


def require_directory_symlink(tmp_path: Path) -> None:
    target = tmp_path / "symlink-probe-target"
    link = tmp_path / "symlink-probe"
    target.mkdir()
    try:
        os.symlink(target.name, link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        target.rmdir()
        pytest.skip(f"directory symlinks unavailable; run this test on Linux: {exc}")
    else:
        link.unlink()
        target.rmdir()


def current_target(root: Path) -> str:
    current = root / "current"
    assert current.is_symlink()
    return os.readlink(current).replace("\\", "/")


def release_paths(root: Path) -> set[str]:
    return {path.name for path in (root / "releases").iterdir()}


def test_runner_command_is_executable_on_linux():
    if os.name == "nt":
        pytest.skip("Windows does not expose the POSIX executable mode used by the Linux runner")
    assert os.access(SCRIPT, os.X_OK)


def test_local_http_reads_extracted_preview_routes_and_version(tmp_path):
    archive = make_zip(tmp_path / "reviewed.zip")
    digest = archive_digest(archive)
    slot = "2026-12-09T12:45Z"
    entries = publisher._validate_archive(archive)
    release = tmp_path / "release"
    release.mkdir()
    publisher._extract_archive(archive, entries, release, slot, digest, archive.stat().st_size)

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(QuietHandler, directory=str(release))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        expected = {
            "/": b"<!doctype html><title>Reviewed preview</title>",
            "/en/": b"<html lang='en'>preview</html>",
            "/feed.xml": b"<rss><channel><title>ZH feed</title></channel></rss>",
            "/en/feed.xml": b"<rss><channel><title>EN feed</title></channel></rss>",
        }
        for route, content in expected.items():
            with urllib.request.urlopen(base + route, timeout=5) as response:
                assert response.status == 200
                assert response.read() == content
        with urllib.request.urlopen(base + f"/{publisher.VERSION_NAME}", timeout=5) as response:
            marker = json.loads(response.read().decode("utf-8"))
            assert response.status == 200
        assert marker == {
            "schema": 1, "slot": slot, "sha256": digest, "zipBytes": archive.stat().st_size
        }
        assert (release / "assets/site.woff2").read_bytes() == b"font-data"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

def test_digest_slot_and_release_root_are_checked_before_switch(tmp_path):
    root = tmp_path / "release-root"
    root.mkdir()
    archive = make_zip(tmp_path / "reviewed.zip")
    slot = "2026-12-09T12:45Z"

    bad_digest = invoke(root, slot, archive, "0" * 64)
    assert bad_digest.returncode == 1
    assert "SHA-256" in bad_digest.stderr
    assert not (root / "current").exists()

    bad_slot = invoke(root, "2026-12-09T12:30Z", archive)
    assert bad_slot.returncode == 1
    assert "UTC :45" in bad_slot.stderr

    inside_root = make_zip(root / "already-public.zip")
    escaped_source = invoke(root, slot, inside_root)
    assert escaped_source.returncode == 1
    assert "outside the release root" in escaped_source.stderr


@pytest.mark.parametrize(
    "member",
    [
        "../outside.html",
        "/absolute.html",
        r"assets\windows-path.css",
        "admin/index.html",
        "u/index.html",
        "m/index.html",
        "internal/raw.json",
        "data/pending.json",
        "private/secret.json",
        ".env",
        ".git/config",
        "assets/copilot.js",
        "assets/traffic-dashboard-app.html",
        "assets/usage-report.js",
        "googleabcdef123456.html",
        "assets/CON.txt",
        "news-backup-version.json",
    ],
)
def test_private_or_unsafe_zip_paths_are_rejected(tmp_path, member):
    root = tmp_path / "release-root"
    root.mkdir()
    archive = make_zip(tmp_path / "unsafe.zip", {member: b"not for publication"})
    result = invoke(root, "2026-12-09T12:45Z", archive)
    assert result.returncode == 1, result.stdout
    assert not (root / "current").exists()


def test_zip_symlinks_duplicate_paths_and_corrupt_archives_are_rejected(tmp_path):
    root = tmp_path / "release-root"
    root.mkdir()
    linked = tmp_path / "linked.zip"
    with zipfile.ZipFile(linked, "w") as archive:
        info = zipfile.ZipInfo("assets/escape")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "../outside")
    result = invoke(root, "2026-12-09T12:45Z", linked)
    assert result.returncode == 1
    assert "links and special files" in result.stderr

    duplicate = tmp_path / "duplicate.zip"
    with zipfile.ZipFile(duplicate, "w") as archive:
        archive.writestr("en/index.html", b"one")
        archive.writestr("EN/INDEX.HTML", b"two")
    duplicate_result = invoke(root, "2026-12-09T12:45Z", duplicate)
    assert duplicate_result.returncode == 1
    assert "case-colliding" in duplicate_result.stderr

    corrupt = tmp_path / "corrupt.zip"
    corrupt.write_bytes(b"PK\x03\x04 not a complete archive")
    broken = invoke(root, "2026-12-09T12:45Z", corrupt)
    assert broken.returncode == 1
    assert "corrupt" in broken.stderr or "not a plain ZIP" in broken.stderr
    assert not (root / "current").exists()


def test_same_version_retry_and_stale_slots_never_roll_back_even_when_release_remains(tmp_path):
    require_directory_symlink(tmp_path)
    root = tmp_path / "release-root"
    root.mkdir()
    first_archive = make_zip(tmp_path / "first.zip", {"index.html": b"first"})
    second_archive = make_zip(tmp_path / "second.zip", {"index.html": b"second"})
    third_archive = make_zip(tmp_path / "third.zip", {"index.html": b"third"})

    assert invoke(root, "2026-12-09T12:45Z", first_archive).returncode == 0
    first_target = current_target(root)
    first_retry = invoke(root, "2026-12-09T12:45Z", first_archive)
    assert first_retry.returncode == 0, first_retry.stderr
    assert "already_published" in first_retry.stdout
    assert current_target(root) == first_target

    assert invoke(root, "2026-12-09T13:45Z", second_archive).returncode == 0
    second_target = current_target(root)
    assert first_target in ("releases/" + name for name in release_paths(root))

    # The prior release is retained, but a stale retry must not claim success/live status.
    stale_previous = invoke(root, "2026-12-09T12:45Z", first_archive)
    assert stale_previous.returncode == 1
    assert "stale slot" in stale_previous.stderr
    assert current_target(root) == second_target

    assert invoke(root, "2026-12-09T14:45Z", third_archive).returncode == 0
    third_target = current_target(root)
    assert third_target.startswith("releases/20261209T1445Z-")
    assert len(release_paths(root)) == 2
    assert "20261209T1345Z-" + archive_digest(second_archive) in release_paths(root)
    assert "20261209T1245Z-" + archive_digest(first_archive) not in release_paths(root)
    assert not list((root / "releases").rglob("*.zip"))

    stale_deleted = invoke(root, "2026-12-09T12:45Z", first_archive)
    assert stale_deleted.returncode == 1
    assert "stale slot" in stale_deleted.stderr
    assert current_target(root) == third_target

    current_retry = invoke(root, "2026-12-09T14:45Z", third_archive)
    assert current_retry.returncode == 0, current_retry.stderr
    assert "already_published" in current_retry.stdout
    assert current_target(root) == third_target
    assert len(release_paths(root)) == 2


def test_current_slot_rejects_replacement_with_different_zip(tmp_path):
    require_directory_symlink(tmp_path)
    root = tmp_path / "release-root"
    root.mkdir()
    slot = "2026-12-09T12:45Z"
    original = make_zip(tmp_path / "original.zip", {"index.html": b"approved"})
    changed = make_zip(tmp_path / "changed.zip", {"index.html": b"changed"})
    assert invoke(root, slot, original).returncode == 0
    target = current_target(root)

    result = invoke(root, slot, changed)
    assert result.returncode == 1
    assert "different bytes" in result.stderr
    assert current_target(root) == target


def test_failed_switch_keeps_active_release_and_retry_activates_prepared_release(tmp_path, monkeypatch):
    require_directory_symlink(tmp_path)
    root = tmp_path / "release-root"
    root.mkdir()
    monkeypatch.setenv(publisher.STATIC_ROOT_ENV, str(root))
    old_archive = make_zip(tmp_path / "old.zip", {"index.html": b"old"})
    new_archive = make_zip(tmp_path / "new.zip", {"index.html": b"new"})
    old_digest = archive_digest(old_archive)
    new_digest = archive_digest(new_archive)
    publisher.publish("2026-12-09T12:45Z", old_archive, old_digest)
    old_target = current_target(root)

    original_switch = publisher._switch_current

    def fail_switch(_root: Path, _release_name: str) -> None:
        raise OSError("injected atomic-switch failure")

    monkeypatch.setattr(publisher, "_switch_current", fail_switch)
    with pytest.raises(OSError, match="injected"):
        publisher.publish("2026-12-09T13:45Z", new_archive, new_digest)
    assert current_target(root) == old_target
    assert list((root / "releases").glob("20261209T1345Z-*"))

    monkeypatch.setattr(publisher, "_switch_current", original_switch)
    result = publisher.publish("2026-12-09T13:45Z", new_archive, new_digest)
    assert result["status"] == "published"
    assert current_target(root).startswith("releases/20261209T1345Z-")
    assert len(release_paths(root)) == 2


def test_stale_release_cleanup_refuses_unverified_tree_and_keeps_current(tmp_path, monkeypatch):
    require_directory_symlink(tmp_path)
    root = tmp_path / "release-root"
    root.mkdir()
    monkeypatch.setenv(publisher.STATIC_ROOT_ENV, str(root))
    first = make_zip(tmp_path / "first.zip", {"index.html": b"first", "assets/a.css": b"a"})
    second = make_zip(tmp_path / "second.zip", {"index.html": b"second"})
    third = make_zip(tmp_path / "third.zip", {"index.html": b"third"})
    publisher.publish("2026-12-09T12:45Z", first, archive_digest(first))
    publisher.publish("2026-12-09T13:45Z", second, archive_digest(second))
    current_before = current_target(root)
    stale_name = "20261209T1245Z-" + archive_digest(first)
    stale_dir = root / "releases" / stale_name / "assets"
    outside = tmp_path / "outside.txt"
    outside.write_text("preserve", encoding="utf-8")
    os.symlink(outside, stale_dir / "external-link")

    with pytest.raises(publisher.PublishError, match="release tree contains a link"):
        publisher.publish("2026-12-09T14:45Z", third, archive_digest(third))
    assert current_target(root) == current_before
    assert outside.read_text(encoding="utf-8") == "preserve"

    (stale_dir / "external-link").unlink()
    result = publisher.publish("2026-12-09T14:45Z", third, archive_digest(third))
    assert result["status"] == "published"
    assert current_target(root).startswith("releases/20261209T1445Z-")
    assert len(release_paths(root)) == 2


def test_local_http_serves_home_bilingual_feed_and_active_version(tmp_path):
    require_directory_symlink(tmp_path)
    root = tmp_path / "release-root"
    root.mkdir()
    archive = make_zip(tmp_path / "reviewed.zip")
    slot = "2026-12-09T12:45Z"
    published = invoke(root, slot, archive)
    assert published.returncode == 0, published.stderr
    target = current_target(root)
    marker = json.loads(
        (root / "current" / publisher.VERSION_NAME).read_text(encoding="utf-8")
    )
    assert marker["slot"] == slot
    assert marker["sha256"] == archive_digest(archive)

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    document_root = root / "current"
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(QuietHandler, directory=str(document_root))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        expected = {
            "/": b"<!doctype html><title>Reviewed preview</title>",
            "/en/": b"<html lang='en'>preview</html>",
            "/feed.xml": b"<rss><channel><title>ZH feed</title></channel></rss>",
            "/en/feed.xml": b"<rss><channel><title>EN feed</title></channel></rss>",
        }
        for route, content in expected.items():
            with urllib.request.urlopen(base + route, timeout=5) as response:
                assert response.status == 200
                assert response.read() == content
        with urllib.request.urlopen(base + f"/{publisher.VERSION_NAME}", timeout=5) as response:
            served_marker = json.loads(response.read().decode("utf-8"))
            assert response.status == 200
        assert served_marker["slot"] == slot
        assert served_marker["sha256"] == archive_digest(archive)
        assert current_target(root) == target
        assert not list((root / "releases").rglob("*.zip"))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
