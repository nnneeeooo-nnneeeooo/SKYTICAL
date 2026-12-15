"""Run the audited SKYTICAL hourly news pipeline for an external backup host.

Matches the executable contract expected by pipeline/news_backup_runner.py:
    news_backup_producer.py <utc-slot> <output-zip-path>

This module mirrors the production stages, shared paid-budget sync, concurrent
data-merge rebase/guard, image and secret/reasoning audits, and public-only ZIP
packaging used by .github/workflows/hourly.yml and news_backup_static_publisher.py.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import time
from typing import Callable, Sequence
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from news_run_lock import GitRefRunLock, validate_slot
import staging_preview_producer as preview

DEFAULT_REPOSITORY = "nnneeeooo-nnneeeooo/SKYTICAL"
DEFAULT_BRANCH = "main"
RESERVED_VERSION_NAME = "news-backup-version.json"

PIPELINE_STAGES: tuple[tuple[str, ...], ...] = (
    ("pipeline/fetch.py",),
    ("pipeline/news_search.py",),
    ("pipeline/dedupe.py",),
    ("pipeline/write.py",),
    ("pipeline/summary_guard.py",),
    ("pipeline/airport_codes.py",),
    ("pipeline/image_captions.py",),
    ("pipeline/images.py",),
    ("pipeline/image_fallbacks.py",),
    ("tests/test_image_captions.py",),
    ("pipeline/image_qa.py",),
    ("pipeline/search_prompts.py", "--daily-if-due"),
)

BUILD_STAGES: tuple[tuple[str, ...], ...] = (
    ("pipeline/build.py",),
    ("pipeline/radar_snapshot.py", "--optional"),
)

AUDIT_STAGES: tuple[tuple[str, ...], ...] = (
    ("tests/test_recent_image_quality.py",),
)

SCAN_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    (
        "secret-like string",
        re.compile(
            rb"nvapi-[A-Za-z0-9_-]{16,}"
            rb"|AIza[0-9A-Za-z_-]{20,}"
            rb"|sk-ant-[A-Za-z0-9_-]{16,}"
            rb"|sk-or-v1-[A-Za-z0-9_-]{16,}"
            rb"|oc_sk_[A-Za-z0-9_-]{16,}"
            rb"|gsk_[A-Za-z0-9_-]{16,}"
            rb"|Bearer [A-Za-z0-9_./+-]{20,}"
            rb"|\b(?:sk|rk)-(?:proj-)?[A-Za-z0-9_-]{24,}\b"
            rb"|\bgh[pousr]_[A-Za-z0-9_]{30,}\b"
            rb"|\bAKIA[0-9A-Z]{16}\b"
            rb"|-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
        ),
    ),
    (
        "reasoning trace",
        re.compile(rb"reasoning_content|<think>"),
    ),
)

ARCHIVE_FIXTURE_VALUES = frozenset({
    b"nvapi-TESTFAKEKEY1234567890",
    b"oc_sk_test-not-a-real-key",
    b"Bearer test-openai-key-not-real",
    b"reasoning_content",
    b"<think>",
})
ARCHIVE_PATH_RE = re.compile(
    r"^(?:commit-records/|changelog/commits/|[a-z]{2}/changelog/commits/)"
)
LANG_ATTR_RE = re.compile(r"<html\b[^>]*\blang=[\"']([^\"']+)", re.I)
REQUIRED_BILINGUAL_PAGES = (
    ("index.html", "zh"),
    ("news/index.html", "zh"),
    ("en/index.html", "en"),
    ("en/news/index.html", "en"),
)


class BackupProductionError(RuntimeError):
    """Raised when audited backup production cannot safely complete."""


@dataclass(frozen=True)
class ProductionResult:
    slot: str
    archive: Path
    sha256: str
    file_count: int
    zip_bytes: int
    pushed: bool


def _default_runner(
    cmd: Sequence[str], *, cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd),
        cwd=str(cwd),
        env=env,
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _run_checked(
    runner: Callable[..., subprocess.CompletedProcess],
    cmd: Sequence[str],
    *,
    cwd: Path,
    env: dict[str, str],
    label: str,
) -> subprocess.CompletedProcess:
    result = runner(cmd, cwd=cwd, env=env)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise BackupProductionError(
            f"{label} failed (exit {result.returncode}): {detail[:400]}"
        )
    return result


def _validate_archive_target(archive: Path) -> Path:
    expanded = archive.expanduser()
    if expanded.is_symlink():
        raise BackupProductionError("output archive path cannot be a symlink")
    resolved = expanded.resolve()
    if resolved.suffix.casefold() != ".zip":
        raise BackupProductionError("output archive path must end in .zip")
    if resolved.exists():
        raise BackupProductionError("refusing to overwrite an existing archive")
    if not resolved.parent.is_dir() or not os.access(resolved.parent, os.W_OK):
        raise BackupProductionError("output archive directory is not writable")
    return resolved


def scan_output_tree(root: Path, relative_dirs: Sequence[str] = ("site", "data")) -> None:
    """Fail closed if any secret-like string or reasoning trace appears in output."""
    for dirname in relative_dirs:
        base = root / dirname
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(base).as_posix()
            is_commit_archive = dirname == "site" and bool(ARCHIVE_PATH_RE.match(rel))
            data = path.read_bytes()
            for label, pattern in SCAN_PATTERNS:
                for match in pattern.finditer(data):
                    token = match.group(0)
                    if is_commit_archive and token in ARCHIVE_FIXTURE_VALUES:
                        continue
                    raise BackupProductionError(
                        f"{label} found in publishable output: {dirname}/{rel}"
                    )


def _validate_public_bilingual_site(site: Path, *, staging_noindex: bool) -> None:
    robots = site / "robots.txt"
    if staging_noindex:
        robots.write_text("User-agent: *\nDisallow: /\n", encoding="utf-8", newline="\n")
    elif not robots.is_file():
        raise BackupProductionError("built site is missing robots.txt")
    for rel, expected_lang in REQUIRED_BILINGUAL_PAGES:
        page = site / PurePosixPath(rel)
        if not page.is_file() or page.is_symlink() or page.stat().st_size == 0:
            raise BackupProductionError(f"required public page is missing: {rel}")
        html = page.read_text(encoding="utf-8", errors="replace")
        match = LANG_ATTR_RE.search(html)
        if not match or not match.group(1).lower().startswith(expected_lang):
            raise BackupProductionError(
                f"required public page has wrong html lang attribute: {rel}"
            )


def package_audited_site(
    site: Path,
    archive: Path,
    *,
    staging_noindex: bool = False,
) -> tuple[str, int, int]:
    """Filter public files from site/ and write an immutable audited ZIP atomically."""
    if not site.is_dir():
        raise BackupProductionError("build output directory site/ does not exist")
    _validate_public_bilingual_site(site, staging_noindex=staging_noindex)
    try:
        files = preview._public_files(site)
    except preview.PreviewProductionError as exc:
        raise BackupProductionError(str(exc)) from exc
    filtered = [
        (rel, path, payload)
        for rel, path, payload in files
        if rel.as_posix().casefold() != RESERVED_VERSION_NAME
    ]
    names = {rel.as_posix() for rel, _, _ in filtered}
    for required, _ in REQUIRED_BILINGUAL_PAGES:
        if required not in names:
            raise BackupProductionError(f"public ZIP is missing {required}")

    fd, temp_name = tempfile.mkstemp(prefix=".backup-", suffix=".zip", dir=archive.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(
            temp_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as zf:
            for rel, _, payload in filtered:
                info = zipfile.ZipInfo(rel.as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, payload)
        with temp_path.open("rb") as handle:
            os.fsync(handle.fileno())
        digest = hashlib.sha256(temp_path.read_bytes()).hexdigest()
        size = temp_path.stat().st_size
        os.replace(temp_path, archive)
        return digest, len(filtered), size
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _commit_and_replay_data(
    root: Path,
    branch: str,
    python_exe: str,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
    sleep: Callable[[float], None],
) -> None:
    _run_checked(runner, ["git", "add", "data"], cwd=root, env=env, label="git add data")
    diff = runner(["git", "diff", "--cached", "--quiet"], cwd=root, env=env)
    if diff.returncode == 1:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
        _run_checked(
            runner,
            ["git", "commit", "-q", "-m", f"hourly backup update {stamp}"],
            cwd=root,
            env=env,
            label="git commit data",
        )
    elif diff.returncode != 0:
        raise BackupProductionError("git diff --cached failed while staging data")

    _run_checked(
        runner,
        [python_exe, "pipeline/data_merge.py", "install"],
        cwd=root,
        env=env,
        label="data_merge install",
    )
    replayed = False
    for attempt in range(3):
        pull = runner(
            ["git", "pull", "--rebase", "-X", "theirs", "origin", branch],
            cwd=root,
            env=env,
        )
        if pull.returncode == 0:
            replayed = True
            break
        runner(["git", "rebase", "--abort"], cwd=root, env=env)
        if attempt < 2:
            sleep(5)
    if not replayed:
        raise BackupProductionError(
            f"data could not be replayed onto origin/{branch} after 3 attempts"
        )
    _run_checked(
        runner,
        [python_exe, "pipeline/data_merge.py", "guard", f"origin/{branch}"],
        cwd=root,
        env=env,
        label="data_merge guard",
    )


def _push_data_with_retry(
    root: Path,
    branch: str,
    python_exe: str,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
    sleep: Callable[[float], None],
) -> bool:
    _run_checked(runner, ["git", "add", "data"], cwd=root, env=env, label="git add data")
    diff = runner(["git", "diff", "--cached", "--quiet"], cwd=root, env=env)
    if diff.returncode == 1:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
        _run_checked(
            runner,
            ["git", "commit", "-q", "-m", f"hourly backup update {stamp}"],
            cwd=root,
            env=env,
            label="git commit data",
        )

    _run_checked(
        runner,
        [python_exe, "pipeline/data_merge.py", "install"],
        cwd=root,
        env=env,
        label="data_merge install",
    )
    for attempt in range(3):
        pull = runner(
            ["git", "pull", "--rebase", "-X", "theirs", "origin", branch],
            cwd=root,
            env=env,
        )
        if pull.returncode != 0:
            runner(["git", "rebase", "--abort"], cwd=root, env=env)
            if attempt < 2:
                sleep(5)
            continue
        _run_checked(
            runner,
            [python_exe, "pipeline/data_merge.py", "guard", f"origin/{branch}"],
            cwd=root,
            env=env,
            label="data_merge guard",
        )
        _run_checked(runner, ["git", "add", "data"], cwd=root, env=env, label="git add data")
        guarded_diff = runner(["git", "diff", "--cached", "--quiet"], cwd=root, env=env)
        if guarded_diff.returncode == 1:
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
            _run_checked(
                runner,
                ["git", "commit", "-q", "-m", f"keep protected edits {stamp}"],
                cwd=root,
                env=env,
                label="git commit protected edits",
            )
        ahead = _run_checked(
            runner,
            ["git", "rev-list", "-n", "1", f"origin/{branch}..HEAD"],
            cwd=root,
            env=env,
            label="git rev-list",
        )
        if not ahead.stdout.strip():
            return False
        pushed = runner(["git", "push", "origin", f"HEAD:refs/heads/{branch}"], cwd=root, env=env)
        if pushed.returncode == 0:
            return True
        if attempt < 2:
            sleep(5)
    raise BackupProductionError(f"data commit could not be pushed to origin/{branch}")


def _commit_data_locally(
    root: Path,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
) -> None:
    _run_checked(runner, ["git", "add", "data"], cwd=root, env=env, label="git add data")
    diff = runner(["git", "diff", "--cached", "--quiet"], cwd=root, env=env)
    if diff.returncode == 1:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
        _run_checked(
            runner,
            ["git", "commit", "-q", "-m", f"outage backup update {stamp}"],
            cwd=root,
            env=env,
            label="git commit data",
        )
    elif diff.returncode != 0:
        raise BackupProductionError("git diff --cached failed while staging data")


def _restore_offline_data_after_failure(
    root: Path,
    pre_head: str,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess],
) -> None:
    ledger_path = root / "data" / "paid-budget.json"
    ledger_bytes = ledger_path.read_bytes() if ledger_path.is_file() else None
    _run_checked(
        runner,
        ["git", "reset", "--hard", pre_head],
        cwd=root,
        env=env,
        label="git reset offline data",
    )
    _run_checked(
        runner,
        ["git", "clean", "-fd", "data"],
        cwd=root,
        env=env,
        label="git clean offline data",
    )
    if ledger_bytes is None:
        return

    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_bytes(ledger_bytes)
    _run_checked(
        runner,
        ["git", "add", "--", "data/paid-budget.json"],
        cwd=root,
        env=env,
        label="git add outage paid budget",
    )
    diff = runner(
        [
            "git", "diff", "--cached", "--quiet", pre_head,
            "--", "data/paid-budget.json",
        ],
        cwd=root,
        env=env,
    )
    if diff.returncode == 1:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
        _run_checked(
            runner,
            [
                "git", "commit", "-q", "-m", f"outage paid budget update {stamp}",
                "--", "data/paid-budget.json",
            ],
            cwd=root,
            env=env,
            label="git commit outage paid budget",
        )
    elif diff.returncode != 0:
        raise BackupProductionError("git diff failed while preserving outage paid budget")


def produce_backup(
    slot: str,
    archive_path: Path | str,
    *,
    root: Path,
    branch: str = DEFAULT_BRANCH,
    owner: str | None = None,
    staging_noindex: bool = False,
    push_data: bool = True,
    sync_budget: bool = True,
    offline: bool = False,
    python_exe: str = sys.executable,
    env: dict[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess] = _default_runner,
    sleep: Callable[[float], None] = time.sleep,
) -> ProductionResult:
    validate_slot(slot)
    repo_root = root.resolve()
    if not repo_root.is_dir():
        raise BackupProductionError("repository root does not exist")
    archive = _validate_archive_target(Path(archive_path))

    run_env = dict(os.environ if env is None else env)
    run_env.setdefault("GITHUB_REPOSITORY", DEFAULT_REPOSITORY)
    run_env["GITHUB_REF_NAME"] = branch
    run_env["NEWS_SLOT"] = slot
    run_env["PYTHONUNBUFFERED"] = "1"
    run_env.setdefault("AVWIRE_PAID_BUDGET_ENABLED", "true")
    run_env.setdefault("AVWIRE_LUNA_EDITORIAL", "true")
    run_env.setdefault("AVWIRE_FREE_FIRST", "true")
    run_env.setdefault("NEWS_WEB_SEARCH", "true")
    run_env.setdefault("SKYTICAL_REFRESH_ARTICLE_EMBEDDINGS", "true")
    offline = offline or run_env.get("SKYTICAL_BACKUP_OFFLINE") == "1"
    if offline:
        run_env["SKYTICAL_BACKUP_OFFLINE"] = "1"
        run_env.setdefault("GIT_AUTHOR_NAME", "skytical-bot")
        run_env.setdefault("GIT_AUTHOR_EMAIL", "bot@users.noreply.github.com")
        run_env.setdefault("GIT_COMMITTER_NAME", run_env["GIT_AUTHOR_NAME"])
        run_env.setdefault("GIT_COMMITTER_EMAIL", run_env["GIT_AUTHOR_EMAIL"])

    status = _run_checked(
        runner, ["git", "status", "--porcelain"], cwd=repo_root, env=run_env, label="git status"
    )
    if status.stdout.strip():
        raise BackupProductionError("working tree must be clean before backup production")

    pre_head = None
    if offline:
        pre_head = _run_checked(
            runner,
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            env=run_env,
            label="record offline backup head",
        ).stdout.strip()

    if owner and not offline:
        GitRefRunLock.from_repository(repo_root).renew(slot, owner)

    budget_active = (
        not offline
        and sync_budget
        and run_env.get("AVWIRE_PAID_BUDGET_ENABLED") == "true"
        and bool(run_env.get("GH_TOKEN"))
    )
    if (not offline and sync_budget
            and run_env.get("AVWIRE_PAID_BUDGET_ENABLED") == "true"
            and not run_env.get("GH_TOKEN")):
        raise BackupProductionError(
            "GH_TOKEN is required for shared paid budget sync when AVWIRE_PAID_BUDGET_ENABLED=true"
        )

    budget_refreshed = False
    try:
        if push_data and not offline:
            _run_checked(
                runner,
                ["git", "pull", "--ff-only", "origin", branch],
                cwd=repo_root,
                env=run_env,
                label="git pull",
            )

        if budget_active:
            _run_checked(
                runner,
                [python_exe, "pipeline/paid_budget_sync.py", "refresh"],
                cwd=repo_root,
                env=run_env,
                label="paid_budget_sync refresh",
            )
            budget_refreshed = True

        for stage in PIPELINE_STAGES:
            _run_checked(
                runner,
                [python_exe, *stage],
                cwd=repo_root,
                env=run_env,
                label=stage[0],
            )

        if budget_refreshed:
            _run_checked(
                runner,
                [python_exe, "pipeline/paid_budget_sync.py", "persist"],
                cwd=repo_root,
                env=run_env,
                label="paid_budget_sync persist",
            )

        if offline:
            _commit_data_locally(repo_root, run_env, runner)
        else:
            _commit_and_replay_data(repo_root, branch, python_exe, run_env, runner, sleep)

        for stage in BUILD_STAGES:
            _run_checked(
                runner,
                [python_exe, *stage],
                cwd=repo_root,
                env=run_env,
                label=stage[0],
            )

        for stage in AUDIT_STAGES:
            _run_checked(
                runner,
                [python_exe, *stage],
                cwd=repo_root,
                env=run_env,
                label=stage[0],
            )

        scan_output_tree(repo_root)
        digest, file_count, zip_bytes = package_audited_site(
            repo_root / "site", archive, staging_noindex=staging_noindex
        )
        pushed = False
        if push_data and not offline:
            pushed = _push_data_with_retry(
                repo_root, branch, python_exe, run_env, runner, sleep
            )
        return ProductionResult(
            slot=slot,
            archive=archive,
            sha256=digest,
            file_count=file_count,
            zip_bytes=zip_bytes,
            pushed=pushed,
        )
    except Exception:
        if offline:
            if not pre_head:
                raise BackupProductionError("could not restore offline data without its original HEAD")
            _restore_offline_data_after_failure(
                repo_root, pre_head, run_env, runner,
            )
        else:
            runner(["git", "checkout", "--", "data"], cwd=repo_root, env=run_env)
            runner(["git", "clean", "-fd", "data"], cwd=repo_root, env=run_env)
        raise
    finally:
        if budget_refreshed:
            runner(
                [python_exe, "pipeline/paid_budget_sync.py", "persist"],
                cwd=repo_root,
                env=run_env,
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slot", nargs="?", help="UTC :45 publication slot, e.g. 2026-12-10T06:45Z")
    parser.add_argument("archive", type=Path, nargs="?", help="new output ZIP path")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="clean SKYTICAL repository root",
    )
    parser.add_argument("--branch", default=DEFAULT_BRANCH, help="target branch (default: main)")
    parser.add_argument("--owner", default=None, help="lock owner to renew before starting")
    parser.add_argument(
        "--staging-noindex",
        action="store_true",
        help="write Disallow: / into robots.txt for staging rehearsals",
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="skip pushing data commits back to origin (dry-run/staging)",
    )
    parser.add_argument(
        "--skip-budget-sync",
        action="store_true",
        help="skip GitHub API paid_budget_sync (only when paid budget is disabled)",
    )
    parser.add_argument("--offline", action="store_true", help="produce without GitHub operations")
    options = parser.parse_args(argv)
    if options.slot is None or options.archive is None:
        parser.error("slot and archive are required")
    try:
        result = produce_backup(
            options.slot,
            options.archive,
            root=options.root,
            branch=options.branch,
            owner=options.owner,
            staging_noindex=options.staging_noindex,
            push_data=not options.no_push,
            sync_budget=not options.skip_budget_sync,
            offline=options.offline,
        )
    except (BackupProductionError, ValueError, OSError) as exc:
        print(f"news backup producer failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"backup ZIP ready: {result.archive} slot={result.slot} "
        f"files={result.file_count} bytes={result.zip_bytes} "
        f"sha256={result.sha256} pushed={str(result.pushed).lower()}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
