#!/usr/bin/env bash
# Deploy (or update) the AWS stack, then upload the web pages.
#
#   ALERT_EMAILS="first@example.com,second@example.com" infra/deploy.sh
#
# Optional environment: BRANCH (default arch-redesign), REGION (default us-east-2), STACK (default
# prediction-market-arb), INSTANCE_TYPE (default t4g.micro). Needs the AWS CLI with credentials.
#   PLAN_ONLY=1               show what the deploy would change, then stop (nothing deployed, pages not uploaded; the
#                             functions' code is still uploaded to code/lambda/, which nothing uses until a deploy)
#   ALLOW_RECORDER_CHANGE=1   execute even a change set that changes the recorder machine or the data bucket
#   SCHEDULES_STATE=ENABLED|DISABLED   turn the job machines' nightly and refresh schedules on or off; when unset, the
#                             stack keeps their current state (a routine deploy never flips them)
#   NIGHTLY_INSTANCE_TYPE, REFRESH_INSTANCE_TYPE   job machine sizes; when unset, the stack keeps its current ones
#   BUDGET_AMOUNT             the monthly budget in USD (default 70, the template's default; always passed, see below)
#   ASSISTANT_CAP_USD, ASSISTANT_MODEL   the assistant's monthly spend cap in USD and its model (opus-5-5 or
#                             sonnet-5-5); when unset, the stack keeps its current ones (first deploy: 50, opus-5-5)
#   DEPLOY_BUCKET=<bucket>    first deploy only: an existing bucket to stage the template in (later deploys use the
#                             project's data bucket, under deploy/; the template is over CloudFormation's 51,200-byte
#                             limit for templates sent inline)
#
# Note: `cloudformation deploy` keeps the STORED value of any stack parameter not passed below, even if the
# template's default has changed. Pass every parameter whose value should follow this script (BudgetAmount does).
#
# The API functions' code is infra/api/ (the query API and the assistant worker, one package). This script zips its
# .py files (infra/api_zip.py: sorted, at the zip's root, a fixed time and mode, so the zip's bytes depend only on the
# code), uploads the zip to the data bucket as code/lambda/<its sha256>.zip and passes the bucket and key as the
# template's ApiCodeBucket and ApiCodeKey parameters. The upload's name changes only with the code, so an unchanged
# deploy ends at "No changes to deploy". The template itself is deployed exactly as written: do not run it through
# `aws cloudformation package`, which re-serializes every !GetAtt and so changes (and would replace) the recorder.
#
# The recorder's machine image is pinned. The stack's AmiId parameter is an SSM-parameter type that CloudFormation
# looks up again on every update; left at "latest Amazon Linux 2023", a newer image would change the recorder's
# launch template and REPLACE the recorder machine (a gap in the data). So, once the stack exists, this script stores
# the image the recorder runs today in SSM (/prediction-market-arb/recorder-ami) and points AmiId at it. Every
# update is first created as a change set and checked by infra/changeset_guard.py, which stops the deploy if the
# change set would change the recorder machine or remove/replace the data bucket.
#
# The web password is created once in SSM Parameter Store (/prediction-market-arb/web/password) and
# never printed or stored in the repository; only its SHA-256 goes to CloudFormation. To read it:
#   aws ssm get-parameter --region us-east-2 --name /prediction-market-arb/web/password --with-decryption \
#     --query Parameter.Value --output text
#
# The pages are uploaded by `infra/update.sh site` (which can also be run alone, for a change to the pages only).
set -euo pipefail

REGION="${REGION:-us-east-2}"
STACK="${STACK:-prediction-market-arb}"
BRANCH="${BRANCH:-arch-redesign}"
INSTANCE_TYPE="${INSTANCE_TYPE:-t4g.micro}"
PW_PARAM=/prediction-market-arb/web/password
AMI_PARAM=/prediction-market-arb/recorder-ami
TAGS=(Project=prediction-market-arb environment=dev owner=binoy)
HERE="$(cd "$(dirname "$0")" && pwd)"
: "${ALERT_EMAILS:?Set ALERT_EMAILS to one or two comma-separated addresses}"
IFS=, read -r EMAIL1 EMAIL2 <<< "$ALERT_EMAILS"

echo "== Checking the Kalshi key parameters in $REGION"
for p in /prediction-market-arb/kalshi/key-id /prediction-market-arb/kalshi/private-key; do
  aws ssm describe-parameters --region "$REGION" --parameter-filters "Key=Name,Values=$p" \
    --query "Parameters[0].Name" --output text | grep -q "$p" || { echo "Missing $p in $REGION"; exit 1; }
