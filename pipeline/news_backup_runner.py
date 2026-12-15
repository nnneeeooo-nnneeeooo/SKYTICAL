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

import requests

from news_run_lock import GitRefRunLock, OutageRunLock, LeaseBusy, LockError, SlotAlreadyClaimed
from news_run_lock import PublicationBusy, slot_id_for_time, validate_slot


REPOSITORY = "nnneeeooo-nnneeeooo/SKYTICAL"
ENABLE_REF = "refs/heads/automation/news-backup-enabled"
PUBLISH_URL_ENV = "SKYTICAL_ALTARE_PUBLISH_URL"
PUBLISH_TOKEN_ENV = "SKYTICAL_ALTARE_PUBLISH_TOKEN"
OUTAGE_WRITER_ENV = "SKYTICAL_OUTAGE_WRITER"
OUTAGE_BUNDLE_MAX_BYTES = 20 * 1024 * 1024
SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
GRACE = {
    "muse": timedelta(minutes=5),
    "dot": timedelta(minutes=10),
    "altare": timedelta(minutes=25),
}


def run_program(arguments: list[str], timeout: int, root: Path,
                env: dict[str, str] | None = None) -> None:
    # Models may be launched by a child of the producer. Bound the whole group
    # well within the 90-minute lease so a later slot cannot overlap it.
    process = subprocess.Popen(arguments, cwd=root, env=env, start_new_session=True)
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


def github_reachable(root: Path) -> bool:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-remote", "--heads", "origin", "refs/heads/main"],
            env=env, text=True, timeout=20,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        result = None
    if result is not None and result.returncode == 0:
        return True
    try:
        response = requests.get("https://api.github.com/", timeout=10)
    except requests.RequestException:
        return False
    if response.status_code < 500:
        raise LockError("GitHub partially reachable; refusing outage mode")
    return False


def _publish_headers() -> tuple[str, dict[str, str]]:
    base_url = os.environ.get(PUBLISH_URL_ENV, "").strip().rstrip("/")
    token = os.environ.get(PUBLISH_TOKEN_ENV, "").strip()
    parsed = urlsplit(base_url)
    if (parsed.scheme not in {"https", "http"} or not parsed.netloc
            or parsed.username or parsed.password or len(token) < 32):
        raise LockError("Altare publisher URL or token is not configured")
    return base_url, {"Authorization": f"Bearer {token}"}


def outage_activation_enabled() -> bool:
    base_url, headers = _publish_headers()
    try:
        response = requests.get(
            f"{base_url}/flag/news-backup-enabled", headers=headers, timeout=10,
        )
    except requests.RequestException as exc:
        raise LockError("Altare activation lookup failed") from exc
    if response.status_code == 404:
        return False
    if response.status_code != 200 or response.text.strip() != "true":
        raise LockError(f"Altare activation lookup returned HTTP {response.status_code}")
    return True


def outage_release_already_published(slot: str) -> bool:
    base_url, headers = _publish_headers()
    try:
        response = requests.get(f"{base_url}/current", headers=headers, timeout=10)
    except requests.RequestException as exc:
        raise LockError("Altare current-release lookup failed") from exc
    if response.status_code != 200:
        raise LockError(f"Altare current-release lookup returned HTTP {response.status_code}")
    try:
        current = response.json().get("current")
    except (AttributeError, ValueError) as exc:
        raise LockError("Altare current-release response is invalid") from exc
    if current is None:
        return False
    if not isinstance(current, dict) or not isinstance(current.get("release"), str):
        raise LockError("Altare current-release response is invalid")
    match = re.match(r"^(\d{8}T\d{4}Z)-[0-9a-f]{64}$", current["release"])
    if not match:
        raise LockError("Altare current-release name is invalid")
    return match.group(1) >= validate_slot(slot).strftime("%Y%m%dT%H%MZ")


def _git_checked(root: Path, arguments: list[str]) -> subprocess.CompletedProcess:
    result = _git_result(root, arguments)
    if result.returncode:
        raise LockError("GitHub checkout synchronization failed")
    return result


