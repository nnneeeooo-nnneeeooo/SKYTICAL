"""Tests for the staging-only canonical preview producer."""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import staging_preview_producer as producer  # noqa: E402


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def _fixture_repo(root: Path, *, missing_english: bool = False,
                  fail_build: bool = False, leak_secret: bool = False,
                  network_attempt: bool = False, render_failures: int = 0) -> Path:
    root.mkdir(parents=True)
    pipeline_dir = root / "pipeline"
    pipeline_dir.mkdir()
    site_lines = [
        "from pathlib import Path",
        "site = Path(__file__).resolve().parent.parent / 'site'",
        "assert not (Path(__file__).resolve().parent.parent / 'data' / 'paid-budget.json').exists()",
        "def write(name, text):",
        "    path = site / name",
        "    path.parent.mkdir(parents=True, exist_ok=True)",
        "    path.write_text(text, encoding='utf-8')",
        "write('index.html', '<html lang=\"zh-Hant-TW\"><body>繁體中文首頁</body></html>')",
        "write('news/index.html', '<html lang=\"zh-Hant-TW\"><body>新聞</body></html>')",
    ]
    if not missing_english:
        site_lines.extend([
            "write('en/index.html', '<html lang=\"en\"><body>English home</body></html>')",
            "write('en/news/index.html', '<html lang=\"en\"><body>News</body></html>')",
        ])
    site_lines.extend([
        "write('admin/index.html', 'private editor')",
        "write('admin/articles.json', '{\"internal\":true}')",
        "write('m/secret/draft/index.html', 'private draft')",
        "write('u/secret/index.html', 'private dashboard')",
        "write('assets/site.css', 'body { color: navy; }')",
        "write('assets/admin.js', 'private admin code')",
        "write('assets/admin-activate.js', 'private admin code')",
        "write('assets/manual.js', 'private manual code')",
        "write('assets/copilot.js', 'private copilot code')",
        "write('assets/traffic-dashboard-app.html', 'private dashboard')",
        "write('robots.txt', 'placeholder')",
    ])
    if network_attempt:
        site_lines.extend([
            "import socket",
            "try:",
            "    socket.getaddrinfo('127.0.0.1', 80)",
            "except OSError:",
            "    pass",
            "try:",
            "    socket.create_connection(('127.0.0.1', 9), timeout=0.01)",
            "except OSError:",
            "    pass",
        ])
    if leak_secret:
        site_lines.append(
            "write('assets/app.js', 'const key = \"ghp_123456789012345678901234567890123456\";')"
        )
    else:
        site_lines.append("write('assets/app.js', 'console.log(\"public\");')")
    if fail_build:
        site_lines.append("raise SystemExit(7)")
    site_lines.extend([
        f"print('build: 1 articles, 0 flashes, 0 incidents, 4 pages, {render_failures} failed -> site/')",
    ])
    (pipeline_dir / "build.py").write_text("\n".join(site_lines) + "\n", encoding="utf-8")

    _git(root, "init")
    _git(root, "config", "user.name", "Preview Test")
    _git(root, "config", "user.email", "preview@example.invalid")
    data_dir = root / "data"
    data_dir.mkdir()
    (data_dir / "paid-budget.json").write_text("private ledger", encoding="utf-8")
    (root / "README.md").write_text("not a build input", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "fixture")
    return root


