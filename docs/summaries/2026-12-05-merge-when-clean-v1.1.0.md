# Session: merge-when-clean v1.1.0 starts the default branch's workflows after a merge

**Branch:** feat/mwc-dispatch-after-merge
**Date:** 2026-12-05

## Prompt
> Read /Users/tatendazhou/.claude/state/mwc-dispatch-brief.md and do what it says. Goal: after
> a robot merge, main runs its CI and deploys like after an owner merge.

## Steps
- Checked the cause in GitHub's docs ("Triggering a workflow from a workflow") and on
  `Quant_Backtest_Platform`: commit `8cb42e3`, merged by `app/github-actions`, has no `push` run.
- Downloaded every workflow of the 24 caller repos. 38 of them run on a push to the default
  branch. None listens for `repository_dispatch` today, so the new event starts nothing by
  surprise.
- Read the REST docs for "Create a repository dispatch event": it needs "Contents" write.
- Added `notify` to the script, the red exit when the dispatch fails, and 14 cases with mutants.
- Read `gitleaks/gitleaks-action` at the commit `builtby` pins. It exits on any event other
  than `push`, `pull_request`, `workflow_dispatch` and `schedule`.
- Ran `builtby` `ci.yml` by hand on `main` (run 47533766351). All 7 check jobs passed and the
  promote job did nothing, because `production` already held that commit.
- Updated the workflow header, `docs/merge-when-clean.md` and the README.

## Decisions
- `repository_dispatch` from the job, not `gh workflow run`: no caller file changes and no new
  permission.
- One event per merge, sent before the next PR, so each merge commit gets its own run, as a
  push does.
- A failed dispatch turns the run red. A merge that no workflow ran on must not look green.
- The payload carries the merge commit, read after the merge. The event goes out without it
  when that read fails.
- The brief's example said `Quant_Backtest_Platform` had no CI on `main` from 2026-10-26 to
  2026-12-05. The repo had no workflow runs of any kind from 2026-10-30 to 2026-12-04, so that
  gap has another cause too. Only #199 shows the token rule.
