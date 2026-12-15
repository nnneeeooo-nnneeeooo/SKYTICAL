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
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Isolated runner test"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "runner@example.invalid"], check=True)
    (root / "sentinel.txt").write_text("isolated fixture\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "sentinel.txt"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "seed isolated test"], check=True)
    subprocess.run(["git", "-C", str(root), "remote", "add", "origin", str(remote)], check=True)
    subprocess.run(["git", "-C", str(root), "push", "--quiet", "origin", "HEAD:refs/heads/main"], check=True)
    subprocess.run(["git", "-C", str(root), "push", "--quiet", "origin",
                    "HEAD:refs/heads/automation/news-backup-enabled"], check=True)
    lock = runner.GitRefRunLock(str(remote))
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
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
    monkeypatch.setattr(runner, "github_reachable", lambda root: True)
    monkeypatch.setattr(runner, "os", SimpleNamespace(
        name="posix", environ=os.environ,
        W_OK=2, X_OK=1, access=lambda path, mode: True,
    ))
    monkeypatch.setenv("AVWIRE_NEWS_BACKUP_ENABLED", "true")
    monkeypatch.setattr(runner.GitRefRunLock, "from_repository", lambda _: lock)
    def run(args, timeout, root, env=None):
        calls.append(Path(args[0]).name)
        if args[0] == str(producer):
            Path(args[2]).write_bytes(b"audited fixture news")
        else:
            assert args[3] == runner.archive_digest(Path(args[2]))
    monkeypatch.setattr(runner, "run_program", run)
    return (root, artifacts, producer, publisher), calls, slot, lock


def _after_altare_grace(monkeypatch, slot):
    start = runner.validate_slot(slot)

    class Clock:
        @staticmethod
        def now(tz):
            return start + runner.timedelta(minutes=30)

    monkeypatch.setattr(runner, "datetime", Clock)
    return start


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
    archive = args[1] / (runner.validate_slot(slot).strftime("%Y%m%dT%H%MZ") + ".zip")
    archive.write_bytes(b"saved")
    lock.advance(slot, "dot", "artifact_ready", artifact_sha256=runner.archive_digest(archive))
    assert runner.tick("dot", *args, retry_slot=slot) == "published"
    assert calls == ["publish"]


def test_next_tick_retries_publish_without_another_model_run(setup_run, monkeypatch):
    args, calls, _, lock = setup_run
    run = runner.run_program
    def fail_first_publication(argv, timeout, root):
        if argv[0] == str(args[3]) and "unavailable" not in calls:
            calls.append("unavailable")
            raise RuntimeError("publisher unavailable")
        run(argv, timeout, root)
    monkeypatch.setattr(runner, "run_program", fail_first_publication)
    with pytest.raises(RuntimeError, match="publisher unavailable"):
        runner.tick("muse", *args)
    assert lock.status()["active"]["phase"] == "artifact_ready"
    assert runner.tick("dot", *args) == "already claimed"
    assert runner.tick("muse", *args) == "published"
    assert calls == ["produce", "unavailable", "publish"]


def test_disabled_external_tick_performs_no_io(tmp_path, monkeypatch):
    monkeypatch.delenv("AVWIRE_NEWS_BACKUP_ENABLED", raising=False)
    calls = []
    def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError("disabled tick must not perform I/O")
    monkeypatch.setattr(runner, "verify_origin", forbidden)
    monkeypatch.setattr(runner, "activation_ref_enabled", forbidden)
    monkeypatch.setattr(runner.subprocess, "run", forbidden)
    assert runner.tick("muse", tmp_path, tmp_path, tmp_path, tmp_path) == "disabled"
    assert calls == []


def test_wrong_push_destination_stops_before_claim(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    git = ["git", "-C", str(tmp_path), "remote"]
    subprocess.run([*git, "add", "origin", "git@github.com:" + runner.REPOSITORY + ".git"], check=True)
    runner.verify_origin(tmp_path)
    subprocess.run([*git, "set-url", "--push", "origin", str(tmp_path / "other.git")], check=True)
    with pytest.raises(ValueError, match="production SKYTICAL"):
        runner.verify_origin(tmp_path)


def test_missing_activation_ref_starts_no_worker(setup_run):
    args, calls, _, lock = setup_run
    subprocess.run(["git", "-C", str(args[0]), "push", "--quiet", "origin",
                    ":refs/heads/automation/news-backup-enabled"], check=True)
    assert runner.tick("muse", *args) == "disabled"
    assert calls == []
    assert lock.status()["slotCount"] == 0


def test_activation_network_error_fails_closed_before_claim(setup_run):
    args, calls, _, lock = setup_run
    before = lock.status()
    subprocess.run(["git", "-C", str(args[0]), "remote", "set-url", "origin",
                    str(args[0] / "missing-remote.git")], check=True)
    with pytest.raises(runner.LockError, match="activation ref lookup failed"):
        runner.tick("muse", *args)
    assert calls == []
    assert lock.status() == before


def test_changed_archive_is_never_sent(setup_run):
    args, calls, slot, lock = setup_run
    lock.claim(slot, "dot", now=runner.validate_slot(slot))
    lock.advance(slot, "dot", "models_complete")
    archive = args[1] / (runner.validate_slot(slot).strftime("%Y%m%dT%H%MZ") + ".zip")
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
    assert "SKYTICAL_FALLBACK_ENABLED" not in admission
    assert "github.ref == 'refs/heads/main'" in admission
    assert "--check-activation" in admission and "--jq .created_at" in admission
    assert guarded and all("steps.admission.outputs.proceed == 'true'" in step
                           for step in guarded)
    assert "if: needs.update.outputs.publish == 'true'" in deploy
    assert deploy.index("begin-publish") < deploy.index("actions/deploy-pages")
    assert deploy.index("actions/deploy-pages") < deploy.index("--phase published")


def test_actual_admission_shell_decisions(tmp_path):
    # Execute the exact YAML command in a throwaway checkout with a local
    # bare remote; both callers use news_backup_runner's Git-only probe.
    workflow = (ROOT / ".github/workflows/hourly.yml").read_text(encoding="utf8")
    body = workflow.split("id: admission\n")[1].split("        run: |\n")[1].split("\n      - ")[0]
    script = 'set -eo pipefail\ngh() { echo "$TEST_CREATED"; }\n' + textwrap.dedent(body)
    git_dir = Path(shutil.which("git")).resolve().parents[1]
    bash = git_dir / "bin/bash.exe" if os.name == "nt" else Path(shutil.which("bash"))
    if not bash.is_file():
        pytest.skip("requires Bash")
    remote = tmp_path / "remote.git"
    repo = tmp_path / "working"
    subprocess.run(["git", "init", "--quiet", "--bare", str(remote)], check=True)
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Isolated admission test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "admission@example.invalid"], check=True)
    (repo / "sentinel.txt").write_text("isolated fixture\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "sentinel.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "--quiet", "-m", "seed isolated test"], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(remote)], check=True)
    subprocess.run(["git", "-C", str(repo), "push", "--quiet", "origin", "HEAD:refs/heads/main"], check=True)
    (repo / "pipeline").mkdir()
    shutil.copy(ROOT / "pipeline/news_run_lock.py", repo / "pipeline")
    shutil.copy(ROOT / "pipeline/news_backup_runner.py", repo / "pipeline")
    output = repo / "output"
    env = dict(os.environ, GITHUB_ACTIONS="true", GITHUB_REF_NAME="main",
               GITHUB_WORKSPACE=str(repo), GITHUB_OUTPUT="output", GITHUB_RUN_ID="1234",
               GITHUB_REPOSITORY=runner.REPOSITORY)

    def admit(enabled, created):
        output.write_text("")
        result = subprocess.run(
            [str(bash), "-c", script], cwd=repo, check=False, capture_output=True,
            text=True, env=dict(env, GUARDED=enabled, TEST_CREATED=created),
        )
        return result.returncode, output.read_text().splitlines(), result

    missing_remote = str(tmp_path / "absent.git")
    subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin", missing_remote], check=True)
    code, lines, _ = admit("false", "")  # non-main keeps the prior unguarded flow
    assert code == 0 and "proceed=true" in lines and "guarded=false" in lines
    subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin", str(remote)], check=True)

    code, lines, _ = admit("true", "")  # no activation ref means disabled
    assert code == 0 and "guarded=false" in lines and "proceed=true" in lines
    subprocess.run(["git", "-C", str(repo), "push", "--quiet", "origin",
                    "HEAD:refs/heads/automation/news-backup-enabled"], check=True)

    created = datetime.now(timezone.utc).isoformat()
    code, lines, _ = admit("true", created)
    assert code == 0 and "guarded=true" in lines and "proceed=true" in lines
    code, lines, _ = admit("true", created)
    assert code == 0 and "proceed=true" not in lines  # already claimed slot

    subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin", missing_remote], check=True)
    code, lines, result = admit("true", created)
    assert code != 0 and "proceed=true" not in lines
    assert "Activation ref lookup failed" in result.stderr


