"""Deliver one five-minute schedule window after GitHub releases the wait timer."""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
RELAY_WORKFLOW = "schedule-relay.yml"
RELAYED = ("hourly.yml", "briefing.yml", "radar-snapshot.yml",
           "rare-aircraft-monitor.yml")
# Workflows that branch on github.event.schedule receive the cron as an input.
PASS_SCHEDULE = frozenset({"briefing.yml"})
WINDOW = timedelta(minutes=5)
CATCH_UP = timedelta(minutes=10)
# A relay normally waits four minutes before its runner is allocated. Once
# admitted it has a separate 20-minute job timeout in schedule-relay.yml.
QUEUE_LEASE = 2 * WINDOW
RUN_LEASE = QUEUE_LEASE + timedelta(minutes=20)
CRON_LINE = re.compile(r"""^\s*-\s*cron:\s*["']([^"']+)["']""", re.M)
FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def _field(spec: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in spec.split(","):
        base, _, step = part.partition("/")
        if base == "*":
            start, end = low, high
        elif "-" in base:
            start, end = (int(value) for value in base.split("-", 1))
        else:
            start = int(base)
            end = high if step else start
        if not low <= start <= end <= high:
            raise ValueError(f"cron field out of range: {spec}")
        values.update(range(start, end + 1, int(step or 1)))
    return values


def cron_matches(expr: str, moment: datetime) -> bool:
    """Match a five-field numeric UTC cron expression against one minute."""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"unsupported cron expression: {expr}")
    minute, hour, day, month, weekday = (
        _field(field, low, high)
        for field, (low, high) in zip(fields, FIELD_RANGES))
    if (moment.minute not in minute or moment.hour not in hour
            or moment.month not in month):
        return False
    day_ok = moment.day in day
    weekday_ok = (moment.weekday() + 1) % 7 in {value % 7 for value in weekday}
    if fields[2] != "*" and fields[4] != "*":
        return day_ok or weekday_ok
    return day_ok and weekday_ok


def load_schedules(directory: Path = WORKFLOWS_DIR) -> dict[str, list[str]]:
    schedules = {}
    for name in RELAYED:
        crons = CRON_LINE.findall((directory / name).read_text(encoding="utf-8"))
        for cron in crons:
            cron_matches(cron, datetime(2026, 1, 1, tzinfo=timezone.utc))
        if not crons:
            raise ValueError(f"{name} has no cron schedule to relay")
        schedules[name] = crons
    return schedules


def _slots(schedules: dict[str, list[str]], after: datetime,
           until: datetime) -> dict[tuple[str, str], tuple[dict[str, str], datetime]]:
    """Map each workflow (or cron) due in (after, until] to its inputs and slot."""
    minute = max(after, until - CATCH_UP).replace(second=0, microsecond=0)
    found: dict[tuple[str, str], tuple[dict[str, str], datetime]] = {}
    while (minute := minute + timedelta(minutes=1)) <= until:
        for name, crons in schedules.items():
            for cron in crons:
                if not cron_matches(cron, minute):
                    continue
                if name in PASS_SCHEDULE:
                    found[(name, cron)] = ({"schedule": cron}, minute)
                else:
                    found[(name, "")] = ({}, minute)
    return found


def due(schedules: dict[str, list[str]], after: datetime,
        until: datetime) -> list[tuple[str, dict[str, str]]]:
    """Return one dispatch per workflow (or per cron) due in (after, until]."""
    return [(name, inputs) for (name, _), (inputs, _)
            in _slots(schedules, after, until).items()]


class GitHub:
    def __init__(self, repo: str, token: str, ref: str):
        self.base = f"https://api.github.com/repos/{repo}/actions"
        self.token = token
        self.ref = ref

    def _call(self, method: str, path: str, body: dict | None = None):
        request = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.token}",
                     "Accept": "application/vnd.github+json",
                     "Accept-Encoding": "gzip",
                     "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
            if response.headers.get("Content-Encoding") == "gzip":
                payload = gzip.decompress(payload)
        return json.loads(payload) if payload else None

    def dispatch(self, workflow: str, inputs: dict[str, str]) -> None:
        self._call("POST", f"/workflows/{workflow}/dispatches",
                   {"ref": self.ref, "inputs": inputs})

    def active_relay_runs(self, now: datetime) -> dict[int, bool]:
        # Filter on the server as well: completed history cannot own a slot.
        cutoff = (now - RUN_LEASE).strftime("%Y-%m-%dT%H:%M:%SZ")
        query = urllib.parse.urlencode({"branch": self.ref, "created": f">={cutoff}",
                                        "exclude_pull_requests": "true", "per_page": 100})
        peers = {}
        page = 1
        while True:
            data = self._call("GET", f"/workflows/{RELAY_WORKFLOW}/runs?{query}&page={page}")
            for entry in data["workflow_runs"]:
                if entry["status"] == "completed":
                    continue
                created = datetime.fromisoformat(entry["created_at"].replace("Z", "+00:00"))
                lease = RUN_LEASE if entry["status"] == "in_progress" else QUEUE_LEASE
                if now - created < lease:
                    peers[entry["id"]] = entry["display_title"] == "schedule-relay handoff"
            if page * 100 >= data["total_count"]:
                return peers
            page += 1


