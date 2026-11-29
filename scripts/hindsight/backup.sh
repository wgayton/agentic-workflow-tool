#!/usr/bin/env bash
# scripts/hindsight/backup.sh — bounded, idempotent Hindsight bank backups (#47).
#
# Nothing here can wait forever:
#   * every HTTP call carries --max-time / --connect-timeout
#   * every long CLI call runs under `timeout`
#   * every poll loop has an iteration cap AND a per-call timeout
#   * the whole run has a hard deadline (guard before each expensive step)
#   * a lock file stops overlapping timer runs from piling up
#
# Artifacts per run (in $HINDSIGHT_BACKUP_DIR/<UTC timestamp>/):
#   nb-banks.json / nb-tags.json / nb-operations.json  pre-flight snapshot
#   <bank>-export.zip    export-bank  (app-level, portable, embeddings re-derived)
#   db-backup.zip        backup       (logical dump; crash-consistent)
#   SHA256SUMS           checksums of both zips
# Older generations beyond $HINDSIGHT_BACKUP_KEEP are pruned.

set -euo pipefail

DEADLINE_SECS=${HINDSIGHT_BACKUP_DEADLINE:-1800}   # hard cap for the whole run
CURL_MAX=${HINDSIGHT_BACKUP_CURL_MAX:-15}          # per HTTP call, seconds
EXEC_MAX=${HINDSIGHT_BACKUP_EXEC_MAX:-900}         # per podman exec call, seconds
KEEP=${HINDSIGHT_BACKUP_KEEP:-3}                   # generations retained
BK_ROOT=${HINDSIGHT_BACKUP_DIR:-"$HOME/backups/hindsight"}
API=${HINDSIGHT_URL:-http://127.0.0.1:30888}
BANK=${HINDSIGHT_BANK_ID:-sci-pipeline}
CONTAINER=${HINDSIGHT_CONTAINER:-hindsight-server}

START=$SECONDS
TS=$(date -u +%Y%m%dT%H%M%SZ)
DEST="$BK_ROOT/$TS"

log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*"; }
die() { log "FAIL: $*"; exit 1; }
# call before each expensive step: hard stop on the overall deadline
guard() { [ $((SECONDS - START)) -lt "$DEADLINE_SECS" ] || die "deadline ${DEADLINE_SECS}s exceeded at: $1"; }

# --- lock: one run at a time ---------------------------------------------------
mkdir -p "$BK_ROOT"
exec 9>"$BK_ROOT/.lock"
flock -n 9 || die "another backup run holds $BK_ROOT/.lock"

# --- bounded HTTP helper ------------------------------------------------------
http() { curl -fsS --connect-timeout 5 --max-time "$CURL_MAX" "$@"; }

wait_healthy() { # $1 = seconds to wait at most
  local deadline=$((SECONDS + ${1:-120}))
  while [ $SECONDS -lt "$deadline" ]; do
    local code
    code=$(curl -s --connect-timeout 5 --max-time "$CURL_MAX" -o /dev/null -w '%{http_code}' "$API/health" || echo 000)
    [ "$code" = "200" ] && { log "healthy"; return 0; }
    sleep 3
  done
  return 1
}

log "start bank=$BANK dest=$DEST"
guard "pre-flight"
wait_healthy 120 || die "$API/health never became 200 within 120s"

mkdir -p "$DEST"
http "$API/v1/default/banks" -o "$DEST/preflight-banks.json"
http "$API/v1/default/banks/$BANK/tags" -o "$DEST/preflight-tags.json"
http "$API/v1/default/banks/$BANK/operations" -o "$DEST/preflight-operations.json" || true
COUNT=$(python3 -c "import json;print(json.load(open('$DEST/preflight-banks.json'))['banks'][0]['fact_count'])" 2>/dev/null || echo "?")
ACTIVE=$(python3 -c "
import json
ops=json.load(open('$DEST/preflight-operations.json')).get('operations',[])
print(sum(1 for o in ops if o.get('status') in ('pending','running')))" 2>/dev/null || echo "?")
log "pre-flight fact_count=$COUNT active_operations=$ACTIVE"

# --- export-bank (app-level) ---------------------------------------------------
guard "export-bank"
timeout "$EXEC_MAX" podman exec "$CONTAINER" sh -c \
  "cd /app && ./api/.venv/bin/python -m hindsight_api.admin.cli export-bank -b $BANK -o /home/hindsight/$BANK-export.zip --include-history" \
  > "$DEST/export.log" 2>&1 || die "export-bank failed (see $DEST/export.log)"
podman cp "$CONTAINER:/home/hindsight/$BANK-export.zip" "$DEST/$BANK-export.zip"
podman exec "$CONTAINER" rm -f "/home/hindsight/$BANK-export.zip"

# --- backup (logical dump) -----------------------------------------------------
guard "db-backup"
timeout "$EXEC_MAX" podman exec "$CONTAINER" sh -c \
  'cd /app && ./api/.venv/bin/python -m hindsight_api.admin.cli backup /home/hindsight/db-backup.zip' \
  >> "$DEST/export.log" 2>&1 || die "backup failed (see $DEST/export.log)"
podman cp "$CONTAINER:/home/hindsight/db-backup.zip" "$DEST/db-backup.zip"
podman exec "$CONTAINER" rm -f /home/hindsight/db-backup.zip

# --- verify, checksum, prune ---------------------------------------------------
(cd "$DEST" && sha256sum "$BANK-export.zip" db-backup.zip > SHA256SUMS)
python3 - "$DEST" <<'PY' || die "zip integrity check failed"
import sys, zipfile, pathlib
d = pathlib.Path(sys.argv[1])
for name in sorted(d.glob("*.zip")):
    bad = zipfile.ZipFile(name).testzip()
    if bad:
        print("corrupt entry", name, bad); sys.exit(1)
    print("ok", name.name)
PY
ls -1dt "$BK_ROOT"/*/ 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm -rf --
log "done generations_kept=$KEEP fact_count=$COUNT elapsed=$((SECONDS - START))s dest=$DEST"