def test_github_partial_reachability_refuses_outage_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runner.subprocess, "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 128, "", "offline"),
    )
    monkeypatch.setattr(
        runner.requests, "get", lambda *args, **kwargs: SimpleNamespace(status_code=403),
    )
    with pytest.raises(runner.LockError, match="GitHub partially reachable"):
        runner.github_reachable(tmp_path)


def test_unreachable_github_without_outage_writer_returns_closed(setup_run, monkeypatch):
    args, calls, slot, _ = setup_run
    _after_altare_grace(monkeypatch, slot)
    monkeypatch.setattr(runner, "github_reachable", lambda root: False)
    monkeypatch.delenv("SKYTICAL_OUTAGE_WRITER", raising=False)
    assert runner.tick("altare", *args) == "github unreachable"
    assert calls == []


def test_outage_flag_404_disables_production(setup_run, monkeypatch):
    args, calls, slot, _ = setup_run
    _after_altare_grace(monkeypatch, slot)
    monkeypatch.setattr(runner, "github_reachable", lambda root: False)
    monkeypatch.setenv("SKYTICAL_OUTAGE_WRITER", "true")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_URL", "https://publisher.example")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_TOKEN", "t" * 64)
    requests = []
    monkeypatch.setattr(
        runner.requests, "get",
        lambda url, **kwargs: requests.append(url) or SimpleNamespace(
            status_code=404, text="",
        ),
    )
    assert runner.tick("altare", *args) == "disabled"
    assert requests == ["https://publisher.example/flag/news-backup-enabled"]
    assert calls == []