def test_preview_zip_is_bilingual_root_relative_and_private_filtered(tmp_path):
    repo = _fixture_repo(tmp_path / "repo")
    output = tmp_path / "preview.zip"

    result = producer.produce_preview(repo, output)

    assert result.path == output.resolve()
    assert result.file_count > 0
    assert len(result.source_commit) == 40
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert "index.html" in names
        assert "news/index.html" in names
        assert "en/index.html" in names
        assert "en/news/index.html" in names
        assert "assets/site.css" in names
        assert "preview-manifest.json" in names
        assert not any(
            name.startswith(("admin/", "m/", "u/"))
            or name in {
                "assets/admin.js", "assets/admin-activate.js",
                "assets/manual.js", "assets/copilot.js",
                "assets/traffic-dashboard-app.html",
            }
            for name in names
        )
        manifest = json.loads(archive.read("preview-manifest.json"))
        assert manifest["mode"] == "offline-canonical-rebuild"
        assert manifest["newArticlesGenerated"] is False
        assert manifest["networkAccess"] == "blocked"
        assert manifest["networkAttempts"] == 0
        assert "modelCalls" not in manifest
        assert manifest["sourceCommit"] == result.source_commit
        assert manifest["languages"] == ["zh", "en"]
        robots = archive.read("robots.txt").decode("utf-8")
        assert "Disallow: /" in robots
        assert "Sitemap:" not in robots
        assert all("site/" not in item["path"] for item in manifest["files"])


def test_preview_uses_committed_snapshot_not_dirty_worktree(tmp_path):
    repo = _fixture_repo(tmp_path / "repo")
    build_script = repo / "pipeline" / "build.py"
    build_script.write_text(
        build_script.read_text(encoding="utf-8").replace(
            "繁體中文首頁", "DIRTY WORKTREE SHOULD NOT APPEAR"
        ),
        encoding="utf-8",
    )
    output = tmp_path / "committed.zip"

    producer.produce_preview(repo, output)

    with zipfile.ZipFile(output) as archive:
        assert "繁體中文首頁" in archive.read("index.html").decode("utf-8")
        assert "DIRTY WORKTREE SHOULD NOT APPEAR" not in archive.read(
            "index.html"
        ).decode("utf-8")


def test_failed_build_does_not_create_output(tmp_path):
    repo = _fixture_repo(tmp_path / "repo", fail_build=True)
    output = tmp_path / "failed.zip"

    try:
        producer.produce_preview(repo, output)
    except producer.PreviewProductionError:
        pass
    else:
        raise AssertionError("build failure must be rejected")
    assert not output.exists()


def test_incomplete_bilingual_build_does_not_create_output(tmp_path):
    repo = _fixture_repo(tmp_path / "repo", missing_english=True)
    output = tmp_path / "incomplete.zip"

    try:
        producer.produce_preview(repo, output)
    except producer.PreviewProductionError:
        pass
    else:
        raise AssertionError("missing English pages must be rejected")
    assert not output.exists()


def test_secret_like_content_does_not_create_output(tmp_path):
    repo = _fixture_repo(tmp_path / "repo", leak_secret=True)
    output = tmp_path / "secret.zip"

    try:
        producer.produce_preview(repo, output)
    except producer.PreviewProductionError as exc:
        assert "credential-like" in str(exc)
    else:
        raise AssertionError("credential-like content must be rejected")
    assert not output.exists()


def test_existing_zip_is_never_overwritten(tmp_path):
    repo = _fixture_repo(tmp_path / "repo")
    output = tmp_path / "existing.zip"
    output.write_bytes(b"keep this file")

    try:
        producer.produce_preview(repo, output)
    except producer.PreviewProductionError:
        pass
    else:
        raise AssertionError("existing ZIP must not be overwritten")
    assert output.read_bytes() == b"keep this file"



def test_network_attempts_are_blocked_and_no_zip_is_written(tmp_path):
    repo = _fixture_repo(tmp_path / "repo", network_attempt=True)
    output = tmp_path / "network.zip"

    try:
        producer.produce_preview(repo, output)
    except producer.PreviewProductionError as exc:
        assert "attempted network access" in str(exc)
    else:
        raise AssertionError("network use must be blocked and rejected")
    assert not output.exists()


def test_partial_render_failure_does_not_create_output(tmp_path):
    repo = _fixture_repo(tmp_path / "repo", render_failures=1)
    output = tmp_path / "partial.zip"

    try:
        producer.produce_preview(repo, output)
    except producer.PreviewProductionError as exc:
        assert "failed render" in str(exc)
    else:
        raise AssertionError("partial build must be rejected")
    assert not output.exists()
