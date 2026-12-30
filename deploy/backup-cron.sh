#!/bin/sh
# Daily Project Tracker backup (cron entry point).
#
# Once ~/project-tracker/.backup.env exists (mode 600) with
# PT_BACKUP_PASSPHRASE and the PT_R2_* settings, this creates an
# encrypted archive including secrets and uploads it to Cloudflare
# R2, failing loudly if the upload does not happen.  Until then it
# keeps the previous behaviour (local unencrypted archive without
# secrets) and logs a warning, so setting up R2 needs no cron edit.
set -eu
APP_DIR="${PT_APP_DIR:-$HOME/project-tracker}"
OUT_DIR="${PT_BACKUP_DIR:-$HOME/project-tracker-backups}"
ENV_FILE="$APP_DIR/.backup.env"
if [ -f "$ENV_FILE" ]; then
  exec python3 "$APP_DIR/deploy/backup.py" \
    --app-dir "$APP_DIR" --out-dir "$OUT_DIR" --keep 14 \
    --include-secrets --require-r2 --env-file "$ENV_FILE"
fi
echo "WARNING: $ENV_FILE missing; local unencrypted backup only" >&2
exec python3 "$APP_DIR/deploy/backup.py" \
  --app-dir "$APP_DIR" --out-dir "$OUT_DIR" --keep 14
