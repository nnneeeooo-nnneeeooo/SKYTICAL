#!/usr/bin/env bash
set -uo pipefail

CONFIG="${SKYTICAL_BACKUP_CONFIG:-/etc/skytical-backup/config}"
if [ ! -r "$CONFIG" ]; then
  printf 'news backup host: config is not readable: %s\n' "$CONFIG" >&2
  exit 1
fi
set -a
. "$CONFIG"
set +a

load_environment_file() {
  local line name value
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      *=*) name="${line%%=*}"; value="${line#*=}" ;;
      *) printf 'news backup host: invalid environment line\n' >&2; return 1 ;;
    esac
    if [[ ! "$name" =~ ^[A-Z][A-Z0-9_]*$ ]]; then
      printf 'news backup host: invalid environment name\n' >&2
      return 1
    fi
    export "$name=$value"
  done < "$1"
}

mkdir -p /var/log/skytical-backup
exec >> /var/log/skytical-backup/loop.log 2>&1

run_cycle() {
  printf '\n[%s] news backup host cycle started\n' "$(date -u +%FT%TZ)"
  local refresh_env=0
  if [ ! -f "$ENV_FILE" ]; then
    refresh_env=1
  else
    local modified now
    modified="$(stat -c %Y "$ENV_FILE" 2>/dev/null || printf '0')"
    now="$(date +%s)"
    if [ "$modified" -le 0 ] || [ $((now - modified)) -ge 86400 ]; then
      refresh_env=1
    fi
  fi

  local env_ready=1
  if [ "$refresh_env" -eq 1 ]; then
    if ! (cd "$REPO_ROOT" && "$PYTHON" pipeline/news_backup_seal_env.py \
        open --key "$HOST_KEY" --out "$ENV_FILE"); then
      if [ -f "$ENV_FILE" ] && [ -r "$ENV_FILE" ]; then
        printf '[%s] sealed environment refresh failed; using previous environment\n' \
          "$(date -u +%FT%TZ)"
      else
        printf '[%s] sealed environment refresh failed\n' "$(date -u +%FT%TZ)"
        env_ready=0
      fi
    fi
  fi

  if [ "$env_ready" -eq 1 ] && [ -r "$ENV_FILE" ]; then
    if load_environment_file "$ENV_FILE"; then
      (cd "$REPO_ROOT" && "$PYTHON" pipeline/news_backup_runner.py altare \
        --root "$REPO_ROOT" \
        --artifacts "$ARTIFACTS" \
        --producer "$PRODUCER" \
        --publisher "$PUBLISHER") || \
        printf '[%s] backup runner returned a failure\n' "$(date -u +%FT%TZ)"
    else
      printf '[%s] backup runner skipped because the environment file is invalid\n' \
        "$(date -u +%FT%TZ)"
    fi
  else
    printf '[%s] backup runner skipped because no current environment is available\n' \
      "$(date -u +%FT%TZ)"
  fi

  local dns_dry_run=()
  if [ "${DNS_FAILOVER_ENABLED:-false}" != "true" ]; then
    dns_dry_run=(--dry-run)
  fi
  (cd "$REPO_ROOT" && "$PYTHON" pipeline/news_backup_dns_failover.py \
    --state-file "$DNS_STATE_FILE" \
    --repo-root "$REPO_ROOT" \
    --config "$DNS_CONFIG" \
    --altr "$ALTR_BIN" \
    "${dns_dry_run[@]}") || \
    printf '[%s] DNS failover check returned a failure\n' "$(date -u +%FT%TZ)"
  printf '[%s] news backup host cycle finished\n' "$(date -u +%FT%TZ)"
}

while true; do
  run_cycle
  sleep 300
done
