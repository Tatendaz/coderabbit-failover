# coderabbit-failover

A Claude Code skill for people who run many coding agents against CodeRabbit.

- **Budget ledger.** CodeRabbit rate-limits reviews per developer, across all repos. One
  ledger, shared by every session, books each review slot before it is spent.
- **Backup review.** When CodeRabbit is rate-limited or skips a PR, a reviewer on your Mac
  reviews the PR with Claude Code and [open-code-review](https://www.npmjs.com/package/@alibaba-group/open-code-review)
  and posts a `review-failover` commit status. A PR never waits for a review window.

I use it to let agents merge PRs on their own when CI is green and a real review passed
on the head commit.

## What's in it

| Path | What |
|---|---|
| `SKILL.md` | The rules the agent follows. |
| `scripts/coderabbit_budget.py` | The ledger: `run`, `check`, `record-limit`, `failover`, queue, `selftest`. |
| `scripts/coderabbit_status.py` | Reads a PR and says if CodeRabbit really reviewed the head. |
| `reviewer/local_reviewer.py` | The backup reviewer. |
| `tests/test_local_reviewer.py` | Offline tests for the reviewer's triggers, worker pool, locks and backoff. |
| `launchd/review-failover.plist.template` | Runs the reviewer every 3 minutes. |
| `.github/workflows/reusable-merge-when-clean.yml` | Shared job that merges a PR once it is clean. |
| `tests/merge_when_clean/test_merge_when_clean.py` | Runs that job's script against a fake `gh`. |

## Install the skill

```bash
git clone https://github.com/Tatendaz/coderabbit-failover ~/.claude/skills/coderabbit-failover
python3 ~/.claude/skills/coderabbit-failover/scripts/coderabbit_budget.py selftest
```

Needs Python 3.10+ and an authenticated `gh`.

## Set up the backup reviewer (macOS)

1. Install open-code-review where the reviewer finds it:

   ```bash
   mkdir -p ~/.review-failover/.tools && cd ~/.review-failover/.tools
   npm install @alibaba-group/open-code-review@1.12.9
   ```

2. Put a Claude Code token in the Keychain. It reviews on your subscription, not API credits.

   ```bash
   claude setup-token
   security add-generic-password -U -a "$USER" -s claude-code-oauth-token -w
   ```

3. Try it. Nothing is posted with `--dry-run`.

   ```bash
   REVIEW_FAILOVER_OWNER=<your-github-user> python3 reviewer/local_reviewer.py --dry-run
   ```

4. Run it every 3 minutes: fill in `launchd/review-failover.plist.template`, copy it to
   `~/Library/LaunchAgents/local.review-failover.plist`, then
   `launchctl load ~/Library/LaunchAgents/local.review-failover.plist`.

### Settings

| Env var | Default | What |
|---|---|---|
| `REVIEW_FAILOVER_OWNER` | (required) | GitHub user or org to watch. |
| `REVIEW_FAILOVER_HOME` | `~/.review-failover` | State, cache, tools. |
| `REVIEW_FAILOVER_KEYCHAIN` | `claude-code-oauth-token` | Keychain item with the token. |
| `REVIEW_FAILOVER_NOTIFY` | none | A command that takes one message. Called once per run for the PRs that failed 3 tries (it names the first few, then "+N more"). |
| `REVIEW_FAILOVER_CONCURRENCY` | `3` | Reviews that run at the same time (1 to 8). One per repo at a time. |
| `CODERABBIT_LEDGER_DIR` | `~/.claude/coderabbit` | Where the ledger lives. |

### What starts a backup review

- CodeRabbit posts a rate-limit comment on a PR.
- An owner, member or collaborator comments `/open-code-review` (what `budget failover` posts).
- CodeRabbit skips the PR: the latest `CodeRabbit` check run from the `coderabbitai` app on
  the PR's head commit ended `skipped`. It skips PRs from bots such as Dependabot, PRs that
  change only filtered files such as lockfiles, and PRs with no files to review. No comment
  is needed. This trigger leaves out drafts, fork PRs, and PRs whose description says
  `@coderabbitai ignore` (there you ask for the review yourself). A check run with that name
  from any other app does not count.

One review per head commit. A commit that has a `success` or `failure` verdict is not
reviewed again, whichever trigger asks. A new commit gets its own review.
`/open-code-review` still retries a commit whose review ended in `error` or died as `pending`.

It only covers repos you own that are not archived and not forks. Fork PRs are skipped.
It runs only while the Mac is awake, and catches up on wake.

Each backup review uses your Claude plan, so every Dependabot PR costs one review per head
commit. Parallel runs, retries, the read sandbox and the cost of the skip scan:
[docs/backup-reviewer.md](docs/backup-reviewer.md).

| Status | Meaning |
|---|---|
| `pending` | Review running. |
| `success` | No critical or high findings. |
| `failure` | Critical or high findings. Fix and push. |
| `error` | Failed 3 times. Comment `/open-code-review` to retry. |

## Merge when clean (reusable workflow)

Repos call `.github/workflows/reusable-merge-when-clean.yml` at the tag `merge-when-clean-v1`. It merges
a PR once CI is green, a real review ran on the head and no thread is open. After each merge it
sends a `repository_dispatch` event of type `merge-when-clean`, so workflows that listen for it run
on the default branch after the merge. The caller wakes it when a review, a status, a CI workflow
or an app's check run ends. It leaves a Dependabot update to a person when the repo's
`.github/dependabot-watch` names one of its packages. Caller example, release steps and tests:
[docs/merge-when-clean.md](docs/merge-when-clean.md).

## Limits

- The backup review is one model's opinion. It catches a lot, not everything.
- CodeRabbit's limit messages change. If one stops being detected, add it to `RATE_RE`.
- The backup review does not read lockfiles or generated files. On a lockfile-only PR its
  `success` means "nothing hand-written changed", not "the new versions are safe".

MIT license.
