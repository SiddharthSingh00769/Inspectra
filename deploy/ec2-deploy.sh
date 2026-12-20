#!/usr/bin/env bash
# Inspectra: deploy one commit on the EC2 instance.
#
# Run as root by AWS Systems Manager (see .github/workflows/deploy.yml and
# docs/DEPLOY.md). It never touches DynamoDB, S3 data, IoT settings, Nginx,
# IAM or SSH. What it does:
#
#   1. Takes the deploy lock ($LOCK_FILE) so two deploys never overlap.
#      A manual SSH deploy can take the same lock (docs/DEPLOY.md).
#   2. Works out what changed (backend, frontend or both) against what is
#      live, from the tree hashes the workflow sends.
#   3. Checks free disk space, and waits while an inspection is running.
#   4. Downloads the release packages and checks their SHA-256.
#   5. Unpacks them into a new release directory named after the commit:
#      $RELEASES_DIR/main-<sha>/app
#   6. Backend: carries over server-only files from the live release
#      (camera calibration, .env, golden crops, the storage link), reuses
#      the live virtualenv when it already satisfies requirements.txt or
#      builds a new one, then checks that backend.main imports and that
#      the ONNX model loads.
#   7. Frontend: npm ci and npm run build with the production variables.
#   8. Points the services' existing systemd override lines at the new
#      release (the same lines you change when you deploy by hand),
#      restarts only the services that changed and runs the health checks.
#   9. If anything fails from the first override edit on (editing,
#      daemon-reload, restart or health checks), puts the override files
#      back, reloads systemd, restarts the previous release, checks it and
#      exits with an error.
#  10. Keeps the previous release and deletes older ones it made.
#
# Your manual SSH deploy keeps working: it edits the same override lines,
# and the next run of this script treats whatever is live as the previous
# release. Before each change the script copies the unit files it edits to
# $STATE_DIR/systemd-backup/<time>/.
#
# Settings that only the instance knows can go in $BASE_DIR/deploy.env
# (shell syntax, read as root); every variable below has a default.

set -Eeuo pipefail

BASE_DIR=${BASE_DIR:-/home/ubuntu/inspectra}
DEPLOY_CONFIG_FILE=${DEPLOY_CONFIG_FILE:-$BASE_DIR/deploy.env}
if [[ -f $DEPLOY_CONFIG_FILE ]]; then
  # shellcheck source=/dev/null
  source "$DEPLOY_CONFIG_FILE"
fi