done

echo "== Web password"
if ! aws ssm get-parameter --region "$REGION" --name "$PW_PARAM" >/dev/null 2>&1; then
  aws ssm put-parameter --region "$REGION" --name "$PW_PARAM" --type SecureString \
    --value "$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')" \
    --tags Key=Project,Value=prediction-market-arb Key=environment,Value=dev Key=owner,Value=binoy >/dev/null
  echo "   created a new password in $PW_PARAM"
else
  echo "   using the existing password in $PW_PARAM"
fi
HASH="$(aws ssm get-parameter --region "$REGION" --name "$PW_PARAM" --with-decryption --query Parameter.Value \
        --output text | tr -d '\n' | shasum -a 256 | cut -d' ' -f1)"

out() { aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
          --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

# Only "does not exist" means a first deploy. Any other failure (throttling, an expired session, a missing
# permission) stops here: read as a first deploy, it would skip the image pin and the guard. A stack left in
# REVIEW_IN_PROGRESS (an earlier first deploy that was only planned) has no resources yet: also a first deploy.
if STACK_STATUS="$(aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
                   --query "Stacks[0].StackStatus" --output text 2>&1)"; then
  case "$STACK_STATUS" in REVIEW_IN_PROGRESS) STACK_EXISTS=0 ;; *) STACK_EXISTS=1 ;; esac
elif grep -q "does not exist" <<< "$STACK_STATUS"; then
  STACK_EXISTS=0
else
  echo "Could not tell whether stack $STACK exists; nothing deployed:"
  echo "$STACK_STATUS"
  exit 1
fi
AMI_OVERRIDE=()
PARAM_OVERRIDES=()
[ -n "${SCHEDULES_STATE:-}" ] && PARAM_OVERRIDES+=("SchedulesState=$SCHEDULES_STATE")
[ -n "${NIGHTLY_INSTANCE_TYPE:-}" ] && PARAM_OVERRIDES+=("NightlyInstanceType=$NIGHTLY_INSTANCE_TYPE")
[ -n "${REFRESH_INSTANCE_TYPE:-}" ] && PARAM_OVERRIDES+=("RefreshInstanceType=$REFRESH_INSTANCE_TYPE")
PARAM_OVERRIDES+=("BudgetAmount=${BUDGET_AMOUNT:-70}")
[ -n "${ASSISTANT_CAP_USD:-}" ] && PARAM_OVERRIDES+=("AssistantCapUsd=$ASSISTANT_CAP_USD")
[ -n "${ASSISTANT_MODEL:-}" ] && PARAM_OVERRIDES+=("AssistantModel=$ASSISTANT_MODEL")
if [ "$STACK_EXISTS" = 1 ]; then
  echo "== Pinning the recorder's machine image"
  RECORDER_IMAGE="$(aws ec2 describe-instances --region "$REGION" --instance-ids "$(out RecorderInstanceId)" \
                    --query "Reservations[0].Instances[0].ImageId" --output text 2>/dev/null || true)"
  case "$RECORDER_IMAGE" in ami-*) ;; *) echo "Could not read the recorder's image; nothing deployed."; exit 1 ;; esac
  if aws ssm get-parameter --region "$REGION" --name "$AMI_PARAM" >/dev/null 2>&1; then
    aws ssm put-parameter --region "$REGION" --name "$AMI_PARAM" --type String --overwrite \
      --value "$RECORDER_IMAGE" >/dev/null
  else
    aws ssm put-parameter --region "$REGION" --name "$AMI_PARAM" --type String --value "$RECORDER_IMAGE" \
      --tags Key=Project,Value=prediction-market-arb Key=environment,Value=dev Key=owner,Value=binoy >/dev/null
  fi
  AMI_OVERRIDE=("AmiId=$AMI_PARAM")
  echo "   the recorder keeps the image it runs today (stored in $AMI_PARAM)"
else
  echo "== First deploy: the recorder starts from the latest Amazon Linux 2023 image"
fi

if [ "$STACK_EXISTS" = 1 ]; then
  TEMPLATE_BUCKET="$(out DataBucketName)"
else
  TEMPLATE_BUCKET="${DEPLOY_BUCKET:-}"
  if [ -z "$TEMPLATE_BUCKET" ]; then
    echo "A first deploy needs DEPLOY_BUCKET=<an existing S3 bucket in $REGION> to stage the template (it is over"
    echo "CloudFormation's 51,200-byte inline limit). Nothing deployed."
    exit 1
  fi
