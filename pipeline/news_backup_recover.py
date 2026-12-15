"""Replay an Altare outage bundle from the GitHub Actions writer."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Callable
from urllib.parse import urlsplit

import requests

from common import save_json
import news_backup_producer as producer


PUBLISH_URL_ENV = "SKYTICAL_ALTARE_PUBLISH_URL"
PUBLISH_TOKEN_ENV = "SKYTICAL_ALTARE_PUBLISH_TOKEN"
DEFAULT_BRANCH = "main"
MAX_BUNDLE_BYTES = 20 * 1024 * 1024
SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PAID_BUDGET_COMPONENTS = ("draft", "review", "summary")
PAID_BUDGET_PERIODS = ("days", "months")
PAID_BUDGET_FLAGS = ("warned", "warned_usd2")


class RecoveryError(RuntimeError):
    pass


class AltareUnavailable(RuntimeError):
    pass


def _publisher_config(env: dict[str, str]) -> tuple[str, dict[str, str]]:
    url = env.get(PUBLISH_URL_ENV, "").strip().rstrip("/")
    token = env.get(PUBLISH_TOKEN_ENV, "").strip()
    parsed = urlsplit(url)
    if (parsed.scheme not in {"https", "http"} or not parsed.netloc
            or parsed.username or parsed.password or len(token) < 32):
        raise AltareUnavailable("publisher URL or token is not configured")
    return url, {"Authorization": f"Bearer {token}"}


def _request(method: str, url: str, *, headers: dict[str, str], timeout: int,
             **kwargs):
    try:
        response = getattr(requests, method)(url, headers=headers, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise AltareUnavailable("Altare request failed") from exc
    if response.status_code >= 500 or response.status_code in {408, 429}:
        raise AltareUnavailable(f"Altare returned HTTP {response.status_code}")
    return response


def _get_json(base_url: str, headers: dict[str, str], path: str) -> dict | None:
    response = _request("get", f"{base_url}{path}", headers=headers, timeout=20)
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise RecoveryError(f"Altare {path} returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except (ValueError, requests.RequestException) as exc:
        raise RecoveryError(f"Altare {path} returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise RecoveryError(f"Altare {path} returned invalid JSON")
    return payload


def _validate_metadata(metadata: dict) -> tuple[str, str, int, str]:
    head = metadata.get("head")
    base = metadata.get("base")
    size = metadata.get("bytes")
    digest = metadata.get("sha256")
    if (not isinstance(head, str) or not SHA1_RE.fullmatch(head)
            or not isinstance(base, str) or not SHA1_RE.fullmatch(base)
            or type(size) is not int or not 0 < size <= MAX_BUNDLE_BYTES
            or not isinstance(digest, str) or not SHA256_RE.fullmatch(digest)):
        raise RecoveryError("Altare outage bundle metadata is invalid")
    return head, base, size, digest


def _validate_paid_budget_ledger(row: object) -> dict:
    try:
        if not isinstance(row, dict) or row["schemaVersion"] != 1:
            raise ValueError
        for period in PAID_BUDGET_PERIODS:
            if not isinstance(row[period], dict):
                raise ValueError
            for counts in row[period].values():
                if (not isinstance(counts, dict)
                        or any(type(value) is not int or value < 0
                               for value in counts.values())
                        or set(counts) - {
                            "total", "draft", "review", "summary",
                            "warned", "warned_usd2",
                        }
                        or counts.get("total", 0) != sum(
                            counts.get(key, 0) for key in PAID_BUDGET_COMPONENTS
                        )):
                    raise ValueError
        if not isinstance(row["reservations"], dict):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise RecoveryError("paid budget ledger schema is invalid") from exc
    return row


def _parse_paid_budget_ledger(text: str) -> dict:
    try:
        row = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise RecoveryError("paid budget ledger JSON is invalid") from exc
    return _validate_paid_budget_ledger(row)


def _read_paid_budget_tree(
    repo: Path,
    revision: str,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
) -> dict:
    result = _run_checked(
        runner,
        ["git", "show", f"{revision}:data/paid-budget.json"],
        root=repo,
        env=env,
        label=f"read paid budget at {revision}",
    )
    return _parse_paid_budget_ledger(result.stdout)


def _merge_paid_budget_ledgers(online: dict, base: dict, head: dict) -> dict:
    merged = dict(online)
    for period in PAID_BUDGET_PERIODS:
        merged_period = {}
        keys = list(online[period])
        seen = set(keys)
        for source in (base[period], head[period]):
            for key in source:
                if key not in seen:
                    keys.append(key)
                    seen.add(key)
        for key in keys:
            online_counts = online[period].get(key, {})
            base_counts = base[period].get(key, {})
            head_counts = head[period].get(key, {})
            values = {
                component: max(
                    0,
                    online_counts.get(component, 0)
                    + head_counts.get(component, 0)
                    - base_counts.get(component, 0),
                )
                for component in PAID_BUDGET_COMPONENTS
            }
            values["total"] = sum(values.values())
            for flag in PAID_BUDGET_FLAGS:
                if any(flag in row for row in (online_counts, base_counts, head_counts)):
                    values[flag] = max(
                        row.get(flag, 0)
                        for row in (online_counts, base_counts, head_counts)
                    )
            counts = {
                name: values[name] for name in online_counts if name in values
            }
            for name in ("total", *PAID_BUDGET_COMPONENTS, *PAID_BUDGET_FLAGS):
                if name in values and name not in counts:
                    counts[name] = values[name]
            merged_period[key] = counts
        merged[period] = merged_period

    reservations = dict(online["reservations"])
    for token in set(base["reservations"]) - set(head["reservations"]):
        reservations.pop(token, None)
    for token, reservation in head["reservations"].items():
        if token not in base["reservations"]:
            reservations[token] = reservation
    merged["reservations"] = reservations
    return _validate_paid_budget_ledger(merged)


def _paid_budget_merge_exists(
    repo: Path,
    head_sha: str,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
) -> bool:
    subject = f"Merge outage paid API usage {head_sha}"
    subjects = _run_checked(
        runner,
        ["git", "log", "origin/main", "--format=%s"],
        root=repo,
        env=env,
        label="inspect outage paid budget merge history",
    ).stdout.splitlines()
    return subject in subjects


def _merge_and_push_paid_budget(
    repo: Path,
    online: dict,
    base: dict,
    head: dict,
    head_sha: str,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
    sleep: Callable[[float], None],
) -> None:
    if head == base:
        return
    _run_checked(
        runner,
        ["git", "fetch", "origin", DEFAULT_BRANCH],
        root=repo,
        env=env,
        label="refresh main before outage paid budget merge",
    )
    merge_subject = f"Merge outage paid API usage {head_sha}"
    if _paid_budget_merge_exists(repo, head_sha, env, runner):
        return

    merged = _merge_paid_budget_ledgers(online, base, head)
    ledger_path = repo / "data" / "paid-budget.json"
    current = _parse_paid_budget_ledger(ledger_path.read_text(encoding="utf-8"))
    if merged == current:
        return

    save_json(ledger_path, merged)
    _run_checked(
        runner,
        ["git", "add", "--", "data/paid-budget.json"],
        root=repo,
        env=env,
        label="stage merged outage paid budget",
    )
    staged = runner(
        ["git", "diff", "--cached", "--quiet", "--", "data/paid-budget.json"],
        cwd=repo,
        env=env,
    )
    if staged.returncode == 0:
        return
    if staged.returncode != 1:
        raise RecoveryError("could not inspect merged outage paid budget")

    _run_checked(
        runner,
        [
            "git", "commit", "-q", "-m", merge_subject,
            "--", "data/paid-budget.json",
        ],
        root=repo,
        env=env,
        label="commit merged outage paid budget",
    )

    try:
        producer._push_data_with_retry(
            repo, DEFAULT_BRANCH, sys.executable, env, runner, sleep,
        )
    except producer.BackupProductionError as exc:
        raise RecoveryError(
            f"outage paid budget merge push failed; no acknowledgement sent: {exc}"
        ) from exc


def _run_checked(
    runner: Callable[..., subprocess.CompletedProcess],
    command: list[str],
    *,
    root: Path,
    env: dict[str, str],
    label: str,
) -> subprocess.CompletedProcess:
    try:
        result = runner(command, cwd=root, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RecoveryError(f"{label} could not start") from exc
    if result.returncode:
        detail = (result.stderr or "").strip()
        suffix = f": {detail}" if detail else ""
        raise RecoveryError(f"{label} failed{suffix}")
    return result


def _restore_checkout(
    repo: Path,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
    branch: str | None,
    head: str,
) -> None:
    try:
        runner(["git", "rebase", "--abort"], cwd=repo, env=env)
    except Exception:
        pass
    checkout = ["git", "checkout", "-f"]
    if branch:
        checkout.extend(["-B", branch, head])
    else:
        checkout.extend(["--detach", head])
    try:
        runner(checkout, cwd=repo, env=env)
    except Exception:
        pass


def _replay_outage_bundle(
    repo: Path,
    head: str,
    base: str,
    bundle_bytes: bytes,
    base_url: str,
    headers: dict[str, str],
    run_env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
    sleep: Callable[[float], None],
) -> str:
    shallow = _run_checked(
        runner, ["git", "rev-parse", "--is-shallow-repository"],
        root=repo, env=run_env, label="inspect Git history",
    )
    if shallow.stdout.strip() == "true":
        _run_checked(
            runner, ["git", "fetch", "--unshallow", "origin", DEFAULT_BRANCH],
            root=repo, env=run_env, label="fetch complete main history",
        )
    _run_checked(
        runner, ["git", "fetch", "origin", DEFAULT_BRANCH],
        root=repo, env=run_env, label="fetch current main",
    )

    with tempfile.TemporaryDirectory(prefix="skytical-outage-recovery-") as directory:
        bundle = Path(directory) / "outage-backlog.bundle"
        bundle.write_bytes(bundle_bytes)
        _run_checked(
            runner, ["git", "bundle", "verify", str(bundle)],
            root=repo, env=run_env, label="git bundle verify",
        )
        _run_checked(
            runner, ["git", "fetch", str(bundle), head],
            root=repo, env=run_env, label="git fetch outage bundle",
        )
        fetched = _run_checked(
            runner, ["git", "rev-parse", "FETCH_HEAD"],
            root=repo, env=run_env, label="resolve outage bundle head",
        ).stdout.strip()
        if fetched != head:
            raise RecoveryError("fetched outage bundle head does not match its metadata")

    base_on_main = runner(
        ["git", "merge-base", "--is-ancestor", base, "origin/main"],
        cwd=repo,
        env=run_env,
    )
    if base_on_main.returncode == 1:
        raise RecoveryError("outage bundle base is not an ancestor of origin/main")
    if base_on_main.returncode != 0:
        raise RecoveryError("could not validate outage bundle base against origin/main")
    base_on_head = runner(
        ["git", "merge-base", "--is-ancestor", base, head],
        cwd=repo,
        env=run_env,
    )
    if base_on_head.returncode != 0:
        raise RecoveryError("outage bundle base is not an ancestor of its head")
    changed_paths = _run_checked(
        runner, ["git", "diff", "--name-only", "-z", base, head],
        root=repo, env=run_env, label="inspect outage bundle changes",
    ).stdout.split("\0")
    if any(path and not path.startswith("data/") for path in changed_paths):
        raise RecoveryError("outage bundle contains changes outside data/")

    ledger_online = _read_paid_budget_tree(repo, "origin/main", run_env, runner)
    ledger_base = _read_paid_budget_tree(repo, base, run_env, runner)
    ledger_head = _read_paid_budget_tree(repo, head, run_env, runner)

    if _paid_budget_merge_exists(repo, head, run_env, runner):
        merged = _run_checked(
            runner, ["git", "rev-parse", "origin/main"],
            root=repo, env=run_env, label="resolve already pushed main revision",
        ).stdout.strip()
    else:
        recovery_branch = f"outage-recovery-{head[:12]}"
        _run_checked(
            runner, ["git", "checkout", "-B", recovery_branch, head],
            root=repo, env=run_env, label="checkout outage bundle",
        )
        try:
            producer._push_data_with_retry(
                repo, DEFAULT_BRANCH, sys.executable, run_env, runner, sleep,
            )
        except producer.BackupProductionError as exc:
            raise RecoveryError(
                f"outage backlog replay failed; no acknowledgement sent: {exc}"
            ) from exc

        _merge_and_push_paid_budget(
            repo, ledger_online, ledger_base, ledger_head, head,
            run_env, runner, sleep,
        )

        merged = _run_checked(
            runner, ["git", "rev-parse", "HEAD"],
            root=repo, env=run_env, label="resolve pushed main revision",
        ).stdout.strip()
    if not SHA1_RE.fullmatch(merged):
        raise RecoveryError("pushed main revision is invalid")
    _run_checked(
        runner, ["git", "checkout", "-B", DEFAULT_BRANCH, merged],
        root=repo, env=run_env, label="restore main checkout",
    )
    response = _request(
        "put",
        f"{base_url}/outage/bundle-ack",
        headers={**headers, "Content-Type": "application/json"},
        timeout=20,
        json={"head": head, "merged": merged},
    )
    if response.status_code != 200:
        raise RecoveryError(
            f"Altare outage acknowledgement returned HTTP {response.status_code}"
        )
    return f"recovered outage backlog head={head} merged={merged}"


def recover_outage_backlog(
    root: Path | str,
    *,
    env: dict[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess] = producer._default_runner,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    repo = Path(root).resolve()
    if not repo.is_dir():
        raise RecoveryError("repository root does not exist")
    run_env = dict(os.environ if env is None else env)
    run_env.setdefault("GITHUB_REPOSITORY", producer.DEFAULT_REPOSITORY)
    run_env["GITHUB_REF_NAME"] = DEFAULT_BRANCH
    run_env.setdefault("GIT_TERMINAL_PROMPT", "0")
    run_env.setdefault("GIT_AUTHOR_NAME", "skytical-bot")
    run_env.setdefault("GIT_AUTHOR_EMAIL", "bot@users.noreply.github.com")
    run_env.setdefault("GIT_COMMITTER_NAME", run_env["GIT_AUTHOR_NAME"])
    run_env.setdefault("GIT_COMMITTER_EMAIL", run_env["GIT_AUTHOR_EMAIL"])
    base_url, headers = _publisher_config(run_env)

    metadata = _get_json(base_url, headers, "/outage/bundle-meta")
    if metadata is None:
        return "no outage backlog"
    head, base, expected_size, expected_digest = _validate_metadata(metadata)
    acknowledgement = _get_json(base_url, headers, "/outage/bundle-ack")
    if acknowledgement is not None:
        ack_head = acknowledgement.get("head")
        merged = acknowledgement.get("merged")
        if (not isinstance(ack_head, str) or not SHA1_RE.fullmatch(ack_head)
                or not isinstance(merged, str) or not SHA1_RE.fullmatch(merged)):
            raise RecoveryError("Altare outage acknowledgement is invalid")
        if ack_head == head:
            return "no outage backlog"

    response = _request(
        "get", f"{base_url}/outage/bundle", headers=headers, timeout=60,
    )
    if response.status_code != 200:
        raise RecoveryError(f"Altare outage bundle returned HTTP {response.status_code}")
    bundle_bytes = response.content
    if (len(bundle_bytes) != expected_size
            or hashlib.sha256(bundle_bytes).hexdigest() != expected_digest):
        raise RecoveryError("Altare outage bundle failed its size or SHA-256 check")

    status = _run_checked(
        runner, ["git", "status", "--porcelain"],
        root=repo, env=run_env, label="inspect recovery checkout",
    )
    if status.stdout.strip():
        raise RecoveryError("working tree must be clean before outage recovery")

    original_head = _run_checked(
        runner, ["git", "rev-parse", "HEAD"],
        root=repo, env=run_env, label="record original checkout",
    ).stdout.strip()
    if not SHA1_RE.fullmatch(original_head):
        raise RecoveryError("original checkout revision is invalid")
    original_branch = _run_checked(
        runner, ["git", "branch", "--show-current"],
        root=repo, env=run_env, label="record original branch",
    ).stdout.strip() or None

    try:
        return _replay_outage_bundle(
            repo, head, base, bundle_bytes, base_url, headers, run_env, runner, sleep,
        )
    except (RecoveryError, producer.BackupProductionError, OSError, AltareUnavailable):
        _restore_checkout(repo, run_env, runner, original_branch, original_head)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    options = parser.parse_args(argv)
    try:
        print(recover_outage_backlog(options.root))
        return 0
    except AltareUnavailable as exc:
        print(f"warning: outage recovery skipped because {exc}", file=sys.stderr)
        return 0
    except (RecoveryError, producer.BackupProductionError, OSError) as exc:
        print(f"news backup recovery failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
