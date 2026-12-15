"""Atomic cross-host news-run lease backed by one compare-and-swap Git ref.

The lock branch contains only state.json. Mutations replace that one ref with
--force-with-lease against the exact observed object id; races fail closed.
No code in this module calls a model, publisher, or GitHub API.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

DEFAULT_BRANCH = "automation/news-backup-lock"
STATE_PATH = "state.json"
LEASE_DURATION = timedelta(minutes=90)
SLOT_HISTORY = timedelta(days=30)
MAX_SLOT_AGE = timedelta(hours=6)
PHASES = {
    "model_started", "models_complete", "artifact_ready", "publishing",
    "published", "failed", "interrupted",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
OBJECT_ID_RE = re.compile(r"^[0-9a-f]{40,64}$")
OWNER_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
SLOT_FORMAT = "%Y-%m-%dT%H:%MZ"


class LockError(RuntimeError):
    """Lock state or backend could not be safely used."""


class SlotAlreadyClaimed(LockError):
    """This scheduled slot already started; model dispatch must not repeat."""


class LeaseBusy(LockError):
    """Another slot owns the global runner lease."""


class LeaseLost(LockError):
    """The slot or owner is no longer the current active lease."""


class PublicationBusy(LockError):
    """Another publisher currently owns the artifact publication lease."""


class InvalidTransition(LockError):
    """A requested state transition would make recovery unsafe."""


@dataclass(frozen=True)
class ClaimResult:
    slot: str
    owner: str
    phase: str
    lease_expires_utc: str


def _utc(value: datetime | None = None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError("timestamps must include a timezone")
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _utc(value).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise LockError("lock state contains an invalid timestamp") from exc
    if result.tzinfo is None:
        raise LockError("lock state timestamps must include a timezone")
    return result.astimezone(timezone.utc)


def validate_slot(slot: str) -> datetime:
    try:
        parsed = datetime.strptime(slot, SLOT_FORMAT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError) as exc:
        raise ValueError("slot must use YYYY-MM-DDTHH:45Z in UTC") from exc
    if parsed.minute != 45:
        raise ValueError("slot must use the UTC :45 boundary")
    return parsed


def slot_id_for_time(value: datetime) -> str:
    """Return the latest UTC :45 slot at or before the supplied time."""
    moment = _utc(value)
    hour = moment.replace(minute=0, second=0, microsecond=0)
    selected = (hour + timedelta(minutes=45)
                if moment.minute >= 45 else hour - timedelta(minutes=15))
    return selected.strftime(SLOT_FORMAT)


def _at_time(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("--at must be an ISO-8601 timestamp with timezone") from exc
    if result.tzinfo is None:
        raise ValueError("--at must include a timezone")
    return result.astimezone(timezone.utc)


def slot_now(at: datetime | None = None) -> str:
    return slot_id_for_time(at or datetime.now(timezone.utc))


def _empty_state() -> dict:
    return {"schemaVersion": 1, "revisionNonce": "", "active": None, "slots": {}}


def _validate_state(state: object) -> dict:
    if (not isinstance(state, dict) or state.get("schemaVersion") != 1
            or not isinstance(state.get("revisionNonce"), str)
            or not isinstance(state.get("slots"), dict)):
        raise LockError("shared lock state is invalid")
    active = state.get("active")
    if active is not None:
        if (not isinstance(active, dict)
                or active.get("phase") not in PHASES
                or not isinstance(active.get("slot"), str)
                or not isinstance(active.get("owner"), str)):
            raise LockError("shared active lease is invalid")
        validate_slot(active["slot"])
        _parse_iso(active.get("leaseExpiresUtc", ""))
    for slot, record in state["slots"].items():
        validate_slot(slot)
        if (not isinstance(record, dict) or record.get("phase") not in PHASES
                or not isinstance(record.get("owner"), str)):
            raise LockError("shared slot history is invalid")
        if record.get("artifactSha256") is not None and not SHA256_RE.fullmatch(
                str(record["artifactSha256"])):
            raise LockError("shared artifact digest is invalid")
    return state


class GitRefRunLock:
    """One global active lease and a bounded per-slot replay ledger."""

    def __init__(self, remote: str, branch: str = DEFAULT_BRANCH,
                 lease_duration: timedelta = LEASE_DURATION,
                 *, config_paths: tuple[str | Path, ...] = (),
                 before_push: Callable[[], None] | None = None):
        if not branch.startswith("automation/") or ".." in branch:
            raise ValueError("lock ref must be under automation/")
        if lease_duration <= timedelta(0):
            raise ValueError("lease duration must be positive")
        self.remote = remote
        self.branch = branch
        self.ref = f"refs/heads/{branch}"
        self.lease_duration = lease_duration
        self.config_paths = tuple(Path(value).resolve() for value in config_paths)
        # Test hook only; production callers leave this unset.
        self._before_push = before_push

    @classmethod
    def from_repository(cls, root: str | Path = ".",
                        branch: str = DEFAULT_BRANCH) -> "GitRefRunLock":
        result = cls._run_git(
            ["git", "-C", str(Path(root).resolve()),
             "remote", "get-url", "origin"],
            operation="read origin",
        )
        remote = result.stdout.strip()
        if not remote:
            raise LockError("repository origin is empty")
        root = Path(root).resolve()
        config_paths = []
        for flag in ("--git-common-dir", "--git-dir"):
            result = cls._run_git(
                ["git", "-C", str(root), "rev-parse", flag],
                operation="locate repository config",
            )
            git_dir = Path(result.stdout.strip())
            if not git_dir.is_absolute():
                git_dir = root / git_dir
            for name in ("config", "config.worktree"):
                candidate = (git_dir / name).resolve()
                if candidate.is_file() and candidate not in config_paths:
                    config_paths.append(candidate)
        return cls(remote, branch=branch, config_paths=tuple(config_paths))

    @staticmethod
    def _run_git(args: list[str], *, cwd: str | Path | None = None,
                 operation: str, check: bool = True,
                 include_paths: tuple[Path, ...] = ()) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        command = list(args)
        if include_paths:
            # Include checkout config only for transport commands so local
            # checkout settings such as core.worktree never affect this repo.
            command = ["git"]
            for config in include_paths:
                command.extend(["-c", f"include.path={config}"])
            command.extend(args[1:])
        try:
            result = subprocess.run(
                command, cwd=cwd, env=env, text=True, timeout=20,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise LockError(f"git {operation} timed out") from exc
        except OSError as exc:
            raise LockError(f"git {operation} could not start") from exc
        if check and result.returncode:
            # Never echo stderr: a credential helper or remote URL may contain
            # authentication material.
            raise LockError(f"git {operation} failed (exit {result.returncode})")
        return result

    def _clone(self, directory: Path) -> Path:
        # Never clone the large main repository. An empty repo fetches only the
        # one small lock ref. Checkout auth config is included only on transport
        # commands, so core.worktree cannot redirect local index operations.
        checkout = directory / "repo"
        checkout.mkdir()
        self._run_git(
            ["git", "init", "--quiet", str(checkout)],
            operation="initialize lock backend",
        )
        self._run_git(
            ["git", "remote", "add", "origin", self.remote],
            cwd=checkout, operation="configure lock remote",
        )
        return checkout

    def _read_remote(self, checkout: Path) -> tuple[str | None, dict]:
        listed = self._run_git(
            ["git", "ls-remote", "--heads", "origin", self.ref],
            cwd=checkout, operation="read lock ref",
            include_paths=self.config_paths,
        ).stdout.strip()
        expected = None
        if listed:
            fields = listed.split()
            if len(fields) != 2 or fields[1] != self.ref or not OBJECT_ID_RE.fullmatch(fields[0]):
                raise LockError("lock ref response is invalid")
            expected = fields[0]
            self._run_git(
                ["git", "fetch", "--quiet", "--depth=1", "origin",
                 f"+{self.ref}:refs/remotes/origin/news-lock-state"],
                cwd=checkout, operation="fetch lock state",
                include_paths=self.config_paths,
            )
            tree = self._run_git(
                ["git", "ls-tree", "-r", "--name-only",
                 "refs/remotes/origin/news-lock-state"],
                cwd=checkout, operation="inspect lock tree",
            ).stdout.splitlines()
            if tree != [STATE_PATH]:
                raise LockError("lock ref must contain only state.json")
            raw = self._run_git(
                ["git", "show", f"refs/remotes/origin/news-lock-state:{STATE_PATH}"],
                cwd=checkout, operation="read lock state",
            ).stdout
            try:
                state = _validate_state(json.loads(raw))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise LockError("shared lock state is unreadable") from exc
        else:
            state = _empty_state()
        return expected, state

    def _write_remote(self, checkout: Path, expected: str | None,
                      state: dict) -> None:
        # Unique contents make simultaneous same-owner CAS commits differ.
        state["revisionNonce"] = secrets.token_hex(16)
        payload = json.dumps(
            state, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ) + "\n"
        (checkout / STATE_PATH).write_text(payload, encoding="utf-8")
        self._run_git(
            ["git", "checkout", "--quiet", "--orphan", "news-lock-update"],
            cwd=checkout, operation="prepare lock commit",
        )
        self._run_git(
            ["git", "add", "--", STATE_PATH],
            cwd=checkout, operation="stage lock state",
        )
        self._run_git(
            ["git", "-c", "user.name=SKYTICAL news run lock",
             "-c", "user.email=news-run-lock@users.noreply.github.com",
             "commit", "--quiet", "-m", "update shared news run lock"],
            cwd=checkout, operation="commit lock state",
        )
        if self._before_push:
            self._before_push()
        expected_value = expected or ""
        lease = f"--force-with-lease={self.ref}:{expected_value}"
        self._run_git(
            ["git", "push", "--quiet", lease, "origin", f"HEAD:{self.ref}"],
            cwd=checkout, operation="compare-and-swap lock ref",
            include_paths=self.config_paths,
        )

    def _mutate(self, mutation: Callable[[dict, datetime], object],
                now: datetime | None = None):
        moment = _utc(now)
        with tempfile.TemporaryDirectory(prefix="skytical-news-lock-") as temp:
            checkout = self._clone(Path(temp))
            expected, state = self._read_remote(checkout)
            result = mutation(state, moment)
            _validate_state(state)
            self._write_remote(checkout, expected, state)
            return result

    def _read(self) -> dict:
        with tempfile.TemporaryDirectory(prefix="skytical-news-lock-") as temp:
            checkout = self._clone(Path(temp))
            _, state = self._read_remote(checkout)
            return state

    def claim(self, slot: str, owner: str, *,
              now: datetime | None = None) -> ClaimResult:
        """Claim the global lease before any model request.

        A previously claimed slot is always rejected, including for the same
        owner. A failed or interrupted model run is never blindly redispatched.
        """
        slot_time = validate_slot(slot)
        if not OWNER_RE.fullmatch(owner or ""):
            raise ValueError("owner must be 1-128 safe identifier characters")
        moment = _utc(now)
        age = moment - slot_time
        if age > MAX_SLOT_AGE or age < timedelta(0):
            raise ValueError("slot is outside the allowed dispatch window")

        def change(state: dict, current: datetime) -> ClaimResult:
            slots = state["slots"]
            if slot in slots:
                raise SlotAlreadyClaimed("slot was already claimed; do not redispatch")
            cutoff = current - SLOT_HISTORY
            for old_slot in list(slots):
                if validate_slot(old_slot) < cutoff:
                    del slots[old_slot]
            if any(validate_slot(recorded_slot) > slot_time for recorded_slot in slots):
                raise InvalidTransition(
                    "cannot claim an older slot after a newer slot was recorded"
                )
            active = state.get("active")
            if active:
                expires = _parse_iso(active["leaseExpiresUtc"])
                if expires > current:
                    raise LeaseBusy(
                        f"global lease is active for slot {active['slot']}"
                    )
                previous = slots.get(active["slot"])
                if previous:
                    previous["phase"] = "interrupted"
                    previous["updatedUtc"] = _iso(current)
                    previous["interruptedAfterLeaseExpiry"] = True
                state["active"] = None

            expires = current + self.lease_duration
            record = {
                "owner": owner,
                "phase": "model_started",
                "claimedUtc": _iso(current),
                "updatedUtc": _iso(current),
                "leaseExpiresUtc": _iso(expires),
                "artifactSha256": None,
            }
            slots[slot] = record.copy()
            state["active"] = {"slot": slot, **record}
            return ClaimResult(slot, owner, "model_started", _iso(expires))

        return self._mutate(change, moment)

    def _active_for(self, state: dict, slot: str, owner: str,
                    moment: datetime, *,
                    allow_expired: bool = False) -> tuple[dict, dict]:
        validate_slot(slot)
        active = state.get("active")
        record = state["slots"].get(slot)
        if (not active or active.get("slot") != slot
                or active.get("owner") != owner or not record
                or record.get("owner") != owner):
            raise LeaseLost("slot is not the current owner's active lease")
        if not allow_expired and _parse_iso(active["leaseExpiresUtc"]) <= moment:
            raise LeaseLost("slot lease expired; the model stage cannot be resumed")
        return active, record

    def _failed_from_phases(self) -> set[str]:
        return {"model_started", "models_complete"}

    def _allow_expired_failure(self) -> bool:
        return False

    def advance(self, slot: str, owner: str, phase: str, *,
                artifact_sha256: str | None = None,
                now: datetime | None = None) -> dict:
        """Advance a successful stage; never repeats a model call."""
        if phase not in {"models_complete", "artifact_ready", "published", "failed"}:
            raise ValueError("unsupported run phase")
        if artifact_sha256 is not None and not SHA256_RE.fullmatch(artifact_sha256):
            raise ValueError("artifact_sha256 must be a SHA-256 hex digest")
        moment = _utc(now)

        def change(state: dict, current: datetime) -> dict:
            record = state["slots"].get(slot)
            active = state.get("active")
            # Safe idempotency for transition writes after a lost response.
            if (record and record.get("owner") == owner
                    and record.get("phase") == phase):
                if phase != "artifact_ready" or record.get(
                        "artifactSha256") == artifact_sha256:
                    return record.copy()
            active, record = self._active_for(
                state,
                slot,
                owner,
                current,
                allow_expired=phase == "failed" and self._allow_expired_failure(),
            )
            current_phase = active["phase"]
            allowed = {
                "models_complete": {"model_started"},
                "artifact_ready": {"models_complete"},
                "published": {"publishing"},
                "failed": self._failed_from_phases(),
            }
            if current_phase not in allowed[phase]:
                raise InvalidTransition(
                    f"cannot change phase from {current_phase} to {phase}"
                )
            if phase == "artifact_ready" and not artifact_sha256:
                raise ValueError("artifact_ready requires an artifact digest")
            if phase == "published" and artifact_sha256 is not None:
                if artifact_sha256 != record.get("artifactSha256"):
                    raise InvalidTransition("published artifact digest changed")
            record["phase"] = phase
            record["updatedUtc"] = _iso(current)
            active["phase"] = phase
            active["updatedUtc"] = _iso(current)
            if phase == "artifact_ready":
                record["artifactSha256"] = artifact_sha256
                active["artifactSha256"] = artifact_sha256
            if phase in {"models_complete", "artifact_ready"}:
                expires = current + self.lease_duration
                record["leaseExpiresUtc"] = _iso(expires)
                active["leaseExpiresUtc"] = _iso(expires)
            if phase in {"published", "failed"}:
                state["active"] = None
            return record.copy()

        return self._mutate(change, moment)

    def renew(self, slot: str, owner: str, *,
              now: datetime | None = None) -> str:
        """Renew a live runner heartbeat; expired leases cannot be revived."""
        moment = _utc(now)

        def change(state: dict, current: datetime) -> str:
            active, record = self._active_for(state, slot, owner, current)
            expires = current + self.lease_duration
            active["leaseExpiresUtc"] = _iso(expires)
            active["updatedUtc"] = _iso(current)
            record["leaseExpiresUtc"] = _iso(expires)
            record["updatedUtc"] = _iso(current)
            return _iso(expires)

        return self._mutate(change, moment)

    def begin_publish(self, slot: str, owner: str, *,
                      expected_digest: str | None = None,
                      now: datetime | None = None) -> str:
        """Acquire publish lease and return only the stored artifact digest."""
        if expected_digest is not None and not SHA256_RE.fullmatch(expected_digest):
            raise ValueError("expected_digest must be a SHA-256 hex digest")
        moment = _utc(now)

        def change(state: dict, current: datetime) -> str:
            active = state.get("active")
            record = state["slots"].get(slot)
            if (not active or active.get("slot") != slot
                    or active.get("owner") != owner or not record
                    or record.get("owner") != owner):
                raise LeaseLost("artifact is not the active owner's slot")
            phase = active["phase"]
            expires = _parse_iso(active["leaseExpiresUtc"])
            if phase == "publishing" and expires > current:
                raise PublicationBusy("another publish attempt holds the lease")
            if phase not in {"artifact_ready", "publishing"}:
                raise InvalidTransition("only the stored artifact can be published")
            digest = record.get("artifactSha256")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                raise LockError("stored artifact digest is invalid")
            if expected_digest is not None and expected_digest != digest:
                raise InvalidTransition("expected artifact digest does not match stored artifact")
            # An expired publish attempt can be retried only by the same slot
            # owner and with this unchanged digest.
            new_expiry = current + self.lease_duration
            active["phase"] = record["phase"] = "publishing"
            active["updatedUtc"] = record["updatedUtc"] = _iso(current)
            active["leaseExpiresUtc"] = record["leaseExpiresUtc"] = _iso(new_expiry)
            return digest

        return self._mutate(change, moment)

    def publish_failed(self, slot: str, owner: str, *,
                       now: datetime | None = None) -> str:
        """Release a failed publish attempt while preserving its exact artifact."""
        moment = _utc(now)

        def change(state: dict, current: datetime) -> str:
            active = state.get("active")
            record = state["slots"].get(slot)
            if (not active or active.get("slot") != slot
                    or active.get("owner") != owner or not record
                    or record.get("owner") != owner):
                raise LeaseLost("failed publish no longer owns the global lease")
            if active.get("phase") == "artifact_ready":
                return str(record.get("artifactSha256") or "")
            if active.get("phase") != "publishing":
                raise InvalidTransition("only a publishing slot can fail publication")
            digest = record.get("artifactSha256")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                raise LockError("stored artifact digest is invalid")
            expires = current + self.lease_duration
            active["phase"] = record["phase"] = "artifact_ready"
            active["updatedUtc"] = record["updatedUtc"] = _iso(current)
            active["leaseExpiresUtc"] = record["leaseExpiresUtc"] = _iso(expires)
            return digest

        return self._mutate(change, moment)

    def assert_publishable(self, slot: str, owner: str, *,
                           now: datetime | None = None) -> str:
        """Read-only check for the same active slot and persisted artifact."""
        moment = _utc(now)
        state = self._read()
        active, record = self._active_for(state, slot, owner, moment)
        if active["phase"] not in {"artifact_ready", "publishing"}:
            raise InvalidTransition("slot has no verified publish artifact")
        digest = record.get("artifactSha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise LockError("stored artifact digest is invalid")
        return digest

    def retryable_publication(self, slot: str, owner: str) -> bool:
        """The owner can resume an audited artifact after its publisher stops."""
        active = self._read().get("active")
        if not active or active["slot"] != slot or active["owner"] != owner:
            return False
        return (active["phase"] == "artifact_ready"
                or (active["phase"] == "publishing"
                    and _parse_iso(active["leaseExpiresUtc"]) <= _utc()))

    def status(self) -> dict:
        state = self._read()
        active = state.get("active")
        if not active:
            return {"active": None, "slotCount": len(state["slots"])}
        return {
            "active": {
                "slot": active["slot"],
                "phase": active["phase"],
                "leaseExpiresUtc": active["leaseExpiresUtc"],
                "artifactSha256": active.get("artifactSha256"),
            },
            "slotCount": len(state["slots"]),
        }


class OutageRunLock(GitRefRunLock):
    """Host-local lease stored under artifacts and serialized with flock."""

    def __init__(self, artifacts: str | Path,
                 lease_duration: timedelta = LEASE_DURATION):
        super().__init__("local-outage-state", branch="automation/outage-lock",
                         lease_duration=lease_duration)
        self.state_path = Path(artifacts).resolve() / "outage-state.json"
        self.lock_path = self.state_path.with_suffix(".json.lock")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)

    def _failed_from_phases(self) -> set[str]:
        return super()._failed_from_phases() | {"artifact_ready"}

    def _allow_expired_failure(self) -> bool:
        return True

    def _locked_state(self, *, exclusive: bool,
                      mutation: Callable[[dict, datetime], object] | None = None,
                      now: datetime | None = None):
        with self.lock_path.open("a+") as lock_file:
            os.chmod(self.lock_path, 0o600)
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            try:
                try:
                    state = json.loads(self.state_path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    state = _empty_state()
                except (OSError, json.JSONDecodeError) as exc:
                    raise LockError("local outage state is invalid") from exc
                _validate_state(state)
                if mutation is None:
                    return state
                result = mutation(state, _utc(now))
                _validate_state(state)
                fd, temp_name = tempfile.mkstemp(
                    prefix=".outage-state-", dir=self.state_path.parent,
                )
                temp_path = Path(temp_name)
                try:
                    os.fchmod(fd, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                        stream.write(json.dumps(
                            state, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"),
                        ) + "\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temp_path, self.state_path)
                finally:
                    if temp_path.exists():
                        temp_path.unlink()
                return result
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _mutate(self, mutation: Callable[[dict, datetime], object],
                now: datetime | None = None):
        return self._locked_state(exclusive=True, mutation=mutation, now=now)

    def _read(self) -> dict:
        return self._locked_state(exclusive=False)


def _owner_from_env() -> str:
    value = os.environ.get("AVWIRE_NEWS_RUN_OWNER", "").strip()
    if value:
        return value
    if os.environ.get("GITHUB_ACTIONS") == "true":
        run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
        if run_id:
            return f"github-{run_id}"
    raise ValueError("a non-secret owner id is required")


def _mutation_gate() -> None:
    if (os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REF_NAME") == "main"):
        return
    if os.environ.get("AVWIRE_NEWS_BACKUP_ENABLED", "").lower() == "true":
        return
    raise LockError("external backup gate is disabled")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add_root(command):
        command.add_argument("--root", default="",
                             help="checkout whose origin/auth config backs the lock ref")
        return command

    slot = add_root(commands.add_parser("slot-now",
                                        help="print the latest UTC :45 slot"))
    slot.add_argument("--at", default="",
                      help="ISO-8601 timestamp; defaults to current UTC time")
    status = add_root(commands.add_parser("status",
                                          help="read the current shared lease"))
    claim = add_root(commands.add_parser("claim",
                                         help="claim the global model-run lease"))
    claim.add_argument("--slot", required=True)
    claim.add_argument("--owner", default="")
    advance = add_root(commands.add_parser("advance",
                                           help="advance a completed stage"))
    advance.add_argument("--slot", required=True)
    advance.add_argument("--owner", default="")
    advance.add_argument("--phase", required=True,
                         choices=("models_complete", "artifact_ready", "published", "failed"))
    advance.add_argument("--artifact-sha256", default="")
    renew = add_root(commands.add_parser("renew",
                                         help="renew a live runner heartbeat"))
    renew.add_argument("--slot", required=True)
    renew.add_argument("--owner", default="")
    begin = add_root(commands.add_parser("begin-publish",
                                         help="claim publication of stored artifact"))
    begin.add_argument("--slot", required=True)
    begin.add_argument("--owner", default="")
    begin.add_argument("--expected-digest", default="")
    failed = add_root(commands.add_parser("publish-failed",
                                          help="allow retry of the same artifact"))
    failed.add_argument("--slot", required=True)
    failed.add_argument("--owner", default="")
    check = add_root(commands.add_parser("assert-publishable",
                                         help="verify active artifact digest"))
    check.add_argument("--slot", required=True)
    check.add_argument("--owner", default="")

    args = parser.parse_args(argv)
    if args.command == "slot-now":
        print(slot_now(_at_time(args.at) if args.at else None))
        return 0
    try:
        root = (Path(args.root).resolve() if args.root
                else Path(__file__).resolve().parents[1])
        lock = GitRefRunLock.from_repository(root)
        if args.command == "status":
            print(json.dumps(lock.status(), ensure_ascii=False, sort_keys=True))
            return 0
        _mutation_gate()
        owner = getattr(args, "owner", "") or _owner_from_env()
        if args.command == "claim":
            result = lock.claim(args.slot, owner)
            print(json.dumps({
                "claimed": True, "slot": result.slot,
                "owner": result.owner, "phase": result.phase,
                "leaseExpiresUtc": result.lease_expires_utc,
            }, sort_keys=True))
            return 0
        if args.command == "advance":
            record = lock.advance(
                args.slot, owner, args.phase,
                artifact_sha256=args.artifact_sha256 or None,
            )
            print(json.dumps({"phase": record["phase"]}, sort_keys=True))
            return 0
        if args.command == "renew":
            print(json.dumps({"leaseExpiresUtc": lock.renew(args.slot, owner)}))
            return 0
        if args.command == "begin-publish":
            print(lock.begin_publish(
                args.slot, owner, expected_digest=args.expected_digest or None,
            ))
            return 0
        if args.command == "publish-failed":
            print(lock.publish_failed(args.slot, owner))
            return 0
        if args.command == "assert-publishable":
            print(lock.assert_publishable(args.slot, owner))
            return 0
    except SlotAlreadyClaimed as exc:
        print(f"news-run-lock: {exc}", file=sys.stderr)
        return 10
    except LeaseBusy as exc:
        print(f"news-run-lock: {exc}", file=sys.stderr)
        return 11
    except (LockError, ValueError) as exc:
        # Exception messages contain identifiers and error classes only;
        # backend stderr, URLs, credentials, and provider output are suppressed.
        print(f"news-run-lock: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
