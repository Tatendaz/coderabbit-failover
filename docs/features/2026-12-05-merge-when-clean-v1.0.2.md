# Feature: merge-when-clean v1.0.2 counts CodeRabbit's check-run review

**Branch:** fix/mwc-coderabbit-check-run
**Date:** 2026-12-05

## Summary
The shared job now counts a CodeRabbit review that arrives as a check run. Before, it read only
the `CodeRabbit` commit status, so every PR that CodeRabbit reviewed logged `reviewed=no`.

## Why
CodeRabbit stopped posting a commit status and posts a check run named `CodeRabbit` instead.
Security PRs sat open from 2026-10-31. Run 47503181976 in `Tatendaz/quant-ai-maths-course` logs
`#5 0936278...: ... reviewed=no ... not clean yet`, while the check run on that commit says
"Result: Success - Review completed".

## What changed
- A review also counts from the latest check run named `CodeRabbit` that the CodeRabbit app
  created (slug `coderabbitai`, app id 347564), when it is `completed`, its conclusion is
  `success`, and its summary starts `Result: Success - Review completed`.
- Not a review: a `skipped` or `neutral` run, a summary without that first line, and a run named
  `CodeRabbit` from another app. A PR workflow can create a check run with any name through
  `GITHUB_TOKEN`, but only as the `github-actions` app.
- The job keeps the latest check run per name and app, not per name. A same-named run from
  another app cannot replace CodeRabbit's own, and CodeRabbit's green run cannot hide a red
  run of the same name from a workflow. That run is CI.
- CodeRabbit's own check run no longer satisfies "at least one CI check ran".
- The commit status path and the backup review path work as before.
- 14 new test cases, each with its mutant. 136 tests pass with bash 5.3 and with `/bin/bash` 3.2.

## Notes
Release: tag `merge-when-clean-v1.0.2`, move `merge-when-clean-v1`.

Format checked on three reviewed heads: `quant-ai-maths-course` #5 and #8, and
`langchain-fde-curriculum` #27. Skipped runs seen: "Path filters excluded 1 file from this
review" (`quant-ai-maths-course` #7) and "Review skipped: bot user not eligible for review"
(Dependabot PRs). Those PRs still need the backup review.
