"""Exercise the scheduling decision without production credentials or models."""
from datetime import datetime, timezone
from pathlib import Path
import os
import shutil
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import news_backup_runner as runner


@pytest.fixture
def setup_run(tmp_path, monkeypatch):
    remote = tmp_path / "store.git"
    subprocess.run(["git", "init", "--bare", "--quiet", str(remote)], check=True)
    lock = runner.GitRefRunLock(str(remote))
    producer = tmp_path / "produce"
    publisher = tmp_path / "publish"
    for executable in (producer, publisher):
        executable.touch()
        executable.chmod(0o700)
    calls = []
    # Pick a deterministic grace interval on the current valid slot.
    now = datetime.now(timezone.utc)
    slot = runner.slot_id_for_time(now)
    start = runner.validate_slot(slot)
    class Clock:
        @staticmethod
        def now(tz):
            return start + runner.timedelta(minutes=12)
    monkeypatch.setattr(runner, "datetime", Clock)
    monkeypatch.setattr(runner, "verify_origin", lambda root: None)
    monkeypatch.setattr(runner.subprocess, "check_output", lambda *a, **kw: "true")
    monkeypatch.setattr(runner, "os", SimpleNamespace(
        name="posix", environ={"AVWIRE_NEWS_BACKUP_ENABLED": "true"},
        W_OK=2, X_OK=1, access=lambda path, mode: True,
    ))
    monkeypatch.setattr(runner.GitRefRunLock, "from_repository", lambda _: lock)
    def run(args, timeout, root):
        calls.append(Path(args[0]).name)
        if args[0] == str(producer):
            Path(args[2]).write_bytes(b"audited fixture news")
        else:
            assert args[3] == runner.archive_digest(Path(args[2]))
    monkeypatch.setattr(runner, "run_program", run)
    return (tmp_path, tmp_path, producer, publisher), calls, slot, lock


def test_one_producer_and_publisher_across_roles(setup_run):
    args, calls, _, _ = setup_run
    assert runner.tick("muse", *args) == "published"
    assert runner.tick("dot", *args) == "already claimed"
    assert runner.tick("muse", *args) == "already claimed"
    assert calls == ["produce", "publish"]


def test_dot_waits_for_muse(setup_run, monkeypatch):
    args, calls, slot, _ = setup_run
    start = runner.validate_slot(slot)
    class Clock:
        @staticmethod
        def now(tz):
            return start + runner.timedelta(minutes=7)
    monkeypatch.setattr(runner, "datetime", Clock)
    assert runner.tick("dot", *args) == "waiting"
    assert calls == []
    assert runner.tick("muse", *args) == "published"


def test_retry_only_publishes_matching_saved_bytes(setup_run):
    args, calls, slot, lock = setup_run
    lock.claim(slot, "dot", now=runner.validate_slot(slot))
    lock.advance(slot, "dot", "models_complete")
    archive = args[0] / (runner.validate_slot(slot).strftime("%Y%m%dT%H%MZ") + ".zip")
    archive.write_bytes(b"saved")
    lock.advance(slot, "dot", "artifact_ready", artifact_sha256=runner.archive_digest(archive))
    assert runner.tick("dot", *args, retry_slot=slot) == "published"
    assert calls == ["publish"]


def test_no_remote_work_when_disabled(tmp_path, monkeypatch):
    monkeypatch.delenv("AVWIRE_NEWS_BACKUP_ENABLED", raising=False)
    assert runner.tick("muse", tmp_path, tmp_path, tmp_path, tmp_path) == "disabled"


