"""Seal the outage writer environment for its host-only X25519 key."""
from __future__ import annotations

import argparse
import base64
import binascii
from pathlib import Path
import os
import re
import shlex
import sys
import tempfile
from urllib.parse import urlsplit

import requests
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


PUBLISH_URL_ENV = "SKYTICAL_ALTARE_PUBLISH_URL"
PUBLISH_TOKEN_ENV = "SKYTICAL_ALTARE_PUBLISH_TOKEN"
ENVELOPE_PATH = "/sealed/backup-env"
ENVELOPE_VERSION = 1
HKDF_INFO = b"SKYTICAL sealed news backup environment v1"
AAD = b"SKYTICAL sealed news backup environment envelope v1"
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SEALED_ENV_ALLOWLIST = frozenset({
    "SKYTICAL_NEWS_BACKUP_READBACK_URL",
    "AVWIRE_PAID_BUDGET_ENABLED",
    "AVWIRE_LUNA_EDITORIAL",
    "AVWIRE_FREE_FIRST",
    "OPENAI_API_KEY",
    "NEWS_WEB_SEARCH",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "SKYTICAL_REFRESH_ARTICLE_EMBEDDINGS",
    "NVIDIA_API_KEY",
    "OPENROUTER_API_KEY",
    "GROQ_API_KEY",
    "CLOUDFLARE_API_TOKEN",
    "CLOUDFLARE_ACCOUNT_ID",
    "OPENCODE_API_KEY",
    "WECHAT_API_KEY",
    "AEROAPI_KEY",
    "ADSBLOL_API_KEY",
    "AVWIRE_MODEL",
    "AVWIRE_OPENAI_MODEL",
    "AVWIRE_GEMINI_MODEL",
    "AVWIRE_NVIDIA_MODEL",
    "AVWIRE_WECHAT_MODEL",
    "NEWS_MAX_AGE_HOURS",
    "PYTHONUNBUFFERED",
    "AVWIRE_USAGE_TOKEN",
    "ADMIN_KEY",
    "AVWIRE_MANUAL_TOKEN",
    "SKYTICAL_COPILOT_ENABLED",
    "SKYTICAL_GA4_MEASUREMENT_ID",
    "SKYTICAL_TRAFFIC_APP_URL",
    "BRIEFING_INCLUDE_ARTICLES",
})


class SealEnvError(RuntimeError):
    pass


def _b64encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _b64decode(value: object, label: str) -> bytes:
    if not isinstance(value, str):
        raise SealEnvError(f"sealed environment {label} is invalid")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise SealEnvError(f"sealed environment {label} is invalid") from exc


def _read_recipient(path: Path) -> X25519PublicKey:
    try:
        key = serialization.load_pem_public_key(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise SealEnvError("recipient public key could not be read") from exc
    if not isinstance(key, X25519PublicKey):
        raise SealEnvError("recipient key must be X25519")
    return key


def _read_private_key(path: Path) -> X25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError) as exc:
        raise SealEnvError("host private key could not be read") from exc
    if not isinstance(key, X25519PrivateKey):
        raise SealEnvError("host key must be X25519")
    return key


def encrypt_environment(
    plaintext: str,
    recipient: X25519PublicKey,
) -> dict[str, object]:
    ephemeral = X25519PrivateKey.generate()
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=HKDF_INFO,
    ).derive(ephemeral.exchange(recipient))
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), AAD)
    public_bytes = ephemeral.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    return {
        "version": ENVELOPE_VERSION,
        "algorithm": "X25519-HKDF-SHA256-AES-256-GCM",
        "ephemeral_public_key": _b64encode(public_bytes),
        "salt": _b64encode(salt),
        "nonce": _b64encode(nonce),
        "ciphertext": _b64encode(ciphertext),
    }


def decrypt_environment(
    envelope: dict[str, object],
    private_key: X25519PrivateKey,
) -> str:
    if (envelope.get("version") != ENVELOPE_VERSION
            or envelope.get("algorithm") != "X25519-HKDF-SHA256-AES-256-GCM"):
        raise SealEnvError("sealed environment envelope version is unsupported")
    ephemeral_bytes = _b64decode(envelope.get("ephemeral_public_key"), "public key")
    salt = _b64decode(envelope.get("salt"), "salt")
    nonce = _b64decode(envelope.get("nonce"), "nonce")
    ciphertext = _b64decode(envelope.get("ciphertext"), "ciphertext")
    if len(ephemeral_bytes) != 32 or len(salt) != 16 or len(nonce) != 12:
        raise SealEnvError("sealed environment envelope parameters are invalid")
    try:
        ephemeral = X25519PublicKey.from_public_bytes(ephemeral_bytes)
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            info=HKDF_INFO,
        ).derive(private_key.exchange(ephemeral))
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, AAD)
        return plaintext.decode("utf-8")
    except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
        raise SealEnvError("sealed environment authentication failed") from exc


