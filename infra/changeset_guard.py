#!/usr/bin/env python3
"""Check a CloudFormation change set before infra/deploy.sh executes it.

    aws cloudformation describe-change-set --change-set-name <arn> --output json | python3 infra/changeset_guard.py

Prints every change, then any that block, and exits 1 if one does. Blocked:
  - any change to the recorder machine (RecorderInstance, RecorderLaunchTemplate): changing its launch template
    replaces the machine, which leaves a gap in the recorded data;
  - removing or replacing the data bucket (DataBucket);
  - with --first-deploy (no stack yet), anything but an addition: a first deploy only creates resources, so any
    other action means the stack existed after all and must be guarded as an update.
CloudFormation sometimes can't tell before executing whether a resource will be replaced ("Conditional"); that
counts as a replacement. Standard library only: it runs on the deploying laptop with python3.
"""
import json
import sys

RECORDER = ("RecorderInstance", "RecorderLaunchTemplate")
DATA_BUCKET = "DataBucket"


def _changes(changeset):
    for c in changeset.get("Changes", []):
        rc = c.get("ResourceChange")
        if rc:
            yield rc


def blocked_changes(changeset, first_deploy=False):
    """One line per change in a describe-change-set result that must not be executed; empty when safe."""
    out = []
    for rc in _changes(changeset):
        logical, action, replacement = rc.get("LogicalResourceId"), rc.get("Action"), rc.get("Replacement")
        if first_deploy:
            if action != "Add":
                out.append(f"{action} {logical}: a first deploy only adds resources; the stack may exist")
        elif logical in RECORDER:
            out.append(f"{action} {logical} (replacement: {replacement}): the recorder machine must not change")
        elif logical == DATA_BUCKET and (action == "Remove" or replacement in ("True", "Conditional")):
            out.append(f"{action} {logical} (replacement: {replacement}): the data bucket must not be removed "
                       "or replaced")
    return out


def main():
    changeset = json.load(sys.stdin)
    changes = list(_changes(changeset))
    print(f"Changes ({len(changes)}):")
    for rc in changes:
        print(f"  {rc.get('Action')} {rc.get('LogicalResourceId')} ({rc.get('ResourceType')}, "
              f"replacement: {rc.get('Replacement', '-')})")
    blocked = blocked_changes(changeset, first_deploy="--first-deploy" in sys.argv[1:])
    if blocked:
        print("Blocked:")
        for line in blocked:
            print(f"  {line}")
        return 1
    print("No change to the recorder machine or the data bucket.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
