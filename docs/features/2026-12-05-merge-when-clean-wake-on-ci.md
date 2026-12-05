# Feature: the merge-when-clean caller wakes when CI ends

**Branch:** security/mwc-wake-on-ci
**Date:** 2026-12-05

## Summary
This repo's caller, `.github/workflows/merge-when-clean.yml`, has two more triggers:
`workflow_run` for the workflows that run on a pull request (`Self-tests`, `zizmor`), and
`check_run`. A PR whose CI ends after its review now merges when CI ends.

## Why
The caller started on `status`, `pull_request_review`, `schedule` and `workflow_dispatch`. An
Actions job reports as a check run, and a check run sends no `status` event. So nothing woke
the job when CI ended after the review. The schedule was the net: the cron asks for 48 runs a
day, and from 2026-12-01 to 2026-12-05 GitHub started 1 to 5 a day. On 2026-12-05 the job had
to be started by hand for `model-picker` #14, `ideas-inbox` #30, `Vergance` #25 and this
repo's #17.

## What changed
- `merge-when-clean.yml`: `workflow_run` with `types: [completed]`, and `check_run` with
  `types: [completed]`. The `if` skips a run or a check run that did not end `success`.
- `.github/zizmor.yml`: zizmor flags `workflow_run` as high. One entry allows line 18 of
  `merge-when-clean.yml` and nothing else.
- `tests/merge_when_clean/test_caller.py`: 8 checks, each with its breaks (27 tests). They
  hold the facts that make the trigger safe: the shared job is one inline script with no
  `uses:` step, it fetches nothing, it reads nothing from the event, the caller lists the
  pull-request workflows and never itself, and the zizmor entry names one line.
- `docs/merge-when-clean.md`: new caller example, the part "When the job wakes", and the
  zizmor reasoning.

## Notes
The shared job does not change, so there is no new tag.

An inline `# zizmor: ignore[dangerous-triggers]` comment is not used. With zizmor 1.31.1 it
also hid a `pull_request_target` trigger added to the same file. The config entry with a line
number hid only the one line.

The other 23 caller repos get the same change in their own PRs.
