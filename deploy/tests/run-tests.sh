#!/usr/bin/env bash
# Regression tests for deploy/ec2-deploy.sh and the setup's SSH check.
#
# Runs the real deploy script against stand-ins: a mock backend, dashboard
# and Nginx (mock_backend.py), a fake systemctl (bin/systemctl) and unit
# files in a temporary folder. Nothing outside that folder is touched, and
# no AWS account or real service is used. Only the backend is deployed in
# these tests; the dashboard build is covered by the dashboard tests.
#
# Needs root (the deploy script runs as root) and a python3 that has
# requirements.txt installed (the script imports backend.main and loads the
# ONNX model). In GitHub Actions:
#   sudo env "PATH=$PATH" bash deploy/tests/run-tests.sh
# Locally, OLD_VENV=/path/to/venv uses an existing virtualenv as the "live"
# one instead of creating one from python3.

set -uo pipefail

REPO=$(cd "$(dirname "$0")/../.." && pwd)
TESTS=$REPO/deploy/tests
[[ $EUID -eq 0 ]] || { echo "run as root (sudo)"; exit 2; }

WORK=$(mktemp -d /tmp/inspectra-deploy-tests.XXXXXX)
chmod 755 "$WORK"
APP_USER=${TEST_APP_USER:-${SUDO_USER:-root}}
BASE=$WORK/inspectra
STATE=$WORK/state
UNITS=$WORK/systemd
PORT_BACKEND=18000 PORT_FRONTEND=13000 PORT_NGINX=18080
PASSED=0 FAILED=0 FAILED_NAMES=()