def test_outage_rejects_slot_covered_by_current_release(setup_run, monkeypatch):
    args, calls, slot, _ = setup_run
    start = _after_altare_grace(monkeypatch, slot)
    monkeypatch.setattr(runner, "github_reachable", lambda root: False)
    monkeypatch.setenv("SKYTICAL_OUTAGE_WRITER", "true")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_URL", "https://publisher.example")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_TOKEN", "t" * 64)

    def get(url, **kwargs):
        if url.endswith("/flag/news-backup-enabled"):
            return SimpleNamespace(status_code=200, text="true")
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"current": {
                "release": start.strftime("%Y%m%dT%H%MZ") + "-" + "a" * 64,
                "slot": slot,
            }},
        )

    monkeypatch.setattr(runner.requests, "get", get)
    assert runner.tick("altare", *args) == "already published"
    assert calls == []


def test_outage_runs_producer_and_publisher_with_local_lock(setup_run, monkeypatch):
    args, calls, slot, _ = setup_run
    _after_altare_grace(monkeypatch, slot)
    monkeypatch.setattr(runner, "github_reachable", lambda root: False)
    monkeypatch.setattr(runner, "outage_activation_enabled", lambda: True)
    monkeypatch.setattr(runner, "outage_release_already_published", lambda slot: False)
    monkeypatch.setenv("SKYTICAL_OUTAGE_WRITER", "true")
    observed_env = []

    def run(argv, timeout, root, env=None):
        calls.append(Path(argv[0]).name)
        if argv[0] == str(args[2]):
            observed_env.append(env)
            Path(argv[2]).write_bytes(b"offline audited news")
        else:
            assert argv[3] == runner.archive_digest(Path(argv[2]))

    monkeypatch.setattr(runner, "run_program", run)
    assert runner.tick("altare", *args) == "published"
    assert calls == ["produce", "publish"]
    assert observed_env[0]["SKYTICAL_BACKUP_OFFLINE"] == "1"
    lock = runner.OutageRunLock(args[1])
    assert lock.status()["active"] is None
    assert lock.status()["slotCount"] == 1


