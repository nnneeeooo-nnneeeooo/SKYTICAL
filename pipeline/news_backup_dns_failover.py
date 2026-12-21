"""Switch managed DNS records between GitHub Pages and the Altare backup."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any, Callable


DOMAIN = "skytical.tech"
GITHUB_IPS = ("185.199.108.153", "185.199.110.153")
PAGES_URL = "https://skytical.tech/"
ALTARE_URL = "https://skytical-prod.go.altare.global/"
GITHUB_FAILURE_THRESHOLD = 3
GITHUB_RECOVERY_THRESHOLD = 6
MANAGED_TYPES = {"A", "AAAA", "CNAME"}
DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config" / "news-backup-dns.json"
DEFAULT_ALTR = Path.home() / ".local" / "bin" / "altr"

Runner = Callable[..., subprocess.CompletedProcess[str]]


class DnsFailoverError(RuntimeError):
    pass


def _run(
    command: list[str],
    *,
    runner: Runner = subprocess.run,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return runner(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )


def _probe(url: str, *, resolve: str | None = None, runner: Runner = subprocess.run) -> bool:
    command = ["curl", "--silent", "--show-error", "--max-time", "15"]
    if resolve:
        command.extend(["--resolve", resolve])
    command.extend(["--dump-header", "-", "--output", "/dev/null", "--write-out", "\n%{http_code}", url])
    try:
        result = _run(command, runner=runner, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    response, _, status = result.stdout.rstrip().rpartition("\n")
    if status.strip() != "200":
        return False
    headers = {}
    for line in response.splitlines():
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        headers[name.strip().lower()] = value.strip().lower()
    return headers.get("server") == "github.com" if resolve else bool(headers.get("x-skytical-release"))


def probe_github(ip: str, *, runner: Runner = subprocess.run) -> bool:
    return _probe(PAGES_URL, resolve=f"skytical.tech:443:{ip}", runner=runner)


def probe_altare(*, runner: Runner = subprocess.run) -> bool:
    return _probe(ALTARE_URL, runner=runner)


def initial_state() -> dict[str, Any]:
    return {"mode": "github", "github_failures": 0, "github_healthy": 0}


def read_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return initial_state()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DnsFailoverError("DNS failover state file is invalid") from exc
    if (not isinstance(state, dict) or state.get("mode") not in {"github", "altare"}
            or not isinstance(state.get("github_failures"), int)
            or not isinstance(state.get("github_healthy"), int)):
        raise DnsFailoverError("DNS failover state file is invalid")
    return state


def write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def update_state(
    state: dict[str, Any],
    github_healthy: tuple[bool, bool],
    altare_healthy: bool,
    *,
    backlog_clear: bool = False,
) -> tuple[dict[str, Any], str | None]:
    updated = dict(state)
    target = None
    if updated["mode"] == "github":
        if not any(github_healthy) and altare_healthy:
            updated["github_failures"] = min(
                GITHUB_FAILURE_THRESHOLD, updated["github_failures"] + 1,
            )
        else:
            updated["github_failures"] = 0
        updated["github_healthy"] = 0
        if updated["github_failures"] >= GITHUB_FAILURE_THRESHOLD:
            updated["mode"] = target = "altare"
            updated["github_failures"] = 0
    else:
        if all(github_healthy):
            updated["github_healthy"] = min(
                GITHUB_RECOVERY_THRESHOLD, updated["github_healthy"] + 1,
            )
        else:
            updated["github_healthy"] = 0
        updated["github_failures"] = 0
        if (updated["github_healthy"] >= GITHUB_RECOVERY_THRESHOLD
                and backlog_clear):
            updated["mode"] = target = "github"
            updated["github_healthy"] = 0
    return updated, target


def load_config(path: Path) -> dict[str, Any]:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DnsFailoverError("DNS failover configuration is invalid") from exc
    if (not isinstance(config, dict) or config.get("domain") != DOMAIN
            or not isinstance(config.get("github"), dict)
            or not isinstance(config.get("altare"), dict)):
        raise DnsFailoverError("DNS failover configuration is invalid")
    for mode in ("github", "altare"):
        if set(config[mode]) != {"@", "www"}:
            raise DnsFailoverError("DNS failover record set is incomplete")
        for name, records in config[mode].items():
            if (name not in {"@", "www"} or not isinstance(records, list)
                    or any(not isinstance(record, dict) for record in records)):
                raise DnsFailoverError("DNS failover record set is invalid")
            for record in records:
                if (record.get("type") not in MANAGED_TYPES
                        or not isinstance(record.get("content"), str)
                        or not isinstance(record.get("ttl"), int)
                        or record["ttl"] < 1):
                    raise DnsFailoverError("DNS failover record is invalid")
    return config


def _record_name(record: dict[str, Any], domain: str) -> str | None:
    name = record.get("name")
    if name in {"@", "www"}:
        return name
    fqdn = record.get("fqdn")
    if fqdn == domain:
        return "@"
    if fqdn == f"www.{domain}":
        return "www"
    return None


def _signature(record: dict[str, Any], name: str) -> tuple[str, str, int]:
    return (
        str(record.get("type", "")).upper(),
        str(record.get("content", "")).rstrip(".").lower(),
        int(record.get("ttl", 0)),
    )


def plan_records(
    current: list[dict[str, Any]],
    config: dict[str, Any],
    mode: str,
) -> list[dict[str, str]]:
    if mode not in {"github", "altare"}:
        raise DnsFailoverError("DNS target mode is invalid")
    actions: list[dict[str, str]] = []
    for name in ("@", "www"):
        existing = [
            record for record in current
            if _record_name(record, config["domain"]) == name
            and str(record.get("type", "")).upper() in MANAGED_TYPES
        ]
        desired = config[mode].get(name, [])
        existing_signatures = sorted(_signature(record, name) for record in existing)
        desired_signatures = sorted(_signature(record, name) for record in desired)
        if existing_signatures == desired_signatures:
            continue
        for record in existing:
            record_id = record.get("id")
            record_type = str(record.get("type", "")).upper()
            content = record.get("content")
            ttl = record.get("ttl")
            if (not isinstance(record_id, str) or not record_id
                    or record_type not in MANAGED_TYPES
                    or not isinstance(content, str)
                    or not isinstance(ttl, (int, str))):
                raise DnsFailoverError("managed DNS record has no identifier")
            actions.append({
                "action": "remove",
                "name": name,
                "id": record_id,
                "type": record_type,
                "content": content,
                "ttl": str(ttl),
            })
        for record in desired:
            actions.append({
                "action": "add",
                "name": name,
                "type": record["type"],
                "content": record["content"],
                "ttl": str(record["ttl"]),
            })
    return actions


def list_records(
    altr: str,
    domain: str,
    *,
    runner: Runner = subprocess.run,
) -> list[dict[str, Any]]:
    result = _run(
        [altr, "dns", "records", "ls", domain, "--json"],
        runner=runner,
        timeout=30,
    )
    if result.returncode != 0:
        raise DnsFailoverError("Altare DNS record listing failed")
    try:
        records = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise DnsFailoverError("Altare DNS record listing is invalid") from exc
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise DnsFailoverError("Altare DNS record listing is invalid")
    return records


def apply_plan(
    actions: list[dict[str, str]],
    *,
    altr: str,
    domain: str,
    dry_run: bool = False,
    runner: Runner = subprocess.run,
) -> None:
    removed_by_name: dict[str, list[dict[str, str]]] = {}

    def restore_removed(name: str) -> None:
        for removed in removed_by_name.get(name, []):
            command = [
                altr, "dns", "records", "add", domain,
                removed["type"], name, removed["content"],
                "--ttl", removed["ttl"],
            ]
            try:
                _run(command, runner=runner, timeout=30)
            except (OSError, subprocess.SubprocessError):
                pass

    for action in actions:
        if action["action"] == "remove":
            command = [altr, "dns", "records", "rm", domain, action["id"]]
        else:
            command = [
                altr, "dns", "records", "add", domain,
                action["type"], action["name"], action["content"],
                "--ttl", action["ttl"],
            ]
        print(("DRY RUN " if dry_run else "") + " ".join(command))
        if dry_run:
            continue
        try:
            result = _run(command, runner=runner, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            if action["action"] == "add":
                restore_removed(action["name"])
            raise DnsFailoverError(f"Altare DNS {action['action']} failed") from exc
        if result.returncode != 0:
            if action["action"] == "add":
                restore_removed(action["name"])
            raise DnsFailoverError(f"Altare DNS {action['action']} failed")
        if action["action"] == "remove":
            removed_by_name.setdefault(action["name"], []).append(action)


def _backlog_is_clear(repo_root: Path, *, runner: Runner = subprocess.run) -> bool:
    fetched = _run(
        ["git", "-C", str(repo_root), "fetch", "origin", "main"],
        runner=runner,
        timeout=60,
    )
    if fetched.returncode != 0:
        return False
    count = _run(
        ["git", "-C", str(repo_root), "rev-list", "--count", "origin/main..HEAD"],
        runner=runner,
        timeout=20,
    )
    return count.returncode == 0 and count.stdout.strip() == "0"


def run_check(
    state_path: Path,
    repo_root: Path,
    config_path: Path = DEFAULT_CONFIG,
    *,
    altr: str | None = None,
    dry_run: bool = False,
    runner: Runner = subprocess.run,
    github_probes: Callable[..., bool] = probe_github,
    altare_probe: Callable[..., bool] = probe_altare,
) -> dict[str, Any]:
    config = load_config(config_path)
    effective_state_path = (
        state_path.with_name(state_path.stem + ".dry-run.json")
        if dry_run else state_path
    )
    state = read_state(effective_state_path)
    pages = tuple(github_probes(ip, runner=runner) for ip in GITHUB_IPS)
    # A standby probe only affects a decision when both primary probes fail.
    check_standby = state["mode"] == "github" and not any(pages)
    altare_healthy = altare_probe(runner=runner) if check_standby else False
    backlog_clear = False
    if (state["mode"] == "altare" and all(pages)
            and state["github_healthy"] >= GITHUB_RECOVERY_THRESHOLD - 1):
        backlog_clear = _backlog_is_clear(repo_root, runner=runner)
    updated, target = update_state(
        state, pages, altare_healthy, backlog_clear=backlog_clear,
    )
    selected_mode = target or state["mode"]
    if target is not None:
        executable = altr or shutil.which("altr") or str(DEFAULT_ALTR)
        current = list_records(executable, config["domain"], runner=runner)
        actions = plan_records(current, config, selected_mode)
        apply_plan(
            actions,
            altr=executable,
            domain=config["domain"],
            dry_run=dry_run,
            runner=runner,
        )
    write_state(effective_state_path, updated)
    print(
        f"news backup DNS: mode={state['mode']} target={selected_mode} "
        f"github={pages[0]},{pages[1]} altare={altare_healthy if check_standby else 'skipped'} "
        f"backlog_clear={backlog_clear}"
    )
    return updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-file", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--altr")
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args(argv)
    try:
        run_check(
            options.state_file,
            options.repo_root,
            options.config,
            altr=options.altr,
            dry_run=options.dry_run,
        )
    except (DnsFailoverError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"news backup DNS failover: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