def _git_result(root: Path, arguments: list[str]) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *arguments], env=env, text=True, timeout=60,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise LockError("GitHub checkout synchronization failed") from exc
    return result


def _local_ahead_count(root: Path) -> int:
    result = _git_checked(root, ["rev-list", "--count", "origin/main..HEAD"])
    try:
        return int(result.stdout.strip())
    except ValueError as exc:
        raise LockError("local Git backlog count is invalid") from exc


def _outage_json(path: str) -> dict | None:
    base_url, headers = _publish_headers()
    try:
        response = requests.get(f"{base_url}{path}", headers=headers, timeout=20)
    except requests.RequestException as exc:
        raise LockError("Altare outage backlog lookup failed") from exc
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise LockError(f"Altare outage backlog lookup returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except (ValueError, requests.RequestException) as exc:
        raise LockError("Altare outage backlog response is invalid") from exc
    if not isinstance(payload, dict):
        raise LockError("Altare outage backlog response is invalid")
    return payload


def _valid_commit_sha(value: object) -> bool:
    return isinstance(value, str) and SHA1_RE.fullmatch(value) is not None


def _sync_reachable_outage_checkout(root: Path, artifacts: Path) -> str:
    _git_checked(root, ["fetch", "origin", "main"])
    ahead = _local_ahead_count(root)
    if ahead == 0:
        status = _git_checked(root, ["status", "--porcelain"])
        if status.stdout.strip():
            raise LockError("repository checkout must be clean before GitHub fast-forward")
        _git_checked(root, ["merge", "--ff-only", "origin/main"])
        return "github reachable"

    head = _git_checked(root, ["rev-parse", "HEAD"]).stdout.strip()
    if not _valid_commit_sha(head):
        raise LockError("local outage backlog head is invalid")
    ack = _outage_json("/outage/bundle-ack")
    if ack is not None:
        ack_head, merged = ack.get("head"), ack.get("merged")
        if not _valid_commit_sha(ack_head) or not _valid_commit_sha(merged):
            raise LockError("Altare outage acknowledgement is invalid")
        if ack_head == head:
            ancestor = _git_result(
                root, ["merge-base", "--is-ancestor", merged, "origin/main"],
            )
            if ancestor.returncode == 0:
                status = _git_checked(root, ["status", "--porcelain"])
                if status.stdout.strip():
                    raise LockError("repository checkout must be clean before backlog reset")
                _git_checked(root, ["reset", "--hard", "origin/main"])
                return "backlog merged"
            if ancestor.returncode != 1:
                raise LockError("GitHub checkout synchronization failed")

    meta = _outage_json("/outage/bundle-meta")
    if meta is not None:
        meta_head = meta.get("head")
        if not _valid_commit_sha(meta_head):
            raise LockError("Altare outage bundle metadata is invalid")
        if meta_head == head:
            return "backlog pending"

    artifacts.mkdir(parents=True, exist_ok=True)
    bundle = artifacts / "outage-backlog.bundle"
    base = _git_checked(root, ["merge-base", "origin/main", "HEAD"]).stdout.strip()
    if not _valid_commit_sha(base):
        raise LockError("local outage backlog base is invalid")
    _git_checked(
        root,
        ["bundle", "create", str(bundle), "origin/main..HEAD"],
    )
    if bundle.stat().st_size > OUTAGE_BUNDLE_MAX_BYTES:
        raise LockError("outage backlog bundle exceeds 20 MiB")
    base_url, headers = _publish_headers()
    upload_headers = {
        **headers,
        "Content-Type": "application/octet-stream",
        "X-Outage-Head": head,
        "X-Outage-Base": base,
    }
    try:
        response = requests.put(
            f"{base_url}/outage/bundle",
            headers=upload_headers,
            data=bundle.read_bytes(),
            timeout=60,
        )
    except requests.RequestException as exc:
        raise LockError("Altare outage backlog upload failed") from exc
    if response.status_code != 200:
        raise LockError(f"Altare outage backlog upload returned HTTP {response.status_code}")
    return "backlog pending"


def _claim_produce_publish(
    role: str,
    root: Path,
    artifacts: Path,
    producer: Path,
    publisher: Path,
    slot: str,
    start: datetime,
    lock: GitRefRunLock,
    retry_slot: str | None,
    *,
    offline: bool,
) -> str:
    archive = artifacts / (start.strftime("%Y%m%dT%H%MZ") + ".zip")
    if retry_slot is None:
        try:
            lock.claim(slot, role, now=datetime.now(timezone.utc))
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
            arguments = [str(producer), slot, str(archive)]
            if offline:
                run_program(
                    arguments, 55 * 60, root,
                    env={**os.environ, "SKYTICAL_BACKUP_OFFLINE": "1"},
                )
            else:
                run_program(arguments, 55 * 60, root)
            digest = archive_digest(archive)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            lock.advance(slot, role, "failed")
            raise
        lock.advance(slot, role, "models_complete")
        lock.advance(slot, role, "artifact_ready", artifact_sha256=digest)
    digest = archive_digest(archive)
    try:
        lock.begin_publish(slot, role, expected_digest=digest)
    except PublicationBusy:
        return "publication in progress"
    try:
        run_program([str(publisher), slot, str(archive), digest], 10 * 60, root)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        if offline and retry_slot is not None:
            try:
                stale = outage_release_already_published(slot)
            except LockError:
                stale = False
            if stale:
                lock.publish_failed(slot, role)
                lock.advance(slot, role, "failed")
                return "stale publication retired"
        lock.publish_failed(slot, role)
        raise
    lock.advance(slot, role, "published", artifact_sha256=digest)
    return "published"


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
    outage_writer = os.environ.get(OUTAGE_WRITER_ENV) == "true"
    reachable = github_reachable(root)
    offline = not reachable
    if reachable:
        if outage_writer:
            return _sync_reachable_outage_checkout(root, artifacts)
        if not activation_ref_enabled(root):
            return "disabled"
    elif not outage_writer:
        return "github unreachable"
    elif not outage_activation_enabled():
        return "disabled"
    if os.name != "posix":
        raise RuntimeError("the scheduler requires POSIX process groups")
    if not artifacts.is_dir() or not os.access(artifacts, os.W_OK):
        raise ValueError("a writable persistent artifact directory is required")
    lock = OutageRunLock(artifacts) if offline else GitRefRunLock.from_repository(root)
    run_slot, run_start, run_retry_slot = slot, start, retry_slot
    if offline and retry_slot is None:
        active = lock.status().get("active")
        if isinstance(active, dict):
            pending_slot = active.get("slot")
            if (isinstance(pending_slot, str)
                    and lock.retryable_publication(pending_slot, role)):
                pending_start = validate_slot(pending_slot)
                pending_archive = artifacts / (
                    pending_start.strftime("%Y%m%dT%H%MZ") + ".zip"
                )
                if pending_archive.is_file():
                    if outage_release_already_published(pending_slot):
                        if active.get("phase") == "publishing":
                            lock.publish_failed(pending_slot, role)
                        lock.advance(pending_slot, role, "failed")
                    else:
                        run_slot, run_start, run_retry_slot = (
                            pending_slot, pending_start, pending_slot,
                        )
    if (offline and (retry_slot is not None or run_retry_slot is None)
            and outage_release_already_published(slot)):
        return "already published"
    for executable in ([publisher] if run_retry_slot else [producer, publisher]):
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError("the installed backup command is unavailable")
    result = _claim_produce_publish(
        role, root, artifacts, producer, publisher, run_slot, run_start, lock,
        run_retry_slot,
        offline=offline,
    )
    if result != "stale publication retired":
        return result
    if run_slot == slot or outage_release_already_published(slot):
        return "already published"
    if not producer.is_file() or not os.access(producer, os.X_OK):
        raise ValueError("the installed backup command is unavailable")
    return _claim_produce_publish(
        role, root, artifacts, producer, publisher, slot, start, lock, None,
        offline=offline,
    )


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
