"""Verify backup news producer invariants without calling live models or GitHub."""
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import news_backup_producer as producer
import news_backup_static_publisher as publisher

SLOT = "2026-12-10T06:45Z"


def _write_minimal_site(site: Path, *, extra: dict[str, bytes] | None = None) -> None:
    files = {
        "index.html": b'<!doctype html><html lang="zh-Hant"><title>SKYTICAL</title></html>',
        "news/index.html": b'<!doctype html><html lang="zh-Hant"><title>News</title></html>',
        "en/index.html": b'<!doctype html><html lang="en"><title>SKYTICAL</title></html>',
        "en/news/index.html": b'<!doctype html><html lang="en"><title>News</title></html>',
        "robots.txt": b"User-agent: *\nAllow: /\n",
        "assets/style.css": b"body { color: #111; }\n",
    }
    if extra:
        files.update(extra)
    for rel, content in files.items():
        target = site / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def _ok(stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr=stderr)


def _fail(rc: int = 1, stderr: str = "boom") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout="", stderr=stderr)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null"),
        check=True,
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _offline_failure_fixture(tmp_path: Path):
    repo = tmp_path / "offline-repo"
    (repo / "data").mkdir(parents=True)
    ledger_path = repo / "data" / "paid-budget.json"
    ledger_path.write_bytes(
        b'{"schemaVersion":1,"days":{},"months":{},"reservations":{}}\n',
    )
    (repo / "data" / "news.json").write_text('{"existing":true}\n', encoding="utf-8")
    _git(repo, "init", "--quiet", "--initial-branch=main")
    _git(repo, "config", "user.name", "Offline recovery test")
    _git(repo, "config", "user.email", "offline@example.invalid")
    _git(repo, "add", "data")
    _git(repo, "commit", "--quiet", "-m", "seed offline recovery")
    return repo, _git(repo, "rev-parse", "HEAD").stdout.strip()


