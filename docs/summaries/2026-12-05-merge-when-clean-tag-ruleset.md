# Session: a tag ruleset holds the merge-when-clean tags

**Branch:** security/mwc-tag-ruleset
**Date:** 2026-12-05

## Prompt
> Item 3: yes. Add a tag ruleset on coderabbit-failover for refs/tags/merge-when-clean-v*:
> block deletion and non-fast-forward/update, with a bypass only for the repository admin
> role. That stops Actions tokens and deploy keys from moving the tag, while the owner's login
> can still release. Test that your own release step still works through the bypass. Write the
> release steps in the docs.

## Steps
- Saved the tag list, then made the ruleset with the REST API. GitHub answered
  `current_user_can_bypass: always`.
- As the owner: made the probe tag, moved it backwards and forwards with `git push --force`,
  and deleted it at the end. Each push printed "Bypassed rule violations".
- As a workflow: a temporary workflow on this branch ran with `contents: write` and tried to
  move and delete the probe tag through the API. GitHub refused both with HTTP 422. A control
  tag outside the pattern showed that the token could write.
- The first probe run stopped at the refused update, because `bash -e` ended the script. The
  second run used `set +e` and reached the delete.
- Compared the tag list again: no change.
- Wrote the docs and removed the probe workflow.

## Decisions
- The test used a probe tag, not `merge-when-clean-v1`. A move of the real tag is a release.
- The rules do not block the creation of a new tag. A new name changes nothing for a caller
  that pins `merge-when-clean-v1`, and a release makes a new version tag.
- The deploy key case is not tested. The repo has no deploy key.
