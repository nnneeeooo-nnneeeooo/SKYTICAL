"""Command entry point for a model-free Muse or dot scheduler on Linux.

The installed producer runs the site's editorial checks and persists the news
data before returning a closed, audited archive. The publisher accepts that
archive and its SHA-256 and returns only after confirming the remote version.
Both executables and the artifact directory are operator-owned. Nothing is
installed or scheduled by this module.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from news_run_lock import GitRefRunLock, LeaseBusy, LockError, SlotAlreadyClaimed
from news_run_lock import slot_id_for_time, validate_slot


REPOSITORY = "nnneeeooo-nnneeeooo/SKYTICAL"
GRACE = {"muse": timedelta(minutes=5), "dot": timedelta(minutes=10)}


def run_program(arguments: list[str], timeout: int, root: Path) -> None:
    # Models may be launched by a child of the producer. Bound the whole group
    # well within the 90-minute lease so a later slot cannot overlap it.
    process = subprocess.Popen(arguments, cwd=root, start_new_session=True)
    try:
        if process.wait(timeout=timeout):
            raise RuntimeError("installed backup command failed")
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def verify_origin(root: Path) -> None:
    for options in ([], ["--push"]):
        remote = subprocess.check_output(
            ["git", "-C", str(root), "remote", "get-url", *options, "--all", "origin"],
            text=True, timeout=10,
        ).strip()
        if len(remote.splitlines()) != 1:
            raise ValueError("one canonical Git endpoint is required")
        if remote.startswith("git@github.com:"):
            remote = "ssh://git@github.com/" + remote.split(":", 1)[1]
        url = urlsplit(remote)
        if (url.scheme not in {"https", "ssh"}
                or url.hostname not in {"github.com", "ssh.github.com"}
                or url.path.removesuffix(".git") != "/" + REPOSITORY):
            raise ValueError("origin must point to the production SKYTICAL repository")


def archive_digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise ValueError("missing completed news archive")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tick(role: str, root: Path, artifacts: Path, producer: Path, publisher: Path,
         retry_slot: str | None = None) -> str:
    if os.environ.get("AVWIRE_NEWS_BACKUP_ENABLED") != "true":
        return "disabled"
    now = datetime.now(timezone.utc)
    slot = retry_slot or slot_id_for_time(now)
    start = validate_slot(slot)
    if retry_slot is None and now - start < GRACE[role]:
        return "waiting"
    verify_origin(root)
    # Require the same switch the production hourly workflow reads. An HTTP
    # error, missing credential or missing variable must stop before claiming.
    flag = subprocess.check_output([
        "gh", "variable", "get", "SKYTICAL_FALLBACK_ENABLED", "--repo", REPOSITORY,
    ], text=True, timeout=15).strip()
    if flag != "true":
        return "disabled"
    if os.name != "posix":
        raise RuntimeError("the scheduler requires POSIX process groups")
    if not artifacts.is_dir() or not os.access(artifacts, os.W_OK):
        raise ValueError("a writable persistent artifact directory is required")
    for executable in ([publisher] if retry_slot else [producer, publisher]):
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError("the installed backup command is unavailable")
    archive = artifacts / (start.strftime("%Y%m%dT%H%MZ") + ".zip")
    lock = GitRefRunLock.from_repository(root)
    if retry_slot is None:
        try:
            lock.claim(slot, role, now=now)
        except (LeaseBusy, SlotAlreadyClaimed):
            return "already claimed"
        try:
            if archive.exists():
                raise ValueError("archive path already exists")
            run_program([str(producer), slot, str(archive)], 55 * 60, root)
            digest = archive_digest(archive)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            # The child group has ended. Keep this slot spent, free the next one.
            lock.advance(slot, role, "failed")
            raise
        lock.advance(slot, role, "models_complete")
        lock.advance(slot, role, "artifact_ready", artifact_sha256=digest)
    # A publication-only retry can only send the artifact already recorded.
    digest = archive_digest(archive)
    lock.begin_publish(slot, role, expected_digest=digest)
    run_program([str(publisher), slot, str(archive), digest], 10 * 60, root)
    lock.advance(slot, role, "published", artifact_sha256=digest)
    return "published"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=GRACE)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--producer", type=Path, required=True)
    parser.add_argument("--publisher", type=Path, required=True)
    parser.add_argument("--retry-publication", metavar="UTC_SLOT")
    options = parser.parse_args()
    try:
        print(tick(options.role, options.root.resolve(), options.artifacts.resolve(),
                   options.producer.resolve(), options.publisher.resolve(),
                   options.retry_publication))
        return 0
    except (ValueError, LockError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"news backup: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
