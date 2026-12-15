from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_installer_protects_config_before_sourcing_it():
    script = (ROOT / "scripts/news-backup-host/install.sh").read_text(
        encoding="utf-8",
    )
    source = script.index('. "$CONFIG"')
    checks = (
        'install -d -o root -g "$BACKUP_GROUP" -m 0750 "$CONFIG_DIR"',
        'install -o root -g "$BACKUP_GROUP" -m 0640 /dev/stdin "$CONFIG"',
        'if [ "$CONFIG_OWNER" != "0" ]; then',
        'if [[ "${CONFIG_PERMISSIONS:5:1}" == "w" || "${CONFIG_PERMISSIONS:8:1}" == "w" ]]; then',
        'chown root:"$BACKUP_GROUP" "$CONFIG"',
        'chmod 0640 "$CONFIG"',
    )
    assert all(script.index(check) < source for check in checks)
    assert 'if [ -L "$CONFIG" ] || [ ! -f "$CONFIG" ]; then' in script


def test_installer_puts_runtime_keys_and_environment_in_backup_state_dir():
    config = (ROOT / "scripts/news-backup-host/config.example").read_text(
        encoding="utf-8",
    )
    script = (ROOT / "scripts/news-backup-host/install.sh").read_text(
        encoding="utf-8",
    )
    assert 'ENV_FILE="/var/lib/skytical-backup/backup.env"' in config
    assert 'HOST_KEY="/var/lib/skytical-backup/host.key"' in config
    assert 'HOST_PUBLIC_KEY="/var/lib/skytical-backup/host.pub"' in config
    assert 'install -d -o "$BACKUP_USER" -g "$BACKUP_GROUP" -m 0750 "$STATE_DIR"' in script
    assert 'runuser -u "$BACKUP_USER" -- "$PYTHON" \\' in script
    assert 'pipeline/news_backup_seal_env.py" keygen' in script
