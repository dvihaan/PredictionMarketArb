#!/usr/bin/env bash
# Deploy code: record the branch's latest commit as the one the job machines run, and (unless "jobs") update the
# recorder machine to it. Push your commits to GitHub first.
#
#   infra/update.sh         job machines and the recorder (the recorder restarts: a few seconds without data)
#   infra/update.sh jobs    job machines only; the recorder is not touched (most analysis-only changes)
#
# The job machines (nightly, refresh, rebuild) read the commit from SSM (/prediction-market-arb/deployed-commit) when
# they start, so they never run a commit you haven't deployed, even though every commit reaches GitHub.
#
# Optional environment: REGION (default us-east-2), STACK (default prediction-market-arb).
set -euo pipefail
REGION="${REGION:-us-east-2}"
STACK="${STACK:-prediction-market-arb}"
COMMIT_PARAM=/prediction-market-arb/deployed-commit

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
