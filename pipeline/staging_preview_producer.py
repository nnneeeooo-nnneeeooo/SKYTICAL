"""Build a staging-only bilingual preview ZIP from committed canonical data.

This is a build replay, not a news producer: it never calls fetch, write,
briefing, provider, paid-budget, or publication code.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

BUILD_TIMEOUT_SECONDS = 600
BUILD_INPUT_DIRS = (
    "pipeline", "templates", "static", "public",
    "data/articles", "data/briefings", "data/raw",
)
BUILD_INPUT_FILES = frozenset({
    "data/flashes.json", "data/incidents.json", "data/sources.json",
    "data/stats.json", "data/image-captions.json",
    "data/search-prompts.json", "data/search-prompt-aliases.json",
    "config/airline_icao_codes.json", "config/aircraft_types.json",
    "config/tw_civil_airports.json", "config/english_labels.json",
    "config/briefing_editions.json", "config/headline_pins.json",
    "config/search_aliases.json", "config/team.json",
    "config/changelog.json", "config/commit-records.json",
    "config/manufacturer_sources.json",
})
PRIVATE_PATH_COMPONENTS = frozenset({
    "admin", "m", "u", "private", "internal", "raw", "pending", "drafts",
    "data", "debug", ".git", ".github", ".aws", ".codex", ".agents",
    ".venv", "backup",
})
PRIVATE_ASSET_PREFIXES = ("admin", "manual", "copilot", "traffic-dashboard", "usage")
PRIVATE_ASSET_NAMES = frozenset({
    "admin.css", "admin.js", "admin-core.js", "admin-entry.js",
    "manual.css", "manual.js", "manual-image-relation.js",
    "copilot.css", "copilot.js",
    "traffic-dashboard.css", "traffic-dashboard.js",
    "traffic-dashboard-app.html", "usage.css",
})
PRIVATE_FILE_NAMES = frozenset({
    ".env", ".env.local", ".env.production", ".env.development",
    "credentials.json", "secrets.json", "paid-budget.json", "usage.json",
})
SECRET_PATTERNS = (
    re.compile(rb"\b(?:sk|rk)-(?:proj-)?[A-Za-z0-9_-]{24,}\b"),
    re.compile(rb"\bgh[pousr]_[A-Za-z0-9_]{30,}\b"),
    re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    re.compile(
        rb"(?i)(?:api[_-]?key|secret|access[_-]?token)\s*[:=]\s*"
        rb"[\"']?[A-Za-z0-9/_+=.-]{24,}"
    ),
)
BUILD_SUMMARY = re.compile(
    r"build:\s+(?P<articles>\d+)\s+articles,\s+"
    r"(?P<flashes>\d+)\s+flashes,\s+"
    r"(?P<incidents>\d+)\s+incidents,\s+"
    r"(?P<pages>\d+)\s+pages,\s+"
    r"(?P<failed>\d+)\s+failed\s+->"
)
GOOGLE_VERIFY_FILE = re.compile(r"^google[0-9a-f]{8,}\.html$", re.I)


OFFLINE_BUILD_RUNNER = r"""
import runpy
import socket
import sys

attempts = []

class OfflineNetworkAttempt(OSError):
    pass

def deny(name):
    def blocked(*args, **kwargs):
        attempts.append(name)
        raise OfflineNetworkAttempt("network access is disabled for staging build")
    return blocked

for name in ("getaddrinfo", "gethostbyname", "gethostbyaddr", "create_connection"):
    setattr(socket, name, deny(name))
for name in ("connect", "connect_ex", "send", "sendall", "sendto", "sendmsg"):
    if hasattr(socket.socket, name):
        setattr(socket.socket, name, deny("socket." + name))

script = sys.argv[1]
sys.argv = [script]
try:
    runpy.run_path(script, run_name="__main__")
finally:
    print("STAGING_NETWORK_ATTEMPTS=" + str(len(attempts)))
