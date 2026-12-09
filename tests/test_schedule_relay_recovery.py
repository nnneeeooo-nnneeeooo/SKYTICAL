"""Static and policy checks for the workflow-run recovery watchdog."""
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def load_workflow(name):
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def test_recovery_only_subscribes_to_completed_schedule_relay_runs():
    recovery = load_workflow("schedule-relay-recovery.yml")
    assert re.search(
        r'(?m)^  workflow_run:\s*\n    workflows: \["schedule-relay"\]\s*\n    types: \[completed\]$',
        recovery,
    )


def test_recovery_is_limited_to_same_repo_main_failures_and_avoids_self_loop():
    recovery = load_workflow("schedule-relay-recovery.yml")
    match = re.search(
        r"(?ms)^  restart-watchdog:\s*\n    if: >-\s*\n(.*?)^    runs-on:",
        recovery,
    )
    assert match
    condition = match.group(1)
    for required in (
        "failure", "cancelled", "timed_out", "schedule", "workflow_dispatch",
        "push", "head_branch == 'main'", "repository.full_name == github.repository",
        "head_repository.full_name == github.repository",
        "schedule-relay recovery ",
    ):
        assert required in condition
    assert re.search(r"(?m)^permissions:\s*\n  actions: write$", recovery)


def test_recovery_dispatches_only_the_watchdog_and_is_idempotent_per_failed_run():
    recovery = load_workflow("schedule-relay-recovery.yml")
    assert "uses: actions/github-script@v9" in recovery
    script = recovery.split("          script: |\n", 1)[1]
    assert "listWorkflowRuns" in script
    assert script.index("listWorkflowRuns") < script.index("createWorkflowDispatch")
    assert 'workflow_id: "schedule-relay.yml"' in script
    assert "recovery_from: String(failedRunId)" in script
    assert "since:" not in script
    assert "hourly.yml" not in script
    assert "briefing.yml" not in script
    assert "radar-snapshot.yml" not in script
    assert "rare-aircraft-monitor.yml" not in script


def test_recovery_marker_prevents_recursive_restart_and_native_watchdog_remains():
    relay = load_workflow("schedule-relay.yml")
    assert re.search(r"(?m)^      recovery_from:$", relay)
    assert "inputs.recovery_from" in relay
    assert re.search(r'(?m)^    - cron: "\*/15 \* \* \* \*"$', relay)


def test_all_independent_child_schedule_fallbacks_are_unchanged():
    expected = {
        "hourly.yml": ["45 * * * *"],
        "briefing.yml": ["15 23 * * *", "15 7 * * *", "15 15 * * *", "5,35 * * * *"],
        "radar-snapshot.yml": ["*/10 * * * *"],
        "rare-aircraft-monitor.yml": ["*/5 * * * *"],
    }
    for name, crons in expected.items():
        workflow = load_workflow(name)
        found = re.findall(r"""(?m)^\s*-\s*cron:\s*["']([^"']+)["']""", workflow)
        assert found == crons
