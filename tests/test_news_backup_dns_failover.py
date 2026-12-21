import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import news_backup_dns_failover as failover


CONFIG_PATH = ROOT / "config" / "news-backup-dns.json"


def test_failover_and_recovery_thresholds():
    state = failover.initial_state()
    for _ in range(2):
        state, target = failover.update_state(state, (False, False), True)
        assert target is None
    state, target = failover.update_state(state, (False, False), True)
    assert target == "altare"
    assert state["mode"] == "altare"

    for _ in range(5):
        state, target = failover.update_state(state, (True, True), True)
        assert target is None
    state, target = failover.update_state(state, (True, True), True)
    assert target is None
    assert state["github_healthy"] == 6
    state, target = failover.update_state(
        state, (True, True), True, backlog_clear=True,
    )
    assert target == "github"
    assert state["mode"] == "github"


def test_backlog_blocks_recovery_until_clear():
    state = {"mode": "altare", "github_failures": 0, "github_healthy": 5}
    state, target = failover.update_state(
        state, (True, True), True, backlog_clear=False,
    )
    assert target is None
    assert state["github_healthy"] == 6
    state, target = failover.update_state(
        state, (True, True), True, backlog_clear=True,
    )
    assert target == "github"


def test_missing_state_does_not_apply_different_current_records(tmp_path, monkeypatch):
    state_file = tmp_path / "missing-state.json"
    config = failover.load_config(CONFIG_PATH)
    current = [{
        "id": "unexpected-a",
        "name": "@",
        "fqdn": "skytical.tech",
        "type": "A",
        "content": "203.0.113.1",
        "ttl": 60,
    }]
    assert failover.plan_records(current, config, "github")
    applications = []
    monkeypatch.setattr(
        failover,
        "list_records",
        lambda *args, **kwargs: current,
    )
    monkeypatch.setattr(
        failover,
        "apply_plan",
        lambda actions, **kwargs: applications.append(actions),
    )

    updated = failover.run_check(
        state_file,
        tmp_path,
        CONFIG_PATH,
        altr="altr",
        github_probes=lambda ip, **kwargs: True,
        altare_probe=lambda **kwargs: True,
    )

    assert updated["mode"] == "github"
    assert applications == []
    assert json.loads(state_file.read_text(encoding="utf-8"))["mode"] == "github"


