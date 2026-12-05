# Session: backup review when CodeRabbit skips a PR

**Branch:** feat/review-on-coderabbit-skip
**Date:** 2026-12-05

## Prompt
> If CodeRabbit doesn't review, make sure we use the backup reviewer instead.

> Read the brief and do what it says. Goal: the backup reviewer reviews every PR that
> CodeRabbit skips, deployed live and proven.

## Steps
- Checked the facts on real PRs: the `CodeRabbit` check run from app `coderabbitai` has the
  conclusion `skipped` on Dependabot PRs and on a lockfile-only PR, and none of those heads
  had a `review-failover` status.
- Added `SKIP_QUERY`, `open_prs()`, `skip_triggers()`, `find_skips()` and
  `coderabbit_app_id()` to `reviewer/local_reviewer.py`. `poll()` runs the skip scan after
  the comment triggers, through one shared `enqueue()`.
- Changed the head-status gate in `review_pr()`: a `success` or `failure` verdict stops
  every trigger.
- Wrote 15 tests. Each one fails when its part of the change is removed (checked with one
  edited copy of the reviewer per part).
- Updated the README triggers list and the docs site text.

## Decisions
- GraphQL search, not one REST call per PR: one call covers all open PRs and uses the
  GraphQL rate bucket, which the reviewer did not use before.
- The trigger key holds the head commit, so a rebased Dependabot PR is reviewed again and an
  unchanged one is not.
- The skip trigger is not "manual". It respects a status that is already on the head.
- `/open-code-review` no longer reviews a head that has a verdict. `budget failover`
  already refuses to post it in that case, and the brief asks for one review per head even
  when another tool posts the command later.