def test_outage_publish_retry_replays_saved_digest_without_producer(
        setup_run, monkeypatch):
    args, calls, slot, _ = setup_run
    _after_altare_grace(monkeypatch, slot)
    monkeypatch.setattr(runner, "github_reachable", lambda root: False)
    monkeypatch.setattr(runner, "outage_activation_enabled", lambda: True)
    monkeypatch.setattr(runner, "outage_release_already_published", lambda slot: False)
    monkeypatch.setenv("SKYTICAL_OUTAGE_WRITER", "true")
    publish_digests = []

    def run(argv, timeout, root, env=None):
        calls.append(Path(argv[0]).name)
        if argv[0] == str(args[2]):
            Path(argv[2]).write_bytes(b"one offline artifact")
        else:
            publish_digests.append(argv[3])
            if len(publish_digests) == 1:
                raise RuntimeError("publisher unavailable")

    monkeypatch.setattr(runner, "run_program", run)
    with pytest.raises(RuntimeError, match="publisher unavailable"):
        runner.tick("altare", *args)
    assert runner.tick("altare", *args) == "published"
    assert calls == ["produce", "publish", "publish"]
    assert publish_digests[0] == publish_digests[1]


def _configure_outage_sync(
    monkeypatch, setup_run, *, ahead, ack=None, meta=None, ancestor=True,
):
    args, calls, slot, _ = setup_run
    _after_altare_grace(monkeypatch, slot)
    monkeypatch.setenv("SKYTICAL_OUTAGE_WRITER", "true")
    monkeypatch.setattr(runner, "activation_ref_enabled", lambda *_: pytest.fail(
        "outage writer must not enter GitRefRunLock activation",
    ))
    monkeypatch.setattr(runner.GitRefRunLock, "from_repository", lambda *_: pytest.fail(
        "outage writer must not create a GitRefRunLock",
    ))
    monkeypatch.setattr(runner, "run_program", lambda *_args, **_kwargs: pytest.fail(
        "reachable outage writer must not produce or publish",
    ))
    commands = []
    head = "a" * 40
    base = "b" * 40
    responses = {"ack": ack, "meta": meta}

    def git_checked(root, git_args):
        commands.append(git_args)
        if git_args[:2] == ["rev-list", "--count"]:
            return SimpleNamespace(returncode=0, stdout=f"{ahead}\n")
        if git_args[:2] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout=f"{head}\n")
        if git_args[:3] == ["merge-base", "origin/main", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout=f"{base}\n")
        if git_args[:2] == ["bundle", "create"]:
            Path(git_args[2]).write_bytes(b"test bundle")
        return SimpleNamespace(returncode=0, stdout="")

    def git_result(root, git_args):
        commands.append(git_args)
        return SimpleNamespace(returncode=0 if ancestor else 1, stdout="")

    def response(payload):
        if payload is None:
            return SimpleNamespace(status_code=404)
        return SimpleNamespace(status_code=200, json=lambda: payload)

    def get(url, **kwargs):
        if url.endswith("/outage/bundle-ack"):
            return response(responses["ack"])
        if url.endswith("/outage/bundle-meta"):
            return response(responses["meta"])
        raise AssertionError(f"unexpected Altare request: {url}")

    uploads = []

    def put(url, *, headers, data, timeout):
        assert url == "https://publisher.example/outage/bundle"
        assert data == b"test bundle"
        uploads.append(headers)
        responses["meta"] = {"head": headers["X-Outage-Head"]}
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(runner, "_git_checked", git_checked)
    monkeypatch.setattr(runner, "_git_result", git_result)
    monkeypatch.setattr(runner, "_publish_headers", lambda: (
        "https://publisher.example", {"Authorization": "Bearer " + "t" * 64},
    ))
    monkeypatch.setattr(runner.requests, "get", get)
    monkeypatch.setattr(runner.requests, "put", put)
    return args, calls, commands, uploads, head, base