def test_healthy_primary_uses_no_altare_requests(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("healthy primary must not consume Altare requests")

    monkeypatch.setattr(failover, "list_records", unexpected)
    state = failover.run_check(
        tmp_path / "state.json", tmp_path, CONFIG_PATH,
        github_probes=lambda ip, **kwargs: True, altare_probe=unexpected,
    )
    assert state["mode"] == "github" and state["github_failures"] == 0


def test_probes_require_expected_status_and_headers():
    responses = [
        "HTTP/2 200\r\nserver: GitHub.com\r\n\r\n200",
        "HTTP/2 200\r\nx-skytical-release: 20270101T0045Z\r\n\r\n200",
        "HTTP/2 200\r\nserver: cloudflare\r\n\r\n200",
    ]

    def runner(command, **kwargs):
        return SimpleNamespace(returncode=0, stdout=responses.pop(0), stderr="")

    assert failover.probe_github("185.199.108.153", runner=runner)
    assert failover.probe_altare(runner=runner)
    assert not failover.probe_github("185.199.110.153", runner=runner)


def test_plan_follows_config_and_preserves_other_record_types():
    config = failover.load_config(CONFIG_PATH)
    current = [
        {
            "id": "old-a",
            "name": "@",
            "fqdn": "skytical.tech",
            "type": "A",
            "content": "185.199.108.153",
            "ttl": 300,
        },
        {
            "id": "verification",
            "name": "@",
            "fqdn": "skytical.tech",
            "type": "TXT",
            "content": "verification-token",
            "ttl": 14400,
        },
    ]
    actions = failover.plan_records(current, config, "altare")
    assert actions[0] == {
        "action": "remove",
        "name": "@",
        "id": "old-a",
        "type": "A",
        "content": "185.199.108.153",
        "ttl": "300",
    }
    assert actions[1] == {
        "action": "add",
        "name": "@",
        "type": config["altare"]["@"][0]["type"],
        "content": config["altare"]["@"][0]["content"],
        "ttl": str(config["altare"]["@"][0]["ttl"]),
    }
    assert all(action.get("id") != "verification" for action in actions)


def test_add_failure_restores_removed_records_for_that_name():
    config = failover.load_config(CONFIG_PATH)
    current = [{
        "id": "old-a",
        "name": "@",
        "fqdn": "skytical.tech",
        "type": "A",
        "content": "185.199.108.153",
        "ttl": 300,
    }]
    actions = [
        action for action in failover.plan_records(current, config, "altare")
        if action["name"] == "@"
    ]
    calls = []
    add_count = 0

    def runner(command, **kwargs):
        nonlocal add_count
        calls.append(command)
        if command[3] == "add":
            add_count += 1
            if add_count == 1:
                return SimpleNamespace(returncode=1, stdout="", stderr="add failed")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with pytest.raises(failover.DnsFailoverError, match="add failed"):
        failover.apply_plan(
            actions,
            altr="altr",
            domain="skytical.tech",
            runner=runner,
        )

    assert calls[0] == ["altr", "dns", "records", "rm", "skytical.tech", "old-a"]
    assert calls[1][3] == "add"
    assert calls[2] == [
        "altr", "dns", "records", "add", "skytical.tech",
        "A", "@", "185.199.108.153", "--ttl", "300",
    ]


def test_dry_run_does_not_issue_dns_mutations(capsys):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    actions = [
        {"action": "remove", "name": "@", "id": "old-record"},
        {
            "action": "add",
            "name": "@",
            "type": "CNAME",
            "content": "skytical-prod.go.altare.global",
            "ttl": "60",
        },
    ]
    failover.apply_plan(
        actions,
        altr="altr",
        domain="skytical.tech",
        dry_run=True,
        runner=runner,
    )
    assert calls == []
    assert "DRY RUN altr dns records rm skytical.tech old-record" in capsys.readouterr().out


def test_dry_run_threshold_uses_sidecar_state_and_prints_plan(
    tmp_path, monkeypatch, capsys,
):
    state_file = tmp_path / "state.json"
    monkeypatch.setattr(failover, "list_records", lambda *args, **kwargs: [])

    for _ in range(failover.GITHUB_FAILURE_THRESHOLD):
        failover.run_check(
            state_file,
            tmp_path,
            CONFIG_PATH,
            altr="altr",
            dry_run=True,
            github_probes=lambda ip, **kwargs: False,
            altare_probe=lambda **kwargs: True,
        )

    output = capsys.readouterr().out
    dry_run_state = state_file.with_name("state.dry-run.json")
    assert "mode=github target=altare" in output
    assert "DRY RUN altr dns records add skytical.tech" in output
    assert not state_file.exists()
    assert failover.read_state(dry_run_state)["mode"] == "altare"


def test_switchback_fetches_before_testing_backlog(monkeypatch, tmp_path):
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps({"mode": "altare", "github_failures": 0, "github_healthy": 5}),
        encoding="utf-8",
    )
    commands = []

    def runner(command, **kwargs):
        commands.append(command)
        if command[:4] == ["git", "-C", str(tmp_path), "fetch"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if command[:4] == ["git", "-C", str(tmp_path), "rev-list"]:
            return SimpleNamespace(returncode=0, stdout="0\n", stderr="")
        if command[1:4] == ["dns", "records", "ls"]:
            return SimpleNamespace(returncode=0, stdout="[]", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    failover.run_check(
        state_file,
        tmp_path,
        CONFIG_PATH,
        altr="altr",
        runner=runner,
        github_probes=lambda ip, **kwargs: True,
        altare_probe=lambda **kwargs: True,
    )
    git_commands = [command for command in commands if command[0] == "git"]
    assert git_commands[0][-2:] == ["origin", "main"]
    assert git_commands[1][-1] == "origin/main..HEAD"
    assert json.loads(state_file.read_text(encoding="utf-8"))["mode"] == "github"


def test_host_dns_failover_defaults_to_dry_run():
    loop = (ROOT / "scripts/news-backup-host/loop.sh").read_text(encoding="utf-8")
    config = (ROOT / "scripts/news-backup-host/config.example").read_text(
        encoding="utf-8",
    )
    assert 'DNS_FAILOVER_ENABLED="false"' in config
    assert '[ "${DNS_FAILOVER_ENABLED:-false}" != "true" ]' in loop
    assert "dns_dry_run=(--dry-run)" in loop
    assert '"${dns_dry_run[@]}"' in loop
