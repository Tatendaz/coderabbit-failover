# Merge when clean (reusable workflow)

`.github/workflows/reusable-merge-when-clean.yml` merges an open PR once it is clean on its head
commit: CI green, a real review on that commit, and no open thread. Its header lists what it
merges and what it skips. An optional `.github/merge-hold-paths` in the calling repo (one regex
per line) holds more paths for the owner. An optional `.github/dependabot-watch` (one regex per
line) holds Dependabot updates of the packages it names ("The watch list for Dependabot PRs").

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
  workflow_run:
    workflows: [CI, zizmor]    # every workflow that runs on a pull request; never this one
    types: [completed]
  check_run:
    types: [completed]
  workflow_dispatch: {}
permissions:
  contents: write
  pull-requests: write
  checks: read
  statuses: read
jobs:
  merge:
    if: >-
      (github.event_name != 'status' || github.event.state == 'success') &&
      (github.event_name != 'workflow_run' || github.event.workflow_run.conclusion == 'success') &&
      (github.event_name != 'check_run' || github.event.check_run.conclusion == 'success')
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
v1.1.0 it sends a `repository_dispatch` after each merge ("Run CI and deploys after a merge").
From v1.2.0 it leaves a Dependabot update of a watched package to a person ("The watch list for
Dependabot PRs").

## When the job wakes

| Event | What it covers |
|---|---|
| `status` | A commit status turns `success`: the backup review, Vercel, CodeRabbit's older status. |
| `pull_request_review` | A review is submitted. |
| `workflow_run` | A workflow that runs on pull requests ends with `success`: CI ends after the review. |
| `check_run` | A check run from an app ends with `success`: CodeRabbit's review ends after CI. |
| `schedule` | The net under the others. The cron asks for 48 runs a day. From 2026-12-01 to 2026-12-05 GitHub started 1 to 5 a day in these repos. |
| `workflow_dispatch` | By hand: `gh workflow run merge-when-clean.yml -R Tatendaz/<repo>`. |

An Actions job reports as a check run, and a check run sends no `status` event. GitHub also
sends no `check_run` event for the check runs of Actions jobs ("to prevent recursive
workflows", events docs). Before the `workflow_run` trigger, a PR whose CI ended after its
review waited for the schedule or for a run by hand.

`workflow_run` takes workflow names, not files. List every workflow of the repo that has a
`pull_request` trigger. Never list `Merge when clean`: a workflow that listens for its own
runs loops. A new pull-request workflow needs a new name in the list; until then the PR waits
for one of the other events.

A run that starts on a failed or cancelled run, or on a check run that is not `success`, ends
as `skipped` in the `if`. It uses no runner.

### zizmor and `workflow_run`

zizmor's `dangerous-triggers` audit flags `workflow_run` as high. The risk it names: the
started job holds a write token and secrets, also when a fork's pull request started the first
workflow, and many such jobs then run code or files from that pull request.

This job does not:

- The shared job is one inline script. It has no `uses:` step, so no checkout and no artifact
  download. It runs no `git` command.
- It reads 4 values from GitHub: the runner labels the caller passes, the token, the repo name
  and the owner name. It reads nothing from the event.
- The caller has no step of its own. Its `if` reads one field of the event, the conclusion,
  which GitHub sets.
- The event changes when the job runs, not what it does. On every event the job reads all open
  PRs through the API and applies the same rules. Anyone who can submit a review could already
  start it.

`tests/merge_when_clean/test_caller.py` checks the first three points on every run of
`Self-tests`.

Allow the one line in the calling repo's `.github/zizmor.yml`, by its line number:

```yaml
rules:
  dangerous-triggers:
    ignore:
      - merge-when-clean.yml:18    # the line that holds `workflow_run:` in that repo's file
```

Use the number from the repo's own file: `grep -n '^  workflow_run:' .github/workflows/merge-when-clean.yml`.
It is 18 in the 24 caller files today. They carry a header comment that the short example
above leaves out; in that example the line is 8.

Do not use an inline `# zizmor: ignore[dangerous-triggers]` comment. With zizmor 1.31.1 the
comment on the `workflow_run:` line also hid a `pull_request_target` trigger added to the same
file. The entry with a line number hid only the one line. When the line moves, zizmor fails
until the number is right.

The tag is a moving ref with write permissions in every caller. Anyone who can move it changes
what runs in all of them. Only the owner can push to this repo, and a tag ruleset lets only a
repository admin move or delete the tag ("The tag ruleset").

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

## The watch list for Dependabot PRs

The job merges Dependabot minor and patch updates. A repo can name packages that a person must
read first: `.github/dependabot-watch`, one regex per line. Lines that start with `#` and empty
lines do not count. Spaces around a line are cut. Good entries are the web server, sign-in and
token packages, database packages and packages that run a build script on install:

```text
# The web server, sign-in and tokens.
^next$
^jose$
# File storage.
^@aws-sdk/
```

dependabot-heal (`Tatendaz/dependabot-heal`) reads the same file. From v1.2.0 this job reads it
too. On 2026-12-05 heal had no launchd job on the owner's Mac, so this job was the only thing
that merged Dependabot PRs, and it merged them within seconds of green CI.

What the job does on each run:

1. It reads the file from the default branch, never from the PR. A PR cannot take a package off
   the list for itself.
2. For each Dependabot PR it collects every package name that Dependabot wrote:
   - `dependency-name:` lines in the commit messages (all commits of the PR),
   - ``Updates `name` from`` lines and the rows of a group's table, in the PR body and the commit
     messages,
   - each link on a line that starts with `Bumps`,
   - the title: `bump name from 1 to 2` and `Bump a and b`.
3. It tests each name against each line with jq's `test`. A match ends the check for that PR:
   `#211: skip (Dependabot update of a watched package: jose, next; a person merges these)`.

A run with no PR to check (no Dependabot PR and no owner PR that opted in) ends before it
reads the file, so it does not see a broken list. Nothing can merge in such a run.

The job never merges a PR that changes `.github/dependabot-watch`, also not one from the
owner's `security/` branch or with the `automerge` label. The owner merges those, so no PR can
take a package off the list and then merge by itself.

The watch list applies to Dependabot PRs only. The owner's `security/` and `automerge` PRs are
not checked against it. A repo with no file works as before, and the job does not read the
commits there.

The job does not merge a Dependabot PR when it cannot do the check:

| Case | What the job does | Run ends |
|---|---|---|
| The file is missing (HTTP 404) | No watch list. Dependabot PRs merge as before. | green |
| The file cannot be read (any other error) | Merges no Dependabot PR. Owner PRs go on. | red |
| A line is a bad regex | Merges no Dependabot PR. Owner PRs go on. Found at the start of each run that has a PR to check, also when none of them is a Dependabot PR. | red |
| jq fails on the check of one PR | Does not merge that PR. | green |
| The commits of a PR cannot be read | Does not merge that PR. | red |
| No package name can be read from a PR | Does not merge that PR. | green |

Limits:

- **The job reads names, not lockfiles.** A watched package that moves only in the lockfile,
  pulled up by the update of another package, is not seen. dependabot-heal compares the
  lockfile at the PR head with the merge base and catches that case. Until heal runs, keep
  such packages safe another way: pnpm's `minimumReleaseAge` and `allowBuilds`.
- **A commit that a person adds to a Dependabot PR is not checked.** The names come from what
  Dependabot wrote.
- **Regex dialect.** jq uses Oniguruma and heal uses Python's `re`. Both read anchors, classes,
  groups and `\d` the same way. Keep lines simple: `^name$` or `^@scope/`. A line that jq
  cannot compile stops the Dependabot merges, as in the table.

Checked on 2026-12-05 with the title, body and commit of a real group PR (22 updates, private
repo) and that repo's own list of 13 lines. The test harness's fake `gh` served them to the
script with CI and review green and no label. The v1.1.0 script called `gh pr merge`. The
v1.2.0 script named the 7 watched packages in its `skip` line and made no merge call.

## The tag ruleset

A ruleset on this repo holds the tags. Its name is `merge-when-clean tags`, its id is 28821428,
and it is active since 2026-12-05.

| Field | Value |
|---|---|
| Target | tags that match `refs/tags/merge-when-clean-v*` |
| Rules | `deletion` (no delete), `update` (no move), `non_fast_forward` (no force push) |
| Bypass | the repository admin role, always |

| Who | Create a new tag | Move or delete a tag |
|---|---|---|
| The owner's login (admin) | yes | yes, through the bypass |
| A workflow's `GITHUB_TOKEN` with `contents: write` | yes | no |
| A deploy key with write access, or a collaborator with write access below admin | yes | no |
| A read-only deploy key, token or collaborator | no | no |

Callers pin `merge-when-clean-v1`. A new tag with another name changes nothing for them; only
a move of that tag does, and that now needs an admin.

Tested on 2026-12-05 with a probe tag, `merge-when-clean-v0.0.0-probe`:

- The owner's login moved it twice with `git push --force`, once backwards, and then deleted
  it. GitHub printed `Bypassed rule violations for refs/tags/merge-when-clean-v0.0.0-probe:`
  with `- Cannot update this protected ref.` for the move and `- Cannot delete this tag` for
  the delete.
- A workflow job with `contents: write` could not
  (run [47543602684](https://github.com/Tatendaz/coderabbit-failover/actions/runs/47543602684)).
  The update failed with `Repository rule violations found: Cannot update this protected ref.
  (HTTP 422)` and the delete with `Cannot delete this tag (HTTP 422)`. The same token created
  and deleted a tag outside the pattern, so it did hold write access.
- The real tags were not touched. `git ls-remote --tags origin 'merge-when-clean*'` gave the
  same 10 lines before and after.
- A deploy key and a collaborator below admin were not tested. The repo has neither. The rule
  covers them because the bypass list holds the admin role and nothing else.

Read the ruleset. The command finds it by name, because a ruleset that is made again gets a
new id:

```bash
id=$(gh api repos/Tatendaz/coderabbit-failover/rulesets --jq '.[] | select(.name=="merge-when-clean tags") | .id')
gh api "repos/Tatendaz/coderabbit-failover/rulesets/$id" \
  --jq '{id, name, enforcement, include: .conditions.ref_name.include, rules: [.rules[].type], bypass_actors}'
```

Make it again if it is gone (`actor_id` 5 is the admin role). Then change the id in this file:

```bash
gh api -X POST repos/Tatendaz/coderabbit-failover/rulesets --input - <<'JSON'
{
  "name": "merge-when-clean tags",
  "target": "tag",
  "enforcement": "active",
  "bypass_actors": [{ "actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always" }],
  "conditions": { "ref_name": { "include": ["refs/tags/merge-when-clean-v*"], "exclude": [] } },
  "rules": [{ "type": "deletion" }, { "type": "non_fast_forward" }, { "type": "update" }]
}
JSON
```

The ruleset covers tags only. A second ruleset covers branches with the same names.

## The branch ruleset

A branch named `merge-when-clean-v1` would sit next to the tag of the same name. zizmor's
online `ref-confusion` audit flags a `uses:` ref that is both a tag and a branch. Which of the
two GitHub then runs for `uses: ...@merge-when-clean-v1` was not tested. The ruleset removes
the question: nobody but an admin can make such a branch.

Its name is `merge-when-clean branches`, its id is 28827275, and it is active since 2026-12-05.

| Field | Value |
|---|---|
| Target | branches that match `refs/heads/merge-when-clean-v*` |
| Rules | `creation` (no new branch), `update` (no push), `deletion` (no delete), `non_fast_forward` (no force push) |
| Bypass | the repository admin role, always |

No such branch exists, and none is needed. `git ls-remote --heads origin 'merge-when-clean*'`
prints nothing.

Tested on 2026-12-05 with a probe branch, `merge-when-clean-v0.0.0-probe`:

- The owner's login created it, moved it forward, forced it back and deleted it. GitHub printed
  `Bypassed rule violations for refs/heads/merge-when-clean-v0.0.0-probe:` with `- Cannot
  update this protected ref.`, `- Cannot force-push to this branch` and `- Cannot delete this
  branch`. For the create it printed `- Cannot create ref due to creations being restricted.`
  and made the branch.
- A workflow job with `contents: write` could not
  (run [47554542256](https://github.com/Tatendaz/coderabbit-failover/actions/runs/47554542256)).
  The create of `merge-when-clean-v0.0.0-probe2` failed with `Reference update failed (HTTP
  422)`, the update with `Repository rule violations found: Cannot update this protected ref.
  (HTTP 422)`, and the delete with `Cannot delete this branch (HTTP 422)`. The same token
  created and deleted a branch outside the pattern, so it did hold write access.
- Both probe branches are gone, and the 10 tag lines of `git ls-remote --tags origin
  'merge-when-clean*'` did not change.
- A deploy key and a collaborator below admin were not tested. The repo has neither.

Read it, or make it again if it is gone. Then change the id in this file:

```bash
id=$(gh api repos/Tatendaz/coderabbit-failover/rulesets --jq '.[] | select(.name=="merge-when-clean branches") | .id')
gh api "repos/Tatendaz/coderabbit-failover/rulesets/$id" \
  --jq '{id, name, enforcement, include: .conditions.ref_name.include, rules: [.rules[].type], bypass_actors}'

gh api -X POST repos/Tatendaz/coderabbit-failover/rulesets --input - <<'JSON'
{
  "name": "merge-when-clean branches",
  "target": "branch",
  "enforcement": "active",
  "bypass_actors": [{ "actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always" }],
  "conditions": { "ref_name": { "include": ["refs/heads/merge-when-clean-v*"], "exclude": [] } },
  "rules": [{ "type": "creation" }, { "type": "update" }, { "type": "deletion" }, { "type": "non_fast_forward" }]
}
JSON
```

## Release a fix

Each fix is one merge and one tag move. Every caller picks it up on its next run.

1. Change the workflow and its tests in one PR. CI must be green and the PR reviewed. The
   job never merges a PR that touches this file, so the owner merges it.
2. Tag the merge commit with the next version, then move the major tag to it. Do this with
   the owner's login. The tag ruleset refuses the move from any other actor.

   ```bash
   gh auth status                     # must be the owner's login
   new=merge-when-clean-v1.3.0        # the next version; change it
   git fetch origin --tags --force && git switch main && git pull --ff-only &&
     sha=$(git rev-parse HEAD) &&
     git tag -a "$new" -m "$new: <what changed>" "$sha" &&
     git tag -f -a merge-when-clean-v1 -m "merge-when-clean v1 (moving major tag)" "$sha" &&
     git push origin "$new" &&
     git push --force origin merge-when-clean-v1
   ```

   `sha` is the merge commit of the fix. The commands are one chain: when a step fails, the
   steps after it do not run, so a stale local tag is never pushed. The last push prints `Bypassed rule violations for refs/tags/merge-when-clean-v1: - Cannot
   update this protected ref.` That line means the bypass worked. A push that ends with
   `! [remote rejected]` did not move the tag: the login is not an admin of this repo.

3. Check that both tags point to the merge commit. Run this in the shell of step 2: it uses
   `$new` and `$sha`, and stops when one is not set.

   ```bash
   : "${new:?}" "${sha:?}"
   git ls-remote --tags origin 'merge-when-clean-v1*' |
     grep -F -e "refs/tags/merge-when-clean-v1^{}" -e "refs/tags/$new^{}" |
     awk -v s="$sha" '{print} $1!=s{bad=1} END{exit (NR==2 && !bad) ? 0 : 1}' &&
     echo "both tags point to $sha"
   ```

   No last line means a tag is missing or points to another commit.

4. Check one repo: `gh workflow run merge-when-clean.yml -R Tatendaz/<repo>`, then read the
   run log.

A version tag (`merge-when-clean-v1.x.y`) never moves. A wrong one stays, and the fix gets
the next number.

To roll back, move `merge-when-clean-v1` back to the commit of the version before the bad one
and push it with `--force`, again with the owner's login. `v1.1.0` below is an example: put in
the version that was live before the release you undo.

```bash
prev=merge-when-clean-v1.1.0       # example; the version before the bad one
git fetch origin --tags --force &&
  git tag -f -a merge-when-clean-v1 -m "merge-when-clean v1 (moving major tag)" "$prev^{commit}" &&
  git push --force origin merge-when-clean-v1
```

The fetch brings the version tag into the checkout, and the push runs only when the local tag
moved.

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
sent. A fake `sleep` on PATH returns at once and logs the call. The watch-list cases serve
`.github/dependabot-watch` and each PR's commit messages through the same fake.
