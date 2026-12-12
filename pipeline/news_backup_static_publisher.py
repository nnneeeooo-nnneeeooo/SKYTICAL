#!/usr/bin/env python3
"""Publish an audited public ZIP as a versioned static-site release.

Set SKYTICAL_NEWS_BACKUP_STATIC_ROOT to a mounted storage root containing
releases/, .work/, and current. Configure the existing web server document
root as <root>/current. The input ZIP is validated, extracted privately, then
renamed into releases/; only the relative current symlink is switched.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tempfile
import uuid
import zipfile
import zlib

from news_run_lock import validate_slot


STATIC_ROOT_ENV = "SKYTICAL_NEWS_BACKUP_STATIC_ROOT"
RELEASES_NAME = "releases"
WORK_NAME = ".work"
CURRENT_NAME = "current"
VERSION_NAME = "news-backup-version.json"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RELEASE_RE = re.compile(r"^(?P<slot>\d{8}T\d{4}Z)-(?P<sha256>[0-9a-f]{64})$")
GOOGLE_VERIFY_RE = re.compile(r"google[a-f0-9]+\.html$", re.I)
MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_ZIP_ENTRIES = 100_000
PRIVATE_PATH_COMPONENTS = {
    ".agents", ".aws", ".codex", ".git", ".github", ".sites-work", ".venv",
    "admin", "backup", "data", "debug", "drafts", "internal", "m",
    "node_modules", "pending", "private", "raw", "secrets", "u", "venv",
    "__pycache__",
}
PRIVATE_FILE_NAMES = {
    "manual.js", "copilot.js", "copilot.css", "traffic-dashboard-app.html",
    "id_rsa", "id_ed25519", "credentials", "credentials.json",
}
PRIVATE_FILE_PREFIXES = ("admin", "manual", "copilot", "traffic-dashboard", "usage")
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class PublishError(RuntimeError):
    """The archive or release destination cannot be published safely."""


class PublishBusy(PublishError):
    """Another publisher owns the destination lock."""


def _is_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _slot_parts(slot: str) -> tuple[datetime, str]:
    moment = validate_slot(slot)
    return moment, moment.strftime("%Y%m%dT%H%MZ")


def _slot_from_compact(compact: str) -> tuple[datetime, str]:
    try:
        moment = datetime.strptime(compact, "%Y%m%dT%H%MZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError) as exc:
        raise PublishError("release path contains an invalid UTC slot") from exc
    if moment.minute != 45:
        raise PublishError("release path must use the UTC :45 boundary")
    return moment, moment.strftime("%Y-%m-%dT%H:%MZ")


def _release_name(compact_slot: str, digest: str) -> str:
    return f"{compact_slot}-{digest}"


def _is_private_member(parts: tuple[str, ...]) -> bool:
    lowered = tuple(part.casefold() for part in parts)
    if any(part in PRIVATE_PATH_COMPONENTS for part in lowered):
        return True
    filename = lowered[-1]
    if filename == ".nojekyll":
        return False
    if filename == ".env" or filename.startswith(".env."):
        return True
    if filename in PRIVATE_FILE_NAMES or GOOGLE_VERIFY_RE.fullmatch(filename):
        return True
    if filename.endswith((".pem", ".key", ".p12", ".pfx")):
        return True
    if lowered[0] == "assets" and filename.startswith(PRIVATE_FILE_PREFIXES):
        return True
    return False


def _validate_zip_member(info: zipfile.ZipInfo) -> tuple[tuple[str, ...], bool]:
    raw = info.filename
    is_directory = info.is_dir()
    name = raw[:-1] if is_directory else raw
    if (not name or len(name) > 1024 or name.startswith("/")
            or "\\" in name or "\x00" in name
            or any(ord(character) < 32 or ord(character) == 127 for character in name)):
        raise PublishError("ZIP contains an unsafe member path")

    parts = tuple(name.split("/"))
    if any(part in {"", ".", ".."} for part in parts):
        raise PublishError("ZIP contains a path traversal or ambiguous path")
    if any(":" in part or part.endswith((" ", ".")) for part in parts):
        raise PublishError("ZIP contains a non-portable member path")
    for part in parts:
        if part.split(".", 1)[0].upper() in WINDOWS_RESERVED_NAMES:
            raise PublishError("ZIP contains a reserved device path")
    if any(part.startswith(".") and part != ".well-known"
           and not (len(parts) == 1 and part == ".nojekyll")
           for part in parts):
        raise PublishError("ZIP contains a private or hidden member path")
    if _is_private_member(parts):
        raise PublishError("ZIP contains a private website path or asset")
    if len(parts) == 1 and parts[0].casefold() == VERSION_NAME.casefold():
        raise PublishError("ZIP reserves the root news-backup-version.json path")

    unix_mode = info.external_attr >> 16
    kind = stat.S_IFMT(unix_mode)
    if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise PublishError("ZIP links and special files are not publishable")
    if is_directory and kind not in (0, stat.S_IFDIR):
        raise PublishError("ZIP directory metadata is inconsistent")
    if not is_directory and kind == stat.S_IFDIR:
        raise PublishError("ZIP file metadata is inconsistent")
    if info.flag_bits & 0x1:
        raise PublishError("encrypted ZIP members are not publishable")
    if info.file_size < 0 or info.compress_size < 0:
        raise PublishError("ZIP member has an invalid size")

    return parts, is_directory


def _validate_archive(path: Path) -> list[zipfile.ZipInfo]:
    size = path.stat().st_size
    if size <= 0 or size > MAX_ARCHIVE_BYTES:
        raise PublishError("ZIP size is empty or exceeds the public archive limit")
    with path.open("rb") as stream:
        if stream.read(4) != b"PK\x03\x04":
            raise PublishError("source is not a plain ZIP archive")

    try:
        with zipfile.ZipFile(path, "r") as archive:
            entries = archive.infolist()
            if not entries or len(entries) > MAX_ZIP_ENTRIES:
                raise PublishError("ZIP has no files or too many entries")
            seen: set[str] = set()
            files: set[str] = set()
            total_uncompressed = 0
            has_file = False
            for info in entries:
                parts, is_directory = _validate_zip_member(info)
                key = "/".join(parts).casefold()
                if key in seen:
                    raise PublishError("ZIP contains duplicate or case-colliding paths")
                ancestors = ["/".join(parts[:index]).casefold()
                             for index in range(1, len(parts))]
                if any(ancestor in files for ancestor in ancestors):
                    raise PublishError("ZIP file path conflicts with a parent file")
                if not is_directory:
                    prefix = key + "/"
                    if any(existing.startswith(prefix) for existing in seen):
                        raise PublishError("ZIP file path conflicts with a child path")
                    files.add(key)
                    has_file = True
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                    raise PublishError("ZIP expands beyond the public archive limit")
                seen.add(key)
            if not has_file:
                raise PublishError("ZIP contains no public files")
            damaged_member = archive.testzip()
            if damaged_member is not None:
                raise PublishError("ZIP member failed its CRC check")
            return entries
    except PublishError:
        raise
    except (OSError, RuntimeError, EOFError, NotImplementedError,
            zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error) as exc:
        raise PublishError("source ZIP is corrupt or uses unsupported compression") from exc


def _static_root() -> Path:
    configured = os.environ.get(STATIC_ROOT_ENV, "").strip()
    if not configured:
        raise PublishError(f"{STATIC_ROOT_ENV} must point to the mounted release root")
    root = Path(configured).expanduser()
    if not root.is_absolute():
        raise PublishError(f"{STATIC_ROOT_ENV} must be an absolute path")
    if _is_link(root):
        raise PublishError("release root cannot be a symlink or junction")
    try:
        resolved = root.resolve(strict=True)
    except OSError as exc:
        raise PublishError("release root does not exist") from exc
    if not resolved.is_dir():
        raise PublishError("release root must be a directory")
    return resolved


def _ensure_directory(parent: Path, name: str, mode: int = 0o755) -> Path:
    path = parent / name
    if _is_link(path):
        raise PublishError(f"{name} cannot be a symlink or junction")
    if path.exists() and not path.is_dir():
        raise PublishError(f"{name} must be a directory")
    path.mkdir(mode=mode, exist_ok=True)
    os.chmod(path, mode)
    if _is_link(path):
        raise PublishError(f"{name} cannot be a symlink or junction")
    return path


@contextmanager
def _publisher_lock(path: Path):
    if _is_link(path):
        raise PublishError("publisher lock cannot be a symlink")
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise PublishError("cannot open publisher lock") from exc
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(descriptor, 0, os.SEEK_SET)
            try:
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError as exc:
                raise PublishBusy("another publisher is active") from exc
        else:
            import fcntl
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                raise PublishBusy("another publisher is active") from exc
        yield
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(descriptor)


def _sync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_tree(path: Path) -> None:
    if os.name == "nt":
        return
    directories = [path]
    directories.extend(item for item in path.rglob("*") if item.is_dir())
    for directory in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        _sync_directory(directory)


def _write_file(path: Path, content: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o644)
    with os.fdopen(descriptor, "wb") as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
    os.chmod(path, 0o644)


def _extract_archive(archive_path: Path, entries: list[zipfile.ZipInfo],
                     staging: Path, slot: str, digest: str, archive_size: int) -> None:
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            for info in entries:
                parts, is_directory = _validate_zip_member(info)
                destination = staging.joinpath(*parts)
                if is_directory:
                    if destination.exists() and not destination.is_dir():
                        raise PublishError("ZIP has conflicting file and directory paths")
                    destination.mkdir(mode=0o755, parents=True, exist_ok=True)
                    os.chmod(destination, 0o755)
                    continue

                destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                if destination.exists() or _is_link(destination):
                    raise PublishError("ZIP expands to duplicate output paths")
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                descriptor = os.open(destination, flags, 0o644)
                written = 0
                with archive.open(info, "r") as source, os.fdopen(descriptor, "wb") as output:
                    while True:
                        block = source.read(1024 * 1024)
                        if not block:
                            break
                        output.write(block)
                        written += len(block)
                    output.flush()
                    os.fsync(output.fileno())
                if written != info.file_size:
                    raise PublishError("ZIP member size changed during extraction")
                os.chmod(destination, 0o644)

        marker = {
            "schema": 1,
            "slot": slot,
            "sha256": digest,
            "zipBytes": archive_size,
        }
        marker_bytes = (json.dumps(marker, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":")) + "\n").encode("utf-8")
        _write_file(staging / VERSION_NAME, marker_bytes)
        os.chmod(staging, 0o755)
        _sync_tree(staging)
    except PublishError:
        raise
    except (OSError, RuntimeError, EOFError, NotImplementedError,
            zipfile.BadZipFile, zlib.error) as exc:
        raise PublishError("ZIP could not be safely extracted") from exc


def _read_release(releases: Path, release_name: str) -> dict:
    match = RELEASE_RE.fullmatch(release_name)
    if not match:
        raise PublishError("release directory has an invalid name")
    moment, slot = _slot_from_compact(match.group("slot"))
    digest = match.group("sha256")
    directory = releases / release_name
    if _is_link(directory) or not directory.is_dir():
        raise PublishError("release directory is missing or linked")
    marker_path = directory / VERSION_NAME
    if _is_link(marker_path) or not marker_path.is_file() or marker_path.stat().st_size > 4096:
        raise PublishError("release version marker is missing or unsafe")
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PublishError("release version marker cannot be read") from exc
    if (not isinstance(marker, dict)
            or set(marker) != {"schema", "slot", "sha256", "zipBytes"}
            or marker.get("schema") != 1
            or marker.get("slot") != slot
            or marker.get("sha256") != digest
            or type(marker.get("zipBytes")) is not int
            or marker["zipBytes"] <= 0):
        raise PublishError("release marker does not match its immutable release path")
    return {
        "name": release_name,
        "directory": directory,
        "moment": moment,
        "slot": slot,
        "sha256": digest,
        "zipBytes": marker["zipBytes"],
    }


def _scan_releases(releases: Path) -> dict[str, dict]:
    found = {}
    for path in releases.iterdir():
        if not RELEASE_RE.fullmatch(path.name):
            raise PublishError("releases directory contains an unexpected entry")
        if _is_link(path):
            raise PublishError("release entries cannot be symlinks")
        found[path.name] = _read_release(releases, path.name)
    return found


def _verify_release_tree(record: dict) -> None:
    directory = record["directory"]
    releases_root = directory.parent.resolve(strict=True)
    resolved = directory.resolve(strict=True)
    if resolved.parent != releases_root or resolved.name != record["name"]:
        raise PublishError("release cleanup path escaped the dedicated releases directory")
    for current_name, directory_names, file_names in os.walk(directory, followlinks=False):
        current = Path(current_name)
        if _is_link(current):
            raise PublishError("release tree contains a link")
        for name in directory_names + file_names:
            child = current / name
            if _is_link(child):
                raise PublishError("release tree contains a link")
            mode = child.lstat().st_mode
            if name in directory_names:
                if not stat.S_ISDIR(mode):
                    raise PublishError("release tree contains a non-directory entry")
            elif not stat.S_ISREG(mode):
                raise PublishError("release tree contains a special file")
            parts = child.relative_to(directory).parts
            lowered = tuple(part.casefold() for part in parts)
            if any(part in PRIVATE_PATH_COMPONENTS for part in lowered):
                raise PublishError("release tree contains a private path")
            if (any(part.startswith(".") and part != ".well-known"
                    and not (len(parts) == 1 and part == ".nojekyll")
                    for part in parts)
                    and parts != (VERSION_NAME,)):
                raise PublishError("release tree contains an unexpected hidden path")
            if _is_private_member(parts) and parts != (VERSION_NAME,):
                raise PublishError("release tree contains a private asset")


def _cleanup_plan(releases: Path, active_name: str) -> list[dict]:
    records = _scan_releases(releases)
    active = records.get(active_name)
    if active is None:
        raise PublishError("active release is missing from the validated release set")
    previous = max(
        (item for item in records.values() if item["moment"] < active["moment"]),
        key=lambda item: item["moment"],
        default=None,
    )
    keep = {active_name}
    if previous is not None:
        keep.add(previous["name"])
    stale = [item for name, item in records.items() if name not in keep]
    for item in stale:
        _verify_release_tree(item)
    return stale


def _cleanup_releases(releases: Path, stale: list[dict]) -> None:
    releases_root = releases.resolve(strict=True)
    for item in stale:
        directory = item["directory"]
        verified = _read_release(releases, item["name"])
        if verified["sha256"] != item["sha256"] or verified["slot"] != item["slot"]:
            raise PublishError("stale release changed after its ownership check")
        _verify_release_tree(verified)
        resolved = directory.resolve(strict=True)
        if directory.parent.resolve(strict=True) != releases_root or resolved.parent != releases_root:
            raise PublishError("stale release cleanup path escaped releases/")
        shutil.rmtree(directory)
    if stale:
        _sync_directory(releases)

def _read_current(root: Path, releases: Path) -> dict | None:
    current = root / CURRENT_NAME
    if not current.is_symlink():
        if current.exists() or _is_link(current):
            raise PublishError("current must be a relative directory symlink")
        return None
    target = os.readlink(current).replace("\\", "/")
    parts = PurePosixPath(target).parts
    if (PurePosixPath(target).is_absolute() or len(parts) != 2
            or parts[0] != RELEASES_NAME or parts[1] in {"", ".", ".."}):
        raise PublishError("current symlink must point inside releases/")
    release = _read_release(releases, parts[1])
    return release


def _extract_new_release(archive_path: Path, entries: list[zipfile.ZipInfo],
                         work: Path, releases: Path, release_name: str,
                         slot: str, digest: str, archive_size: int) -> dict:
    if work.stat().st_dev != releases.stat().st_dev:
        raise PublishError("private staging and releases must be on the same filesystem")
    stage = Path(tempfile.mkdtemp(prefix="publish-", dir=work))
    try:
        _extract_archive(archive_path, entries, stage, slot, digest, archive_size)
        if _hash_file(archive_path) != digest:
            raise PublishError("source ZIP changed during extraction")
        destination = releases / release_name
        if _is_link(destination) or destination.exists():
            raise PublishError("immutable release destination already exists")
        os.replace(stage, destination)
        _sync_directory(releases)
        return _read_release(releases, release_name)
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def _switch_current(root: Path, release_name: str) -> None:
    current = root / CURRENT_NAME
    if current.exists() and not current.is_symlink():
        raise PublishError("current must be a symlink before it can be switched")
    if current.is_symlink():
        _read_current(root, root / RELEASES_NAME)

    temporary = root / f".current-{uuid.uuid4().hex}"
    target = f"{RELEASES_NAME}/{release_name}"
    try:
        os.symlink(target, temporary, target_is_directory=True)
        os.replace(temporary, current)
        _sync_directory(root)
    finally:
        if temporary.is_symlink():
            temporary.unlink()


def publish(slot: str, archive_value: str | Path, digest: str) -> dict:
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        raise PublishError("sha256 must be 64 lowercase hexadecimal characters")
    slot_moment, compact_slot = _slot_parts(slot)
    root = _static_root()

    archive_path = Path(archive_value).expanduser()
    if _is_link(archive_path):
        raise PublishError("source ZIP cannot be a symlink")
    try:
        archive_path = archive_path.resolve(strict=True)
    except OSError as exc:
        raise PublishError("source ZIP does not exist") from exc
    if archive_path.suffix.casefold() != ".zip" or not archive_path.is_file():
        raise PublishError("source archive must be a regular .zip file")
    if archive_path.is_relative_to(root):
        raise PublishError("source ZIP must be outside the release root")
    archive_size = archive_path.stat().st_size
    if _hash_file(archive_path) != digest:
        raise PublishError("source ZIP SHA-256 does not match the requested digest")
    entries = _validate_archive(archive_path)

    releases = _ensure_directory(root, RELEASES_NAME)
    work = _ensure_directory(root, WORK_NAME, mode=0o700)
    root_device = root.stat().st_dev
    if releases.stat().st_dev != root_device or work.stat().st_dev != root_device:
        raise PublishError("current, releases, and private staging must share one filesystem")
    release_name = _release_name(compact_slot, digest)

    with _publisher_lock(root / ".publisher.lock"):
        current = _read_current(root, releases)
        existing_releases = _scan_releases(releases)
        same_slot = [
            release for release in existing_releases.values()
            if release["name"].startswith(compact_slot + "-")
        ]
        if any(release["sha256"] != digest for release in same_slot):
            raise PublishError("a published slot cannot be replaced with different bytes")

        existing = existing_releases.get(release_name)
        if existing is not None and existing["zipBytes"] != archive_size:
            raise PublishError("release marker does not match the supplied ZIP size")

        highest = max(existing_releases.values(), key=lambda item: item["moment"],
                      default=None)
        if current is not None and slot_moment < current["moment"]:
            raise PublishError("stale slot cannot replace a newer active release")
        if highest is not None and slot_moment < highest["moment"]:
            raise PublishError("stale slot cannot replace a newer published release")
        if current is not None and slot_moment == current["moment"]:
            if digest != current["sha256"]:
                raise PublishError("a published slot cannot be replaced with different bytes")
            if existing is None:
                raise PublishError("current symlink points to an untracked release")
            stale = _cleanup_plan(releases, current["name"])
            _cleanup_releases(releases, stale)
            return {
                "status": "already_published",
                "slot": slot,
                "sha256": digest,
                "release": release_name,
            }

        if existing is None:
            _extract_new_release(
                archive_path, entries, work, releases, release_name,
                slot, digest, archive_size,
            )

        stale = _cleanup_plan(releases, release_name)
        _switch_current(root, release_name)
        active = _read_current(root, releases)
        if active is None or active["name"] != release_name:
            raise PublishError("current symlink did not activate the requested release")
        _cleanup_releases(releases, stale)
        return {
            "status": "published",
            "slot": slot,
            "sha256": digest,
            "release": release_name,
        }

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slot", help="UTC :45 publication slot, e.g. 2026-12-09T12:45Z")
    parser.add_argument("path", type=Path, help="audited public ZIP path")
    parser.add_argument("sha256", help="expected lowercase SHA-256 digest")
    options = parser.parse_args(argv)
    try:
        result = publish(options.slot, options.path, options.sha256)
        print(f"{result['status']} current -> releases/{result['release']} "
              f"slot={result['slot']} sha256={result['sha256']}")
        return 0
    except (OSError, ValueError, PublishError, zipfile.BadZipFile) as exc:
        print(f"news backup publisher: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
