# Merge when clean (reusable workflow)

`.github/workflows/reusable-merge-when-clean.yml` merges an open PR once it is clean on its head
commit: CI green, a real review on that commit, and no open thread. Its header lists what it
merges and what it skips. An optional `.github/merge-hold-paths` in the calling repo (one regex
per line) holds more paths for the owner.

## What counts as a review

One of these, on the PR's head commit:

- CodeRabbit's check run. It must be named `CodeRabbit`, come from the CodeRabbit app (slug
  `coderabbitai`, app id 347564), be `completed` with conclusion `success`, and have a summary
  that starts `Result: Success - Review completed`. The job reads the latest such run.
- CodeRabbit's older commit status: context `CodeRabbit`, state `success`, creator
  `coderabbitai[bot]`, description containing `Review completed`.
- The owner's backup review: commit status `review-failover` = `success`, posted by the owner.

These are not a review:

- A CodeRabbit check run that ended `skipped` or `neutral`. CodeRabbit skips lockfile-only PRs
  ("Path filters excluded 1 file from this review") and bot authors ("Review skipped: bot user
  not eligible for review"). Such a run is a green check, so CI stays green, but the PR waits
  for the backup review.
- A `success` run whose summary does not start with the "Review completed" result line.
- A check run named `CodeRabbit` from another app. A PR workflow can create a check run with
  any name through `GITHUB_TOKEN`. That run belongs to the `github-actions` app, so the job
  reads it as a CI check and never as a review. It blocks the merge when it is not green.

The job keeps the latest check run per name and app. A green run from one app cannot hide a red
or running one with the same name from another app.

CodeRabbit's check run is also not CI. A commit with that run and nothing else gets
"no CI checks on this commit yet".

The app id comes from `gh api apps/coderabbitai --jq .id`. GitHub never reuses an app id.

## Call it from a repo

`.github/workflows/merge-when-clean.yml`:

```yaml
name: Merge when clean
on:
  schedule:
    - cron: '23,53 * * * *'
  status: {}
  pull_request_review:
    types: [submitted]
  workflow_dispatch: {}
permissions:
  contents: write
  pull-requests: write
  checks: read
  statuses: read
jobs:
  merge:
    if: github.event_name != 'status' || github.event.state == 'success'
    uses: Tatendaz/coderabbit-failover/.github/workflows/reusable-merge-when-clean.yml@merge-when-clean-v1
    # Private repos on self-hosted runners:
    # with:
    #   runs-on: '["self-hosted","macOS","ARM64"]'
```

Do not add a `merge-when-clean` concurrency group to the caller. The shared job holds that
group, and two holders of one group deadlock.

The caller pins the moving major tag `merge-when-clean-v1`, not a sha. With a sha pin, every fix
would need one Dependabot PR per repo. Those PRs change a workflow file, which `GITHUB_TOKEN`
cannot merge, so a person would merge each one. The tag lives in this repo, so only people with
write access here can move it. Third-party actions stay pinned to a sha.

zizmor's `unpinned-uses` audit wants a sha by default. Allow a tag pin for this one workflow path
in the calling repo's `.github/zizmor.yml`:

```yaml
rules:
  unpinned-uses:
    config:
      policies:
        "Tatendaz/coderabbit-failover/.github/workflows/reusable-merge-when-clean.yml": ref-pin
```

Other paths in this repo, and every other `uses:`, still fall under zizmor's implicit
`"*": hash-pin`. From v1.0.1 the shared job never merges a PR that touches the zizmor
config; the owner merges those. From v1.0.2 it counts CodeRabbit's check-run review. From
v1.1.0 it sends a `repository_dispatch` after each merge (next section).

The tag is a moving ref with write permissions in every caller. Anyone who can move it changes
what runs in all of them. Only the owner can push to this repo. A tag ruleset that blocks
updates and deletes of `merge-when-clean-v*` for everyone but the owner would make that explicit.

## Run CI and deploys after a merge

The job merges with `GITHUB_TOKEN`. GitHub starts no workflow from an event that this token
made, so a workflow with `on: push` does not run on the merge commit: no CI on the default
branch and no deploy. GitHub's docs name two exceptions, `workflow_dispatch` and
`repository_dispatch` ("Triggering a workflow from a workflow"). Example of the gap: the job
merged `Quant_Backtest_Platform` #199 on 2026-12-05, and the merge commit `8cb42e3` got no `CI`
run and no `Scan` run.

From v1.1.0 the job sends one `repository_dispatch` event after each merge, before it looks at
the next PR. The call is `POST /repos/{owner}/{repo}/dispatches`. It needs `contents: write`,
which every caller already grants, so the caller file does not change.

A workflow that must run after a merge listens for the event type:

```yaml
on:
  push:
    branches: [main]
  pull_request:
  repository_dispatch:
    types: [merge-when-clean]
```

What the workflow sees:

| Value | After a merge by the job | After a push |
|---|---|---|
| `github.event_name` | `repository_dispatch` | `push` |
| `github.ref` | the default branch (`refs/heads/main`) | the pushed branch |
| `github.sha` | the newest commit on the default branch when the event arrives | the pushed commit |
| `github.event.client_payload` | `pr`, `sha`, `head_sha`, `base` | not set |

`github.sha` is the merge commit in the usual case: the job sends the event right after the
merge. A commit that lands on the default branch in between makes `github.sha` that later
commit, and the run then covers both. `client_payload.sha` is always the merge commit and
`head_sha` is the PR's last commit. `sha` is `""` when the job could not read the merge commit;
the event still goes out. A workflow that must test the merge commit itself checks it out:

```yaml
- uses: actions/checkout@<sha>
  with:
    ref: ${{ github.event.client_payload.sha || github.sha }}
```

Do not put a payload value in a `run:` line. Pass it through `env:`.

Check three things when you add the trigger:

- **Jobs with `if: github.event_name == 'push'`.** They skip on this event. Add
  `|| github.event_name == 'repository_dispatch'` where the job must run after a merge.
- **`paths:` filters.** They apply to `push` and `pull_request` only. A workflow with the new
  trigger runs after every merge by the job, whatever the merge changed.
- **Actions that read the event.** `gitleaks/gitleaks-action` v3.0.0 stops with "The
  [repository_dispatch] event is not yet supported". For such a workflow, add a small relay
  workflow that listens for the event and starts the real one with `gh workflow run` (needs
  `actions: write`). `Tatendaz/builtby` does this.

A repo with no listener ignores the event. Nothing else changes for it.

The job tries the dispatch 3 times, 5 seconds apart. When all 3 fail, the PR stays merged, the
log says `merged, but the repository_dispatch failed 3 times`, the other PRs are still
checked, and the run ends red. Then start the workflows by hand:
`gh workflow run <file> -R Tatendaz/<repo>` for one with `workflow_dispatch`, or send the
event again:

```bash
gh api -X POST repos/Tatendaz/<repo>/dispatches -f event_type=merge-when-clean
```

Anyone who can push to the repo can send this event. It starts the default branch's own copy
of each workflow on the default branch's own code, the same as a push to that branch does.

## Release a fix

Each fix is one merge and one tag move. Every caller picks it up on its next run.

1. Change the workflow and its tests in one PR. CI must be green and the PR reviewed. The
   job never merges a PR that touches this file, so the owner merges it.
2. Tag the merge commit with the next version, then move the major tag to it:

   ```bash
   git fetch origin && git switch main && git pull --ff-only
   sha=$(git rev-parse HEAD)          # the merge commit of the fix
   git tag -a merge-when-clean-v1.1.0 -m "merge-when-clean v1.1.0: <what changed>" "$sha"
   git tag -f -a merge-when-clean-v1 -m "merge-when-clean v1 (moving major tag)" "$sha"
   git push origin merge-when-clean-v1.1.0
   git push --force origin merge-when-clean-v1
   ```

3. Check one repo: `gh workflow run merge-when-clean.yml -R Tatendaz/<repo>`, then read the
   run log.

To roll back, move `merge-when-clean-v1` back to the previous `merge-when-clean-v1.x.y` commit
and push it with `--force`.

A change that callers must act on (a new required input, other permissions, other triggers)
gets a new major tag, `merge-when-clean-v2`. Callers move to it in their own PRs.

## Tests

```bash
pip install --require-hashes -r tests/merge_when_clean/requirements.txt
python -m pytest tests/merge_when_clean
```

Each case extracts the `run:` script from the workflow, puts a fake `gh`
(`tests/merge_when_clean/fake_gh.py`) first on PATH, and runs the script with
`bash --noprofile --norc -e -o pipefail`, the way GitHub runs `shell: bash`. Each case also has
a mutant, a small break in the script, and `test_case_catches_mutant` checks that the case fails
on it. Set `MWC_BASH=/bin/bash` to run the cases with another bash. They run in the `Self-tests`
workflow on Ubuntu and macOS.

The fake `gh` logs the body of each `--input -` call, so a case can read the dispatch the script
sent. A fake `sleep` on PATH returns at once and logs the call.
