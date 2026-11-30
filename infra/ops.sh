#!/usr/bin/env bash
# Day-to-day operations for the recorder, from your own computer (AWS CLI with credentials).
#
#   infra/ops.sh status                     recorder state and memory, timers, recent log, alarms, last heartbeat
#   infra/ops.sh logs [recorder|recorder-nightly|recorder-refresh] [lines]   the recorder machine's journal
#   infra/ops.sh logs nightly|refresh|rebuild [lines]   the latest job machine run (CloudWatch Logs)
#   infra/ops.sh stop | start | restart     control the recorder service (stop = no order-book data until start)
#   infra/ops.sh refresh                    rebuild today's clean tables now on the recorder (until the switch-over)
#   infra/ops.sh jobs                       job machines running now
#   infra/ops.sh run nightly|refresh        start a job machine now (the nightly one processes yesterday)
#   infra/ops.sh rebuild FROM [TO]          start a machine that redoes the nights FROM..TO (default yesterday,
#                                           UTC): processing with the Polymarket re-fetch, then the results
#   infra/ops.sh bootlog                    the latest job machine's start-up log (for a machine that failed to start)
#   infra/ops.sh alarms                     state of every project alarm
#   infra/ops.sh test-alarm [name]          force an alarm to ALARM to test the email path, no outage needed;
#                                           it returns to OK on its next evaluation (default: recorder-down)
#   infra/ops.sh shell                      interactive shell on the recorder (needs the Session Manager plugin)
#
# Optional environment: REGION (default us-east-2), STACK (default prediction-market-arb).
set -euo pipefail
REGION="${REGION:-us-east-2}"
STACK="${STACK:-prediction-market-arb}"
PREFIX=prediction-market-arb

instance() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='RecorderInstanceId'].OutputValue" --output text
}

# Run a shell command on the instance through SSM Run Command and print its output.
remote() {
  local id cmd_id params
  id="$(instance)"
  params="$(python3 -c 'import json, sys; print(json.dumps({"commands": [sys.argv[1]]}))' "$1")"
  cmd_id="$(aws ssm send-command --region "$REGION" --instance-ids "$id" --document-name AWS-RunShellScript \
    --comment "ops.sh: ${2:-command}" --parameters "$params" --query Command.CommandId --output text)"
  aws ssm wait command-executed --region "$REGION" --command-id "$cmd_id" --instance-id "$id" 2>/dev/null || true
  aws ssm get-command-invocation --region "$REGION" --command-id "$cmd_id" --instance-id "$id" \
    --query "[StandardOutputContent, StandardErrorContent]" --output text
}

alarms() {
  aws cloudwatch describe-alarms --region "$REGION" --alarm-name-prefix "$PREFIX" \
    --query "MetricAlarms[].[StateValue, AlarmName]" --output text | sed "s/$PREFIX-//"
}

unit_name() {
  case "${1:-recorder}" in
    recorder) echo pma-recorder ;;
    recorder-nightly) echo pma-compact ;;
    recorder-refresh) echo pma-refresh ;;
    *) echo "unknown unit '$1' (recorder, recorder-nightly or recorder-refresh)" >&2; exit 2 ;;
  esac
}

output() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

# Start a job machine from a launch template, tagged with the job (the machine reads its tags at start-up).
start_job() {
  local template="$1"; shift
  local tags="{Key=pma-job,Value=$1}"; shift
  local kv
  for kv in "$@"; do tags="$tags,{Key=pma-${kv%%=*},Value=${kv#*=}}"; done
  aws ec2 run-instances --region "$REGION" \
    --launch-template "LaunchTemplateId=$(output "$template"),Version=\$Latest" \
    --tag-specifications "ResourceType=instance,Tags=[$tags]" --query "Instances[0].InstanceId" --output text
}

