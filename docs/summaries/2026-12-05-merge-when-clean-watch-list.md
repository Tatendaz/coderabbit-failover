# Session: merge-when-clean v1.2.0 reads the Dependabot watch list

**Branch:** security/mwc-watch
**Date:** 2026-12-05

## Prompt
> Read the brief and do what it says. Goal: the shared merge job must never merge a watched
> Dependabot update, plus a branch ruleset for merge-when-clean-v*.

The brief gave two designs. A: take Dependabot out of the shared job, if dependabot-heal is
live. B: the job reads `.github/dependabot-watch` from the default branch and fails closed.

## Steps
- Checked heal: `launchctl print gui/<uid>/com.tatendaz.dependabot-heal` finds no service, and
  `~/Library/LaunchAgents` has no file for it. So design B.
- Read a real group PR to see where Dependabot writes names: the commit message's
  `updated-dependencies:` block, the "Updates" lines, the table, the title.
- Added the watch-list read, `watch_hits` and `dep_names` to the script, and the check in
  `check_pr` after the major-update check.
- Wrote 27 cases. Each has a mutant that it fails on. Ran the suite with bash 5.3 and with
  `/bin/bash` 3.2: 245 passed on both.
- Ran the v1.1.0 script and the new script on the real PR's data through the fake `gh`.
- Made the branch ruleset and tested it with a probe branch and a temporary workflow on its own
  branch. Deleted both.

## Decisions
- jq's `test`, not `grep -E`: heal matches with Python's `re`, and jq's engine reads `\d` and
  groups the same way. A line that jq cannot compile fails the check, and the job then merges
  no Dependabot PR.
- One check, at the first Dependabot PR, finds a bad regex. There is no separate check of the
  file at the start of the run, so every line of the script has a case that fails without it.
- A missing file means "no list", as with `.github/merge-hold-paths`. Any other read error
  stops the Dependabot merges and ends the run red, but lets owner PRs go on.
- The names come from every place Dependabot writes them, not from one. A source that reads
  too much holds a PR for a person. A source that reads too little would merge it.
- Version 1.2.0, not 1.1.1: the job reads a new file.
- The lockfile is not read. That check lives in dependabot-heal.