def test_produce_backup_runs_stages_audits_and_packs_publishable_zip(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    archive = tmp_path / "out" / "20261210T0645Z.zip"
    archive.parent.mkdir()
    commands: list[list[str]] = []

    def fake_runner(cmd, *, cwd, env):
        cmd_list = list(cmd)
        commands.append(cmd_list)
        if cmd_list[:2] == ["git", "status"]:
            return _ok("")
        if cmd_list[:3] == ["git", "diff", "--cached"]:
            return _ok("")
        if cmd_list[:2] == ["git", "rev-list"]:
            return _ok("abc123\n")
        if len(cmd_list) >= 2 and cmd_list[1] == "pipeline/build.py":
            _write_minimal_site(
                repo / "site",
                extra={
                    "admin/index.html": b"<html>private admin</html>",
                    "assets/admin.js": b"console.log('private');",
                },
            )
            return _ok("build ok\n")
        return _ok("")

    result = producer.produce_backup(
        SLOT,
        archive,
        root=repo,
        staging_noindex=True,
        push_data=True,
        sync_budget=True,
        python_exe="python",
        env={"GH_TOKEN": "test-token", "AVWIRE_PAID_BUDGET_ENABLED": "true"},
        runner=fake_runner,
        sleep=lambda _: None,
    )
    assert result.slot == SLOT
    assert result.archive == archive.resolve()
    assert result.pushed is True
    assert archive.is_file()

    # Budget refresh happened before fetch, and persist ran after write.
    joined = [" ".join(c) for c in commands]
    assert joined.index("python pipeline/paid_budget_sync.py refresh") < joined.index(
        "python pipeline/fetch.py"
    )
    assert joined.index("python pipeline/write.py") < joined.index(
        "python pipeline/paid_budget_sync.py persist"
    )
    assert "python tests/test_recent_image_quality.py" in joined

    # Private admin paths were excluded and robots.txt has Disallow: /
    with zipfile.ZipFile(archive, "r") as zf:
        names = set(zf.namelist())
        assert "index.html" in names
        assert "en/index.html" in names
        assert "admin/index.html" not in names
        assert "assets/admin.js" not in names
        assert "assets/style.css" in names
        assert "Disallow: /" in zf.read("robots.txt").decode("utf-8")

    # End-to-end compatibility with news_backup_static_publisher
    static_root = tmp_path / "www"
    static_root.mkdir()
    monkeypatch.setenv(publisher.STATIC_ROOT_ENV, str(static_root))
    published = publisher.publish(SLOT, archive, result.sha256)
    assert published["status"] == "published"


def test_produce_backup_persists_budget_even_when_write_fails(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    archive = tmp_path / "20261210T0645Z.zip"
    commands: list[list[str]] = []

    def failing_runner(cmd, *, cwd, env):
        cmd_list = list(cmd)
        commands.append(cmd_list)
        if cmd_list[:2] == ["git", "status"]:
            return _ok("")
        if len(cmd_list) >= 2 and cmd_list[1] == "pipeline/write.py":
            return _fail(1, "provider timeout")
        return _ok("")

    with pytest.raises(producer.BackupProductionError, match="pipeline/write.py failed"):
        producer.produce_backup(
            SLOT,
            archive,
            root=repo,
            python_exe="python",
            env={"GH_TOKEN": "test-token", "AVWIRE_PAID_BUDGET_ENABLED": "true"},
            runner=failing_runner,
            sleep=lambda _: None,
        )

    assert not archive.exists()
    joined = [" ".join(c) for c in commands]
    assert "python pipeline/paid_budget_sync.py refresh" in joined
    assert "python pipeline/paid_budget_sync.py persist" in joined
    assert "git checkout -- data" in joined
    assert "git clean -fd data" in joined


def test_produce_backup_requires_gh_token_when_paid_budget_enabled(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    archive = tmp_path / "20261210T0645Z.zip"

    with pytest.raises(producer.BackupProductionError, match="GH_TOKEN is required"):
        producer.produce_backup(
            SLOT,
            archive,
            root=repo,
            env={"AVWIRE_PAID_BUDGET_ENABLED": "true"},
            runner=lambda cmd, *, cwd, env: _ok(""),
        )


def test_produce_backup_rejects_dirty_working_tree(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    archive = tmp_path / "20261210T0645Z.zip"

    with pytest.raises(producer.BackupProductionError, match="working tree must be clean"):
        producer.produce_backup(
            SLOT,
            archive,
            root=repo,
            sync_budget=False,
            env={"AVWIRE_PAID_BUDGET_ENABLED": "false"},
            runner=lambda cmd, *, cwd, env: _ok(" M data/stats.json\n"),
        )


def test_scan_output_tree_blocks_secret_and_allows_commit_archive_fixture(tmp_path):
    repo = tmp_path / "repo"
    archive_page = repo / "site" / "changelog" / "commits" / "abc.html"
    archive_page.parent.mkdir(parents=True)
    archive_page.write_bytes(b"<p>nvapi-TESTFAKEKEY1234567890</p><p>&lt;think&gt;</p>")
    # Known fixture in commit archive is permitted
    producer.scan_output_tree(repo)

    # Real secret outside commit archive fails closed
    leaked = repo / "site" / "index.html"
    leaked.write_bytes(b"<html>nvapi-REALKEY123456789012345</html>")
    with pytest.raises(producer.BackupProductionError, match="secret-like string"):
        producer.scan_output_tree(repo)


def test_offline_production_commits_data_locally_without_github_or_budget_sync(tmp_path):
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    archive = tmp_path / "out" / "outage.zip"
    archive.parent.mkdir()
    commands = []

    def fake_runner(cmd, *, cwd, env):
        args = list(cmd)
        commands.append(args)
        if args[:2] == ["git", "status"]:
            return _ok("")
        if args[:3] == ["git", "diff", "--cached"]:
            return _fail(1, "staged data diff")
        if len(args) >= 2 and args[1] == "pipeline/build.py":
            _write_minimal_site(repo / "site")
        return _ok("")

    result = producer.produce_backup(
        SLOT,
        archive,
        root=repo,
        owner="altare",
        env={"AVWIRE_PAID_BUDGET_ENABLED": "true", "SKYTICAL_BACKUP_OFFLINE": "1"},
        runner=fake_runner,
        sleep=lambda _: None,
    )
    joined = [" ".join(command) for command in commands]
    assert result.pushed is False
    assert any("outage backup update" in command for command in joined)
    assert not any("git pull" in command or "git push" in command for command in joined)
    assert not any("data_merge" in command or "paid_budget_sync" in command for command in joined)
    assert not any("renew" in command for command in joined)
    assert all("GH_TOKEN" not in key for command in commands for key in command)


@pytest.mark.parametrize(
    "failure_stage",
    ("pipeline/image_qa.py", "tests/test_recent_image_quality.py"),
    ids=("before-local-commit", "after-local-commit"),
)
def test_offline_failure_rolls_back_news_and_keeps_paid_budget(
    tmp_path, failure_stage,
):
    repo, pre_head = _offline_failure_fixture(tmp_path)
    ledger_path = repo / "data" / "paid-budget.json"
    spent_ledger = (
        b'{"schemaVersion":1,"days":{"2026-12-10":{"total":10,"draft":10}},'
        b'"months":{"2026-12":{"total":10,"draft":10}},"reservations":{}}\n'
    )

    def runner(cmd, *, cwd, env):
        args = list(cmd)
        if args[0] == "git":
            return producer._default_runner(args, cwd=cwd, env=env)
        if len(args) > 1 and args[1] == "pipeline/write.py":
            ledger_path.write_bytes(spent_ledger)
            (repo / "data" / "news.json").write_text(
                '{"rejected":true}\n', encoding="utf-8",
            )
            (repo / "data" / "rejected-news.json").write_text(
                '{"rejected":true}\n', encoding="utf-8",
            )
        if len(args) > 1 and args[1] == failure_stage:
            return _fail(1, "forced offline audit failure")
        return _ok()

    archive_dir = tmp_path / "archives"
    archive_dir.mkdir()
    with pytest.raises(producer.BackupProductionError, match="forced offline audit failure"):
        producer.produce_backup(
            SLOT,
            archive_dir / "failed-outage.zip",
            root=repo,
            offline=True,
            env=dict(
                os.environ,
                AVWIRE_PAID_BUDGET_ENABLED="true",
                GIT_CONFIG_GLOBAL="/dev/null",
            ),
            python_exe="python",
            runner=runner,
            sleep=lambda _: None,
        )

    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "rev-parse", "HEAD^").stdout.strip() == pre_head
    assert _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout.splitlines() == [
        "data/paid-budget.json",
    ]
    assert _git(repo, "log", "-1", "--format=%s").stdout.strip().startswith(
        "outage paid budget update ",
    )
    assert ledger_path.read_bytes() == spent_ledger
    assert (repo / "data" / "news.json").read_text(encoding="utf-8") == (
        '{"existing":true}\n'
    )
    assert not (repo / "data" / "rejected-news.json").exists()
    assert _git(repo, "status", "--porcelain").stdout == ""
    assert head != pre_head
