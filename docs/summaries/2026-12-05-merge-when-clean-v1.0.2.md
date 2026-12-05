# Session: merge-when-clean v1.0.2 counts CodeRabbit's check-run review

**Branch:** fix/mwc-coderabbit-check-run
**Date:** 2026-12-05

## Prompt
> Make the shared merge-when-clean job count CodeRabbit's check-run review, release it, and
> unstick the security PRs in quant-ai-maths-course and langchain-fde-curriculum.

## Steps
- Read the check runs on three reviewed PR heads and on four skipped ones. Confirmed the app
  with `gh api apps/coderabbitai` (id 347564, slug `coderabbitai`).
- Changed the reusable workflow: keep the latest check run per name and app, take the review
  from CodeRabbit's own run, keep the status path.
- Added 14 test cases with mutants and updated the template v7 comparison test.
- CodeRabbit's review of PR #14 found that a green CodeRabbit run could hide a red run of the
  same name from another app. Fixed by grouping per name and app, with two more cases.
- Ran the script against both repos with a `gh` wrapper that refuses `pr merge`:
  `quant-ai-maths-course` #5 and #8 read `reviewed=yes`, #7 (skipped) reads `reviewed=no`.
- Updated the workflow header and `docs/merge-when-clean.md`.

## Decisions
- Match the first line of the summary, not any "Review completed" text in it.
- Pin both the app id and the slug.
- Group check runs by name and app. A later fake run then changes nothing, and a red one still blocks.