"""


class PreviewProductionError(RuntimeError):
    """Raised when a safe, complete preview cannot be produced."""


@dataclass(frozen=True)
class PreviewResult:
    path: Path
    source_commit: str
    file_count: int
    zh_pages: int
    en_pages: int
    article_count: int
    sha256: str


def _runtime_environment() -> dict[str, str]:
    """Pass only runtime necessities; never pass model or publishing secrets."""
    env = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "TEMP", "TMP", "TMPDIR")
        if os.environ.get(key)
    }
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONNOUSERSITE": "1",
        "AVWIRE_BASE_PATH": "",
        "AVWIRE_SITE_ORIGIN": "https://skytical.tech",
    })
    return env


def _git(repo_root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-c", f"safe.directory={repo_root.as_posix()}", "-C", str(repo_root), *args],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_runtime_environment(),
    )
    if completed.returncode:
        stderr = completed.stderr.decode("utf-8", "replace").strip()
        raise PreviewProductionError(
            f"git {' '.join(args[:2])} failed with exit code "
            f"{completed.returncode}: {stderr[:400]}"
        )
    return completed.stdout.decode("utf-8", "strict").strip()


def _resolve_commit(repo_root: Path, revision: str) -> str:
    commit = _git(
        repo_root, "rev-parse", "--verify", "--end-of-options",
        f"{revision}^{{commit}}",
    )
    if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit):
        raise PreviewProductionError("git did not resolve a full commit id")
    return commit.lower()


def _archive_pathspecs(repo_root: Path, commit: str) -> list[str]:
    tracked = set(_git(repo_root, "ls-tree", "-r", "--name-only", commit).splitlines())
    pathspecs = [
        directory for directory in BUILD_INPUT_DIRS
        if any(path.startswith(directory + "/") for path in tracked)
    ]
    pathspecs.extend(sorted(path for path in BUILD_INPUT_FILES if path in tracked))
    if "pipeline/build.py" not in tracked:
        raise PreviewProductionError("committed snapshot has no pipeline/build.py")
    return pathspecs


def _safe_extract_archive(archive_path: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    destination_real = destination.resolve()
    with tarfile.open(archive_path, mode="r:") as archive:
        for member in archive:
            raw_name = member.name
            if (not raw_name or "\\" in raw_name or "\x00" in raw_name
                    or raw_name.startswith("/")):
                raise PreviewProductionError("committed archive has an unsafe path")
            name = raw_name[:-1] if member.isdir() and raw_name.endswith("/") else raw_name
            parts = name.split("/")
            if (not name or any(part in {"", ".", ".."} for part in parts)
                    or PureWindowsPath(name).drive
                    or PureWindowsPath(name).is_absolute()):
                raise PreviewProductionError("committed archive has an unsafe path")
            relative = PurePosixPath(name)
            target = destination.joinpath(*relative.parts)
            try:
                target.resolve().relative_to(destination_real)
            except ValueError as exc:
                raise PreviewProductionError(
                    "committed archive escapes its temporary root"
                ) from exc
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                raise PreviewProductionError(
                    "committed archive contains a link or special file"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                raise PreviewProductionError("committed archive has duplicate paths")
            source = archive.extractfile(member)
            if source is None:
                raise PreviewProductionError("committed archive file is unreadable")
            with source, target.open("xb") as output:
                shutil.copyfileobj(source, output)


def _private_output_path(relative: PurePosixPath) -> bool:
    parts = [part.casefold() for part in relative.parts]
    name = parts[-1] if parts else ""
    if any(part in PRIVATE_PATH_COMPONENTS for part in parts):
        return True
    if name in PRIVATE_FILE_NAMES or name.endswith((".pem", ".key", ".p12", ".pfx")):
        return True
    if GOOGLE_VERIFY_FILE.fullmatch(name):
        return True
    if parts and parts[0] == "assets" and (
        name in PRIVATE_ASSET_NAMES or name.startswith(PRIVATE_ASSET_PREFIXES)
    ):
        return True
    return False


def _verify_public_content(path: Path, relative: PurePosixPath) -> None:
    if relative.suffix.casefold() not in {
        ".html", ".css", ".js", ".mjs", ".json", ".xml", ".txt",
        ".svg", ".webmanifest", ".map",
    }:
        return
    data = path.read_bytes()
    for pattern in SECRET_PATTERNS:
        if pattern.search(data):
            raise PreviewProductionError(
                f"credential-like content detected in public file {relative.as_posix()}"
            )


def _build_summary(output: str) -> dict[str, int]:
    matches = list(BUILD_SUMMARY.finditer(output))
    if not matches:
        raise PreviewProductionError("build.py did not report its final summary")
    result = {key: int(value) for key, value in matches[-1].groupdict().items()}
    if result["failed"] != 0:
        raise PreviewProductionError(
            f"build.py reported {result['failed']} failed render(s)"
        )
    return result


def _write_preview_robots(site: Path) -> None:
    robots = site / "robots.txt"
    if not robots.is_file():
        raise PreviewProductionError("build output has no robots.txt")
    robots.write_text("User-agent: *\nDisallow: /\n", encoding="utf-8", newline="\n")


def _validate_bilingual_site(site: Path) -> tuple[int, int]:
    robots = site / "robots.txt"
    if not robots.is_file() or "Disallow: /" not in robots.read_text(encoding="utf-8"):
        raise PreviewProductionError("preview robots.txt must disallow all crawling")
    required = (
        ("index.html", "zh"),
        ("news/index.html", "zh"),
        ("en/index.html", "en"),
        ("en/news/index.html", "en"),
    )
    for rel, expected_language in required:
        page = site / PurePosixPath(rel)
        if not page.is_file() or page.stat().st_size == 0:
            raise PreviewProductionError(f"required public page is missing: {rel}")
        html = page.read_text(encoding="utf-8", errors="replace").lower()
        match = re.search(r"<html\b[^>]*\blang=[\"']([^\"']+)", html)
        if not match or not match.group(1).startswith(expected_language):
            raise PreviewProductionError(
                f"required page has the wrong language marker: {rel}"
            )
    zh_pages = sum(
        1 for path in site.rglob("*.html")
        if path.is_file() and not path.is_symlink()
        and "en" not in {part.casefold() for part in path.relative_to(site).parts}
    )
    en_pages = sum(
        1 for path in (site / "en").rglob("*.html")
        if path.is_file() and not path.is_symlink()
    )
    return zh_pages, en_pages


def _public_files(site: Path) -> list[tuple[PurePosixPath, Path, bytes]]:
    files: list[tuple[PurePosixPath, Path, bytes]] = []
    seen = set()
    for path in sorted(site.rglob("*")):
        if path.is_symlink():
            raise PreviewProductionError("build output contains a symbolic link")
        if not path.is_file():
            continue
        relative = PurePosixPath(path.relative_to(site).as_posix())
        if _private_output_path(relative):
            continue
        key = relative.as_posix().casefold()
        if key in seen:
            raise PreviewProductionError("build output has case-colliding paths")
        seen.add(key)
        _verify_public_content(path, relative)
        files.append((relative, path, path.read_bytes()))
    return files


def _write_zip_atomically(
    output: Path,
    source_commit: str,
    summary: dict[str, int],
    zh_pages: int,
    en_pages: int,
    files: list[tuple[PurePosixPath, Path, bytes]],
    network_attempts: int,
) -> tuple[int, str]:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise PreviewProductionError("refusing to overwrite an existing ZIP")
    manifest = {
        "schemaVersion": 1,
        "mode": "offline-canonical-rebuild",
        "sourceType": "committed-git-snapshot",
        "sourceCommit": source_commit,
        "newArticlesGenerated": False,
        "buildExecution": "offline build.py replay; news generation is not invoked",
        "networkAccess": "blocked",
        "networkAttempts": network_attempts,
        "languages": ["zh", "en"],
        "build": summary,
        "pages": {"zh": zh_pages, "en": en_pages},
        "files": [
            {
                "path": relative.as_posix(),
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            for relative, _path, data in files
        ],
    }
    manifest_bytes = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(
            temp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as archive:
            for relative, _path, data in files:
                info = zipfile.ZipInfo(relative.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data)
            info = zipfile.ZipInfo(
                "preview-manifest.json", date_time=(1980, 1, 1, 0, 0, 0)
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, manifest_bytes)
        with zipfile.ZipFile(temp_path, "r") as archive:
            if archive.testzip() is not None:
                raise PreviewProductionError("preview ZIP integrity check failed")
            names = archive.namelist()
            if "index.html" not in names or "en/index.html" not in names:
                raise PreviewProductionError("preview ZIP lost a language home page")
            if any(_private_output_path(PurePosixPath(name)) for name in names):
                raise PreviewProductionError("preview ZIP contains a private path")
        if output.exists():
            raise PreviewProductionError("output appeared while ZIP was being written")
        os.replace(temp_path, output)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    return len(files), digest


def produce_preview(
    repo_root: str | Path,
    output_path: str | Path,
    revision: str = "HEAD",
) -> PreviewResult:
    """Build a bilingual public ZIP from the committed tree at revision."""
    repo = Path(repo_root).resolve()
    if not repo.is_dir():
        raise PreviewProductionError("repository root does not exist")
    output = Path(output_path)
    if not output.is_absolute():
        output = repo / output
    output = output.resolve()
    if output.suffix.casefold() != ".zip":
        raise PreviewProductionError("output path must end in .zip")
    if output.exists():
        raise PreviewProductionError("refusing to overwrite an existing ZIP")

    commit = _resolve_commit(repo, revision)
    with tempfile.TemporaryDirectory(prefix="sp-") as temp:
        temp_root = Path(temp)
        archive_path = temp_root / "committed-source.tar"
        with archive_path.open("wb") as archive_file:
            completed = subprocess.run(
                ["git", "-c", f"safe.directory={repo.as_posix()}", "-C", str(repo),
             "archive", "--format=tar", commit, "--", *_archive_pathspecs(repo, commit)],
                check=False,
                stdout=archive_file,
                stderr=subprocess.PIPE,
                env=_runtime_environment(),
            )
        if completed.returncode:
            stderr = completed.stderr.decode("utf-8", "replace").strip()
            raise PreviewProductionError(
                f"git archive failed with exit code {completed.returncode}: {stderr[:400]}"
            )
        build_root = temp_root / "source"
        _safe_extract_archive(archive_path, build_root)
        build_script = build_root / "pipeline" / "build.py"
        if not build_script.is_file():
            raise PreviewProductionError("committed snapshot has no pipeline/build.py")
        built = subprocess.run(
            [sys.executable, "-B", "-c", OFFLINE_BUILD_RUNNER, str(build_script)],
            cwd=build_root,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=_runtime_environment(),
            timeout=BUILD_TIMEOUT_SECONDS,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if built.returncode:
            raise PreviewProductionError(
                f"offline build.py failed with exit code {built.returncode}"
            )
        network_markers = re.findall(
            r"(?m)^STAGING_NETWORK_ATTEMPTS=(\d+)\s*$", built.stdout
        )
        if len(network_markers) != 1:
            raise PreviewProductionError("offline network guard did not report its result")
        network_attempts = int(network_markers[0])
        if network_attempts:
            raise PreviewProductionError(
                f"build.py attempted network access {network_attempts} time(s)"
            )
        summary = _build_summary(built.stdout)
        site = build_root / "site"
        if not site.is_dir():
            raise PreviewProductionError("offline build.py did not create site/")
        _write_preview_robots(site)
        zh_pages, en_pages = _validate_bilingual_site(site)
        files = _public_files(site)
        if not any(item[0].as_posix() == "index.html" for item in files):
            raise PreviewProductionError("public ZIP has no Traditional Chinese home page")
        if not any(item[0].as_posix() == "en/index.html" for item in files):
            raise PreviewProductionError("public ZIP has no English home page")
        count, digest = _write_zip_atomically(
            output, commit, summary, zh_pages, en_pages, files, network_attempts
        )
    return PreviewResult(
        path=output,
        source_commit=commit,
        file_count=count,
        zh_pages=zh_pages,
        en_pages=en_pages,
        article_count=summary["articles"],
        sha256=digest,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", required=True,
        help="new ZIP path; existing paths are never overwritten",
    )
    parser.add_argument(
        "--revision", default="HEAD",
        help="committed git revision to rebuild (default: HEAD)",
    )
    args = parser.parse_args(argv)
    repo_root = Path(__file__).resolve().parent.parent
    try:
        result = produce_preview(repo_root, args.output, args.revision)
    except (
        PreviewProductionError, OSError, subprocess.SubprocessError,
        tarfile.TarError, zipfile.BadZipFile,
    ) as exc:
        print(f"staging preview failed: {exc}", file=sys.stderr)
        return 1
    print(
        "staging preview ZIP ready: "
        f"{result.path} ({result.file_count} public files, "
        f"{result.article_count} committed articles, "
        f"{result.zh_pages} zh pages, {result.en_pages} en pages, "
        f"sha256={result.sha256})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
