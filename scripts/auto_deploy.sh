#!/bin/bash
# Deploy origin/main to the live voice server when it is safe. Run by nina-autodeploy.timer every few minutes; cheap and idempotent.
#
# It deploys only when ALL of these hold, otherwise it logs why and exits (the next tick tries again):
#   1. origin/main has a commit that is not live yet
#   2. the live release is itself a main commit (an ancestor of origin/main). A release built from a branch/worktree (someone testing a
#      feature live) is never overwritten
#   3. every CI check on the target commit completed with success (still running or not started = wait)
#   4. nobody is using it: /api/activity says no connection is awake (kiosk browsers stay connected but asleep, so "connected" is not "busy")
#   5. this commit has not already failed to deploy (a failed release rolls back and restarts voice; never loop on it)
#   6. the kill switch file does not exist
# The actual deploy is scripts/deploy_voice.sh (smoke test + automatic rollback), taken from origin/main. Failures open an ATQ task.
#
#   Kill switch:   touch ~/.local/share/nina/autodeploy.off      (rm it to resume)
#   Retry a failed commit:   rm ~/.local/share/nina/autodeploy.failed
#   Dry run:   NINA_AUTODEPLOY_DRY=1 scripts/auto_deploy.sh
set -u
REPO=${NINA_REPO:-$HOME/nina}; CUR=${NINA_CURRENT:-$HOME/nina-current}; STATE=${NINA_STATE:-$HOME/.local/share/nina}
PORT=${PORT:-8443}; SLUG=${NINA_SLUG:-smaniktahla/nina-full-duplex-voice-AI}; ATQ=${ATQ_URL:-http://localhost:8700}
TOKEN_FILE=${NINA_AUTH_DIR:-$HOME/.config/nina}/service_token
log() { echo "[$(date '+%F %T')] autodeploy: $*"; }
mkdir -p "$STATE"
exec 9>"$STATE/autodeploy.lock"; flock -n 9 || exit 0                       # one run at a time
[ -e "$STATE/autodeploy.off" ] && { log "disabled (kill switch $STATE/autodeploy.off)"; exit 0; }

git -C "$REPO" fetch -q origin || { log "git fetch failed"; exit 0; }
TARGET=$(git -C "$REPO" rev-parse origin/main) || exit 0; T7=${TARGET:0:7}
LIVE=$(basename "$(readlink -f "$CUR")")
[ "$LIVE" = "$T7" ] && exit 0                                               # up to date: stay quiet

git -C "$REPO" cat-file -e "$LIVE^{commit}" 2>/dev/null || { log "skip: live release '$LIVE' is not a known commit (legacy tree?)"; exit 0; }
git -C "$REPO" merge-base --is-ancestor "$LIVE" "$TARGET" || { log "skip: live release $LIVE is not on main (branch deploy?); not overwriting"; exit 0; }
[ "$(cat "$STATE/autodeploy.failed" 2>/dev/null)" = "$TARGET" ] && { log "skip: $T7 already failed to deploy (rm $STATE/autodeploy.failed to retry)"; exit 0; }

# ---- CI: every check completed and succeeded
runs=$(gh api "repos/$SLUG/commits/$TARGET/check-runs" --jq '.check_runs[] | .status + ":" + (.conclusion // "none")' 2>/dev/null) || { log "cannot read CI for $T7 (gh failed); will retry"; exit 0; }
[ -n "$runs" ] || { log "$T7: no CI runs yet; waiting"; exit 0; }
if echo "$runs" | grep -qv '^completed:'; then log "$T7: CI still running; waiting"; exit 0; fi
if echo "$runs" | grep -qv '^completed:success$'; then
  log "$T7: CI is not green; not deploying"; echo "$TARGET" > "$STATE/autodeploy.failed"
  curl -s -m 10 -X POST "$ATQ/tasks" -H 'Content-Type: application/json' -d "{\"type\":\"agent_task\",\"assigned_to\":\"claude\",\"priority\":5,\"instructions\":\"Author: Claude (auto-deploy). main commit $T7 of $SLUG has failing CI, so auto-deploy skipped it. Fix main.\"}" >/dev/null 2>&1 || true
  exit 0
fi

# ---- idle: no awake session
act=$(curl -sk -m 5 -w '\n%{http_code}' -H "X-Nina-Service: $(cat "$TOKEN_FILE" 2>/dev/null)" "https://localhost:$PORT/api/activity" 2>/dev/null)
code=${act##*$'\n'}; body=${act%$'\n'*}
case "$code" in
  200) busy=$(printf '%s' "$body" | python3 -c 'import json,sys; print(json.load(sys.stdin)["busy"])' 2>/dev/null) || { log "unreadable /api/activity; waiting"; exit 0; }
       [ "$busy" = "0" ] || { log "$T7 ready but $busy session(s) in use; waiting"; exit 0; } ;;
  404|401) log "live release $LIVE has no usable /api/activity ($code): deploy once by hand (scripts/deploy_voice.sh --force) to turn auto-deploy on"; exit 0 ;;
  *) log "voice server not answering on :$PORT (code '$code'): nothing in use, proceeding" ;;
esac

[ "${NINA_AUTODEPLOY_DRY:-0}" = "1" ] && { log "DRY RUN: would deploy $T7 over $LIVE"; exit 0; }
DEPLOY=${NINA_DEPLOY_CMD:-}
if [ -z "$DEPLOY" ]; then                                                   # use the target's own deploy script, not the clone's possibly stale checkout
  DEPLOY=$(mktemp "$STATE/deploy_voice.XXXXXX.sh"); trap 'rm -f "$DEPLOY"' EXIT
  git -C "$REPO" show "$TARGET:scripts/deploy_voice.sh" > "$DEPLOY" || { log "cannot read deploy script from $T7"; exit 0; }
fi
log "deploying $T7 over $LIVE (CI green, idle)"
out=$(NINA_REPO="$REPO" bash "$DEPLOY" "$TARGET" --force 2>&1); rc=$?
echo "$out" | tail -15
if [ $rc = 0 ]; then log "DONE: $T7 is live"; rm -f "$STATE/autodeploy.failed"; exit 0; fi
echo "$TARGET" > "$STATE/autodeploy.failed"
if echo "$out" | grep -q "ROLLED BACK"; then
  log "FAILED: $T7 did not pass its smoke test; rolled back to $LIVE"
  msg="Author: Claude (auto-deploy). main commit $T7 failed its smoke test on AI2 and was rolled back to $LIVE; voice is up on the old release. Log: $STATE/server.log. Fix forward, or rm $STATE/autodeploy.failed to retry."
  curl -s -m 10 -X POST "$ATQ/tasks" -H 'Content-Type: application/json' -d "{\"type\":\"agent_task\",\"assigned_to\":\"claude\",\"priority\":8,\"instructions\":\"$msg\"}" >/dev/null 2>&1 || true
else
  log "FAILED: $T7 deploy failed and rollback is not confirmed: VOICE MAY BE DOWN"
  msg="Author: Claude (auto-deploy). P0: auto-deploy of $T7 failed and rollback to $LIVE is NOT confirmed; Nina voice may be down. Check systemctl --user status nina-voice and $STATE/server.log."
  curl -s -m 10 -X POST "$ATQ/tasks" -H 'Content-Type: application/json' -d "{\"type\":\"escalate_user\",\"assigned_to\":\"hermes-ai2\",\"priority\":10,\"instructions\":\"$msg\"}" >/dev/null 2>&1 || true
fi
exit 1