def test_reachable_outage_writer_only_syncs_checkout(setup_run, monkeypatch):
    args, calls, commands, uploads, _, _ = _configure_outage_sync(
        monkeypatch, setup_run, ahead=0,
    )
    assert runner.tick("altare", *args) == "github reachable"
    assert calls == []
    assert uploads == []
    assert commands == [
        ["fetch", "origin", "main"],
        ["rev-list", "--count", "origin/main..HEAD"],
        ["status", "--porcelain"],
        ["merge", "--ff-only", "origin/main"],
    ]


def test_reachable_outage_writer_uploads_bundle_only_once(setup_run, monkeypatch):
    args, calls, commands, uploads, head, base = _configure_outage_sync(
        monkeypatch, setup_run, ahead=2,
    )
    assert runner.tick("altare", *args) == "backlog pending"
    assert runner.tick("altare", *args) == "backlog pending"
    assert calls == []
    assert len(uploads) == 1
    assert uploads[0]["X-Outage-Head"] == head
    assert uploads[0]["X-Outage-Base"] == base
    assert sum(command[:2] == ["bundle", "create"] for command in commands) == 1


def test_reachable_outage_writer_resets_after_matching_ack(setup_run, monkeypatch):
    head = "a" * 40
    merged = "c" * 40
    args, calls, commands, uploads, _, _ = _configure_outage_sync(
        monkeypatch, setup_run, ahead=2, ack={"head": head, "merged": merged},
    )
    assert runner.tick("altare", *args) == "backlog merged"
    assert calls == []
    assert uploads == []
    assert ["reset", "--hard", "origin/main"] in commands


def test_reachable_outage_writer_ack_mismatch_stays_pending(setup_run, monkeypatch):
    args, calls, commands, uploads, head, _ = _configure_outage_sync(
        monkeypatch,
        setup_run,
        ahead=2,
        ack={"head": "c" * 40, "merged": "d" * 40},
        meta={"head": "a" * 40},
    )
    assert runner.tick("altare", *args) == "backlog pending"
    assert calls == []
    assert uploads == []
    assert not any(command[:2] == ["reset", "--hard"] for command in commands)


def test_outage_next_tick_retries_failed_publication_before_new_slot(
    setup_run, monkeypatch,
):
    args, calls, slot, _ = setup_run
    start = _after_altare_grace(monkeypatch, slot)
    monkeypatch.setattr(runner, "github_reachable", lambda root: False)
    monkeypatch.setattr(runner, "outage_activation_enabled", lambda: True)
    monkeypatch.setattr(runner, "outage_release_already_published", lambda slot: False)
    monkeypatch.setenv("SKYTICAL_OUTAGE_WRITER", "true")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_URL", "https://publisher.example")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_TOKEN", "t" * 64)

    actual_run = runner.run_program
    publish_attempts = []

    def fail_first_publish(arguments, timeout, root, env=None):
        if arguments[0] == str(args[3]):
            publish_attempts.append((arguments[1], arguments[3]))
            if len(publish_attempts) == 1:
                calls.append("publish")
                raise RuntimeError("publisher unavailable")
        actual_run(arguments, timeout, root, env)

    monkeypatch.setattr(runner, "run_program", fail_first_publish)
    with pytest.raises(RuntimeError, match="publisher unavailable"):
        runner.tick("altare", *args)

    outage_lock = runner.OutageRunLock(args[1])
    assert outage_lock.status()["active"]["slot"] == slot
    assert outage_lock.status()["active"]["phase"] == "artifact_ready"
    archive = args[1] / (start.strftime("%Y%m%dT%H%MZ") + ".zip")
    saved_digest = runner.archive_digest(archive)

    next_start = start + runner.timedelta(hours=1)

    class NextClock:
        @staticmethod
        def now(tz):
            return next_start + runner.timedelta(minutes=30)

    monkeypatch.setattr(runner, "datetime", NextClock)
    assert runner.tick("altare", *args) == "published"
    assert calls == ["produce", "publish", "publish"]
    assert publish_attempts == [(slot, saved_digest), (slot, saved_digest)]
    assert outage_lock.status()["active"] is None
    assert outage_lock._read()["slots"][slot]["phase"] == "published"


