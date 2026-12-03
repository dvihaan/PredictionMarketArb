#!/usr/bin/env bash
# Deploy code: record the branch's latest commit as the one the job machines run, and (unless "jobs") update the
# recorder machine to it. Push your commits to GitHub first.
#
#   infra/update.sh         job machines and the recorder (the recorder restarts: a few seconds without data)
#   infra/update.sh jobs    job machines only; the recorder is not touched (most analysis-only changes)
#   infra/update.sh site    the web pages only: builds the site folder (infra/site_bundle.py) from this working copy
#                           and uploads it. Touches neither the recorder nor the job machines, and needs only the AWS CLI
#                           and python3: no pushed commit, no GitHub, none of the recorder deploy's prerequisites.
#
# The job machines (nightly, refresh, rebuild) read the commit from SSM (/prediction-market-arb/deployed-commit) when
# they start, so they never run a commit you haven't deployed, even though every commit reaches GitHub.
#
# Optional environment: REGION (default us-east-2), STACK (default prediction-market-arb).
set -euo pipefail
REGION="${REGION:-us-east-2}"
STACK="${STACK:-prediction-market-arb}"
COMMIT_PARAM=/prediction-market-arb/deployed-commit
HERE="$(cd "$(dirname "$0")" && pwd)"

case "${1:-}" in ""|jobs|site) ;; *) echo "usage: infra/update.sh [jobs|site]" >&2; exit 2 ;; esac

if [ "${1:-}" = site ]; then
  # The folder is built first, in a fresh temporary folder: a bundle that cannot be built uploads nothing, and every
  # sync below sees exactly the bundle (an old file left in a reused folder would be uploaded again).
  BUNDLE="$(mktemp -d)"
  trap 'rm -rf "$BUNDLE"' EXIT
  FILES="$(python3 "$HERE/site_bundle.py" "$BUNDLE" | wc -l | tr -d ' ')"
  for f in index.html login.html library/index.json; do
    [ -f "$BUNDLE/$f" ] || { echo "The site folder has no $f; nothing uploaded."; exit 1; }
  done
  BUCKET="$(aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='DataBucketName'].OutputValue" --output text)"
  case "$BUCKET" in ""|None) echo "Could not read the data bucket of stack $STACK; nothing uploaded."; exit 1 ;; esac

  # One sync of one folder under its own prefix, for the files the filters pick: --delete removes what the bucket has
  # there and the bundle does not, only among those files. Never a sync of the bucket root.
  sync_pass() {  # sync_pass PREFIX CONTENT_TYPE FILTER...   (CONTENT_TYPE "": the AWS CLI guesses it)
    local prefix="$1" type="$2"; shift 2
    local type_args=()
    [ -z "$type" ] || type_args=(--content-type "$type")
    aws s3 sync --region "$REGION" --only-show-errors "$BUNDLE/$prefix" "s3://$BUCKET/$prefix/" --delete --cache-control no-cache ${type_args[@]+"${type_args[@]}"} "$@"
  }
  echo "== Uploading the site ($FILES files)"
  for prefix in js library vendor; do
    mkdir -p "$BUNDLE/$prefix"   # a folder the bundle does not have: the bucket's copy of it is emptied
    sync_pass "$prefix" "text/html; charset=utf-8" --exclude "*" --include "*.html"
    sync_pass "$prefix" "text/javascript" --exclude "*" --include "*.js" --include "*.mjs"
    sync_pass "$prefix" "text/plain; charset=utf-8" --exclude "*" --include "*.sql"
    sync_pass "$prefix" "" --exclude "*.html" --exclude "*.js" --exclude "*.mjs" --exclude "*.json" --exclude "*.sql"
    # last: library/index.json lists the queries above, so it never names a file that is not up yet
    sync_pass "$prefix" "application/json" --exclude "*" --include "*.json"
  done
  # The pages last, so a new page never points at a file that is not up yet.
  for page in index.html login.html; do
    aws s3 cp --region "$REGION" --only-show-errors "$BUNDLE/$page" "s3://$BUCKET/$page" \
      --content-type "text/html; charset=utf-8" --cache-control no-cache
  done
  echo "Done: the recorder and the job machines were not touched."
  exit 0
fi

param() { aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
            --query "Stacks[0].Parameters[?ParameterKey=='$1'].ParameterValue" --output text; }
REPO_URL="$(param RepoUrl)"
BRANCH="$(param RepoBranch)"
SHA="$(git ls-remote "$REPO_URL" "refs/heads/$BRANCH" | cut -f1)"
[ -n "$SHA" ] || { echo "Could not read the latest commit of $BRANCH; nothing deployed."; exit 1; }

echo "== Job machines will run $SHA (${BRANCH})"
aws ssm put-parameter --region "$REGION" --name "$COMMIT_PARAM" --type String --overwrite --value "$SHA" >/dev/null
if [ "${1:-}" = jobs ]; then
  echo "Done: the recorder was not touched."
  exit 0
fi

INSTANCE="$(aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='RecorderInstanceId'].OutputValue" --output text)"
echo "== Running pma-update $SHA on $INSTANCE"
CMD_ID="$(aws ssm send-command --region "$REGION" --instance-ids "$INSTANCE" \
  --document-name AWS-RunShellScript --comment "pma-update" \
  --parameters "commands=[\"/usr/local/bin/pma-update $SHA\"]" --query Command.CommandId --output text)"
aws ssm wait command-executed --region "$REGION" --command-id "$CMD_ID" --instance-id "$INSTANCE" || true
aws ssm get-command-invocation --region "$REGION" --command-id "$CMD_ID" --instance-id "$INSTANCE" \
  --query "[Status, StandardOutputContent, StandardErrorContent]" --output text | tail -25
