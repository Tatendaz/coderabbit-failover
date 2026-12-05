# The backup reviewer: how it runs

Setup, settings and the list of triggers are in the [README](../README.md).

## Parallel runs and retries

Reviews run in parallel, up to `REVIEW_FAILOVER_CONCURRENCY`, but never two in one repo at
once, because they share that repo's cache clone. While reviews run, the reviewer polls again
every 2 minutes, so a new trigger is queued without waiting for the batch. If Claude reports
a usage or rate limit, new reviews wait until the limit resets (when it gives no time: 15
minutes, doubling each time, 6 hours at most). Those tries count as failures only after 24 hours. If a PR's head moves during its review, the
new head is reviewed 3 minutes later.

## The skip scan

On each poll, one GraphQL search reads every open PR of the owner, with the `CodeRabbit`
check runs of the `coderabbitai` app on each PR's last commit. It costs one call per 50 open
PRs (about 6 GraphQL points for 43 PRs, measured 2026-12-05). GraphQL has its own rate
bucket, apart from the REST calls of the comment triggers. If the scan fails, the reviewer
logs `skip scan failed` and tries again on the next poll. The comment triggers still run.

A skipped head is queued once. The reviewer keeps the head in its state file for 14 days,
then checks it again; a head that already has a `review-failover` status is not reviewed twice.

Known gap: a draft that turns ready keeps its old `skipped` check run until CodeRabbit posts
a new one. It can get a backup review in that gap.

## What a review can read

The reviewing Claude can read only the PR checkout, and run only `ocr delegate`,
`git diff`, `git show` and `git log`. Those commands run in Claude Code's sandbox: no
network, and no reads in your home folder except this PR's worktree (under `.worktrees/<repo>`), this
repo's cache clone and `.tools`. So a review can't read another review's worktree. Symlinks
in the PR are checked out as plain files. Its findings are posted publicly, so a prompt
hidden in PR code must not reach other files on the Mac.
