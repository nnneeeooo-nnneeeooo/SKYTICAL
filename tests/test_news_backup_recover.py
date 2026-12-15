from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import news_backup_recover as recover


PUBLISH_URL = "https://publisher.example"
PUBLISH_TOKEN = "t" * 64


class Response:
    def __init__(self, status_code, *, payload=None, content=b""):
        self.status_code = status_code
        self._payload = payload
        self.content = content

    def json(self):
        return self._payload


def _run_git(root: Path, *args: str, env: dict[str, str] | None = None):
    return subprocess.run(
        ["git", *args],
        cwd=root,
        env=env or dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null"),
        check=True,
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _paid_budget_ledger(
    *,
    draft: int = 0,
    review: int = 0,
    summary: int = 0,
    warned: int = 0,
    warned_usd2: int = 0,
    reservations: dict | None = None,
) -> str:
    days = {}
    months = {}
    if any((draft, review, summary, warned, warned_usd2)):
        counts = {
            "total": draft + review + summary,
            "draft": draft,
            "review": review,
            "summary": summary,
            "warned": warned,
            "warned_usd2": warned_usd2,
        }
        days["2026-12-10"] = counts
        months["2026-12"] = counts
    return json.dumps(
        {
            "schemaVersion": 1,
            "days": days,
            "months": months,
            "reservations": reservations or {},
        },
        sort_keys=True,
        separators=(",", ":"),
    ) + "\n"


def _seed_recovery_repos(
    tmp_path: Path,
    *,
    touch_pipeline: bool = False,
    base_ledger: str | None = None,
    outage_ledger: str | None = None,
    online_ledger: str | None = None,
):
    base_ledger = base_ledger or _paid_budget_ledger()
    outage_ledger = outage_ledger or _paid_budget_ledger(review=10)
    bare = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    _run_git(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    _run_git(tmp_path, "init", "--initial-branch=main", str(seed))
    _run_git(seed, "config", "user.name", "Recovery test")
    _run_git(seed, "config", "user.email", "recovery@example.invalid")
    pipeline = seed / "pipeline"
    pipeline.mkdir()
    for name in ("data_merge.py", "common.py", "roundup_images.py"):
        shutil.copy(ROOT / "pipeline" / name, pipeline / name)
    data = seed / "data"
    data.mkdir()
    (data / "paid-budget.json").write_text(base_ledger, encoding="utf-8")
    _run_git(seed, "add", "pipeline", "data")
    _run_git(seed, "commit", "-m", "seed recovery repository")
    _run_git(seed, "remote", "add", "origin", str(bare))
    _run_git(seed, "push", "-u", "origin", "main")

    host = tmp_path / "host"
    _run_git(tmp_path, "clone", str(bare), str(host))
    _run_git(host, "config", "user.name", "Altare outage host")
    _run_git(host, "config", "user.email", "altare@example.invalid")
    (host / "data" / "paid-budget.json").write_text(outage_ledger, encoding="utf-8")
    _run_git(host, "add", "data/paid-budget.json")
    if touch_pipeline:
        (host / "pipeline" / "x.py").write_text("print('unexpected')\n", encoding="utf-8")
        _run_git(host, "add", "pipeline/x.py")
    _run_git(host, "commit", "-m", "outage backup update")
    head = _run_git(host, "rev-parse", "HEAD").stdout.strip()
    base = _run_git(host, "rev-parse", "origin/main").stdout.strip()
    bundle = tmp_path / "outage.bundle"
    _run_git(host, "bundle", "create", str(bundle), "origin/main..HEAD")

    if online_ledger is None:
        _run_git(seed, "commit", "--allow-empty", "-m", "advance main during outage")
    else:
        (seed / "data" / "paid-budget.json").write_text(online_ledger, encoding="utf-8")
        _run_git(seed, "add", "data/paid-budget.json")
        _run_git(seed, "commit", "-m", "online paid budget update")
    _run_git(seed, "push", "origin", "main")
    action = tmp_path / "action"
    _run_git(
        tmp_path, "clone", "--depth", "1", f"file://{bare}", str(action),
    )
    return bare, host, action, head, base, bundle.read_bytes()


def _env():
    return dict(
        os.environ,
        GIT_CONFIG_GLOBAL="/dev/null",
        SKYTICAL_ALTARE_PUBLISH_URL=PUBLISH_URL,
        SKYTICAL_ALTARE_PUBLISH_TOKEN=PUBLISH_TOKEN,
    )


def test_missing_bundle_metadata_is_a_noop(tmp_path, monkeypatch):
    requests_seen = []

    def get(url, **kwargs):
        requests_seen.append(url)
        return Response(404)

    monkeypatch.setattr(recover.requests, "get", get)
    assert recover.recover_outage_backlog(tmp_path, env=_env()) == "no outage backlog"
    assert requests_seen == [f"{PUBLISH_URL}/outage/bundle-meta"]


def test_matching_acknowledgement_is_a_noop(tmp_path, monkeypatch):
    head = "a" * 40
    requests_seen = []

    def get(url, **kwargs):
        requests_seen.append(url)
        if url.endswith("/outage/bundle-meta"):
            return Response(200, payload={
                "head": head,
                "base": "b" * 40,
                "bytes": 1,
                "sha256": "c" * 64,
                "uploadedUtc": "2026-12-15T00:00:00Z",
            })
        if url.endswith("/outage/bundle-ack"):
            return Response(200, payload={"head": head, "merged": "d" * 40})
        raise AssertionError(url)

    monkeypatch.setattr(recover.requests, "get", get)
    assert recover.recover_outage_backlog(tmp_path, env=_env()) == "no outage backlog"
    assert requests_seen == [
        f"{PUBLISH_URL}/outage/bundle-meta",
        f"{PUBLISH_URL}/outage/bundle-ack",
    ]


def test_bundle_digest_mismatch_fails_without_ack(tmp_path, monkeypatch):
    bundle = b"corrupt bundle"
    metadata = {
        "head": "a" * 40,
        "base": "b" * 40,
        "bytes": len(bundle),
        "sha256": hashlib.sha256(b"different bytes").hexdigest(),
        "uploadedUtc": "2026-12-15T00:00:00Z",
    }
    acks = []

    def get(url, **kwargs):
        if url.endswith("/outage/bundle-meta"):
            return Response(200, payload=metadata)
        if url.endswith("/outage/bundle-ack"):
            return Response(404)
        if url.endswith("/outage/bundle"):
            return Response(200, content=bundle)
        raise AssertionError(url)

    monkeypatch.setattr(recover.requests, "get", get)
    monkeypatch.setattr(recover.requests, "put", lambda *args, **kwargs: acks.append(args))
    with pytest.raises(recover.RecoveryError, match="SHA-256"):
        recover.recover_outage_backlog(tmp_path, env=_env())
    assert acks == []


def test_bundle_with_non_data_path_is_rejected_without_ack(tmp_path, monkeypatch):
    _, _, action, head, base, bundle = _seed_recovery_repos(
        tmp_path, touch_pipeline=True,
    )
    metadata = {
        "head": head,
        "base": base,
        "bytes": len(bundle),
        "sha256": hashlib.sha256(bundle).hexdigest(),
        "uploadedUtc": "2026-12-15T00:00:00Z",
    }
    acknowledgements = []

    def get(url, **kwargs):
        if url.endswith("/outage/bundle-meta"):
            return Response(200, payload=metadata)
        if url.endswith("/outage/bundle-ack"):
            return Response(404)
        if url.endswith("/outage/bundle"):
            return Response(200, content=bundle)
        raise AssertionError(url)

    monkeypatch.setattr(recover.requests, "get", get)
    monkeypatch.setattr(
        recover.requests,
        "put",
        lambda *args, **kwargs: acknowledgements.append(args),
    )
    with pytest.raises(recover.RecoveryError, match="outside data/"):
        recover.recover_outage_backlog(action, env=_env())
    assert acknowledgements == []


def test_offline_only_paid_usage_replays_when_main_has_no_spend(tmp_path, monkeypatch):
    bare, _, action, head, base, bundle = _seed_recovery_repos(tmp_path)
    assert _run_git(action, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    metadata = {
        "head": head,
        "base": base,
        "bytes": len(bundle),
        "sha256": hashlib.sha256(bundle).hexdigest(),
        "uploadedUtc": "2026-12-15T00:00:00Z",
    }
    acknowledgement = {}
    push_calls = []
    actual_push = recover.producer._push_data_with_retry

    def track_push(*args, **kwargs):
        push_calls.append(args[0])
        return actual_push(*args, **kwargs)

    monkeypatch.setattr(recover.producer, "_push_data_with_retry", track_push)

    def get(url, **kwargs):
        assert kwargs["headers"]["Authorization"] == f"Bearer {PUBLISH_TOKEN}"
        if url.endswith("/outage/bundle-meta"):
            return Response(200, payload=metadata)
        if url.endswith("/outage/bundle-ack"):
            return Response(404)
        if url.endswith("/outage/bundle"):
            return Response(200, content=bundle)
        raise AssertionError(url)

    def put(url, *, headers, timeout, json):
        assert url == f"{PUBLISH_URL}/outage/bundle-ack"
        assert headers["Authorization"] == f"Bearer {PUBLISH_TOKEN}"
        assert _run_git(
            tmp_path,
            "--git-dir",
            str(bare),
            "log",
            "-1",
            "--format=%s",
            "refs/heads/main",
        ).stdout.strip() == "outage backup update"
        assert _run_git(
            tmp_path,
            "--git-dir",
            str(bare),
            "rev-list",
            "--count",
            "refs/heads/main",
        ).stdout.strip() == "3"
        assert len(push_calls) == 1
        acknowledgement.update(json)
        return Response(200, payload=json)

    monkeypatch.setattr(recover.requests, "get", get)
    monkeypatch.setattr(recover.requests, "put", put)
    result = recover.recover_outage_backlog(
        action,
        env=_env(),
        runner=recover.producer._default_runner,
        sleep=lambda _: None,
    )

    pushed = _run_git(
        tmp_path, "--git-dir", str(bare), "rev-parse", "refs/heads/main",
    ).stdout.strip()
    assert result == f"recovered outage backlog head={head} merged={pushed}"
    assert acknowledgement == {"head": head, "merged": pushed}
    assert json.loads(_run_git(
        tmp_path,
        "--git-dir",
        str(bare),
        "show",
        "refs/heads/main:data/paid-budget.json",
    ).stdout) == json.loads(_paid_budget_ledger(review=10))
    assert len(push_calls) == 1
    assert _run_git(action, "branch", "--show-current").stdout.strip() == "main"
    assert _run_git(action, "rev-parse", "HEAD").stdout.strip() == pushed
    assert _run_git(action, "rev-parse", "--is-shallow-repository").stdout.strip() == "false"


def test_recovery_sums_concurrent_online_and_offline_paid_usage(tmp_path, monkeypatch):
    base_reservation = {
        "day": "2026-12-10", "month": "2026-12", "purpose": "draft", "micros": 20,
    }
    online_reservation = {
        "day": "2026-12-10", "month": "2026-12", "purpose": "summary", "micros": 7,
    }
    offline_reservation = {
        "day": "2026-12-10", "month": "2026-12", "purpose": "review", "micros": 9,
    }
    base_ledger = _paid_budget_ledger(
        draft=20,
        reservations={"base-held": base_reservation},
    )
    online_ledger = _paid_budget_ledger(
        draft=120,
        warned_usd2=1,
        reservations={
            "base-held": base_reservation,
            "online-held": online_reservation,
        },
    )
    outage_ledger = _paid_budget_ledger(
        draft=20,
        review=30,
        warned=1,
        reservations={"offline-held": offline_reservation},
    )
    bare, _, action, head, base, bundle = _seed_recovery_repos(
        tmp_path,
        base_ledger=base_ledger,
        online_ledger=online_ledger,
        outage_ledger=outage_ledger,
    )
    metadata = {
        "head": head,
        "base": base,
        "bytes": len(bundle),
        "sha256": hashlib.sha256(bundle).hexdigest(),
        "uploadedUtc": "2026-12-15T00:00:00Z",
    }
    acknowledgement = {}

    def get(url, **kwargs):
        if url.endswith("/outage/bundle-meta"):
            return Response(200, payload=metadata)
        if url.endswith("/outage/bundle-ack"):
            return Response(404)
        if url.endswith("/outage/bundle"):
            return Response(200, content=bundle)
        raise AssertionError(url)

    def put(url, *, headers, timeout, json):
        pushed = _run_git(
            tmp_path, "--git-dir", str(bare), "rev-parse", "refs/heads/main",
        ).stdout.strip()
        assert json["merged"] == pushed
        acknowledgement.update(json)
        return Response(200, payload=json)

    monkeypatch.setattr(recover.requests, "get", get)
    monkeypatch.setattr(recover.requests, "put", put)
    result = recover.recover_outage_backlog(
        action,
        env=_env(),
        runner=recover.producer._default_runner,
        sleep=lambda _: None,
    )

    pushed = _run_git(
        tmp_path, "--git-dir", str(bare), "rev-parse", "refs/heads/main",
    ).stdout.strip()
    final_ledger_text = _run_git(
        tmp_path,
        "--git-dir",
        str(bare),
        "show",
        "refs/heads/main:data/paid-budget.json",
    ).stdout
    final_ledger = json.loads(final_ledger_text)
    assert result == f"recovered outage backlog head={head} merged={pushed}"
    assert acknowledgement == {"head": head, "merged": pushed}
    assert final_ledger_text == json.dumps(
        final_ledger, ensure_ascii=False, indent=2,
    ) + "\n"
    online_row = json.loads(online_ledger)
    assert list(final_ledger) == list(online_row)
    assert final_ledger["days"]["2026-12-10"] == {
        "total": 150,
        "draft": 120,
        "review": 30,
        "summary": 0,
        "warned": 1,
        "warned_usd2": 1,
    }
    assert list(final_ledger["days"]["2026-12-10"]) == list(
        online_row["days"]["2026-12-10"],
    )
    assert final_ledger["months"]["2026-12"] == final_ledger["days"]["2026-12-10"]
    assert set(final_ledger["reservations"]) == {"online-held", "offline-held"}
    assert _run_git(action, "log", "-1", "--format=%s").stdout.strip() == (
        f"Merge outage paid API usage {head}"
    )


def test_paid_budget_retry_after_ack_failure_does_not_merge_twice(
    tmp_path, monkeypatch,
):
    base_ledger = _paid_budget_ledger(draft=20)
    online_ledger = _paid_budget_ledger(draft=120)
    outage_ledger = _paid_budget_ledger(draft=20, review=30)
    bare, _, action, head, base, bundle = _seed_recovery_repos(
        tmp_path,
        base_ledger=base_ledger,
        online_ledger=online_ledger,
        outage_ledger=outage_ledger,
    )
    metadata = {
        "head": head,
        "base": base,
        "bytes": len(bundle),
        "sha256": hashlib.sha256(bundle).hexdigest(),
        "uploadedUtc": "2026-12-15T00:00:00Z",
    }
    put_calls = 0
    acknowledgements = []
    run_env = {**_env(), "PYTHONDONTWRITEBYTECODE": "1"}

    def get(url, **kwargs):
        if url.endswith("/outage/bundle-meta"):
            return Response(200, payload=metadata)
        if url.endswith("/outage/bundle-ack"):
            return Response(404)
        if url.endswith("/outage/bundle"):
            return Response(200, content=bundle)
        raise AssertionError(url)

    def put(url, *, headers, timeout, json):
        nonlocal put_calls
        put_calls += 1
        assert url == f"{PUBLISH_URL}/outage/bundle-ack"
        if put_calls == 1:
            raise requests.ConnectionError("ack request failed")
        pushed = _run_git(
            tmp_path, "--git-dir", str(bare), "rev-parse", "refs/heads/main",
        ).stdout.strip()
        assert json["merged"] == pushed
        acknowledgements.append(json)
        return Response(200, payload=json)

    monkeypatch.setattr(recover.requests, "get", get)
    monkeypatch.setattr(recover.requests, "put", put)
    with pytest.raises(recover.AltareUnavailable):
        recover.recover_outage_backlog(
            action,
            env=run_env,
            runner=recover.producer._default_runner,
            sleep=lambda _: None,
        )

    merged_sha = _run_git(
        tmp_path, "--git-dir", str(bare), "rev-parse", "refs/heads/main",
    ).stdout.strip()
    ledger_after_first = _run_git(
        tmp_path,
        "--git-dir",
        str(bare),
        "show",
        "refs/heads/main:data/paid-budget.json",
    ).stdout
    subject = f"Merge outage paid API usage {head}"
    subjects = _run_git(
        tmp_path,
        "--git-dir",
        str(bare),
        "log",
        "--format=%s",
        "refs/heads/main",
    ).stdout.splitlines()
    assert subjects.count(subject) == 1
    assert json.loads(ledger_after_first)["days"]["2026-12-10"] == {
        "total": 150, "draft": 120, "review": 30, "summary": 0,
        "warned": 0, "warned_usd2": 0,
    }

    result = recover.recover_outage_backlog(
        action,
        env=run_env,
        runner=recover.producer._default_runner,
        sleep=lambda _: None,
    )
    ledger_after_retry = _run_git(
        tmp_path,
        "--git-dir",
        str(bare),
        "show",
        "refs/heads/main:data/paid-budget.json",
    ).stdout
    retry_sha = _run_git(
        tmp_path, "--git-dir", str(bare), "rev-parse", "refs/heads/main",
    ).stdout.strip()
    retry_subjects = _run_git(
        tmp_path,
        "--git-dir",
        str(bare),
        "log",
        "--format=%s",
        "refs/heads/main",
    ).stdout.splitlines()
    assert result == f"recovered outage backlog head={head} merged={merged_sha}"
    assert retry_sha == merged_sha
    assert ledger_after_retry == ledger_after_first
    assert retry_subjects.count(subject) == 1
    assert acknowledgements == [{"head": head, "merged": merged_sha}]


def test_replay_failure_restores_original_checkout_without_ack(tmp_path, monkeypatch):
    _, _, action, head, base, bundle = _seed_recovery_repos(tmp_path)
    original_head = _run_git(action, "rev-parse", "HEAD").stdout.strip()
    original_branch = _run_git(action, "branch", "--show-current").stdout.strip()
    metadata = {
        "head": head,
        "base": base,
        "bytes": len(bundle),
        "sha256": hashlib.sha256(bundle).hexdigest(),
        "uploadedUtc": "2026-12-15T00:00:00Z",
    }
    acknowledgements = []

    def get(url, **kwargs):
        if url.endswith("/outage/bundle-meta"):
            return Response(200, payload=metadata)
        if url.endswith("/outage/bundle-ack"):
            return Response(404)
        if url.endswith("/outage/bundle"):
            return Response(200, content=bundle)
        raise AssertionError(url)

    def fail_replay(*args, **kwargs):
        assert _run_git(action, "branch", "--show-current").stdout.strip() == (
            f"outage-recovery-{head[:12]}"
        )
        raise recover.producer.BackupProductionError("forced replay failure")

    monkeypatch.setattr(recover.requests, "get", get)
    monkeypatch.setattr(
        recover.requests,
        "put",
        lambda *args, **kwargs: acknowledgements.append(args),
    )
    monkeypatch.setattr(recover.producer, "_push_data_with_retry", fail_replay)

    with pytest.raises(recover.RecoveryError, match="no acknowledgement sent"):
        recover.recover_outage_backlog(action, env=_env())

    assert acknowledgements == []
    assert _run_git(action, "rev-parse", "HEAD").stdout.strip() == original_head
    assert _run_git(action, "branch", "--show-current").stdout.strip() == original_branch
    assert _run_git(action, "status", "--porcelain").stdout == ""


def test_altare_network_error_warns_and_does_not_block_hourly(
    tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_URL", PUBLISH_URL)
    monkeypatch.setenv("SKYTICAL_ALTARE_PUBLISH_TOKEN", PUBLISH_TOKEN)
    monkeypatch.setattr(
        recover.requests,
        "get",
        lambda *args, **kwargs: (_ for _ in ()).throw(requests.ConnectionError("offline")),
    )
    assert recover.main(["--root", str(tmp_path)]) == 0
    assert "warning: outage recovery skipped" in capsys.readouterr().err


def test_hourly_recovery_step_precedes_news_pipeline_and_skips_pull_requests():
    workflow = (ROOT / ".github/workflows/hourly.yml").read_text(encoding="utf-8")
    update = workflow.split("\n  deploy:\n", 1)[0]
    step = update.index("name: Recover Altare outage backlog")
    assert step < update.index("name: Admit one hourly writer before provider access")
    assert "if: github.event_name != 'pull_request' && github.ref == 'refs/heads/main'" in update
    assert update.index("concurrency:") < step
    assert 'git config user.name "skytical-bot"' in update[step:]
    assert 'git config user.email "bot@users.noreply.github.com"' in update[step:]
    assert "python pipeline/news_backup_recover.py" in update[step:]
    sealed = (ROOT / ".github/workflows/news-backup-host-env.yml").read_text(
        encoding="utf-8",
    )
    assert "GH_TOKEN" not in sealed
