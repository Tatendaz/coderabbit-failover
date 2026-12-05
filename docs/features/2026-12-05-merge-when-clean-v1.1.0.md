# Feature: merge-when-clean v1.1.0 starts the default branch's workflows after a merge

**Branch:** feat/mwc-dispatch-after-merge
**Date:** 2026-12-05

## Summary
After each merge, the shared job sends one `repository_dispatch` event of type
`merge-when-clean`. A workflow that listens for it runs on the default branch's newest commit,
which is the merge commit unless another commit landed first.

## Why
The job merges with `GITHUB_TOKEN`. GitHub starts no workflow from an event that this token
made, except `workflow_dispatch` and `repository_dispatch`. So a workflow with `on: push` did
not run after a merge by the job: no CI on the default branch and no deploy. The job merged
`Quant_Backtest_Platform` #199 on 2026-12-05, and the merge commit `8cb42e3` got no `CI` run
and no `Scan` run. In `builtby`, the push to `main` is what moves the `production` branch.

## What changed
- New `notify` step in the script. It runs right after a merge and before the next PR:
  `POST /repos/{owner}/{repo}/dispatches` with `event_type: merge-when-clean` and
  `client_payload: {pr, sha, head_sha, base}`. `sha` is the merge commit.
- The call needs `contents: write`. Every caller already grants it, so no caller file changes.
- The job tries the call 3 times, 5 seconds apart. When all 3 fail, the PR stays merged, the
  other PRs are still checked, and the run ends red.
- A merge commit that cannot be read does not stop the event. The payload then has `sha: ""`.
- `selftest.yml` and `zizmor.yml` in this repo listen for the event.
- 14 new test cases, each with its mutant, and the fake `gh` logs the body of an `--input -`
  call. 164 tests pass with bash 5.3 and with `/bin/bash` 3.2.

## Notes
Release: tag `merge-when-clean-v1.1.0`, move `merge-when-clean-v1`.

Each repo adds the trigger to its own push workflows in its own PR:

```yaml
repository_dispatch:
  types: [merge-when-clean]
```

Two other designs were weighed. `gh workflow run` from the job needs `actions: write` in all 24
caller files, and each caller file is a held path. A nightly `schedule` run finds a broken
default branch within a day and deploys nothing.

`gitleaks/gitleaks-action` v3.0.0 refuses this event, so `builtby` uses a relay workflow that
starts its `ci.yml` with `workflow_dispatch`.