fi

echo "== Uploading the functions' code (infra/api/)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
python3 "$HERE/api_zip.py" "$HERE/api" "$WORK/api.zip"
API_CODE_KEY="code/lambda/$(shasum -a 256 "$WORK/api.zip" | cut -d' ' -f1).zip"
aws s3 cp --region "$REGION" --only-show-errors "$WORK/api.zip" "s3://$TEMPLATE_BUCKET/$API_CODE_KEY"
PARAM_OVERRIDES+=("ApiCodeBucket=$TEMPLATE_BUCKET" "ApiCodeKey=$API_CODE_KEY")

echo "== Preparing the change set for $STACK in $REGION (branch $BRANCH, instance $INSTANCE_TYPE)"
DEPLOY_OUT="$(aws cloudformation deploy --region "$REGION" --stack-name "$STACK" \
  --template-file "$HERE/stack.yaml" \
  --s3-bucket "$TEMPLATE_BUCKET" --s3-prefix deploy \
  --capabilities CAPABILITY_IAM \
  --no-execute-changeset \
  --no-fail-on-empty-changeset \
  --tags "${TAGS[@]}" \
  --parameter-overrides "AlertEmail1=$EMAIL1" "AlertEmail2=${EMAIL2:-}" "WebPasswordHash=$HASH" "RepoBranch=$BRANCH" \
    "InstanceType=$INSTANCE_TYPE" ${AMI_OVERRIDE[@]+"${AMI_OVERRIDE[@]}"} ${PARAM_OVERRIDES[@]+"${PARAM_OVERRIDES[@]}"} \
    2>&1)" || { echo "$DEPLOY_OUT"; exit 1; }

if grep -q "No changes to deploy" <<< "$DEPLOY_OUT"; then
  echo "   no changes to the stack"
  [ "${PLAN_ONLY:-}" = 1 ] && { echo "PLAN_ONLY=1: nothing deployed."; exit 0; }
else
  CHANGE_SET="$(grep -o 'arn:aws:cloudformation:[^ ]*:changeSet/[^ ]*' <<< "$DEPLOY_OUT" | head -1)"
  [ -n "$CHANGE_SET" ] || { echo "$DEPLOY_OUT"; echo "Could not find the change set in the output above."; exit 1; }
  drop() { aws cloudformation delete-change-set --region "$REGION" --change-set-name "$CHANGE_SET"; }
  # A first deploy is checked too: it may only add resources (anything else means the stack existed after all).
  GUARD_MODE=()
  [ "$STACK_EXISTS" = 1 ] || GUARD_MODE=(--first-deploy)
  if ! aws cloudformation describe-change-set --region "$REGION" --change-set-name "$CHANGE_SET" --output json \
       | python3 "$HERE/changeset_guard.py" ${GUARD_MODE[@]+"${GUARD_MODE[@]}"}; then
    if [ "${ALLOW_RECORDER_CHANGE:-}" != 1 ]; then
      drop
      echo "Stopped: this change set would change the recorder or the data bucket (see above). Nothing was deployed."
      echo "To proceed anyway: ALLOW_RECORDER_CHANGE=1 infra/deploy.sh"
      exit 1
    fi
    echo "   ALLOW_RECORDER_CHANGE=1: executing despite the blocked changes above"
  fi
  if [ "${PLAN_ONLY:-}" = 1 ]; then
    drop
    echo "PLAN_ONLY=1: nothing deployed."
    exit 0
  fi
  echo "== Deploying; a first deploy takes about 10 minutes"
  aws cloudformation execute-change-set --region "$REGION" --change-set-name "$CHANGE_SET"
  if [ "$STACK_EXISTS" = 1 ]; then
    aws cloudformation wait stack-update-complete --region "$REGION" --stack-name "$STACK"
  else
    aws cloudformation wait stack-create-complete --region "$REGION" --stack-name "$STACK"
  fi
fi
BUCKET="$(out DataBucketName)"
URL="$(out WebUrl)"

echo "== Uploading the web pages"
REGION="$REGION" STACK="$STACK" "$HERE/update.sh" site

echo
echo "Done."
echo "  Web address:   $URL"
echo "  Data bucket:   s3://$BUCKET"
echo "  Instance:      $(out RecorderInstanceId)  (shell: aws ssm start-session --region $REGION --target <id>)"
echo "  Alert emails:  each address must click the confirmation link AWS just sent."
