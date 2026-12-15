from pathlib import Path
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
        ["OPENAI_API_KEY", "NEWS_WEB_SEARCH"],
        publish_url=PUBLISH_URL,
        publish_token=PUBLISH_TOKEN,
        environment={"OPENAI_API_KEY": "private value with 'quotes'", "NEWS_WEB_SEARCH": ""},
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
    assert output_path.read_text(encoding="utf-8").splitlines() == [
        "OPENAI_API_KEY=private value with 'quotes'",
        "NEWS_WEB_SEARCH=",
    ]


def test_sealed_environment_rejects_wrong_private_key(tmp_path, monkeypatch):
    private_path = tmp_path / "host.key"
    public_path = tmp_path / "recipient.pub"
    wrong_private_path = tmp_path / "wrong.key"
    wrong_public_path = tmp_path / "wrong.pub"
    seal_env.keygen(private_path, public_path)
    seal_env.keygen(wrong_private_path, wrong_public_path)
    envelope = seal_env.encrypt_environment(
        "OPENAI_API_KEY='not printed'\n",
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


def test_open_rejects_names_outside_allowlist_and_preserves_old_file(
    tmp_path, monkeypatch,
):
    private_path = tmp_path / "host.key"
    public_path = tmp_path / "host.pub"
    output = tmp_path / "backup.env"
    seal_env.keygen(private_path, public_path)
    output.write_text("OPENAI_API_KEY=old value\n", encoding="utf-8")
    envelope = seal_env.encrypt_environment(
        "GH_TOKEN='must not be loaded'\n",
        seal_env._read_recipient(public_path),
    )
    monkeypatch.setattr(
        seal_env.requests, "get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200, json=lambda: envelope,
        ),
    )

    with pytest.raises(seal_env.SealEnvError, match="unsupported name"):
        seal_env.open_environment(
            private_path,
            output,
            publish_url=PUBLISH_URL,
            publish_token=PUBLISH_TOKEN,
        )
    assert output.read_text(encoding="utf-8") == "OPENAI_API_KEY=old value\n"


def test_open_rejects_multiline_values_and_preserves_old_file(tmp_path, monkeypatch):
    private_path = tmp_path / "host.key"
    public_path = tmp_path / "host.pub"
    output = tmp_path / "backup.env"
    seal_env.keygen(private_path, public_path)
    output.write_text("OPENAI_API_KEY=old value\n", encoding="utf-8")
    envelope = seal_env.encrypt_environment(
        "OPENAI_API_KEY='first line\nsecond line'\n",
        seal_env._read_recipient(public_path),
    )
    monkeypatch.setattr(
        seal_env.requests, "get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200, json=lambda: envelope,
        ),
    )

    with pytest.raises(seal_env.SealEnvError, match="multiline"):
        seal_env.open_environment(
            private_path,
            output,
            publish_url=PUBLISH_URL,
            publish_token=PUBLISH_TOKEN,
        )
    assert output.read_text(encoding="utf-8") == "OPENAI_API_KEY=old value\n"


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


def test_host_loaders_parse_environment_without_shell_source():
    paths = (
        ROOT / "scripts/news-backup-host/loop.sh",
        ROOT / "scripts/news-backup-host/produce",
        ROOT / "scripts/news-backup-host/publish",
    )
    for path in paths:
        content = path.read_text(encoding="utf-8")
        assert '. "$ENV_FILE"' not in content
        assert "while IFS= read -r line" in content
        assert 'export "$name=$value"' in content
        assert '[[ ! "$name" =~ ^[A-Z][A-Z0-9_]*$ ]]' in content

    workflow = (ROOT / ".github/workflows/news-backup-host-env.yml").read_text(
        encoding="utf-8",
    )
    names = workflow.split("--names ", 1)[1].splitlines()[0]
    assert "SKYTICAL_ALTARE_PUBLISH_URL" not in names
    assert "SKYTICAL_ALTARE_PUBLISH_TOKEN" not in names