cleanup() {
  [[ -n ${MOCK_PID:-} ]] && kill "$MOCK_PID" 2> /dev/null
  chattr -i "$UNITS"/*.service 2> /dev/null
  rm -rf "$WORK"
}
trap cleanup EXIT

pass() { PASSED=$((PASSED + 1)); echo "PASS  $1"; }
fail() { FAILED=$((FAILED + 1)); FAILED_NAMES+=("$1"); echo "FAIL  $1"; sed 's/^/      | /' "$WORK/out" | tail -n 25; }

# ------------------------------------------------------------ fixtures

mkdir -p "$STATE" "$UNITS/inspectra-backend.service.d" "$BASE/updates/main-old/app" \
  "$BASE/updates/dashboard-old/app/dashboard" "$BASE/updates/venv-old" "$BASE/storage" "$WORK/pkg"

git -c safe.directory="$REPO" -C "$REPO" archive HEAD backend inspection config contracts sim models requirements.txt \
  ':(exclude)backend/tests' | tar -x -C "$BASE/updates/main-old/app"
git -c safe.directory="$REPO" -C "$REPO" archive --format=tar.gz -o "$WORK/pkg/backend.tar.gz" HEAD \
  backend inspection config contracts sim models requirements.txt ':(exclude)backend/tests'
git -c safe.directory="$REPO" -C "$REPO" archive --format=tar.gz -o "$WORK/pkg/frontend.tar.gz" HEAD dashboard contracts
BACKEND_SHA256=$(sha256sum "$WORK/pkg/backend.tar.gz" | cut -d' ' -f1)
FRONTEND_SHA256=$(sha256sum "$WORK/pkg/frontend.tar.gz" | cut -d' ' -f1)

if [[ -n ${OLD_VENV:-} ]]; then
  ln -s "$OLD_VENV" "$BASE/updates/venv-old/.venv"
else
  python3 -m venv --system-site-packages "$BASE/updates/venv-old/.venv"
fi
chown -R "$APP_USER" "$BASE"

cat > "$UNITS/inspectra-backend.service" <<EOF
[Service]
WorkingDirectory=$BASE
ExecStart=/bin/false
EOF
cat > "$UNITS/inspectra-backend.service.d/override.conf" <<EOF
[Service]
WorkingDirectory=$BASE/updates/main-old/app
Environment=INSPECTRA_IOT_ENABLED=1
ExecStart=
ExecStart=$BASE/updates/venv-old/.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000
EOF
cat > "$UNITS/inspectra-frontend.service" <<EOF
[Service]
WorkingDirectory=$BASE/updates/dashboard-old/app/dashboard
ExecStart=/opt/nodejs/bin/node node_modules/next/dist/bin/next start -H 127.0.0.1 -p 3000
EOF
echo "$BASE/updates/main-old/app" > "$STATE/live-backend"

python3 "$TESTS/mock_backend.py" "$STATE" "$PORT_BACKEND" "$PORT_FRONTEND" "$PORT_NGINX" &
MOCK_PID=$!
for _ in $(seq 50); do curl -fs "http://127.0.0.1:$PORT_BACKEND/health" > /dev/null && break; sleep 0.2; done

# Fake busy checkers for the fail-closed tests.
mkdir -p "$WORK/fake"
printf '#!/bin/sh\nexit 1\n' > "$WORK/fake/crash"
printf '#!/bin/sh\nkill -9 $$\n' > "$WORK/fake/killed"
printf '#!/bin/sh\necho idle\nexit 10\n' > "$WORK/fake/wrong-output"
printf '#!/bin/sh\nexit 0\n' > "$WORK/fake/empty"
chmod +x "$WORK/fake/"*

N=0
# Runs the deploy script; extra VAR=value arguments override the defaults.
deploy() {
  N=$((N + 1))
  env PATH="$TESTS/bin:$PATH" SYSTEMD_DIR="$UNITS" STATE="$STATE" \
    BASE_DIR="$BASE" APP_USER="$APP_USER" DEPLOY_CONFIG_FILE=/nonexistent \
    BACKEND_LOCAL_URL="http://127.0.0.1:$PORT_BACKEND" \
    FRONTEND_LOCAL_URL="http://127.0.0.1:$PORT_FRONTEND" \
    NGINX_LOCAL_URL="http://127.0.0.1:$PORT_NGINX" NGINX_CHECK_PATHS="/overview" \
    BUSY_WAIT_SECONDS=2 BUSY_POLL_SECONDS=1 HEALTH_TIMEOUT_SECONDS=3 LOCK_WAIT_SECONDS=5 \
    DEPLOY_SHA="$(printf '%07d' "$N")aaaaaaaaa" DEPLOY_COMPONENTS=backend DEPLOY_SKIP_BUSY_CHECK=false \
    DEPLOY_BACKEND_URL="file://$WORK/pkg/backend.tar.gz" DEPLOY_BACKEND_SHA256="$BACKEND_SHA256" \
    DEPLOY_BACKEND_HASH="backend-$N" \
    DEPLOY_FRONTEND_URL="file://$WORK/pkg/frontend.tar.gz" DEPLOY_FRONTEND_SHA256="$FRONTEND_SHA256" \
    DEPLOY_FRONTEND_HASH=frontend-1 \
    "$@" bash "$REPO/deploy/ec2-deploy.sh" > "$WORK/out" 2>&1
}

live_dir() { sed -n 's/^WorkingDirectory=//p' "$UNITS/inspectra-backend.service.d/override.conf"; }
has() { grep -q -- "$1" "$WORK/out"; }

# The deploy failed, said nothing was switched, and the live release stayed.
expect_blocked() {
  local name=$1 pattern=$2 rc=$3 before=$4
  if [[ $rc -ne 0 ]] && has "nothing was switched" && has "$pattern" && [[ $(live_dir) == "$before" ]]; then
    pass "$name"
  else
    fail "$name"
  fi
}

# The deploy failed after the switch and put the previous release back.
expect_rolled_back() {
  local name=$1 rc=$2 before=$3
  if [[ $rc -ne 0 ]] && has "rolling back" && [[ $(live_dir) == "$before" ]] \
     && [[ $(cat "$STATE/live-backend") == "$before" ]]; then
    pass "$name"
  else
    fail "$name"
  fi
}

reset_state() {
  rm -f "$STATE"/{backend-down,not-loaded,storage-error,unsaved,phase,batch.json,inspections.json} \
        "$STATE"/{inspections-empty,inspections-malformed,bad-release,fail-restart,fail-reload}
}

# ------------------------------------------------------------- deploys

deploy; rc=$?
if [[ $rc -eq 0 ]] && has "is live" && [[ $(live_dir) == "$BASE/updates/main-0000001/app" ]] \
   && [[ -x $BASE/deploy-lock ]]; then
  pass "first deploy switches the backend and installs the manual lock helper"
else
  fail "first deploy switches the backend and installs the manual lock helper"
fi
good=$(live_dir)

# The frontend is never deployed here; record it as live so "auto" skips it.
echo frontend-1 > "$BASE/deploy-state/frontend.hash"
readlink -f "$BASE/updates/dashboard-old/app/dashboard" > "$BASE/deploy-state/frontend.release"
deploy DEPLOY_COMPONENTS=auto DEPLOY_BACKEND_HASH=backend-1; rc=$?
if [[ $rc -eq 0 ]] && has "nothing to deploy" && [[ $(live_dir) == "$good" ]]; then
  pass "a commit that is already live deploys nothing"
else
  fail "a commit that is already live deploys nothing"
fi

# ------------------------------------------------------------ rollback

reset_state; echo "$BASE/updates/main-$(printf '%07d' $((N + 1)))/app" > "$STATE/fail-restart"
deploy; rc=$?; expect_rolled_back "a failed service restart rolls back" "$rc" "$good"

reset_state; touch "$STATE/fail-reload"
deploy; rc=$?; expect_rolled_back "a failed daemon-reload rolls back" "$rc" "$good"

reset_state; echo "$BASE/updates/main-$(printf '%07d' $((N + 1)))/app" > "$STATE/bad-release"
deploy; rc=$?; expect_rolled_back "a failed health check after restart rolls back" "$rc" "$good"

reset_state; touch "$STATE/not-loaded"
deploy DEPLOY_SKIP_BUSY_CHECK=true; rc=$?
expect_rolled_back "records not loaded after restart rolls back" "$rc" "$good"

reset_state
if chattr +i "$UNITS/inspectra-backend.service.d/override.conf" 2> /dev/null; then
  deploy; rc=$?
  chattr -i "$UNITS/inspectra-backend.service.d/override.conf"
  if [[ $rc -ne 0 ]] && has "could not edit" && [[ $(live_dir) == "$good" ]]; then
    pass "a unit file that cannot be edited stops the deploy"
  else
    fail "a unit file that cannot be edited stops the deploy"
  fi
else
  echo "SKIP  a unit file that cannot be edited stops the deploy (chattr not supported here)"
fi

# ---------------------------------------------------------- busy check

reset_state; touch "$STATE/backend-down"
deploy; rc=$?; expect_blocked "busy: backend unreachable blocks" "could not read /health" "$rc" "$good"

reset_state; touch "$STATE/not-loaded"
deploy; rc=$?; expect_blocked "busy: records_loaded false blocks" "records are not loaded" "$rc" "$good"

reset_state; echo "DynamoDB timeout" > "$STATE/storage-error"
deploy; rc=$?; expect_blocked "busy: storage error blocks" "storage error" "$rc" "$good"

reset_state; echo 2 > "$STATE/unsaved"
deploy; rc=$?; expect_blocked "busy: unsaved DynamoDB changes block" "not yet saved" "$rc" "$good"

reset_state; echo comparing > "$STATE/phase"
deploy; rc=$?; expect_blocked "busy: photo being processed blocks" "phase comparing" "$rc" "$good"

reset_state
python3 - "$STATE/inspections.json" <<'PY'
import json, sys
items = [{"inspection_id": f"INS-{i}", "status": "done", "created_at": "2026-12-01T10:00:00Z"} for i in range(1500)]
items[1400]["status"] = "inspecting"
json.dump({"inspections": items}, open(sys.argv[1], "w"))
PY
deploy; rc=$?; expect_blocked "busy: inspecting on the second page blocks" "INS-1400" "$rc" "$good"

reset_state
python3 - "$STATE/inspections.json" <<'PY'
import json, sys
from datetime import datetime, timezone
now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
json.dump({"inspections": [{"inspection_id": "INS-NEW", "status": "receiving", "created_at": now}]}, open(sys.argv[1], "w"))
PY
deploy; rc=$?; expect_blocked "busy: recently created receiving inspection blocks" "INS-NEW" "$rc" "$good"

reset_state; touch "$STATE/inspections-empty"
deploy; rc=$?; expect_blocked "busy: empty inspections answer blocks" "unexpected answer from /inspections" "$rc" "$good"

reset_state; touch "$STATE/inspections-malformed"
deploy; rc=$?; expect_blocked "busy: malformed inspection entry blocks" "an entry lacks" "$rc" "$good"

reset_state
echo '{"inspections": [{"inspection_id": "INS-OLD", "status": "receiving", "created_at": "2026-12-01T10:00:00Z"}]}' > "$STATE/inspections.json"
deploy; rc=$?
if [[ $rc -eq 0 ]] && has "treated as abandoned: INS-OLD" && has "is live"; then
  pass "busy: an old receiving inspection is logged and does not block"
else
  fail "busy: an old receiving inspection is logged and does not block"
fi
good=$(live_dir)

reset_state; echo '{"batch_id": "b1", "total": 5, "completed": 2}' > "$STATE/batch.json"
deploy BUSY_WAIT_SECONDS=30 BATCH_STALL_SECONDS=3; rc=$?
if [[ $rc -eq 0 ]] && has "has not moved" && has "is live"; then
  pass "busy: a photo batch that stopped moving is treated as stopped"
else
  fail "busy: a photo batch that stopped moving is treated as stopped"
fi
good=$(live_dir)

reset_state; echo '{"batch_id": "b2", "total": 5, "completed": 2}' > "$STATE/batch.json"
deploy BATCH_STALL_SECONDS=60; rc=$?; expect_blocked "busy: a moving photo batch blocks" "photo batch b2" "$rc" "$good"

# Fail closed: only exit 10 with IDLE allows the deploy.
reset_state
deploy BUSY_CHECK_PYTHON="$WORK/fake/crash"; rc=$?
expect_blocked "busy check crashing blocks" "did not confirm" "$rc" "$good"
deploy BUSY_CHECK_PYTHON="$WORK/fake/killed"; rc=$?
expect_blocked "busy check being killed blocks" "did not confirm" "$rc" "$good"
deploy BUSY_CHECK_PYTHON="$WORK/fake/does-not-exist"; rc=$?
expect_blocked "busy check that cannot run blocks" "did not confirm" "$rc" "$good"
deploy BUSY_CHECK_PYTHON="$WORK/fake/wrong-output"; rc=$?
expect_blocked "busy check with exit 10 but other output blocks" "did not confirm" "$rc" "$good"
deploy BUSY_CHECK_PYTHON="$WORK/fake/empty"; rc=$?
expect_blocked "busy check exiting 0 with no reason blocks" "did not confirm" "$rc" "$good"

# ---------------------------------------------------------------- lock

reset_state
runuser -u "$APP_USER" -- "$BASE/deploy-lock" sleep 8 > /dev/null &
helper=$!
sleep 1
deploy LOCK_WAIT_SECONDS=2; rc=$?
wait "$helper"
if [[ $rc -ne 0 ]] && has "deploy lock was still held" && [[ $(live_dir) == "$good" ]]; then
  pass "a manual deploy holding the lock makes the automatic deploy stop"
else
  fail "a manual deploy holding the lock makes the automatic deploy stop"
fi

# ------------------------------------------------- setup's SSH check

# The one-line check from docs/DEPLOY.md, with its fixed paths pointed at
# the test folder, run with a PATH that holds only the tools given.
REMOTE=$(python3 - "$REPO/docs/DEPLOY.md" <<'PY'
import re, sys
print(re.search(r"^\$Remote = '(.*)'$", open(sys.argv[1]).read(), re.M).group(1))
PY
)
mkdir -p "$WORK/node/bin"
printf '#!/bin/sh\necho v22.0.0\n' > "$WORK/node/bin/node"
cat > "$WORK/fake/sudo" <<'EOF'
#!/bin/sh
[ "$1 $2" = "snap restart" ] && exit 0
[ "$1 $2" = "snap services" ] && { echo "amazon-ssm-agent.amazon-ssm-agent  enabled  active  -"; exit 0; }
exit 1
EOF
chmod +x "$WORK/node/bin/node" "$WORK/fake/sudo"
remote_check() {  # $@: tools to leave out
  local bin=$WORK/remote-bin tool
  rm -rf "$bin"; mkdir -p "$bin"
  ln -s "$WORK/fake/sudo" "$bin/sudo"
  ln -s "$(command -v python3)" "$bin/python3.11"
  for tool in grep df awk flock curl runuser; do
    [[ " $* " == *" $tool "* ]] || ln -s "$(command -v "$tool")" "$bin/$tool"
  done
  printf '%s\r\n' "$REMOTE" | sed "s#/opt/nodejs#$WORK/node#g; s#/home/ubuntu/inspectra#$WORK#g" > "$WORK/remote.sh"
  env -i PATH="$bin" /bin/bash -s < "$WORK/remote.sh" > "$WORK/out" 2>&1
}
remote_check; rc=$?
if [[ $rc -eq 0 ]] && has "ok: flock found" && has "ok: curl found" && has "ok: runuser found" && has "MB free"; then
  pass "SSH check passes when every tool is there"
else
  fail "SSH check passes when every tool is there"
fi
for tool in flock curl runuser; do
  remote_check "$tool"; rc=$?
  if [[ $rc -ne 0 ]] && ! has "ok: $tool found" && ! has "MB free"; then
    pass "SSH check stops when $tool is missing"
  else
    fail "SSH check stops when $tool is missing"
  fi
done

echo
echo "$PASSED passed, $FAILED failed"
if (( FAILED )); then printf 'failed: %s\n' "${FAILED_NAMES[@]}"; exit 1; fi
