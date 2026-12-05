# Session: the merge-when-clean caller wakes when CI ends

**Branch:** security/mwc-wake-on-ci
**Date:** 2026-12-05

## Prompt
> Item 2: Option 1. Do the workflow_run callers yourself: add a trigger that starts each
> caller when CI ends, in all 24 caller files. Check whether check_run: completed (CodeRabbit's
> check run comes from a GitHub App, not from Actions) also starts the job. Add it too if a
> test shows it works. zizmor flags workflow_run as a dangerous trigger. The job never checks
> out PR code. Prove that, and use a scoped zizmor ignore with a reason. Do not use a blanket
> ignore.

## Steps
- Read GitHub's events docs. `workflow_run` runs the default branch's copy of the workflow
  whatever the first run's result was. `check_run` does not start for check suites that
  Actions made.
- Listed the workflows with a `pull_request` trigger in each of the 24 caller repos.
- Ran zizmor 1.31.1 on a caller with the trigger: `dangerous-triggers`, high.
- Compared two ways to allow it, with a `pull_request_target` trigger added as a second
  finding. The inline comment hid both. The config entry `merge-when-clean.yml:<line>` hid one.
- Read the shared job: no `uses:` step, no `git` command, 4 expressions, none from the event.
- Wrote `test_caller.py` and saw each check fail on its broken copy.

## Decisions
- `workflow_run` lists workflow names by hand. GitHub has no "all workflows" value, and a
  caller that listened for every workflow would start on its own runs.
- The `if` passes only `success`. A failed run cannot make a PR clean.
- `check_run` takes any app, not only CodeRabbit. A green check from another app can also be
  the last thing a PR waits for.
- This repo goes first. Its next PR shows if `check_run` starts the job, before the other 23
  repos get that trigger.