def _parse_environment(plaintext: str) -> str:
    if "\x00" in plaintext or "\r" in plaintext:
        raise SealEnvError("sealed environment contains an invalid value")
    lines = plaintext.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise SealEnvError("sealed environment is empty")
    names = set()
    output = []
    for line in lines:
        if not line or "=" not in line:
            raise SealEnvError("sealed environment contains an invalid line")
        name, encoded_value = line.split("=", 1)
        if (not ENV_NAME_RE.fullmatch(name) or name not in SEALED_ENV_ALLOWLIST
                or name in names):
            raise SealEnvError("sealed environment contains an unsupported name")
        try:
            values = shlex.split(encoded_value, comments=False, posix=True)
        except ValueError as exc:
            raise SealEnvError("sealed environment contains an invalid or multiline value") from exc
        if len(values) != 1 or any(char in values[0] for char in "\r\n\x00"):
            raise SealEnvError("sealed environment contains an invalid or multiline value")
        names.add(name)
        output.append(f"{name}={values[0]}")
    return "\n".join(output) + "\n"


def _environment_text(names: list[str], environment: dict[str, str]) -> str:
    if not names or len(names) != len(set(names)):
        raise SealEnvError("at least one unique environment name is required")
    lines = []
    for name in names:
        if not ENV_NAME_RE.fullmatch(name):
            raise SealEnvError("environment name is invalid")
        lines.append(f"{name}={shlex.quote(environment.get(name, ''))}")
    return "\n".join(lines) + "\n"


def _publisher_config(
    publish_url: str | None = None,
    publish_token: str | None = None,
) -> tuple[str, dict[str, str]]:
    base_url = (publish_url if publish_url is not None
                else os.environ.get(PUBLISH_URL_ENV, "")).strip().rstrip("/")
    token = (publish_token if publish_token is not None
             else os.environ.get(PUBLISH_TOKEN_ENV, "")).strip()
    parsed = urlsplit(base_url)
    local_http = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if (parsed.scheme not in {"https", "http"} or not parsed.netloc
            or parsed.username or parsed.password
            or (parsed.scheme == "http" and not local_http)
            or len(token) < 32):
        raise SealEnvError("Altare publisher URL or token is not configured")
    return base_url, {"Authorization": f"Bearer {token}"}


def seal_environment(
    recipient_path: Path | str,
    names: list[str],
    *,
    publish_url: str | None = None,
    publish_token: str | None = None,
    environment: dict[str, str] | None = None,
) -> dict[str, object]:
    recipient = _read_recipient(Path(recipient_path))
    plaintext = _environment_text(names, dict(os.environ if environment is None else environment))
    envelope = encrypt_environment(plaintext, recipient)
    base_url, headers = _publisher_config(publish_url, publish_token)
    try:
        response = requests.put(
            f"{base_url}{ENVELOPE_PATH}",
            json=envelope,
            headers=headers,
            timeout=20,
        )
    except requests.RequestException as exc:
        raise SealEnvError("sealed environment upload failed") from exc
    if response.status_code != 200:
        raise SealEnvError(f"sealed environment upload returned HTTP {response.status_code}")
    return envelope


def _atomic_write(path: Path, payload: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def open_environment(
    key_path: Path | str,
    output_path: Path | str,
    *,
    publish_url: str | None = None,
    publish_token: str | None = None,
) -> None:
    private_key = _read_private_key(Path(key_path))
    base_url, headers = _publisher_config(publish_url, publish_token)
    try:
        response = requests.get(
            f"{base_url}{ENVELOPE_PATH}", headers=headers, timeout=20,
        )
    except requests.RequestException as exc:
        raise SealEnvError("sealed environment download failed") from exc
    if response.status_code != 200:
        raise SealEnvError(f"sealed environment download returned HTTP {response.status_code}")
    try:
        envelope = response.json()
    except ValueError as exc:
        raise SealEnvError("sealed environment response is invalid") from exc
    if not isinstance(envelope, dict):
        raise SealEnvError("sealed environment response is invalid")
    plaintext = _parse_environment(decrypt_environment(envelope, private_key))
    _atomic_write(Path(output_path), plaintext.encode("utf-8"), 0o600)


def keygen(key_path: Path | str, public_path: Path | str) -> None:
    private = X25519PrivateKey.generate()
    private_bytes = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_bytes = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    _atomic_write(Path(key_path), private_bytes, 0o600)
    _atomic_write(Path(public_path), public_bytes, 0o644)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seal = commands.add_parser("seal")
    seal.add_argument("--recipient", type=Path, required=True)
    seal.add_argument("--names", required=True, help="comma-separated environment names")
    open_cmd = commands.add_parser("open")
    open_cmd.add_argument("--key", type=Path, required=True)
    open_cmd.add_argument("--out", type=Path, required=True)
    generate = commands.add_parser("keygen")
    generate.add_argument("--key", type=Path, required=True)
    generate.add_argument("--pub", type=Path, required=True)
    options = parser.parse_args(argv)
    try:
        if options.command == "seal":
            names = [name.strip() for name in options.names.split(",") if name.strip()]
            seal_environment(options.recipient, names)
            print("sealed environment uploaded")
        elif options.command == "open":
            open_environment(options.key, options.out)
            print("environment file written")
        else:
            keygen(options.key, options.pub)
            print("host key pair created")
    except (SealEnvError, OSError) as exc:
        print(f"news backup seal env: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