APP_USER=${APP_USER:-ubuntu}
RELEASES_DIR=${RELEASES_DIR:-$BASE_DIR/updates}
STATE_DIR=${STATE_DIR:-$BASE_DIR/deploy-state}
VENVS_DIR=${VENVS_DIR:-$BASE_DIR/venvs}
BACKEND_SERVICE=${BACKEND_SERVICE:-inspectra-backend}
FRONTEND_SERVICE=${FRONTEND_SERVICE:-inspectra-frontend}
BACKEND_LOCAL_URL=${BACKEND_LOCAL_URL:-http://127.0.0.1:8000}
FRONTEND_LOCAL_URL=${FRONTEND_LOCAL_URL:-http://127.0.0.1:3000}
FRONTEND_CHECK_PATH=${FRONTEND_CHECK_PATH:-/login}
NGINX_LOCAL_URL=${NGINX_LOCAL_URL:-http://127.0.0.1}
NGINX_CHECK_PATHS=${NGINX_CHECK_PATHS:-/overview /boards /inspections?limit=1}
NODE_BIN_DIR=${NODE_BIN_DIR:-/opt/nodejs/bin}
PYTHON_BIN=${PYTHON_BIN:-python3.11}
MIN_FREE_MB_BACKEND=${MIN_FREE_MB_BACKEND:-1024}
MIN_FREE_MB_FRONTEND=${MIN_FREE_MB_FRONTEND:-2048}
BUSY_WAIT_SECONDS=${BUSY_WAIT_SECONDS:-600}
# An inspection still "receiving" region photos counts as busy when it was
# created this recently (older ones are treated as abandoned).
RECEIVING_WINDOW_MINUTES=${RECEIVING_WINDOW_MINUTES:-15}
# A browser photo batch that has not completed counts as busy until it has
# made no progress for this long (a failed photo never completes it).
BATCH_STALL_SECONDS=${BATCH_STALL_SECONDS:-300}
LOCK_FILE=${LOCK_FILE:-$BASE_DIR/deploy.lock}
LOCK_WAIT_SECONDS=${LOCK_WAIT_SECONDS:-1800}
BUSY_POLL_SECONDS=${BUSY_POLL_SECONDS:-15}
# Only unit files under this folder are edited (changed by the tests only).
SYSTEMD_DIR=${SYSTEMD_DIR:-/etc/systemd/system}
# Interpreter for the busy check (changed by the tests only).
BUSY_CHECK_PYTHON=${BUSY_CHECK_PYTHON:-python3}
HEALTH_TIMEOUT_SECONDS=${HEALTH_TIMEOUT_SECONDS:-180}
# Files and folders that exist only on the server, copied from the live
# backend release into the new one when the package does not have them.
CARRY_OVER_PATHS=${CARRY_OVER_PATHS:-config/camera_calibration.yaml .env inspection/references}

# Sent by the workflow.
DEPLOY_SHA=${DEPLOY_SHA:?DEPLOY_SHA is required}
DEPLOY_COMPONENTS=${DEPLOY_COMPONENTS:-auto}          # auto | backend | frontend | both
DEPLOY_SKIP_BUSY_CHECK=${DEPLOY_SKIP_BUSY_CHECK:-false}
DEPLOY_BACKEND_URL=${DEPLOY_BACKEND_URL:?DEPLOY_BACKEND_URL is required}
DEPLOY_BACKEND_SHA256=${DEPLOY_BACKEND_SHA256:?DEPLOY_BACKEND_SHA256 is required}
DEPLOY_BACKEND_HASH=${DEPLOY_BACKEND_HASH:?DEPLOY_BACKEND_HASH is required}
DEPLOY_FRONTEND_URL=${DEPLOY_FRONTEND_URL:?DEPLOY_FRONTEND_URL is required}
DEPLOY_FRONTEND_SHA256=${DEPLOY_FRONTEND_SHA256:?DEPLOY_FRONTEND_SHA256 is required}
DEPLOY_FRONTEND_HASH=${DEPLOY_FRONTEND_HASH:?DEPLOY_FRONTEND_HASH is required}

MARKER=.deployed-by-github
APP_HOME=$(getent passwd "$APP_USER" | cut -d: -f6)
APP_GROUP=$(id -gn "$APP_USER")

log() { printf '[deploy %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { printf '[deploy %s] ERROR: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; exit 1; }

# Runs a command as the app user with a clean, predictable environment.
as_app() {
  runuser -u "$APP_USER" -- env HOME="$APP_HOME" \
    PATH="$NODE_BIN_DIR:/usr/local/bin:/usr/bin:/bin" "$@"
}

# ------------------------------------------------------- systemd units

# Unit files of a service, in the order systemd applies them.
unit_files() {
  systemctl show -p FragmentPath --value "$1"
  systemctl show -p DropInPaths --value "$1" | tr ' ' '\n'
}

# The last unit file that sets KEY to a non-empty value.
defining_file() {
  local file found=""
  while read -r file; do
    [[ -n $file && -f $file ]] || continue
    if grep -Eq "^[[:space:]]*$2=[^[:space:]]" "$file"; then found=$file; fi
  done < <(unit_files "$1")
  [[ -n $found ]] || die "$1: no unit file sets $2"
  [[ $found == "$SYSTEMD_DIR"/* ]] || die "$1: $2 is set in $found, outside $SYSTEMD_DIR"
  printf '%s' "$found"
}

# The value of the last KEY= line in a unit file.
unit_value() {
  local line
  line=$(grep -E "^[[:space:]]*$2=[^[:space:]]" "$1" | tail -n 1)
  [[ $line != *\\ ]] || die "$1: $2 continues on the next line; this script cannot edit it"
  line=${line#*"$2"=}
  printf '%s' "$line"
}

# Edits the last KEY= line of a unit file. "set VALUE" replaces its value;
# "replace OLD NEW" replaces text inside it.
edit_unit() {
  python3 - "$@" <<'PY'
import re, sys
path, key, mode = sys.argv[1:4]
with open(path) as f:
    lines = f.read().split("\n")
hits = [i for i, line in enumerate(lines) if re.match(r"\s*" + re.escape(key) + r"=\S", line)]
if not hits:
    sys.exit(f"{path}: no {key}= line")
i = hits[-1]
if mode == "set":
    lines[i] = f"{key}={sys.argv[4]}"
else:
    old, new = sys.argv[4], sys.argv[5]
    if old not in lines[i]:
        sys.exit(f"{path}: {old!r} is not in its {key}= line")
    lines[i] = lines[i].replace(old, new)
with open(path, "w") as f:
    f.write("\n".join(lines))
PY
}

# Copies a unit file aside once per run, so a failed deploy can put it back.
backup_unit() {
  local copy
  copy=$backup_dir/$(echo "$1" | tr '/' '_')
  [[ -e $copy ]] && return 0
  cp -p "$1" "$copy"
  echo "$1" >> "$backup_dir/files"
}

restore_units() {
  local file copy status=0
  [[ -f $backup_dir/files ]] || return 0
  while read -r file; do
    copy=$backup_dir/$(echo "$file" | tr '/' '_')
    cmp -s "$copy" "$file" && continue  # never changed
    cp -p "$copy" "$file" || status=1
  done < "$backup_dir/files"
  return $status
}

# Points a service at a new directory (and, for the backend, a new venv).
switch_service() {
  local service=$1 old_dir=$2 new_dir=$3 old_venv=${4:-} new_venv=${5:-}
  local wd_file exec_file exec_line
  wd_file=$(defining_file "$service" WorkingDirectory)
  exec_file=$(defining_file "$service" ExecStart)
  backup_unit "$wd_file" || die "could not back up $wd_file"
  backup_unit "$exec_file" || die "could not back up $exec_file"
  edit_unit "$wd_file" WorkingDirectory set "$new_dir" || die "could not edit $wd_file"
  exec_line=$(unit_value "$exec_file" ExecStart)
  if [[ -n $old_venv && $old_venv != "$new_venv" ]]; then
    edit_unit "$exec_file" ExecStart replace "$old_venv" "$new_venv" || die "could not edit $exec_file"
    exec_line=$(unit_value "$exec_file" ExecStart)
  fi
  if [[ $exec_line == *"$old_dir"* ]]; then
    edit_unit "$exec_file" ExecStart replace "$old_dir" "$new_dir" || die "could not edit $exec_file"
  fi
}

# A variable from a service's Environment= or EnvironmentFile= settings.
service_env() {
  local service=$1 name=$2 value file
  value=$(systemctl show -p Environment --value "$service" | tr ' ' '\n' | sed -n "s/^$name=//p" | tail -n 1)
  if [[ -z $value ]]; then
    while read -r file _; do
      file=${file#-}
      [[ -f $file ]] || continue
      value=$(sed -n "s/^[[:space:]]*\(export[[:space:]]\+\)\?$name=//p" "$file" | tail -n 1 | tr -d "\"'")
      [[ -n $value ]] && break
    done < <(systemctl show -p EnvironmentFiles --value "$service" | tr ';' '\n')
  fi
  printf '%s' "$value"
}

# ------------------------------------------------------------- checks

free_mb() { df -Pm "$BASE_DIR" | awk 'NR==2 {print $4}'; }

# Checks whether a backend restart must wait. It fails closed: only exit
# code 10 with the single word IDLE as output means "nothing is running".
# Any other result (a reason and exit 0, a crash, a kill, a missing
# interpreter, any other exit code or output) means wait, so nothing is
# switched. A reason that starts with "batch " is a browser photo batch that
# is not complete yet; the caller decides whether it is still moving.
BUSY_IDLE_EXIT=10
backend_busy() {
  BACKEND="$BACKEND_LOCAL_URL" WINDOW="$RECEIVING_WINDOW_MINUTES" "$BUSY_CHECK_PYTHON" - <<'PY'
import json, os, sys, urllib.request
from datetime import datetime, timedelta, timezone

base = os.environ["BACKEND"].rstrip("/")

def busy(message):
    print(message)
    sys.exit(0)

def get(path, timeout=30):
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as response:
            return json.load(response)
    except Exception as exc:  # unreachable, HTTP error or not JSON: fail safe
        busy(f"could not read {path} ({exc.__class__.__name__}: {exc})")

def main():
    check()

def expect(condition, what):
    """Anything but the expected answer counts as busy."""
    if not condition:
        busy(f"unexpected answer from {what}")

def check():
    health = get("/health", timeout=10)
    expect(isinstance(health, dict) and isinstance(health.get("storage"), dict), "/health")
    storage = health["storage"]
    if health.get("status") != "healthy":
        busy(f"/health says status {health.get('status')!r}")
    if storage.get("records_loaded") is not True:
        busy("/health says the records are not loaded from DynamoDB (records_loaded is not true)")
    if storage.get("error"):
        busy(f"/health reports a storage error: {storage['error']}")
    unsaved = storage.get("unsaved_changes")
    expect(isinstance(unsaved, int), "/health (storage.unsaved_changes)")
    if unsaved:
        # Record changes not yet written to DynamoDB live only in memory.
        busy(f"{unsaved} record change(s) not yet saved to DynamoDB")
    if storage.get("memory_only"):
        # Kinds without a DynamoDB table by design; noted, not blocking.
        print(f"note: kept in memory only (no DynamoDB table): {storage['memory_only']}", file=sys.stderr)

    live = get("/photo-progress/live/current", timeout=10)
    expect(isinstance(live, dict) and isinstance(live.get("phase"), str), "/photo-progress/live/current")
    if live["phase"] not in {"idle", "done", "error", "upload_failed", "not_identified"}:
        busy(f"a photo is being processed or uploaded (phase {live['phase']})")

    # Every inspection, page by page (the API returns at most 1000 at a time).
    items, offset, total = [], 0, None
    while True:
        page = get(f"/inspections?limit=1000&offset={offset}", timeout=120)
        expect(isinstance(page, dict) and isinstance(page.get("inspections"), list)
               and isinstance(page.get("total"), int) and not isinstance(page.get("total"), bool),
               "/inspections (needs an inspections list and a total)")
        if total is None:
            total = page["total"]
        expect(page["total"] == total, "/inspections (the total changed while paging)")
        for item in page["inspections"]:
            expect(isinstance(item, dict) and all(isinstance(item.get(key), str)
                   for key in ("inspection_id", "status", "created_at")),
                   "/inspections (an entry lacks inspection_id, status or created_at)")
        items += page["inspections"]
        offset += len(page["inspections"])
        if offset >= total:
            break
        expect(page["inspections"], "/inspections (an empty page before the total was reached)")
    expect(len(items) == total, "/inspections (fewer entries than its total)")

    recent = datetime.now(timezone.utc) - timedelta(minutes=int(os.environ["WINDOW"]))
    running, receiving, stale = [], [], []
    for item in items:
        if item["status"] == "inspecting":
            running.append(item["inspection_id"])
        elif item["status"] == "receiving":
            try:
                created = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00"))
            except ValueError:
                busy(f"inspection {item['inspection_id']} is receiving and its created_at cannot be read")
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            (receiving if created >= recent else stale).append(item["inspection_id"])
    if running:
        busy("inspection running: " + ", ".join(running))
    if receiving:
        busy("inspection receiving photos: " + ", ".join(receiving))
    if stale:
        # Not silent: these show in the deploy log for you to look at.
        print(f"note: {len(stale)} inspection(s) still 'receiving' but created more than "
              f"{os.environ['WINDOW']} min ago are treated as abandoned: " + ", ".join(stale[:20]),
              file=sys.stderr)

    batch = get("/photo-progress/batches/current", timeout=10)
    expect(isinstance(batch, dict) and "batch_id" in batch
           and isinstance(batch.get("total"), int) and isinstance(batch.get("completed"), int),
           "/photo-progress/batches/current")
    if batch["batch_id"] and batch["completed"] < batch["total"]:
        busy(f"batch {batch['batch_id']} {batch['completed']}/{batch['total']}")
    print("IDLE")
    sys.exit(10)

try:
    main()
except SystemExit:
    raise
except Exception as exc:  # any surprise in the answers: fail safe
    busy(f"could not check whether the backend is busy ({exc.__class__.__name__}: {exc})")
PY
}

backend_healthy() {
  local body
  body=$(curl -fsS -m 10 "$BACKEND_LOCAL_URL/health") || return 1
  BODY="$body" python3 -c '
import json, os, sys
d = json.loads(os.environ["BODY"])
st = d.get("storage") if isinstance(d, dict) else None
ok = isinstance(st, dict) and d.get("status") == "healthy" and st.get("records_loaded") is True and not st.get("error")
sys.exit(0 if ok else 1)'
}

iot_connected() {
  local body
  body=$(curl -fsS -m 10 "$BACKEND_LOCAL_URL/iot/status") || return 1
  BODY="$body" python3 -c '
import json, os, sys
d = json.loads(os.environ["BODY"])
sys.exit(0 if d.get("enabled") and d.get("connected") else 1)'
}

wait_for() {
  local what=$1; shift
  local deadline=$((SECONDS + HEALTH_TIMEOUT_SECONDS))
  until "$@"; do
    if (( SECONDS >= deadline )); then
      log "health check failed: $what"
      return 1
    fi
    sleep 5
  done
  log "ok: $what"
}

url_ok() { curl -fsS -m 15 -o /dev/null "$1"; }

health_checks() {
  if [[ $deploy_backend == true ]]; then
    wait_for "backend /health healthy, cloud records loaded, no storage error" backend_healthy || return 1
    if [[ $iot_was_connected == true ]]; then
      wait_for "MQTT enabled and connected (/iot/status)" iot_connected || return 1
    fi
    wait_for "backend /inspections?limit=1" url_ok "$BACKEND_LOCAL_URL/inspections?limit=1" || return 1
  fi
  if [[ $deploy_frontend == true ]]; then
    wait_for "frontend $FRONTEND_CHECK_PATH" url_ok "$FRONTEND_LOCAL_URL$FRONTEND_CHECK_PATH" || return 1
  fi
  local path
  for path in $NGINX_CHECK_PATHS; do
    wait_for "nginx $path" url_ok "$NGINX_LOCAL_URL$path" || return 1
  done
}

restart_changed() {
  if [[ $deploy_backend == true ]]; then systemctl restart "$BACKEND_SERVICE" || return 1; fi
  if [[ $deploy_frontend == true ]]; then systemctl restart "$FRONTEND_SERVICE" || return 1; fi
  return 0
}

# Puts back the unit files, reloads systemd, restarts the previous release
# and checks it. Runs with errexit off so every step is tried.
rollback() {
  set +e
  log "rolling back to the previous release"
  journalctl -u "$BACKEND_SERVICE" -u "$FRONTEND_SERVICE" -n 40 --no-pager
  restore_units || log "could not restore every unit file; copies are in $backup_dir"
  systemctl daemon-reload || log "systemctl daemon-reload failed"
  restart_changed || log "restarting the previous release failed"
  if health_checks; then
    log "rolled back; the previous release is healthy"
  else
    log "rolled back, but the previous release's health checks fail too; check the services by hand"
  fi
}

# A release or venv that the live or previous setup still uses.
is_protected() {
  local dir path
  dir=$(readlink -f "$1")
  for path in "$(live_dir "$BACKEND_SERVICE")" "$(live_dir "$FRONTEND_SERVICE")" \
              "$(live_venv)" "$(live_dir "$BACKEND_SERVICE")/storage" \
              "$(cat "$STATE_DIR/previous-backend" 2>/dev/null)" \
              "$(cat "$STATE_DIR/previous-frontend" 2>/dev/null)" \
              "$(cat "$STATE_DIR/previous-venv" 2>/dev/null)"; do
    [[ -n $path && -e $path ]] || continue
    path=$(readlink -f "$path")
    [[ $path == "$dir" || $path == "$dir"/* ]] && return 0
  done
  return 1
}

prune() {
  local dir
  for dir in "$RELEASES_DIR"/main-* "$VENVS_DIR"/py-*; do
    [[ -d $dir && -f $dir/$MARKER ]] || continue
    is_protected "$dir" && continue
    log "removing old $dir"
    rm -rf --one-file-system -- "$dir"
  done
}

# Live directory and venv, as written in the unit files.
live_dir_raw() {
  local dir
  dir=$(unit_value "$(defining_file "$1" WorkingDirectory)" WorkingDirectory)
  printf '%s' "${dir#-}"
}
live_dir() { readlink -f "$(live_dir_raw "$1")"; }
live_venv_raw() {
  local exe
  exe=$(unit_value "$(defining_file "$BACKEND_SERVICE" ExecStart)" ExecStart)
  exe=${exe%% *}
  exe=${exe##[-@:+!]}
  dirname "$(dirname "$exe")"
}
live_venv() { readlink -f "$(live_venv_raw)"; }

# ---------------------------------------------------------------- start

[[ $EUID -eq 0 ]] || die "run as root (Systems Manager does)"
mkdir -p "$STATE_DIR" "$RELEASES_DIR"
# The lock is shared with manual deploys: the app user can take it too.
touch "$LOCK_FILE"
chown "$APP_USER:$APP_GROUP" "$LOCK_FILE"
exec 9>> "$LOCK_FILE"
if ! flock -n 9; then
  log "waiting for the deploy lock ($LOCK_FILE): another deploy, maybe a manual one, holds it"
  flock -w "$LOCK_WAIT_SECONDS" 9 || die "the deploy lock was still held after ${LOCK_WAIT_SECONDS}s; nothing was changed"
fi

# Install the helper that manual SSH deploys use to take the same lock.
helper=$(mktemp "$BASE_DIR/.deploy-lock.XXXXXX")
cat > "$helper" <<EOF
#!/usr/bin/env bash
# Holds the Inspectra deploy lock while you deploy by hand, so an automatic
# deploy from GitHub waits until you finish. Installed by ec2-deploy.sh.
#   $BASE_DIR/deploy-lock             opens a shell; type exit when done
#   $BASE_DIR/deploy-lock COMMAND...  runs one command, then releases
set -eu
exec 9>> "$LOCK_FILE"
if ! flock -n 9; then
  echo "An automatic deploy is running; waiting for it to finish..."
  flock 9
fi
echo "Holding the deploy lock ($LOCK_FILE). Automatic deploys wait until you exit."
if [ "\$#" -gt 0 ]; then "\$@"; else bash -i; fi
EOF
chmod 0755 "$helper"
chown "$APP_USER:$APP_GROUP" "$helper"
mv -f "$helper" "$BASE_DIR/deploy-lock"

log "commit $DEPLOY_SHA, components: $DEPLOY_COMPONENTS"

# What is live now, from the unit files (also after a manual deploy).
prev_backend_raw=$(live_dir_raw "$BACKEND_SERVICE")
prev_frontend_raw=$(live_dir_raw "$FRONTEND_SERVICE")
prev_venv_raw=$(live_venv_raw)
prev_backend=$(readlink -f "$prev_backend_raw")
prev_frontend=$(readlink -f "$prev_frontend_raw")
prev_venv=$(readlink -f "$prev_venv_raw")
[[ -d $prev_backend ]] || die "$BACKEND_SERVICE: live directory $prev_backend_raw not found"
[[ -d $prev_frontend ]] || die "$FRONTEND_SERVICE: live directory $prev_frontend_raw not found"
[[ -f $prev_venv/pyvenv.cfg ]] || die "$BACKEND_SERVICE: no virtualenv found from ExecStart ($prev_venv_raw)"
log "live backend: $prev_backend_raw"
log "live frontend: $prev_frontend_raw"

deploy_backend=false
deploy_frontend=false
case $DEPLOY_COMPONENTS in
  both) deploy_backend=true; deploy_frontend=true ;;
  backend) deploy_backend=true ;;
  frontend) deploy_frontend=true ;;
  auto)
    # Changed code, or something else (such as a manual deploy) is live.
    [[ $(cat "$STATE_DIR/backend.hash" 2>/dev/null) == "$DEPLOY_BACKEND_HASH" &&
       $(cat "$STATE_DIR/backend.release" 2>/dev/null) == "$prev_backend" ]] || deploy_backend=true
    [[ $(cat "$STATE_DIR/frontend.hash" 2>/dev/null) == "$DEPLOY_FRONTEND_HASH" &&
       $(cat "$STATE_DIR/frontend.release" 2>/dev/null) == "$prev_frontend" ]] || deploy_frontend=true
    ;;
  *) die "unknown DEPLOY_COMPONENTS '$DEPLOY_COMPONENTS'" ;;
esac
if [[ $deploy_backend == false && $deploy_frontend == false ]]; then
  log "backend and frontend are already live at this code; nothing to deploy"
  exit 0
fi
log "deploying backend: $deploy_backend, frontend: $deploy_frontend"

# Fail now, not after the build, if the unit files cannot be edited.
for service in "$BACKEND_SERVICE" "$FRONTEND_SERVICE"; do
  defining_file "$service" WorkingDirectory > /dev/null
  defining_file "$service" ExecStart > /dev/null
done

need_mb=$MIN_FREE_MB_BACKEND
[[ $deploy_frontend == true ]] && need_mb=$MIN_FREE_MB_FRONTEND
have_mb=$(free_mb)
(( have_mb >= need_mb )) || die "only ${have_mb} MB free under $BASE_DIR, need ${need_mb} MB"
log "disk: ${have_mb} MB free"

# Download and verify the packages.
incoming=$STATE_DIR/incoming
rm -rf "$incoming"
mkdir -p "$incoming"
switch_started=false
switch_done=false
on_exit() {
  local status=$?
  rm -rf "$incoming"
  if [[ $switch_started == true && $switch_done != true ]]; then
    rollback
    status=1
  fi
  exit "$status"
}
trap on_exit EXIT
fetch() {
  curl -fsSL --retry 3 -o "$incoming/$1" "$2"
  echo "$3  $incoming/$1" | sha256sum -c --quiet - || die "$1: SHA-256 does not match"
}
[[ $deploy_backend == true ]] && fetch backend.tar.gz "$DEPLOY_BACKEND_URL" "$DEPLOY_BACKEND_SHA256"
[[ $deploy_frontend == true ]] && fetch frontend.tar.gz "$DEPLOY_FRONTEND_URL" "$DEPLOY_FRONTEND_SHA256"

# New release directory.
release=$RELEASES_DIR/main-${DEPLOY_SHA:0:7}
if [[ -e $release ]]; then
  if [[ -f $release/$MARKER ]] && ! is_protected "$release"; then
    rm -rf --one-file-system -- "$release"
  else
    release=$release-$(date -u +%Y%m%d%H%M%S)
  fi
fi
mkdir -p "$release/app"
touch "$release/$MARKER"
chown -R "$APP_USER:$APP_GROUP" "$release"
log "release directory: $release"
[[ $deploy_backend == true ]] && as_app tar -xzf "$incoming/backend.tar.gz" -C "$release/app"
[[ $deploy_frontend == true ]] && as_app tar -xzf "$incoming/frontend.tar.gz" -C "$release/app"

new_venv=$prev_venv_raw
if [[ $deploy_backend == true ]]; then
  app=$release/app

  for path in $CARRY_OVER_PATHS; do
    if [[ -e $prev_backend/$path && ! -e $app/$path ]]; then
      mkdir -p "$(dirname "$app/$path")"
      cp -a "$prev_backend/$path" "$app/$path"
      log "carried over $path"
    fi
  done

  # Local file cache: keep using the same one when the service does not
  # set INSPECTRA_STORAGE_DIR (the backend then uses <release>/storage).
  if [[ -z $(service_env "$BACKEND_SERVICE" INSPECTRA_STORAGE_DIR) ]]; then
    if [[ -e $prev_backend/storage ]]; then
      storage_target=$(readlink -f "$prev_backend/storage")
    else
      storage_target=$BASE_DIR/storage
      mkdir -p "$storage_target"
      chown "$APP_USER:$APP_GROUP" "$storage_target"
    fi
    as_app ln -sfn "$storage_target" "$app/storage"
    log "storage -> $storage_target"
  fi

  # Virtualenv: reuse the live one if it already has everything.
  if dry_run=$(as_app "$prev_venv/bin/python" -m pip install --dry-run --no-input --disable-pip-version-check \
                 -r "$app/requirements.txt" 2>&1) && ! grep -q '^Would install' <<< "$dry_run"; then
    log "virtualenv: reusing $prev_venv_raw"
  else
    req_hash=$(sha256sum "$app/requirements.txt" | cut -c1-12)
    new_venv=$VENVS_DIR/py-$req_hash
    if [[ -f $new_venv/.complete ]]; then
      log "virtualenv: reusing $new_venv"
    else
      log "virtualenv: requirements changed, building $new_venv"
      python=$PYTHON_BIN
      command -v "$python" > /dev/null || python="$(sed -n 's/^home *= *//p' "$prev_venv/pyvenv.cfg")/python3"
      mkdir -p "$VENVS_DIR"
      chown "$APP_USER:$APP_GROUP" "$VENVS_DIR"
      rm -rf --one-file-system -- "$new_venv"
      as_app "$python" -m venv "$new_venv"
      as_app touch "$new_venv/$MARKER"
      as_app "$new_venv/bin/pip" install --no-input -q --disable-pip-version-check -r "$app/requirements.txt"
      as_app touch "$new_venv/.complete"
    fi
  fi

  # The new code imports, and the ONNX model loads.
  check_dir=$(as_app mktemp -d)
  as_app bash -c 'cd "$1" && INSPECTRA_STORAGE_DIR="$2" INSPECTRA_IOT_ENABLED=0 "$3/bin/python" -c "import backend.main"' \
    _ "$app" "$check_dir" "$new_venv" > /dev/null || die "backend.main does not import; nothing was switched"
  model=$(service_env "$BACKEND_SERVICE" INSPECTRA_ONNX_MODEL_PATH)
  model=${model:-$app/models/best.onnx}
  as_app bash -c 'cd "$1" && "$2/bin/python" -c "import sys; from inspection.onnx_detector import load_detector; load_detector(sys.argv[1])" "$3"' \
    _ "$app" "$new_venv" "$model" || die "the ONNX model $model does not load; nothing was switched"
  rm -rf "$check_dir"
  log "backend checks passed"
fi

if [[ $deploy_frontend == true ]]; then
  dash=$release/app/dashboard
  [[ -x $NODE_BIN_DIR/node ]] || die "node not found in $NODE_BIN_DIR (set NODE_BIN_DIR in $DEPLOY_CONFIG_FILE)"
  log "frontend: npm ci"
  as_app bash -c 'cd "$1" && npm ci --no-audit --no-fund --loglevel=error' _ "$dash" \
    || die "npm ci failed; nothing was switched"
  log "frontend: npm run build"
  # NEXT_PUBLIC_API_URL must be an empty string (not unset) so the browser
  # calls the same origin and Nginx forwards to the backend.
  as_app env NEXT_PUBLIC_API_URL= NEXT_PUBLIC_USE_MOCKS=false NEXT_TELEMETRY_DISABLED=1 \
    bash -c 'cd "$1" && npm run build' _ "$dash" > "$STATE_DIR/last-frontend-build.log" 2>&1 \
    || { tail -n 40 "$STATE_DIR/last-frontend-build.log"; die "frontend build failed; nothing was switched"; }
  [[ -f $dash/.next/BUILD_ID ]] || die "frontend build left no .next/BUILD_ID; nothing was switched"
  # next start does not read the build cache, so leaving it out keeps each
  # release smaller. (Image resizing recreates .next/cache/images if needed.)
  rm -rf --one-file-system -- "$dash/.next/cache"
  log "frontend build passed ($(du -sm "$dash" | cut -f1) MB)"
fi

iot_was_connected=false
if [[ $deploy_backend == true ]] && iot_connected; then iot_was_connected=true; fi

if [[ $deploy_backend == true && $DEPLOY_SKIP_BUSY_CHECK != true ]]; then
  deadline=$((SECONDS + BUSY_WAIT_SECONDS))
  batch_seen=""
  batch_since=$SECONDS
  while true; do
    rc=0
    reason=$(backend_busy) || rc=$?
    if [[ $rc -eq $BUSY_IDLE_EXIT && $reason == IDLE ]]; then
      break  # confirmed idle
    fi
    if [[ $rc -ne 0 || -z $reason || $reason == IDLE ]]; then
      reason="the busy check did not confirm the backend is idle (exit code $rc)"
    fi
    if [[ $reason == batch\ * ]]; then
      # A batch counts only while it moves: a failed or skipped photo never
      # completes, so one that stands still this long is treated as stopped.
      if [[ $reason != "$batch_seen" ]]; then
        batch_seen=$reason
        batch_since=$SECONDS
      elif (( SECONDS - batch_since >= BATCH_STALL_SECONDS )); then
        log "photo batch ${reason#batch } has not moved for ${BATCH_STALL_SECONDS}s and nothing else is running; treating it as stopped"
        break
      fi
      reason="photo batch ${reason#batch } done"
    fi
    (( SECONDS < deadline )) || die "still busy after ${BUSY_WAIT_SECONDS}s ($reason); nothing was switched. Run the workflow again later, or with skip busy check if the backend is down and this deploy is the fix."
    log "waiting: $reason"
    sleep "$BUSY_POLL_SECONDS"
  done
fi

# Switch: edit the override lines, keeping copies for rollback. From here
# on any failure (edit, daemon-reload, restart, health check) ends in
# on_exit, which rolls back.
backup_dir=$STATE_DIR/systemd-backup/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$backup_dir"
switch_started=true
if [[ $deploy_backend == true ]]; then
  switch_service "$BACKEND_SERVICE" "$prev_backend_raw" "$release/app" "$prev_venv_raw" "$new_venv"
fi
if [[ $deploy_frontend == true ]]; then
  switch_service "$FRONTEND_SERVICE" "$prev_frontend_raw" "$release/app/dashboard"
fi
systemctl daemon-reload || die "systemctl daemon-reload failed"
log "switched; restarting"
restart_changed || die "restarting the new release failed"
health_checks || die "the new release failed its health checks"
switch_done=true

# Record what is live and what to roll back to by hand.
if [[ $deploy_backend == true ]]; then
  echo "$DEPLOY_BACKEND_HASH" > "$STATE_DIR/backend.hash"
  readlink -f "$release/app" > "$STATE_DIR/backend.release"
  echo "$prev_backend" > "$STATE_DIR/previous-backend"
  echo "$prev_venv" > "$STATE_DIR/previous-venv"
fi
if [[ $deploy_frontend == true ]]; then
  echo "$DEPLOY_FRONTEND_HASH" > "$STATE_DIR/frontend.hash"
  readlink -f "$release/app/dashboard" > "$STATE_DIR/frontend.release"
  echo "$prev_frontend" > "$STATE_DIR/previous-frontend"
fi
echo "$(date -u +%FT%TZ) $DEPLOY_SHA backend=$deploy_backend frontend=$deploy_frontend $release (backup: $backup_dir)" >> "$STATE_DIR/history.log"

# Keep the five newest backups of the unit files.
find "$STATE_DIR/systemd-backup" -mindepth 1 -maxdepth 1 -type d | sort | head -n -5 | xargs -r rm -rf --

prune
log "done: $DEPLOY_SHA is live (free disk: $(free_mb) MB)"
