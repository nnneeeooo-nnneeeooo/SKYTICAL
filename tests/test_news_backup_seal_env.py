from pathlib import Path
import shlex
import stat
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import news_backup_seal_env as seal_env


PUBLISH_URL = "https://publisher.example"
PUBLISH_TOKEN = "t" * 64


def test_seal_open_round_trip_uses_private_atomic_file(tmp_path, monkeypatch):
    private_path = tmp_path / "host.key"
    public_path = tmp_path / "recipient.pub"
    output_path = tmp_path / "runtime" / "backup.env"
    seal_env.keygen(private_path, public_path)
    assert stat.S_IMODE(private_path.stat().st_mode) == 0o600

    uploaded = {}

    def put(url, *, json, headers, timeout):
        uploaded.update(url=url, envelope=json, headers=headers, timeout=timeout)
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(seal_env.requests, "put", put)
    envelope = seal_env.seal_environment(
        public_path,
        ["API_KEY", "EMPTY"],
        publish_url=PUBLISH_URL,
        publish_token=PUBLISH_TOKEN,
        environment={"API_KEY": "private value with 'quotes'", "EMPTY": ""},
    )
    assert uploaded["url"] == f"{PUBLISH_URL}/sealed/backup-env"
    assert uploaded["headers"]["Authorization"] == f"Bearer {PUBLISH_TOKEN}"
    assert uploaded["envelope"] == envelope
    assert "private value with 'quotes'" not in repr(envelope)

    monkeypatch.setattr(
        seal_env.requests, "get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200, json=lambda: envelope,
        ),
    )
    seal_env.open_environment(
        private_path,
        output_path,
        publish_url=PUBLISH_URL,
        publish_token=PUBLISH_TOKEN,
    )
    assert stat.S_IMODE(output_path.stat().st_mode) == 0o600
    lines = output_path.read_text(encoding="utf-8").splitlines()
    assert shlex.split(lines[0].split("=", 1)[1]) == ["private value with 'quotes'"]
    assert shlex.split(lines[1].split("=", 1)[1]) == [""]


def test_sealed_environment_rejects_wrong_private_key(tmp_path, monkeypatch):
    private_path = tmp_path / "host.key"
    public_path = tmp_path / "recipient.pub"
    wrong_private_path = tmp_path / "wrong.key"
    wrong_public_path = tmp_path / "wrong.pub"
    seal_env.keygen(private_path, public_path)
    seal_env.keygen(wrong_private_path, wrong_public_path)
    envelope = seal_env.encrypt_environment(
        "API_KEY='not printed'\n",
        seal_env._read_recipient(public_path),
    )
    monkeypatch.setattr(
        seal_env.requests, "get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200, json=lambda: envelope,
        ),
    )
    output = tmp_path / "backup.env"
    with pytest.raises(seal_env.SealEnvError, match="authentication failed"):
        seal_env.open_environment(
            wrong_private_path,
            output,
            publish_url=PUBLISH_URL,
            publish_token=PUBLISH_TOKEN,
        )
    assert not output.exists()


def test_seal_rejects_invalid_environment_names(tmp_path):
    private_path = tmp_path / "host.key"
    public_path = tmp_path / "host.pub"
    seal_env.keygen(private_path, public_path)
    with pytest.raises(seal_env.SealEnvError, match="environment name"):
        seal_env.seal_environment(
            public_path,
            ["BAD=NAME"],
            publish_url=PUBLISH_URL,
            publish_token=PUBLISH_TOKEN,
            environment={"BAD=NAME": "value"},
        )
