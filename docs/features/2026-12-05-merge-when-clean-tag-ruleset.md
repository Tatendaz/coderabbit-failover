# Feature: a tag ruleset holds the merge-when-clean tags

**Branch:** security/mwc-tag-ruleset
**Date:** 2026-12-05

## Summary
Only a repository admin can move or delete a `merge-when-clean-v*` tag. `docs/merge-when-clean.md`
describes the ruleset and has the release steps that go with it.

## Why
24 repos call the shared job at the moving tag `merge-when-clean-v1`, and the job holds a write
token in each of them. Whoever moves the tag changes what runs there. Until now nothing but
"only the owner can push" stood behind that. A workflow token with `contents: write` in this
repo could have moved the tag.

## What changed
- Ruleset `merge-when-clean tags` (id 28821428) on this repo: target tags
  `refs/tags/merge-when-clean-v*`, rules `deletion`, `update` and `non_fast_forward`, bypass for
  the repository admin role only. It is a repo setting, made with
  `gh api -X POST repos/Tatendaz/coderabbit-failover/rulesets`.
- `docs/merge-when-clean.md`: new part "The tag ruleset" (what it blocks, how to read it, how to
  make it again) and longer release steps (owner's login, the bypass line that the push prints,
  the check of both tags, the rollback command).

## Notes
Test with the probe tag `merge-when-clean-v0.0.0-probe`:

- The owner's login moved it and deleted it through the bypass.
- A workflow job with `contents: write` could not move it or delete it (run 47543602684). The
  same token created and deleted a tag outside the pattern.

The probe workflow lived on this branch for two commits and is gone. The real tags did not
change.

Not covered: a branch named `merge-when-clean-v1`. The ruleset is for tags.
