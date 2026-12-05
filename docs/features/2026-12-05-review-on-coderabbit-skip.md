# Feature: backup review when CodeRabbit skips a PR

**Branch:** feat/review-on-coderabbit-skip
**Date:** 2026-12-05

## Summary
The backup reviewer now reviews a PR when CodeRabbit's check run on its head ends `skipped`.
Each head commit gets one review, whichever trigger asks.

## Why
CodeRabbit skips every Dependabot PR ("bot user not eligible for review") and every PR that
changes only filtered files, such as a lockfile. The backup reviewer started only on a
rate-limit comment or on `/open-code-review`, so those PRs had no review and never merged.
On 2026-12-05, 11 open PRs in 6 repos were in that state.

## What changed
- New trigger. On each poll, one GraphQL search reads every open PR of the owner with the
  `CodeRabbit` check runs of the `coderabbitai` app on its last commit. If the latest run
  has the conclusion `skipped`, the PR is queued once for that head.
- The trigger leaves out drafts, fork PRs, repos that are not active, and PRs whose body
  says `@coderabbitai ignore`. A check run named `CodeRabbit` from another app does not count.
- One review per head. `review_pr()` now skips a head that has a `review-failover` verdict
  (`success` or `failure`) for every trigger. Before, `/open-code-review` always reviewed
  again. It still retries a head whose review ended in `error` or died as `pending`.
- A failed skip scan is logged and tried again on the next poll. It does not stop the
  comment triggers.
- The log line for a queued skip names the reason: `queued repo#7 (manual=False, CodeRabbit
  skipped head abc1234)`.
- `tests/test_local_reviewer.py`: 15 new tests.

## Notes
- Cost: about 6 GraphQL points per poll for 43 open PRs (measured 2026-12-05), and one
  Claude review per skipped head.
- The read sandbox, `core.symlinks=false`, the denied git flags, the worker pool and the
  per-repo lock are unchanged.
- Not handled: a draft that turns ready keeps its old `skipped` run until CodeRabbit posts a
  new one, so it can get a backup review in that gap.
