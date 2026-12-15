#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  printf 'Run install.sh with sudo so it can install system packages.\n' >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
BACKUP_USER="${SUDO_USER:-root}"
BACKUP_GROUP="$(id -gn "$BACKUP_USER")"
CONFIG_DIR="/etc/skytical-backup"
CONFIG="$CONFIG_DIR/config"
STATE_DIR="/var/lib/skytical-backup"
LOG_DIR="/var/log/skytical-backup"

apt-get update
apt-get install -y ca-certificates curl git python3 python3-pip python3-venv util-linux

install -d -o root -g "$BACKUP_GROUP" -m 0750 "$CONFIG_DIR"
install -d -o "$BACKUP_USER" -g "$BACKUP_GROUP" -m 0750 "$STATE_DIR" "$STATE_DIR/artifacts" "$LOG_DIR"

if [ ! -e "$CONFIG" ] && [ ! -L "$CONFIG" ]; then
  escaped_root="$(printf '%s' "$REPO_ROOT" | sed 's/[&|]/\\&/g')"
  sed "s|@REPO_ROOT@|$escaped_root|g" "$SCRIPT_DIR/config.example" \
    | install -o root -g "$BACKUP_GROUP" -m 0640 /dev/stdin "$CONFIG"
fi

if [ -L "$CONFIG" ] || [ ! -f "$CONFIG" ]; then
  printf 'Backup config must be a regular, non-symlink file.\n' >&2
  exit 1
fi
CONFIG_OWNER="$(stat -c '%u' "$CONFIG")"
CONFIG_PERMISSIONS="$(stat -c '%A' "$CONFIG")"
if [ "$CONFIG_OWNER" != "0" ]; then
  printf 'Backup config must be owned by root; inspect it before continuing.\n' >&2
  exit 1
fi
if [[ "${CONFIG_PERMISSIONS:5:1}" == "w" || "${CONFIG_PERMISSIONS:8:1}" == "w" ]]; then
  printf 'Backup config must not be group- or world-writable.\n' >&2
  exit 1
fi
chown root:"$BACKUP_GROUP" "$CONFIG"
chmod 0640 "$CONFIG"

if [ "$BACKUP_USER" = "root" ]; then
  python3 -m venv "$REPO_ROOT/.venv"
  "$REPO_ROOT/.venv/bin/pip" install -r "$REPO_ROOT/requirements.txt"
else
  runuser -u "$BACKUP_USER" -- python3 -m venv "$REPO_ROOT/.venv"
  runuser -u "$BACKUP_USER" -- "$REPO_ROOT/.venv/bin/pip" \
    install -r "$REPO_ROOT/requirements.txt"
fi

set -a
. "$CONFIG"
set +a
if [ -e "$HOST_KEY" ] && [ -e "$HOST_PUBLIC_KEY" ]; then
  printf 'Preserving existing host key pair.\n'
elif [ -e "$HOST_KEY" ] || [ -e "$HOST_PUBLIC_KEY" ]; then
  printf 'Host key pair is incomplete; inspect it before running keygen.\n' >&2
  exit 1
elif [ "$BACKUP_USER" = "root" ]; then
  "$PYTHON" "$REPO_ROOT/pipeline/news_backup_seal_env.py" keygen \
    --key "$HOST_KEY" --pub "$HOST_PUBLIC_KEY"
else
  runuser -u "$BACKUP_USER" -- "$PYTHON" \
    "$REPO_ROOT/pipeline/news_backup_seal_env.py" keygen \
    --key "$HOST_KEY" --pub "$HOST_PUBLIC_KEY"
fi

install -o "$BACKUP_USER" -g "$BACKUP_GROUP" -m 0750 \
  "$SCRIPT_DIR/produce" /usr/local/bin/skytical-backup-produce
install -o "$BACKUP_USER" -g "$BACKUP_GROUP" -m 0750 \
  "$SCRIPT_DIR/publish" /usr/local/bin/skytical-backup-publish
printf 'Host setup complete. Add %s to the repository as config/news-backup-host-key.pub, refresh the sealed environment, then start loop.sh with nohup or tmux.\n' \
  "$HOST_PUBLIC_KEY"
