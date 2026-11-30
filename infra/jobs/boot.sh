#!/usr/bin/env bash
# A job machine's start-up, after the user-data stub (infra/stack.yaml) has set a shutdown backstop and an exit trap,
# written /etc/pma-jobs.env and checked out the deployed commit into /opt/pma/app (docs/RESEARCH_PAGE_DESIGN.md §4.3).
#
#   1. read the job from the machine's tags (pma-job = nightly | refresh | rebuild; pma-from, pma-to)
#   2. re-arm the shutdown timer for the job: nightly 180 min, refresh 45, rebuild 480 (jobs/main.py LIMIT_MIN)
#   3. install the job packages (requirements-jobs.txt)
#   4. run python -m jobs.main <job>, with output to /var/log/pma-job.log, stopped with SIGTERM 10 minutes before
#      the time limit so it releases the lock and the log still gets uploaded; temporary files go to the 30 GB disk
#      (TMPDIR), not /tmp, which is memory-backed on Amazon Linux 2023
#   5. upload the log to CloudWatch Logs (<job>/<date>/<instance>), then exit: the stub's trap shuts the machine
#      down, and it deletes itself on shutdown
#
# PMA_DRY_RUN=1 prints the commands instead of running them; PMA_TAGS="job=rebuild from=D to=D" then stands in for
# the tags (tests/test_jobs_boot.py).
set -uo pipefail
[ -f /etc/pma-jobs.env ] && source /etc/pma-jobs.env
DRY="${PMA_DRY_RUN:-}"
APP=/opt/pma/app
VENV=/opt/pma/venv
LOG=/var/log/pma-job.log
[ "$DRY" = 1 ] && LOG=/dev/stdout

run() { if [ "$DRY" = 1 ]; then echo "+ $*"; else "$@"; fi; }

imds() {
  local token
  token="$(curl -s -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 300")"
  curl -sf -H "X-aws-ec2-metadata-token: $token" "http://169.254.169.254/latest/meta-data/$1" || true
}

tag() {
  if [ -n "${PMA_TAGS:-}" ]; then
    local kv
    for kv in $PMA_TAGS; do [ "${kv%%=*}" = "$1" ] && echo "${kv#*=}"; done
    return 0
  fi
  imds "tags/instance/pma-$1"
}

JOB="$(tag job)"
case "$JOB" in
  nightly) LIMIT=180; ARGS=(nightly) ;;
  refresh) LIMIT=45; ARGS=(refresh) ;;
  rebuild)
    LIMIT=480; ARGS=(rebuild --from "$(tag from)" --to "$(tag to)") ;;
  *) echo "boot.sh: unknown job '$JOB' (tag pma-job); nothing to run" >&2; exit 2 ;;
esac

run shutdown -c 2>/dev/null
run shutdown -h "+$LIMIT"

INSTANCE="dry-run"
[ "$DRY" = 1 ] || INSTANCE="$(imds instance-id)"

run mkdir -p /opt/pma/work/tmp
export TMPDIR=/opt/pma/work/tmp
run python3.12 -m venv "$VENV"
run "$VENV/bin/pip" install -q -r "$APP/requirements-jobs.txt"

cd "$APP" 2>/dev/null || [ "$DRY" = 1 ] || { echo "boot.sh: $APP missing" >&2; exit 2; }
PMA_INSTANCE_ID="$INSTANCE" PMA_DUCKDB_MEMORY=1GB run timeout -s TERM "$((LIMIT - 10))m" \
  "$VENV/bin/python" -m jobs.main "${ARGS[@]}" >> "$LOG" 2>&1
RC=$?
echo "boot.sh: $JOB finished with exit code $RC" >> "$LOG"
run "$VENV/bin/python" -m jobs.cloud upload-log --group "${PMA_LOG_GROUP:-/prediction-market-arb/jobs}" \
  --stream "$JOB/$(date -u +%F)/$INSTANCE" --path "$LOG" --region "${AWS_REGION:-us-east-2}"
exit "$RC"
