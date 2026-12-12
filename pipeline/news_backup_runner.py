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
import re
import signal
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from news_run_lock import GitRefRunLock, LeaseBusy, LockError, SlotAlreadyClaimed
from news_run_lock import PublicationBusy, slot_id_for_time, validate_slot


REPOSITORY = "nnneeeooo-nnneeeooo/SKYTICAL"
ENABLE_REF = "refs/heads/automation/news-backup-enabled"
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


def activation_ref_enabled(root: Path) -> bool:
    """Read the shared opt-in ref through Git, without the Actions API."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    command = [
        "git", "-C", str(root), "ls-remote", "--exit-code", "--heads",
        "origin", ENABLE_REF,
    ]
    try:
        result = subprocess.run(
            command, env=env, text=True, timeout=15,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise LockError("activation ref lookup timed out") from exc
    except OSError as exc:
        raise LockError("activation ref lookup could not start") from exc

    if result.returncode == 2 and not result.stdout.strip():
        return False
    if result.returncode != 0:
        # Keep transport diagnostics private; they can include remote details.
        raise LockError(f"activation ref lookup failed (exit {result.returncode})")
    lines = result.stdout.splitlines()
    if len(lines) != 1:
        raise LockError("activation ref response is invalid")
    fields = lines[0].split()
    if (len(fields) != 2 or fields[1] != ENABLE_REF
            or not re.fullmatch(r"[0-9a-f]{40,64}", fields[0])):
        raise LockError("activation ref response is invalid")
    return True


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
    # Git is the shared switch for the external tick and GitHub hourly. A
    # missing ref disables this writer; transport failures stop before claim.
    if not activation_ref_enabled(root):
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
        except LeaseBusy:
            return "already claimed"
        except SlotAlreadyClaimed:
            if not archive.is_file() or not lock.retryable_publication(slot, role):
                return "already claimed"
            retry_slot = slot
    if retry_slot is None:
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
    try:
        lock.begin_publish(slot, role, expected_digest=digest)
    except PublicationBusy:
        return "publication in progress"
    try:
        run_program([str(publisher), slot, str(archive), digest], 10 * 60, root)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        # The child has exited. A later tick may replay this digest only.
        lock.publish_failed(slot, role)
        raise
    lock.advance(slot, role, "published", artifact_sha256=digest)
    return "published"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=GRACE, nargs="?")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--producer", type=Path)
    parser.add_argument("--publisher", type=Path)
    parser.add_argument("--retry-publication", metavar="UTC_SLOT")
    parser.add_argument("--check-activation", action="store_true")
    options = parser.parse_args()
    if options.check_activation:
        try:
            enabled = activation_ref_enabled(options.root.resolve())
            print("enabled" if enabled else "disabled")
            return 0 if enabled else 2
        except (LockError, OSError, subprocess.SubprocessError) as exc:
            print(f"news backup: {exc}", file=sys.stderr)
            return 1
    if (options.role is None or options.artifacts is None
            or options.producer is None or options.publisher is None):
        parser.error("role, --artifacts, --producer and --publisher are required")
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