def test_wrong_push_destination_stops_before_claim(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    git = ["git", "-C", str(tmp_path), "remote"]
    subprocess.run([*git, "add", "origin", "git@github.com:" + runner.REPOSITORY + ".git"], check=True)
    runner.verify_origin(tmp_path)
    subprocess.run([*git, "set-url", "--push", "origin", str(tmp_path / "other.git")], check=True)
    with pytest.raises(ValueError, match="production SKYTICAL"):
        runner.verify_origin(tmp_path)


def test_unavailable_shared_switch_starts_no_worker(setup_run, monkeypatch):
    args, calls, _, lock = setup_run
    def unavailable(*args, **kwargs):
        raise subprocess.TimeoutExpired("gh", 15)
    monkeypatch.setattr(runner.subprocess, "check_output", unavailable)
    with pytest.raises(subprocess.TimeoutExpired):
        runner.tick("muse", *args)
    assert calls == []
    assert lock.status()["slotCount"] == 0


def test_changed_archive_is_never_sent(setup_run):
    args, calls, slot, lock = setup_run
    lock.claim(slot, "dot", now=runner.validate_slot(slot))
    lock.advance(slot, "dot", "models_complete")
    archive = args[0] / (runner.validate_slot(slot).strftime("%Y%m%dT%H%MZ") + ".zip")
    archive.write_bytes(b"approved")
    lock.advance(slot, "dot", "artifact_ready", artifact_sha256=runner.archive_digest(archive))
    archive.write_bytes(b"changed")
    with pytest.raises(runner.LockError, match="does not match"):
        runner.tick("dot", *args, retry_slot=slot)
    assert calls == []
    assert lock.status()["active"]["phase"] == "artifact_ready"


def test_workflow_guards_budget_models_data_and_deploy():
    workflow = (ROOT / ".github/workflows/hourly.yml").read_text(encoding="utf8")
    update, deploy = workflow.split("\n  deploy:\n")
    admission, *guarded = update.split("id: admission\n")[1].split("\n      - ")
    assert "SKYTICAL_FALLBACK_ENABLED" in admission and "--jq .created_at" in admission
    assert guarded and all("steps.admission.outputs.proceed == 'true'" in step
                           for step in guarded)
    assert "if: needs.update.outputs.publish == 'true'" in deploy
    assert deploy.index("begin-publish") < deploy.index("actions/deploy-pages")
    assert deploy.index("actions/deploy-pages") < deploy.index("--phase published")


def test_actual_admission_shell_decisions(tmp_path):
    # Execute the exact YAML command in a throwaway checkout with a local
    # bare remote and a stub for GitHub's read-only run metadata endpoint.
    workflow = (ROOT / ".github/workflows/hourly.yml").read_text(encoding="utf8")
    body = workflow.split("id: admission\n")[1].split("        run: |\n")[1].split("\n      - ")[0]
    script = "set -eo pipefail\ngh() { echo \"$TEST_CREATED\"; }\n" + textwrap.dedent(body)
    git_dir = Path(shutil.which("git")).resolve().parents[1]
    bash = git_dir / "bin/bash.exe" if os.name == "nt" else Path(shutil.which("bash"))
    if not bash.is_file():
        pytest.skip("requires Bash")
    remote = tmp_path / "remote.git"
    repo = tmp_path / "working"
    subprocess.run(["git", "init", "--quiet", "--bare", str(remote)], check=True)
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(remote)], check=True)
    (repo / "pipeline").mkdir()
    shutil.copy(ROOT / "pipeline/news_run_lock.py", repo / "pipeline")
    output = repo / "output"
    env = dict(os.environ, GITHUB_ACTIONS="true", GITHUB_REF_NAME="main",
               GITHUB_OUTPUT="output", GITHUB_RUN_ID="1234", GITHUB_REPOSITORY=runner.REPOSITORY)
    def admit(enabled, created):
        output.write_text("")
        subprocess.run([str(bash), "-c", script], cwd=repo, check=True,
                       env=dict(env, GUARDED=enabled, TEST_CREATED=created))
        return output.read_text().splitlines()
    assert "proceed=true" in admit("false", "")
    assert "proceed=true" not in admit("true", "2020-01-01T00:45:00Z")
    created = datetime.now(timezone.utc).isoformat()
    assert "proceed=true" in admit("true", created)
    assert "proceed=true" not in admit("true", created)
