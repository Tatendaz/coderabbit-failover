# Feature: merge-when-clean v1.2.0 reads the Dependabot watch list

**Branch:** security/mwc-watch
**Date:** 2026-12-05

## Summary
The shared merge job no longer merges a Dependabot PR that updates a package on the repo's
watch list, `.github/dependabot-watch`. A branch ruleset now holds the branch names
`merge-when-clean-v*`, next to the tag ruleset.

## Why
The watch list names packages that a person must read before they merge: sign-in, tokens, the
database, packages that run a build script. dependabot-heal honours the list, but on 2026-12-05
heal had no launchd job on the owner's Mac. The shared job merged Dependabot minor and patch
updates and did not read the list. Since the callers wake on `workflow_run`, it merged them
about 10 seconds after CI ended, and one caller deploys to production after a merge. A group PR
with 22 updates, 7 of them watched, was stopped by hand with a `needs-owner` label.

## What changed
- `.github/workflows/reusable-merge-when-clean.yml`: reads `.github/dependabot-watch` from the
  default branch on each run. For a Dependabot PR it collects the package names from the commit
  messages (`dependency-name:`), the "Updates" lines, the group table, the "Bumps" links and
  the title, and tests each name against each line with jq. A match skips the PR.
- Fail closed. A file that cannot be read, or a line that is a bad regex, stops the Dependabot
  merges of the run and turns it red. Owner PRs still merge. A PR with no readable name, or
  with commits that cannot be read, is not merged.
- A repo with no watch file works as before, with one more API call per run.
- The job tries every line of the list once when it has read the file, so a bad regex shows
  in a run that checks only owner PRs too. A run with no PR to check ends before the read. The check of a PR lets it go on only when jq answers
  "no match". A jq that fails prints nothing, and the PR is then not merged.
- `.github/dependabot-watch` is now a protected path, like `.github/merge-hold-paths`: the
  job never merges a PR that changes it.
- `tests/merge_when_clean/test_merge_when_clean.py`: 30 new cases, each with a mutant
  (251 tests in all). The fake `gh` serves the watch file and each PR's commits.
- Ruleset `merge-when-clean branches` (id 28827275): target `refs/heads/merge-when-clean-v*`,
  rules `creation`, `update`, `deletion`, `non_fast_forward`, bypass for the repository admin
  role only. It is a repo setting.
- `docs/merge-when-clean.md`: new parts "The watch list for Dependabot PRs" and "The branch
  ruleset".

## Notes
- Not covered: a watched package that moves only in the lockfile, pulled up by another
  package's update. The job reads names, not lockfiles. dependabot-heal reads lockfiles.
- Not covered: a commit that a person adds to a Dependabot PR.
- Design A (take Dependabot out of this job and leave it to dependabot-heal) was not used,
  because heal is not running. It stays the plan for the release after heal is live.
- Proof with real data: the title, body and commit of the real group PR, served by the fake
  `gh` with CI and review green and no label. The v1.1.0 script merged it. The v1.2.0 script
  skipped it and named the 7 watched packages.
- Branch ruleset test: the owner's login created, moved, forced and deleted the probe branch
  `merge-when-clean-v0.0.0-probe` through the bypass. A workflow job with `contents: write`
  could not create, move or delete one (run 47554542256), and the same token created and
  deleted a branch outside the pattern.