case "${1:-status}" in
  status)
    remote 'echo "recorder: $(systemctl is-active pma-recorder) since $(systemctl show pma-recorder -p ActiveEnterTimestamp --value)"
            echo "code:     $(git -C /opt/pma/app log -1 --format="%h %s" | cut -c1-70)"
            free -m | awk "NR==2{print \"memory:   \" \$7 \" MB available of \" \$2 \" MB\"} NR==3{print \"swap:     \" \$3 \" MB used\"}"
            systemctl list-timers "pma-*" --no-pager | head -3
            echo; journalctl -u pma-recorder -n 3 --no-pager -o cat' status
    echo "alarms:"; alarms | sed 's/^/  /'
    echo "last heartbeat: $(aws cloudwatch get-metric-statistics --region "$REGION" --namespace PredictionMarketArb \
      --metric-name Heartbeat --start-time "$(python3 -c 'import datetime as d; print((d.datetime.now(d.timezone.utc) - d.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"))')" \
      --end-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --period 60 --statistics Sum \
      --query 'sort_by(Datapoints,&Timestamp)[-1].Timestamp' --output text)"
    ;;
  logs)
    case "${2:-recorder}" in
      nightly|refresh|rebuild)
        group="$(output JobsLogGroupName)"
        stream="$(aws logs describe-log-streams --region "$REGION" --log-group-name "$group" \
          --log-stream-name-prefix "$2/" --query 'reverse(sort_by(logStreams,&lastEventTimestamp))[0].logStreamName' \
          --output text)"
        if [ -z "$stream" ] || [ "$stream" = None ]; then
          echo "no $2 job logs yet (before the switch-over, use: infra/ops.sh logs recorder-$2)"
        else
          echo "== $stream"
          aws logs get-log-events --region "$REGION" --log-group-name "$group" --log-stream-name "$stream" \
            --query 'events[].message' --output text | tr '\t' '\n' | tail -n "${3:-30}"
        fi
        ;;
      *)
        u="$(unit_name "${2:-recorder}")"
        remote "journalctl -u $u -n ${3:-30} --no-pager -o cat" "logs $u"
        ;;
    esac
    ;;
  jobs)
    aws ec2 describe-instances --region "$REGION" \
      --filters Name=tag-key,Values=pma-job Name=instance-state-name,Values=pending,running,stopping,shutting-down \
      --query 'Reservations[].Instances[].[InstanceId, Tags[?Key==`pma-job`]|[0].Value, State.Name, LaunchTime, InstanceType]' \
      --output text | sed 's/^/  /'
    ;;
  run)
    case "${2:-}" in
      nightly) echo "started $(start_job NightlyLaunchTemplateId nightly)" ;;
      refresh) echo "started $(start_job RefreshLaunchTemplateId refresh)" ;;
      *) echo "usage: infra/ops.sh run nightly|refresh" >&2; exit 2 ;;
    esac
    ;;
  rebuild)
    [ -n "${2:-}" ] || { echo "usage: infra/ops.sh rebuild FROM [TO]" >&2; exit 2; }
    from="$2"
    to="${3:-$(python3 -c 'import datetime as d; print(d.datetime.now(d.timezone.utc).date() - d.timedelta(days=1))')}"
    echo "started $(start_job NightlyLaunchTemplateId rebuild "from=$from" "to=$to") (rebuild $from..$to)"
    ;;
  bootlog)
    bucket="$(output DataBucketName)"
    key="$(aws s3 ls --region "$REGION" --recursive "s3://$bucket/jobs/boot-logs/" | sort | tail -1 | awk '{print $4}')"
    if [ -z "$key" ]; then echo "no start-up logs yet"; else echo "== $key"; aws s3 cp --region "$REGION" --quiet "s3://$bucket/$key" - | tail -n 60; fi
    ;;
  stop|start|restart)
    remote "systemctl $1 pma-recorder; sleep 3; echo recorder: \$(systemctl is-active pma-recorder)" "$1 recorder"
    ;;
  refresh)
    remote 'systemctl start pma-refresh; echo "refresh: $(systemctl show pma-refresh -p Result --value)"; journalctl -u pma-refresh -n 3 --no-pager -o cat' refresh
    ;;
  alarms)
    alarms
    ;;
  test-alarm)
    name="$PREFIX-${2:-recorder-down}"
    aws cloudwatch set-alarm-state --region "$REGION" --alarm-name "$name" --state-value ALARM \
      --state-reason "Manual test from infra/ops.sh"
    echo "$name set to ALARM; an email goes to confirmed subscribers. It returns to OK on its next evaluation."
    ;;
  shell)
    aws ssm start-session --region "$REGION" --target "$(instance)"
    ;;
  *)
    sed -n '2,20p' "$0"; exit 2
    ;;
esac
