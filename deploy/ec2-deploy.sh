#!/usr/bin/env bash
# Inspectra: deploy one commit on the EC2 instance.
#
# Run as root by AWS Systems Manager (see .github/workflows/deploy.yml and
# docs/DEPLOY.md). It never touches DynamoDB, S3 data, IoT settings, Nginx
# or your own systemd override files. What it does:
#
#   1. Takes a lock so two deploys never overlap.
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
#   8. Switches the "current" symlinks to the new release, restarts only
#      the services that changed and runs the health checks.
#   9. If anything fails after the switch, switches the links back,
#      restarts again and exits with an error.
#  10. Keeps the previous release and deletes older ones it made.
#
# The first run adds one systemd drop-in per service
# (/etc/systemd/system/<service>.service.d/zz-github-deploy.conf) so that
# the services run from the "current" symlinks. It is written from the
# services' own settings, with the live paths swapped for the links, so
# the first run changes nothing until the links move. Delete those two
# files and run "systemctl daemon-reload" to undo it.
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

CURRENT_BACKEND_LINK=$BASE_DIR/current-backend
CURRENT_FRONTEND_LINK=$BASE_DIR/current-frontend
CURRENT_VENV_LINK=$BASE_DIR/current-venv
DROPIN_NAME=zz-github-deploy.conf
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

# Points a symlink at a target in one atomic rename.
set_link() {
  ln -sfn "$2" "$1.tmp"
  mv -Tf "$1.tmp" "$1"
  chown -h "$APP_USER:$APP_GROUP" "$1"
}