def _try(action, label: str, attempts: int = 3, pause=time.sleep):
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except (urllib.error.URLError, OSError, ValueError, KeyError) as error:
            print(f"::warning::{label} failed (attempt {attempt}): {error}")
            if attempt < attempts:
                pause(5)
    return None


def run(api, schedules: dict[str, list[str]], run_id: int, *,
        since: datetime | None = None, handoff_from: int | None = None,
        now=lambda: datetime.now(timezone.utc), sleep=time.sleep) -> str:
    """Dispatch the next UTC window and queue the successor."""
    started = now()
    active = _try(lambda: api.active_relay_runs(now()), "relay peer check", pause=sleep)
    if active is None:
        raise RuntimeError("cannot establish which relay owns the schedule")
    # An unlisted runner is outside the ownership window (or is not yet
    # visible to its peers). Never dispatch downstream work from that runner.
    if run_id not in active:
        if active:
            return "standby"
        if _try(lambda: api.dispatch(RELAY_WORKFLOW, {}) or True,
                "start a fresh watchdog", pause=sleep):
            return "handed_off"
        return "handoff_failed"
    # A late successor may already have been replaced by a generic queued run.
    expired = since is not None and started - since >= QUEUE_LEASE
    if expired and any(peer not in (run_id, handoff_from) for peer in active):
        print("expired handoff yielded to a live relay")
        return "standby"
    # A delayed watchdog can be older than the current handoff.
    owners = [peer for peer, chain in active.items()
              if peer not in (run_id, handoff_from) and
              ((chain and (not handoff_from or peer < run_id))
               or (not chain and not handoff_from and peer < run_id))]
    if owners:
        print("another relay is active; nothing to do")
        return "standby"
    # Anchor each handoff to UTC slots so queue and startup latency do not
    # accumulate. When a runner starts late, immediately process the due work.
    last = since if since and since <= started else started
    boundary = last.replace(minute=last.minute - last.minute % 5,
                            second=0, microsecond=0) + WINDOW
    delay = (boundary - started).total_seconds()
    if delay > 0:
        sleep(delay)
    current = now()
    pending = _slots(schedules, last, current)
    for (workflow, _), (inputs, slot) in pending.items():
        while now() - slot < CATCH_UP:
            if _try(lambda: api.dispatch(workflow, inputs) or True,
                    f"dispatch {workflow}", pause=sleep):
                print(f"{now():%FT%H:%MZ} dispatched {workflow} {inputs or ''}")
                break
            sleep(10)
        else:
            print(f"::warning::gave up on {workflow} slot {slot:%FT%H:%MZ}")
    last = current.replace(second=0, microsecond=0)
    inputs = {"since": str(int(last.timestamp())), "handoff_from": str(run_id)}
    for _ in range(5):
        if _try(lambda: api.dispatch(RELAY_WORKFLOW, inputs) or True,
                "relay handoff", attempts=1):
            return "handed_off"
        sleep(10)
        active = _try(lambda: api.active_relay_runs(now()), "relay handoff check", attempts=1)
        if any(chain and peer > run_id for peer, chain in (active or {}).items()):
            return "handed_off"
    print("::error::relay handoff failed; the fallback cron must restart it")
    return "handoff_failed"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", default="",
                        help="epoch seconds already covered by the previous run")
    parser.add_argument("--handoff-from", default="",
                        help="run id of the relay run that started this one")
    args = parser.parse_args(argv)
    api = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"],
                 os.environ.get("GITHUB_REF_NAME", "main"))
    since = (datetime.fromtimestamp(int(args.since), timezone.utc)
             if args.since.isdigit() else None)
    handoff_from = int(args.handoff_from) if args.handoff_from.isdigit() else None
    schedules = load_schedules()
    print("relaying:", json.dumps(schedules))
    result = run(api, schedules, int(os.environ["GITHUB_RUN_ID"]),
                 since=since, handoff_from=handoff_from)
    return 1 if result == "handoff_failed" else 0


if __name__ == "__main__":
    sys.exit(main())