def test_outage_retires_already_stale_publication_before_current_slot(
    setup_run, monkeypatch,
):
    args, calls, slot, _ = setup_run
    start = _after_altare_grace(monkeypatch, slot)
    next_start = start + runner.timedelta(hours=1)
    next_slot = runner.slot_id_for_time(next_start)
    monkeypatch.setattr(runner, "github_reachable", lambda root: False)
    monkeypatch.setattr(runner, "outage_activation_enabled", lambda: True)
    responses = {slot: [False, True], next_slot: [False]}
    monkeypatch.setattr(
        runner,
        "outage_release_already_published",
        lambda target: responses[target].pop(0),
    )
    monkeypatch.setenv("SKYTICAL_OUTAGE_WRITER", "true")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_URL", "https://publisher.example")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_TOKEN", "t" * 64)

    actual_run = runner.run_program
    publish_attempts = []

    def fail_first_publish(arguments, timeout, root, env=None):
        if arguments[0] == str(args[3]):
            publish_attempts.append(arguments[1])
            if len(publish_attempts) == 1:
                calls.append("publish")
                raise RuntimeError("publisher unavailable")
        actual_run(arguments, timeout, root, env)

    monkeypatch.setattr(runner, "run_program", fail_first_publish)
    with pytest.raises(RuntimeError, match="publisher unavailable"):
        runner.tick("altare", *args)

    class NextClock:
        @staticmethod
        def now(tz):
            return next_start + runner.timedelta(minutes=30)

    monkeypatch.setattr(runner, "datetime", NextClock)
    assert runner.tick("altare", *args) == "published"
    outage_lock = runner.OutageRunLock(args[1])
    assert outage_lock._read()["slots"][slot]["phase"] == "failed"
    assert outage_lock._read()["slots"][next_slot]["phase"] == "published"
    assert publish_attempts == [slot, next_slot]
    assert calls == ["produce", "publish", "produce", "publish"]


def test_outage_retires_retry_rejected_as_stale_and_runs_current_slot(
    setup_run, monkeypatch,
):
    args, calls, slot, _ = setup_run
    start = _after_altare_grace(monkeypatch, slot)
    next_start = start + runner.timedelta(hours=1)
    next_slot = runner.slot_id_for_time(next_start)
    monkeypatch.setattr(runner, "github_reachable", lambda root: False)
    monkeypatch.setattr(runner, "outage_activation_enabled", lambda: True)
    responses = {slot: [False, False, True], next_slot: [False]}
    monkeypatch.setattr(
        runner,
        "outage_release_already_published",
        lambda target: responses[target].pop(0),
    )
    monkeypatch.setenv("SKYTICAL_OUTAGE_WRITER", "true")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_URL", "https://publisher.example")
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_TOKEN", "t" * 64)

    actual_run = runner.run_program
    publish_attempts = []

    def reject_retry_as_stale(arguments, timeout, root, env=None):
        if arguments[0] == str(args[3]):
            publish_attempts.append(arguments[1])
            if len(publish_attempts) <= 2:
                calls.append("publish")
                raise RuntimeError("publisher rejected stale slot")
        actual_run(arguments, timeout, root, env)

    monkeypatch.setattr(runner, "run_program", reject_retry_as_stale)
    with pytest.raises(RuntimeError, match="stale slot"):
        runner.tick("altare", *args)

    class NextClock:
        @staticmethod
        def now(tz):
            return next_start + runner.timedelta(minutes=30)

    monkeypatch.setattr(runner, "datetime", NextClock)
    assert runner.tick("altare", *args) == "published"
    outage_lock = runner.OutageRunLock(args[1])
    assert outage_lock._read()["slots"][slot]["phase"] == "failed"
    assert outage_lock._read()["slots"][next_slot]["phase"] == "published"
    assert publish_attempts == [slot, slot, next_slot]
    assert calls == ["produce", "publish", "publish", "produce", "publish"]