# The effective ExecStart line of a service, as written in its unit files.
last_execstart() {
  local line
  line=$(systemctl cat "$1" | grep -E '^[[:space:]]*ExecStart=[^[:space:]]' | tail -n 1 || true)
  [[ -n $line ]] || die "$1: no ExecStart found"
  [[ $line != *\\ ]] || die "$1: ExecStart continues on the next line; set the drop-in up by hand (docs/DEPLOY.md)"
  line=${line#*ExecStart=}
  printf '%s' "$line"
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

# First run only: make a service start from the "current" symlinks.
bootstrap_service() {
  local service=$1 link=$2 kind=$3
  local dropin_dir=/etc/systemd/system/$service.service.d
  local dropin=$dropin_dir/$DROPIN_NAME
  [[ -f $dropin ]] && return 0

  local old_wd exec_line new_exec
  old_wd=$(systemctl show -p WorkingDirectory --value "$service")
  old_wd=${old_wd#-}
  [[ -n $old_wd && -d $old_wd ]] || die "$service: WorkingDirectory '$old_wd' not found"
  exec_line=$(last_execstart "$service")
  new_exec=$exec_line

  set_link "$link" "$(readlink -f "$old_wd")"

  if [[ $kind == backend ]]; then
    local exe old_venv
    exe=${exec_line%% *}
    exe=${exe##[-@:+!]}
    old_venv=$(dirname "$(dirname "$exe")")
    [[ -f $old_venv/pyvenv.cfg ]] || die "$service: cannot find the virtualenv from ExecStart '$exec_line'"
    set_link "$CURRENT_VENV_LINK" "$(readlink -f "$old_venv")"
    new_exec=${new_exec//"$old_venv"/"$CURRENT_VENV_LINK"}
  fi
  new_exec=${new_exec//"$old_wd"/"$link"}

  mkdir -p "$dropin_dir"
  {
    echo "# Added by Inspectra's GitHub deploy (deploy/ec2-deploy.sh) on $(date -u +%F)."
    echo "# Runs the service from the release that is live now. To undo: delete"
    echo "# this file and run: sudo systemctl daemon-reload"
    echo "# Before: WorkingDirectory=$old_wd"
    echo "# Before: ExecStart=$exec_line"
    echo "[Service]"
    echo "WorkingDirectory=$link"
    if [[ $new_exec != "$exec_line" ]]; then
      echo "ExecStart="
      echo "ExecStart=$new_exec"
    fi
  } > "$dropin"
  log "$service: added $dropin (no change until the links move)"
  systemctl daemon-reload
}

free_mb() { df -Pm "$BASE_DIR" | awk 'NR==2 {print $4}'; }

# Prints why the backend is busy and returns 0, or returns 1 when idle.
backend_busy() {
  curl -fsS -m 10 "$BACKEND_LOCAL_URL/health" > /dev/null 2>&1 || return 1  # down: nothing is running
  local live list
  live=$(curl -fsS -m 10 "$BACKEND_LOCAL_URL/photo-progress/live/current") \
    || { echo "could not read the live photo progress"; return 0; }
  list=$(curl -fsS -m 30 "$BACKEND_LOCAL_URL/inspections?limit=25") \
    || { echo "could not read recent inspections"; return 0; }
  LIVE="$live" LIST="$list" python3 - <<'PY'
import json, os, sys
live = json.loads(os.environ["LIVE"])
idle = {"idle", "done", "error", "upload_failed", "not_identified"}
if live.get("phase", "idle") not in idle:
    print(f"a photo is being processed (phase {live.get('phase')})")
    sys.exit(0)
running = [i["inspection_id"] for i in json.loads(os.environ["LIST"]).get("inspections", [])
           if i.get("status") == "inspecting"]
if running:
    print("inspection running: " + ", ".join(running))
    sys.exit(0)
sys.exit(1)
PY
}

backend_healthy() {
  local body
  body=$(curl -fsS -m 10 "$BACKEND_LOCAL_URL/health") || return 1
  BODY="$body" python3 -c '
import json, os, sys
d = json.loads(os.environ["BODY"])
sys.exit(0 if d.get("status") == "healthy" and d.get("storage", {}).get("records_loaded") else 1)'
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
    wait_for "backend /health healthy with cloud records loaded" backend_healthy || return 1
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
  [[ $deploy_backend == true ]] && systemctl restart "$BACKEND_SERVICE"
  [[ $deploy_frontend == true ]] && systemctl restart "$FRONTEND_SERVICE"
  return 0
}

rollback() {
  log "rolling back"
  if [[ $deploy_backend == true ]]; then
    set_link "$CURRENT_BACKEND_LINK" "$prev_backend"
    set_link "$CURRENT_VENV_LINK" "$prev_venv"
  fi
  [[ $deploy_frontend == true ]] && set_link "$CURRENT_FRONTEND_LINK" "$prev_frontend"
  restart_changed
  if health_checks; then
    log "rolled back to the previous release; it is healthy"
  else
    log "rolled back to the previous release, but its health checks fail too"
  fi
}

# A release or venv still in use by the live or previous setup.
is_protected() {
  local dir path
  dir=$(readlink -f "$1")
  for path in "$CURRENT_BACKEND_LINK" "$CURRENT_FRONTEND_LINK" "$CURRENT_VENV_LINK" \
              "$CURRENT_BACKEND_LINK/storage" \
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

# ---------------------------------------------------------------- start

[[ $EUID -eq 0 ]] || die "run as root (Systems Manager does)"
mkdir -p "$STATE_DIR" "$RELEASES_DIR"
exec 9> "$STATE_DIR/deploy.lock"
flock -w 1800 9 || die "another deploy is still running"

log "commit $DEPLOY_SHA, components: $DEPLOY_COMPONENTS"

bootstrap_service "$BACKEND_SERVICE" "$CURRENT_BACKEND_LINK" backend
bootstrap_service "$FRONTEND_SERVICE" "$CURRENT_FRONTEND_LINK" frontend

prev_backend=$(readlink -f "$CURRENT_BACKEND_LINK")
prev_frontend=$(readlink -f "$CURRENT_FRONTEND_LINK")
prev_venv=$(readlink -f "$CURRENT_VENV_LINK")

deploy_backend=false
deploy_frontend=false
case $DEPLOY_COMPONENTS in
  both) deploy_backend=true; deploy_frontend=true ;;
  backend) deploy_backend=true ;;
  frontend) deploy_frontend=true ;;
  auto)
    [[ $(cat "$STATE_DIR/backend.hash" 2>/dev/null) == "$DEPLOY_BACKEND_HASH" ]] || deploy_backend=true
    [[ $(cat "$STATE_DIR/frontend.hash" 2>/dev/null) == "$DEPLOY_FRONTEND_HASH" ]] || deploy_frontend=true
    ;;
  *) die "unknown DEPLOY_COMPONENTS '$DEPLOY_COMPONENTS'" ;;
esac
if [[ $deploy_backend == false && $deploy_frontend == false ]]; then
  log "backend and frontend are already live at this code; nothing to deploy"
  exit 0
fi
log "deploying backend: $deploy_backend, frontend: $deploy_frontend"

need_mb=$MIN_FREE_MB_BACKEND
[[ $deploy_frontend == true ]] && need_mb=$MIN_FREE_MB_FRONTEND
have_mb=$(free_mb)
(( have_mb >= need_mb )) || die "only ${have_mb} MB free under $BASE_DIR, need ${need_mb} MB"
log "disk: ${have_mb} MB free"

# Download and verify the packages.
incoming=$STATE_DIR/incoming
rm -rf "$incoming"
mkdir -p "$incoming"
trap 'rm -rf "$incoming"' EXIT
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

new_venv=$prev_venv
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
    log "virtualenv: reusing $prev_venv"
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
  log "frontend build passed"
fi

# Note what was live before the switch, for rollback and pruning.
iot_was_connected=false
if [[ $deploy_backend == true ]] && iot_connected; then iot_was_connected=true; fi

if [[ $deploy_backend == true && $DEPLOY_SKIP_BUSY_CHECK != true ]]; then
  deadline=$((SECONDS + BUSY_WAIT_SECONDS))
  while reason=$(backend_busy); do
    (( SECONDS < deadline )) || die "still busy after ${BUSY_WAIT_SECONDS}s ($reason); nothing was switched. Run the workflow again later."
    log "waiting: $reason"
    sleep 15
  done
fi

# Switch.
if [[ $deploy_backend == true ]]; then
  set_link "$CURRENT_BACKEND_LINK" "$release/app"
  set_link "$CURRENT_VENV_LINK" "$new_venv"
fi
[[ $deploy_frontend == true ]] && set_link "$CURRENT_FRONTEND_LINK" "$release/app/dashboard"
log "switched; restarting"
restart_changed

if ! health_checks; then
  journalctl -u "$BACKEND_SERVICE" -u "$FRONTEND_SERVICE" -n 40 --no-pager || true
  rollback
  die "the new release failed its health checks and was rolled back"
fi

# Record what is live and what to roll back to by hand.
if [[ $deploy_backend == true ]]; then
  echo "$DEPLOY_BACKEND_HASH" > "$STATE_DIR/backend.hash"
  echo "$prev_backend" > "$STATE_DIR/previous-backend"
  echo "$prev_venv" > "$STATE_DIR/previous-venv"
fi
if [[ $deploy_frontend == true ]]; then
  echo "$DEPLOY_FRONTEND_HASH" > "$STATE_DIR/frontend.hash"
  echo "$prev_frontend" > "$STATE_DIR/previous-frontend"
fi
echo "$(date -u +%FT%TZ) $DEPLOY_SHA backend=$deploy_backend frontend=$deploy_frontend $release" >> "$STATE_DIR/history.log"

prune
log "done: $DEPLOY_SHA is live (free disk: $(free_mb) MB)"
