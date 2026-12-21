# Pausing and resuming data collection

**Status: paused since 2026-12-21 05:53 UTC.** The published data covers **2026-11-16 to 2026-12-20**. Raw files for the
first hours of 2026-12-21 are in the bucket but were not processed.

Pausing stops the parts that cost money every hour: the recorder machine and the scheduled job machines that process
and publish each day. Everything researchers use stays up: the data bucket, the research page, Guided and SQL modes,
the pair explorer and daily report, the assistant, Athena and the Glue tables.

| | Paused | Kept |
|---|---|---|
| Recorder machine | stopped (its disk is kept, so resuming is a start, not a rebuild) | |
| Job machines (nightly at 00:30 UTC, refresh every 3 h) | schedules disabled | |
| Alarms `recorder-down`, `nightly-job-missing`, `results-missing`, `instance-recovery` | emails switched off (they treat silence as a fault and would email daily) | |
| Other alarms, the AWS Budget | | on |
| Data bucket, page, API, assistant, Athena, Glue | | on, paid per use |

Cost while paused: about $2 a month (the recorder's 8 GB disk, the alarms, about 10 GB of S3) plus what the page and
the assistant are used for. Running, it was about $15 a month plus storage growth.

All commands run from the repository folder, with AWS credentials for the account.

```bash
export AWS_REGION=us-east-2
```

## Pause

1. **Stop recording cleanly.** This closes and uploads the open raw files.

   ```bash
   infra/ops.sh stop
   ```

   For a complete last day, run it just after 00:00 UTC, then wait for the 00:30 UTC nightly run to finish (step 3)
   before step 2. Otherwise the day in progress stays unprocessed.

2. **Turn off the job schedules.** Check the plan first: it should show only the two schedules changing. Use the
   usual alert addresses.

   ```bash
   PLAN_ONLY=1 SCHEDULES_STATE=DISABLED ALERT_EMAILS="<alert addresses>" infra/deploy.sh
   SCHEDULES_STATE=DISABLED ALERT_EMAILS="<alert addresses>" infra/deploy.sh
   ```

3. **Check that no job machine is running.** A run that already started finishes in a few minutes and deletes
   itself.

   ```bash
   infra/ops.sh jobs
   ```

4. **Switch off the emails of the alarms that would fire daily.**

   ```bash
   aws cloudwatch disable-alarm-actions --alarm-names \
     prediction-market-arb-recorder-down prediction-market-arb-nightly-job-missing \
     prediction-market-arb-results-missing prediction-market-arb-instance-recovery
   ```

5. **Stop the recorder machine.** Its public address is released and its compute charge stops; its disk is kept.

   ```bash
   aws ec2 stop-instances --instance-ids $(aws ec2 describe-instances \
     --filters Name=tag:Name,Values=prediction-market-arb-recorder Name=instance-state-name,Values=running \
     --query "Reservations[].Instances[].InstanceId" --output text)
   ```

### Check the pause

```bash
aws ec2 describe-instances --filters Name=tag:Name,Values=prediction-market-arb-recorder \
  --query "Reservations[].Instances[].State.Name" --output text                       # stopped
for s in nightly refresh; do aws scheduler get-schedule --name prediction-market-arb-$s --query State --output text; done   # DISABLED twice
aws cloudwatch describe-alarms --alarm-name-prefix prediction-market-arb \
  --query "MetricAlarms[].[AlarmName,ActionsEnabled]" --output text                   # the four above: False
infra/ops.sh jobs                                                                     # none running
```

## Resume

1. **Start the recorder machine.** The recorder service starts on boot, on the code it last ran.

   ```bash
   aws ec2 start-instances --instance-ids $(aws ec2 describe-instances \
     --filters Name=tag:Name,Values=prediction-market-arb-recorder Name=instance-state-name,Values=stopped \
     --query "Reservations[].Instances[].InstanceId" --output text)
   ```

2. **Check that it records.** Give it a few minutes after the start. Both feeds should be connected, with their
   message counts rising between two runs.

   ```bash
   infra/ops.sh status
   ```

   If the recorder should run newer code from `arch-redesign`, update it afterwards with `infra/update.sh`.

3. **Switch the alarms' emails back on.**

   ```bash
   aws cloudwatch enable-alarm-actions --alarm-names \
     prediction-market-arb-recorder-down prediction-market-arb-nightly-job-missing \
     prediction-market-arb-results-missing prediction-market-arb-instance-recovery
   ```

4. **Turn the job schedules back on** (plan first, as before).

   ```bash
   PLAN_ONLY=1 SCHEDULES_STATE=ENABLED ALERT_EMAILS="<alert addresses>" infra/deploy.sh
   SCHEDULES_STATE=ENABLED ALERT_EMAILS="<alert addresses>" infra/deploy.sh
   ```

   The first nightly run (00:30 UTC) publishes the first full day after the restart. The paused days are a gap in the
   data: no order books were recorded then. Their trades can still be fetched from the venues' histories if needed
   (`infra/ops.sh rebuild FROM TO` redoes processing with the Polymarket re-fetch).

## Things to know

- Any `infra/deploy.sh` run turns the alarms' emails back on, because the stack sets them. While paused, run step 4 of
  the pause again after a deploy.
- A deploy with `SCHEDULES_STATE=ENABLED` starts the job machines again; while paused, pass `DISABLED` (when unset,
  the schedules keep their state).
- The pairs list is ageing: by 2026-12-20, 23 of the original pairs had closed and 34 were still active. Before a long
  new recording, refresh the pairs (TASKS.md Stage 4).
- Known limit of the recorded data: from 2026-12-15, Polymarket's live feed stopped sending the trade's transaction
  hash, so Polymarket trades from then on have only the venue's own time (to the second), not our receive time. The
  maker results (Q7) treat such trades as known at the end of their second.
