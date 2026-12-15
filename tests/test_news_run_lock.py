"""Race and recovery tests for the shared cross-host Git ref lock."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import news_run_lock as lockmod


UTC = timezone.utc
SLOT = datetime(2026, 12, 9, 12, 45, tzinfo=UTC)
NEXT_SLOT = SLOT + timedelta(hours=1)


def git(*args: str, cwd: Path | None = None, check: bool = True):
    return subprocess.run(
        ["git", *map(str, args)],
        cwd=cwd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=check,
        timeout=20,
    )


def make_remote(tmp_path: Path) -> Path:
    remote = tmp_path / "store.git"
    git("init", "--bare", "--quiet", str(remote))
    return remote


def make_nonempty_checkout(tmp_path: Path) -> tuple[Path, Path]:
    remote = make_remote(tmp_path)
    root = tmp_path / "source-checkout"
    git("init", "--quiet", "--initial-branch=main", str(root))
    git("-C", str(root), "config", "user.name", "Lock test")
    git("-C", str(root), "config", "user.email", "lock-test@example.invalid")
    (root / "main-sentinel.txt").write_text("main history stays separate\n", encoding="utf-8")
    git("-C", str(root), "add", "--", "main-sentinel.txt")
    git("-C", str(root), "commit", "--quiet", "-m", "seed non-empty main")
    git("-C", str(root), "remote", "add", "origin", str(remote))
    git("-C", str(root), "push", "--quiet", "-u", "origin", "main")
    return root, remote


def remote_head(remote: Path, branch: str = lockmod.DEFAULT_BRANCH) -> str | None:
    result = git("ls-remote", "--heads", str(remote), f"refs/heads/{branch}")
    line = result.stdout.strip()
    return line.split()[0] if line else None


def test_slot_floor_uses_only_current_or_previous_utc_45():
    cases = [
        ("2026-12-09T12:44:59+00:00", "2026-12-09T11:45Z"),
        ("2026-12-09T12:45:00+00:00", "2026-12-09T12:45Z"),
        ("2026-12-09T12:59:59+00:00", "2026-12-09T12:45Z"),
        ("2026-12-09T13:00:00+00:00", "2026-12-09T12:45Z"),
    ]
    for source, expected in cases:
        assert lockmod.slot_now(datetime.fromisoformat(source)) == expected


def test_slot_now_cli_accepts_at_and_root(capsys, tmp_path):
    assert lockmod.main([
        "slot-now", "--at", "2026-12-09T12:44:00+00:00",
        "--root", str(tmp_path),
    ]) == 0
    assert capsys.readouterr().out.strip() == "2026-12-09T11:45Z"


def test_claim_rejects_future_slot_and_late_older_slot(tmp_path):
    remote = make_remote(tmp_path)
    lock = lockmod.GitRefRunLock(str(remote))
    moment = datetime(2026, 12, 9, 13, 30, tzinfo=UTC)
    future_slot = lockmod.slot_id_for_time(moment + timedelta(minutes=20))
    with pytest.raises(ValueError, match="dispatch window"):
        lock.claim(future_slot, "future-run", now=moment)

    newer_slot = lockmod.slot_now(NEXT_SLOT)
    older_slot = lockmod.slot_now(SLOT)
    lock.claim(newer_slot, "newer-run", now=NEXT_SLOT)
    with pytest.raises(lockmod.InvalidTransition, match="older slot"):
        lock.claim(older_slot, "late-run", now=NEXT_SLOT)


def test_nonempty_checkout_is_not_cloned_or_modified(tmp_path, monkeypatch):
    root, remote = make_nonempty_checkout(tmp_path)
    lock = lockmod.GitRefRunLock.from_repository(root)
    observed_calls = []
    run_git = lockmod.GitRefRunLock._run_git

    def recording_run_git(args, **kwargs):
        observed_calls.append((
            kwargs.get("operation"),
            tuple(kwargs.get("include_paths", ())),
            tuple(args),
        ))
        return run_git(args, **kwargs)

    monkeypatch.setattr(
        lockmod.GitRefRunLock, "_run_git", staticmethod(recording_run_git),
    )
    lock.claim(lockmod.slot_now(SLOT), "altare-job-123", now=SLOT)

    assert git("-C", str(root), "status", "--porcelain").stdout == ""
    assert (root / "main-sentinel.txt").read_text(encoding="utf-8") == "main history stays separate\n"
    assert git("--git-dir", str(remote), "ls-tree", "-r", "--name-only",
               f"refs/heads/{lockmod.DEFAULT_BRANCH}").stdout.splitlines() == [
                   lockmod.STATE_PATH,
               ]
    lock_commit = git(
        "--git-dir", str(remote), "rev-list", "--parents", "-n", "1",
        f"refs/heads/{lockmod.DEFAULT_BRANCH}",
    ).stdout.split()
    assert len(lock_commit) == 1  # The lock history has no main-repository parent.
    main_tree = git("--git-dir", str(remote), "ls-tree", "-r", "--name-only",
                    "refs/heads/main").stdout.splitlines()
    assert main_tree == ["main-sentinel.txt"]

    transport_ops = {"read lock ref", "fetch lock state", "compare-and-swap lock ref"}
    for operation, includes, _ in observed_calls:
        if operation in transport_ops:
            assert root / ".git" / "config" in includes
        else:
            assert not includes
    assert not any("main-sentinel.txt" in args for _, _, args in observed_calls)


def _race_claims(remote: Path, owners: tuple[str, str], monkeypatch):
    # Pin commit dates so equal owner/time claims would make identical Git
    # commits without the per-write revision nonce.
    monkeypatch.setenv("GIT_AUTHOR_DATE", "@1796814000 +0000")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "@1796814000 +0000")
    barrier = Barrier(2, timeout=15)
    locks = [
        lockmod.GitRefRunLock(
            str(remote), before_push=lambda: barrier.wait(),
        )
        for _ in owners
    ]

    def try_claim(index: int):
        try:
            return locks[index].claim(
                lockmod.slot_now(SLOT), owners[index], now=SLOT,
            )
        except lockmod.LockError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(try_claim, range(2)))
    winners = [item for item in outcomes if isinstance(item, lockmod.ClaimResult)]
    failures = [item for item in outcomes if isinstance(item, lockmod.LockError)]
    assert len(winners) == 1
    assert len(failures) == 1
    assert remote_head(remote) is not None
    assert lockmod.GitRefRunLock(str(remote))._read()["active"]["owner"] == winners[0].owner
    return outcomes


def test_two_distinct_owners_cannot_claim_one_slot(tmp_path, monkeypatch):
    _race_claims(make_remote(tmp_path), ("muse-run-44", "dot-run-44"), monkeypatch)


def test_same_owner_same_timestamp_cas_still_has_one_winner(tmp_path, monkeypatch):
    _race_claims(make_remote(tmp_path), ("same-owner", "same-owner"), monkeypatch)


def test_failed_cas_can_be_retried_without_repeating_model_dispatch(tmp_path):
    remote = make_remote(tmp_path)
    failures_left = 1

    def fail_first_write():
        nonlocal failures_left
        if failures_left:
            failures_left -= 1
            raise lockmod.LockError("injected CAS transport failure")

    lock = lockmod.GitRefRunLock(str(remote), before_push=fail_first_write)
    model_calls = []

    def dispatch_once():
        result = lock.claim(lockmod.slot_now(SLOT), "muse-run-45", now=SLOT)
        model_calls.append(result.slot)

    with pytest.raises(lockmod.LockError, match="injected CAS"):
        dispatch_once()
    assert model_calls == []
    assert remote_head(remote) is None

    dispatch_once()
    assert model_calls == [lockmod.slot_now(SLOT)]
    with pytest.raises(lockmod.SlotAlreadyClaimed):
        dispatch_once()
    assert model_calls == [lockmod.slot_now(SLOT)]


def test_one_global_lease_blocks_next_slot_then_marks_old_slot_interrupted(tmp_path):
    remote = make_remote(tmp_path)
    lock = lockmod.GitRefRunLock(str(remote))
    lock.claim(lockmod.slot_now(SLOT), "muse-run-46", now=NEXT_SLOT)
    with pytest.raises(lockmod.LeaseBusy):
        lock.claim(lockmod.slot_now(NEXT_SLOT), "dot-run-46",
                   now=NEXT_SLOT + timedelta(minutes=5))

    after_expiry = NEXT_SLOT + timedelta(minutes=91)
    replacement = lock.claim(
        lockmod.slot_now(after_expiry), "dot-run-47", now=after_expiry,
    )
    assert replacement.phase == "model_started"
    state = lock._read()
    assert state["slots"][lockmod.slot_now(SLOT)]["phase"] == "interrupted"
    with pytest.raises(lockmod.SlotAlreadyClaimed):
        lock.claim(lockmod.slot_now(SLOT), "muse-run-46", now=after_expiry)


def test_renew_extends_only_a_live_lease_and_expiry_cannot_be_revived(tmp_path):
    remote = make_remote(tmp_path)
    lock = lockmod.GitRefRunLock(str(remote))
    slot = lockmod.slot_now(SLOT)
    lock.claim(slot, "dot-run-48", now=SLOT)
    renewed = lock.renew(slot, "dot-run-48", now=SLOT + timedelta(minutes=10))
    assert datetime.fromisoformat(renewed.replace("Z", "+00:00")) == SLOT + timedelta(minutes=100)

    later = SLOT + timedelta(minutes=101)
    with pytest.raises(lockmod.LeaseLost):
        lock.renew(slot, "dot-run-48", now=later)
    with pytest.raises(lockmod.LeaseLost):
        lock.advance(slot, "dot-run-48", "models_complete", now=later)


def test_publish_retry_keeps_exact_saved_digest_and_mismatch_does_not_write(tmp_path):
    remote = make_remote(tmp_path)
    lock = lockmod.GitRefRunLock(str(remote))
    slot = lockmod.slot_now(SLOT)
    model_calls = []
    lock.claim(slot, "altare-run-49", now=SLOT)
    model_calls.append("one model dispatch")
    lock.advance(slot, "altare-run-49", "models_complete", now=SLOT)
    digest = hashlib.sha256(b"stored offline artifact").hexdigest()
    lock.advance(
        slot, "altare-run-49", "artifact_ready",
        artifact_sha256=digest, now=SLOT,
    )

    before = remote_head(remote)
    with pytest.raises(lockmod.InvalidTransition, match="does not match"):
        lock.begin_publish(
            slot, "altare-run-49", expected_digest="0" * 64,
            now=SLOT + timedelta(minutes=1),
        )
    assert remote_head(remote) == before
    assert lock.assert_publishable(slot, "altare-run-49", now=SLOT) == digest

    assert lock.begin_publish(
        slot, "altare-run-49", expected_digest=digest,
        now=SLOT + timedelta(minutes=1),
    ) == digest
    with pytest.raises(lockmod.PublicationBusy):
        lock.begin_publish(
            slot, "altare-run-49", expected_digest=digest,
            now=SLOT + timedelta(minutes=2),
        )

    # A crashed publisher may reacquire only the same persisted artifact after
    # expiry. Explicit failure also returns to artifact_ready for same-digest retry.
    assert lock.begin_publish(
        slot, "altare-run-49", expected_digest=digest,
        now=SLOT + timedelta(minutes=92),
    ) == digest
    assert lock.publish_failed(
        slot, "altare-run-49", now=SLOT + timedelta(minutes=93),
    ) == digest
    assert lock.begin_publish(
        slot, "altare-run-49", expected_digest=digest,
        now=SLOT + timedelta(minutes=94),
    ) == digest
    lock.advance(slot, "altare-run-49", "published", now=SLOT + timedelta(minutes=95))
    assert lock.status()["active"] is None
    assert model_calls == ["one model dispatch"]


def test_cli_mutation_is_disabled_by_default_and_exit_codes_are_stable(
        tmp_path, monkeypatch, capsys):
    root, remote = make_nonempty_checkout(tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    monkeypatch.setenv("GITHUB_REF_NAME", "feature")
    monkeypatch.delenv("AVWIRE_NEWS_BACKUP_ENABLED", raising=False)
    slot = lockmod.slot_id_for_time(datetime.now(UTC) - timedelta(hours=2))
    argv = ["claim", "--root", str(root), "--slot", slot, "--owner", "cli-owner"]
    assert lockmod.main(argv) == 1
    assert "gate is disabled" in capsys.readouterr().err
    assert remote_head(remote) is None

    monkeypatch.setenv("AVWIRE_NEWS_BACKUP_ENABLED", "true")
    assert lockmod.main(argv) == 0
    capsys.readouterr()
    assert lockmod.main(argv) == 10
    assert "already claimed" in capsys.readouterr().err

    newer = lockmod.slot_id_for_time(
        lockmod.validate_slot(slot) + timedelta(hours=1),
    )
    assert lockmod.main([
        "claim", "--root", str(root), "--slot", newer, "--owner", "cli-other",
    ]) == 11
    assert "lease is active" in capsys.readouterr().err


def test_git_timeout_is_bounded_and_error_text_hides_transport_output(monkeypatch, tmp_path):
    def timeout(*args, **kwargs):
        assert kwargs["timeout"] == 20
        raise subprocess.TimeoutExpired(
            args[0], 20, stderr="private transport diagnostic",
        )

    monkeypatch.setattr(lockmod.subprocess, "run", timeout)
    with pytest.raises(lockmod.LockError) as caught:
        lockmod.GitRefRunLock._run_git(
            ["git", "push", "origin"],
            operation="compare-and-swap lock ref",
        )
    assert "timed out" in str(caught.value)
    assert "private transport diagnostic" not in str(caught.value)


def test_outage_lock_persists_publication_retry_without_repeating_models(tmp_path):
    lock = lockmod.OutageRunLock(tmp_path)
    slot = lockmod.slot_now(SLOT)
    digest = hashlib.sha256(b"one offline artifact").hexdigest()
    lock.claim(slot, "altare", now=SLOT)
    lock.advance(slot, "altare", "models_complete", now=SLOT)
    lock.advance(
        slot, "altare", "artifact_ready", artifact_sha256=digest, now=SLOT,
    )
    assert lock.begin_publish(
        slot, "altare", expected_digest=digest, now=SLOT,
    ) == digest
    assert lock.publish_failed(slot, "altare", now=SLOT) == digest
    assert lock.retryable_publication(slot, "altare")
    assert lockmod.OutageRunLock(tmp_path).begin_publish(
        slot, "altare", expected_digest=digest, now=SLOT,
    ) == digest
    lock.advance(
        slot, "altare", "published", artifact_sha256=digest, now=SLOT,
    )
    with pytest.raises(lockmod.SlotAlreadyClaimed):
        lock.claim(slot, "altare", now=SLOT)
    assert lock.status()["active"] is None
    assert (tmp_path / "outage-state.json").is_file()


def test_outage_lock_can_retire_expired_artifact_ready_slot(tmp_path):
    lock = lockmod.OutageRunLock(tmp_path)
    slot = lockmod.slot_now(SLOT)
    digest = hashlib.sha256(b"stale offline artifact").hexdigest()
    lock.claim(slot, "altare", now=SLOT)
    lock.advance(slot, "altare", "models_complete", now=SLOT)
    lock.advance(
        slot, "altare", "artifact_ready", artifact_sha256=digest, now=SLOT,
    )

    result = lock.advance(
        slot, "altare", "failed", now=SLOT + timedelta(hours=3),
    )

    assert result["phase"] == "failed"
    assert lock.status()["active"] is None
    assert lock._read()["slots"][slot]["phase"] == "failed"


def test_outage_lock_serializes_concurrent_claims(tmp_path):
    lock = lockmod.OutageRunLock(tmp_path)
    slot = lockmod.slot_now(SLOT)

    def claim(owner):
        try:
            return lockmod.OutageRunLock(tmp_path).claim(slot, owner, now=SLOT)
        except lockmod.LockError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(claim, ("altare-a", "altare-b")))
    winners = [item for item in outcomes if isinstance(item, lockmod.ClaimResult)]
    failures = [item for item in outcomes if isinstance(item, lockmod.SlotAlreadyClaimed)]
    assert len(winners) == 1
    assert len(failures) == 1
    state = lock.status()
    assert state["active"]["slot"] == slot
