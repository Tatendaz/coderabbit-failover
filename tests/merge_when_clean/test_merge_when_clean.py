"""Tests for .github/workflows/reusable-merge-when-clean.yml.

Each case pulls the `run:` script out of the workflow, puts a fake `gh` (fake_gh.py)
first on PATH, and runs the script the way GitHub runs `shell: bash`:
`bash --noprofile --norc -e -o pipefail`. Set MWC_BASH to try another bash.

Every case also names one small break in the script (a mutant). test_case_catches_mutant
applies it and checks the case then fails, so a case that cannot fail is caught.

A fake `sleep` is on PATH too. It logs the call and returns at once, so the wait between
two dispatch tries costs no time.
"""
import json
import re
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
WORKFLOW = ROOT / ".github/workflows/reusable-merge-when-clean.yml"
FAKE_GH = HERE / "fake_gh.py"
REPO = "Tatendaz/demo"
OWNER = "Tatendaz"


def extract_script(text):
    """The block scalar under `run: |` of the "Merge every clean PR" step."""
    lines = text.splitlines()
    step = next(i for i, l in enumerate(lines) if l.strip() == "- name: Merge every clean PR")
    start = next(i for i in range(step, len(lines)) if lines[i].strip() == "run: |")
    indent, body = None, []
    for line in lines[start + 1:]:
        if not line.strip():
            body.append("")
            continue
        ind = len(line) - len(line.lstrip())
        if indent is None:
            indent = ind
        if ind < indent:
            break
        body.append(line[indent:])
    return "\n".join(body).rstrip("\n") + "\n"


SCRIPT = extract_script(WORKFLOW.read_text())


# ---------- fixtures: one repo, a few PRs, all clean unless a case changes them ----------

def make_pr(number, **kw):
    pr = {
        "number": number,
        "author": OWNER,
        "ref": f"security/fix-{number}",
        "fork": False,
        "draft": False,
        "labels": [],
        "title": f"security: fix {number}",
        "body": "",
        "sha": f"{number:040x}",
        "mergeable_state": "clean",
        "files": [["README.md", ""]],
        "changed_files": None,  # None = len(files)
        "checks": [check("CI")],
        "statuses": [status("CodeRabbit", "success", "coderabbitai[bot]", "Review completed")],
        "commits": [],  # commit messages, oldest first
        "decision": None,
        "opinions": [],
        "threads": [],
        "threads_more": False,
    }
    pr.update(kw)
    return pr


def check(name, status_="completed", conclusion="success", started="2026-10-26T10:00:00Z"):
    return {"name": name, "status": status_, "conclusion": conclusion, "started_at": started}


CR_APP = {"id": 347564, "slug": "coderabbitai"}
ACTIONS_APP = {"id": 15368, "slug": "github-actions"}
CR_REVIEWED = ("Result: Success - Review completed\nRun ID: `636ad464`\n"
               "CodeRabbit Review: [Open CodeRabbit Review](https://app.coderabbit.ai/x)\n\n"
               "| Step | Status | Time |\n| --- | --- | --- |\n| Publish review results | Completed | 9s |")
CR_PATH_FILTERS = "Path filters excluded 1 file from this review"
CR_BOT_AUTHOR = "Review skipped: bot user not eligible for review"


def cr_check(conclusion="success", summary=CR_REVIEWED, title="Finished", app=None,
             status_="completed", started="2026-10-26T10:05:00Z"):
    """CodeRabbit's check run, as the API returns it on a reviewed commit."""
    c = check("CodeRabbit", status_, conclusion, started)
    c["app"] = dict(CR_APP if app is None else app)
    c["output"] = {"title": title, "summary": summary}
    return c


def cr_skipped(reason):
    return cr_check("skipped", f"Result: Skipped - {reason}", title=reason)


def check_run_pr(number, *cr_runs, **kw):
    """A PR whose only review signal is the given CodeRabbit check run(s): no commit status."""
    return make_pr(number, statuses=[], checks=[check("CI")] + list(cr_runs), **kw)


def status(context, state, login, description="", created="2026-10-26T10:00:00Z"):
    return {"context": context, "state": state, "creator": {"login": login},
            "description": description, "created_at": created}


DISPATCHES = f"repos/{REPO}/dispatches"


def merge_sha(number):
    """The merge commit GitHub makes for PR `number`: never the same as its head commit."""
    return f"{number:039x}f"


def dependabot_pr(number, title, body, **kw):
    return make_pr(number, author="dependabot[bot]", ref=f"dependabot/npm_and_yarn/x-{number}",
                   title=title, body=body, **kw)


WATCH_FILE = f"repos/{REPO}/contents/.github/dependabot-watch"


def dep_commit(*names):
    """A Dependabot commit message. It names each package in its `updated-dependencies:` block,
    and puts a name that starts with `@` in double quotes, as Dependabot's YAML does."""
    lines = ["Bump some packages", "", "---", "updated-dependencies:"]
    for n in names:
        shown = f'"{n}"' if n.startswith("@") else n
        lines += [f"- dependency-name: {shown}", "  dependency-version: 1.2.4",
                  "  dependency-type: direct:production", "  update-type: version-update:semver-patch"]
    return "\n".join(lines + ["...", "", "Signed-off-by: dependabot[bot] <support@github.com>"])


def routes_for(prs, hold=None, overrides=None, watch=None):
    """hold, watch: None = file missing (404), a string = its content, a dict = a raw route."""
    r = {f"repos/{REPO}": {"json": {"default_branch": "main"}}}
    r[DISPATCHES] = {"raw": ""}  # GitHub answers 204 with no body
    r[f"repos/{REPO}/pulls"] = {"pages": [[{
        "number": p["number"],
        "draft": p["draft"],
        "user": {"login": p["author"]},
        "head": {"ref": p["ref"], "repo": {"full_name": "someone/fork" if p["fork"] else REPO}},
        "labels": [{"name": n} for n in p["labels"]],
    } for p in prs]]}
    if hold is None:
        r[f"repos/{REPO}/contents/.github/merge-hold-paths"] = {"error": "gh: Not Found (HTTP 404)"}
    elif isinstance(hold, dict):
        r[f"repos/{REPO}/contents/.github/merge-hold-paths"] = hold
    else:
        r[f"repos/{REPO}/contents/.github/merge-hold-paths"] = {"raw": hold}
    if watch is None:
        r[WATCH_FILE] = {"error": "gh: Not Found (HTTP 404)"}
    elif isinstance(watch, dict):
        r[WATCH_FILE] = watch
    else:
        r[WATCH_FILE] = {"raw": watch}
    for p in prs:
        n, sha = p["number"], p["sha"]
        changed = len(p["files"]) if p["changed_files"] is None else p["changed_files"]
        r[f"repos/{REPO}/pulls/{n}"] = {"json": {
            "number": n, "title": p["title"], "body": p["body"], "user": {"login": p["author"]},
            "labels": [{"name": l} for l in p["labels"]], "head": {"sha": sha},
            "changed_files": changed, "mergeable_state": p["mergeable_state"]}}
        r[f"repos/{REPO}/pulls/{n}/files"] = {"pages": [[
            {"filename": f, "previous_filename": prev or None} for f, prev in p["files"]]]}
        # Two check runs per page, so a read without --paginate misses some.
        pages = [p["checks"][i:i + 2] for i in range(0, len(p["checks"]), 2)] or [[]]
        r[f"repos/{REPO}/commits/{sha}/check-runs"] = {"pages": [
            {"total_count": len(p["checks"]), "check_runs": page} for page in pages]}
        r[f"repos/{REPO}/commits/{sha}/statuses"] = {"pages": [p["statuses"]]}
        # Two commits per page, so a read without --paginate misses some.
        r[f"repos/{REPO}/pulls/{n}/commits"] = {"pages": [
            [{"commit": {"message": m}} for m in p["commits"][i:i + 2]]
            for i in range(0, len(p["commits"]), 2)] or [[]]}
        r[f"merge:{n}"] = {}
        # What the script reads once the PR is merged: the merge commit, for the dispatch payload.
        r[f"after-merge:repos/{REPO}/pulls/{n}"] = {"json": {
            "number": n, "merged": True, "merge_commit_sha": merge_sha(n)}}
        r[f"graphql:{n}"] = {"json": {"data": {"repository": {"pullRequest": {
            "reviewDecision": p["decision"],
            "latestOpinionatedReviews": {"nodes": [{"state": s} for s in p["opinions"]]},
            "reviewThreads": {"pageInfo": {"hasNextPage": p["threads_more"]},
                              "nodes": [{"isResolved": t} for t in p["threads"]]}}}}}}
    r.update(overrides or {})
    return r


class Result:
    def __init__(self, rc, out, calls):
        self.rc, self.out, self.calls = rc, out, calls
        self.merged = [int(c[2]) for c in calls if c[:2] == ["pr", "merge"]]
        self.merge_calls = [c for c in calls if c[:2] == ["pr", "merge"]]
        # Every `gh api -X POST repos/<repo>/dispatches --input -`, as the JSON body it sent.
        self.dispatch_calls = [c for c in calls if c[:1] == ["api"] and DISPATCHES in c]
        self.dispatches = [json.loads(c[c.index("<<<") + 1]) for c in self.dispatch_calls]
        self.sleeps = [c[1] for c in calls if c[:1] == ["sleep"]]
        # Every read of a PR's commit list: `gh api --paginate repos/<repo>/pulls/<n>/commits...`.
        self.commit_reads = [c for c in calls if c[:1] == ["api"]
                             and any("/pulls/" in a and "/commits" in a for a in c)]
        # "merge 5", "dispatch 5", ... in the order the script made the calls.
        self.order = [f"merge {c[2]}" if c[:2] == ["pr", "merge"]
                      else f"dispatch {json.loads(c[c.index('<<<') + 1])['client_payload']['pr']}"
                      for c in calls if c[:2] == ["pr", "merge"] or (c[:1] == ["api"] and DISPATCHES in c)]

    def __repr__(self):
        return f"rc={self.rc} merged={self.merged} dispatches={self.dispatches}\n{self.out}"


class Runner:
    def __init__(self, tmp_path, script):
        self.tmp = tmp_path
        self.script = tmp_path / "merge.sh"
        self.script.write_text(script)
        bindir = tmp_path / "bin"
        bindir.mkdir()
        gh = bindir / "gh"
        gh.write_text(f'#!/bin/sh\nexec python3 "{FAKE_GH}" "$@"\n')
        gh.chmod(0o755)
        sleep = bindir / "sleep"
        sleep.write_text('#!/bin/sh\nprintf \'["sleep","%s"]\\n\' "$1" >> "$FAKE_GH_LOG"\n')
        sleep.chmod(0o755)
        self.bindir = bindir

    def __call__(self, prs, hold=None, overrides=None, watch=None, jq_fails_on=None):
        """jq_fails_on: a package name. The watch check that reads it gets a jq that prints nothing
        and exits 5, as a crashed jq does. Every other jq call runs the real jq."""
        routes = self.tmp / "routes.json"
        log = self.tmp / "calls.log"
        if jq_fails_on:
            jq = self.bindir / "jq"
            jq.write_text(f"""#!/bin/sh
case " $* " in *" pats "*)
  in=$(cat)
  case "$in" in *"$FAKE_JQ_FAIL"*) exit 5;; esac
  printf '%s\\n' "$in" | "{shutil.which("jq")}" "$@"
  exit $?;;
esac
exec "{shutil.which("jq")}" "$@"
""")
            jq.chmod(0o755)
        routes.write_text(json.dumps(routes_for(prs, hold, overrides, watch)))
        log.write_text("")
        env = dict(os.environ, PATH=f"{self.bindir}:{os.environ['PATH']}", REPO=REPO, OWNER=OWNER,
                   GH_TOKEN="fake", FAKE_GH_ROUTES=str(routes), FAKE_GH_LOG=str(log),
                   FAKE_JQ_FAIL=jq_fails_on or "")
        bash = os.environ.get("MWC_BASH", "bash")
        p = subprocess.run([bash, "--noprofile", "--norc", "-e", "-o", "pipefail", str(self.script)],
                           env=env, capture_output=True, text=True, timeout=60)
        calls = [json.loads(l) for l in log.read_text().splitlines() if l]
        return Result(p.returncode, p.stdout + p.stderr, calls)


# ---------- cases ----------

CASES = {}


def case(old, new):
    """Register a case and the mutant (replace `old` with `new` in the script) it must catch."""
    def deco(fn):
        CASES[fn.__name__] = (fn, old, new)
        return fn
    return deco


def assert_not_merged(r, rc=0, says=None):
    assert r.rc == rc, r
    assert r.merged == [], r
    if says:
        assert says in r.out, r


# The happy path

@case('gh pr merge "$pr" --repo', 'echo gh pr merge "$pr" --repo')
def clean_pr_merges(run):
    r = run([make_pr(5)])
    assert r.rc == 0, r
    assert r.merged == [5], r
    assert "#5: merged" in r.out, r


@case('--match-head-commit "$sha"', '')
def merge_pins_the_head_commit(run):
    r = run([make_pr(5)])
    assert r.merge_calls, r
    call = r.merge_calls[0]
    assert "--match-head-commit" in call, r
    assert call[call.index("--match-head-commit") + 1] == f"{5:040x}", r
    assert "--squash" in call and "--delete-branch" in call, r


@case('sort -n <<<"$prs"', 'cat <<<"$prs"')
def oldest_pr_first(run):
    r = run([make_pr(12), make_pr(3)])
    assert r.rc == 0, r
    assert r.merged == [3, 12], r


@case('[ -z "$prs" ] && { echo "no open PRs to check"; exit 0; }', '')
def no_open_prs_exits_0(run):
    r = run([])
    assert r.rc == 0, r
    assert "no open PRs to check" in r.out, r
    assert not any(c[:2] == ["api", f"repos/{REPO}/contents/.github/merge-hold-paths?ref=main"]
                   for c in r.calls), r


# Which PRs are in scope

@case('(.head.ref | startswith(\\"security/\\"))', 'true')
def non_security_owner_pr_skipped(run):
    r = run([make_pr(5, ref="feat/thing")])
    assert_not_merged(r, says="no open PRs to check")


@case(' or any(.labels[]; .name==\\"automerge\\")', '')
def owner_pr_labelled_automerge_merges(run):
    r = run([make_pr(5, ref="feat/thing", labels=["automerge"])])
    assert r.merged == [5], r


@case('(.user.login==\\"$OWNER\\"', '(true')
def other_author_pr_skipped(run):
    r = run([make_pr(5, author="mallory")])
    assert_not_merged(r, says="no open PRs to check")


@case('select(.draft==false) | ', '')
def draft_pr_skipped(run):
    r = run([make_pr(5, draft=True)])
    assert_not_merged(r, says="no open PRs to check")


@case('| select(.head.repo.full_name==\\"$REPO\\")', '')
def fork_pr_skipped(run):
    r = run([make_pr(5, fork=True)])
    assert_not_merged(r, says="no open PRs to check")


@case('*,needs-owner,*|', '')
def needs_owner_label_skipped(run):
    r = run([make_pr(5, labels=["needs-owner"])])
    assert_not_merged(r, says="#5: skip (label)")


@case('|*,do-not-merge,*', '')
def do_not_merge_label_skipped(run):
    r = run([make_pr(5, labels=["do-not-merge"])])
    assert_not_merged(r, says="#5: skip (label)")


@case("grep -q 'Tatendaz/ideas-inbox#17'", "grep -q 'no-such-marker'")
def night_shift_pr_skipped(run):
    r = run([make_pr(5, body="Nightly batch. Tracked in Tatendaz/ideas-inbox#17.")])
    assert_not_merged(r, says="#5: skip (Night Shift PR)")


# Dependabot major / minor

@case('if [ "$author" = "dependabot[bot]" ] && is_major', 'if false && is_major')
def dependabot_major_title_skipped(run):
    r = run([dependabot_pr(5, "Bump left-pad from 1.3.0 to 2.0.0",
                           "Bumps [left-pad](https://x) from 1.3.0 to 2.0.0.")])
    assert_not_merged(r, says="#5: skip (Dependabot major update")


@case('[ "${a%%.*}" = 0 ] &&', 'false &&')
def dependabot_zero_x_minor_counts_as_major(run):
    r = run([dependabot_pr(5, "Bump tiny from 0.3.1 to 0.4.0",
                           "Bumps [tiny](https://x) from 0.3.1 to 0.4.0.")])
    assert_not_merged(r, says="#5: skip (Dependabot major update")


@case('[ "$seen" = no ]', 'false')
def dependabot_without_versions_counts_as_major(run):
    r = run([dependabot_pr(5, "Bump the stuff", "Some text with no versions.")])
    assert_not_merged(r, says="#5: skip (Dependabot major update")


@case('is_major <<<"$title"$\'\\n\'"$summary"', 'is_major <<<"$title"$\'\\n\'"$body"')
def dependabot_minor_with_major_release_notes_merges(run):
    body = ("Bumps [left-pad](https://x) from 1.3.0 to 1.4.0.\n"
            "<details><summary>Release notes</summary>\n"
            "<p>See the guide for moving from 1.x to 2.x before the next major.</p>\n"
            "</details>")
    r = run([dependabot_pr(5, "Bump left-pad from 1.3.0 to 1.4.0", body)])
    assert r.merged == [5], r


GROUP_TITLE = "Bump the npm-minor group across 1 directory with 3 updates"


@case("| awk '{print $2, $4}')", "| awk '{print $2, $4}' | head -n 1)")
def dependabot_group_with_one_major_skipped(run):
    body = ("Bumps the npm-minor group with 3 updates: [a](https://x), [b](https://x) and [c](https://x).\n\n"
            "Updates `a` from 1.0.0 to 1.1.0\n"
            "Updates `b` from 2.4.0 to 3.0.0\n"
            "Updates `c` from 0.1.0 to 0.1.1\n")
    r = run([dependabot_pr(5, GROUP_TITLE, body)])
    assert_not_merged(r, says="#5: skip (Dependabot major update")


@case("grep -E '^(Updates `|Bumps \\[)'", "grep -E '^(Bumps \\[)'")
def dependabot_group_all_minor_merges(run):
    body = ("Bumps the npm-minor group with 2 updates: [a](https://x) and [c](https://x).\n\n"
            "Updates `a` from 1.0.0 to 1.1.0\n"
            "Updates `c` from 0.1.0 to 0.1.1\n")
    r = run([dependabot_pr(5, GROUP_TITLE, body)])
    assert r.merged == [5], r


# Files the owner merges

@case('if [ "$rc" != 1 ]; then echo "#$pr: skip (touches files', 'if false; then echo "#$pr: skip (touches files')
def protected_path_skipped(run):
    for path in ["firestore.rules", "app/storage.rules", "database.rules.json", "db/migrations/001.sql",
                 "terraform/main.tf", "infra/net.tf", ".github/workflows/merge-when-clean.yml",
                 ".github/merge-hold-paths"]:
        r = run([make_pr(5, files=[["README.md", ""], [path, ""]])])
        assert_not_merged(r, says="#5: skip (touches files the owner merges")


@case('|^(\\.github/)?zizmor\\.ya?ml$', '')
def zizmor_config_skipped(run):
    # It holds the one exception to sha pinning, so a PR must not loosen it on its own.
    for path in [".github/zizmor.yml", ".github/zizmor.yaml", "zizmor.yml"]:
        r = run([make_pr(5, files=[[path, ""]])])
        assert_not_merged(r, says="#5: skip (touches files the owner merges")


@case('workflows/(reusable-)?merge', 'workflows/merge')
def reusable_workflow_path_skipped(run):
    r = run([make_pr(5, files=[[".github/workflows/reusable-merge-when-clean.yml", ""]])])
    assert_not_merged(r, says="#5: skip (touches files the owner merges")


@case('"\\(.filename)\\t\\(.previous_filename // "")"', '"\\(.filename)\\t"')
def rename_away_from_protected_path_skipped(run):
    r = run([make_pr(5, files=[["rules/old-firestore.rules.bak", "firestore.rules"]])])
    assert_not_merged(r, says="#5: skip (touches files the owner merges")


@case(' || [ "$(grep -c . <<<"$files")" != "$changed" ]', '')
def file_list_count_mismatch_not_merged(run):
    r = run([make_pr(5, changed_files=2)])
    assert_not_merged(r, says="#5: file list incomplete (2 changed)")


# The hold file

@case('grep -Eq -f <(printf \'%s\\n\' "$hold") <<<"$paths"; rc=$?', 'rc=1')
def hold_path_match_skipped(run):
    r = run([make_pr(5, files=[["docs/guide.md", ""]])], hold="# held by the owner\n^docs/\n")
    assert_not_merged(r, says="#5: skip (matches .github/merge-hold-paths")
    assert "hold paths: ^docs/" in r.out, r


@case("hold=$(grep -vE '^[[:space:]]*(#|$)' <<<\"$hold\" || true)", "true")
def hold_comments_and_blank_lines_ignored(run):
    # As regexes, "# x|README" would match README.md and a blank line matches every path.
    r = run([make_pr(5)], hold="# x|README\n\n^infra/\n")
    assert r.merged == [5], r


@case('(grep $rc); merging nothing"; exit 1', '(grep $rc); merging nothing"; exit 0')
def bad_hold_regex_exits_1(run):
    r = run([make_pr(5)], hold="^docs/(\n")
    assert_not_merged(r, rc=1, says="bad regex in .github/merge-hold-paths")


@case('$(head -c 200 "$err"); merging nothing"; exit 1', '$(head -c 200 "$err"); merging nothing"; exit 0')
def unreadable_hold_file_exits_1(run):
    r = run([make_pr(5)], hold={"error": "gh: Server Error (HTTP 500)"})
    assert_not_merged(r, rc=1, says="could not read .github/merge-hold-paths")


# Checks and statuses

@case('[ "$pending" != 0 ] || ', '')
def pending_check_not_merged(run):
    r = run([make_pr(5, checks=[check("CI"), check("e2e", "in_progress", None)])])
    assert_not_merged(r, says="#5: not clean yet")


@case('[ "$failed" != 0 ] || ', '')
def failed_check_not_merged(run):
    r = run([make_pr(5, checks=[check("CI"), check("lint", conclusion="failure")])])
    assert_not_merged(r, says="#5: not clean yet")


@case('if [ "$ci" = 0 ]; then', 'if false; then')
def zero_checks_not_merged(run):
    r = run([make_pr(5, checks=[])])
    assert_not_merged(r, says="#5: no CI checks on this commit yet")


@case('if [ "$ci" = 0 ]; then', 'if [ "$total" = 0 ]; then')
def coderabbit_check_run_alone_is_not_ci(run):
    # The review check run finishes on its own; it must not stand in for "a CI check ran".
    r = run([make_pr(5, statuses=[], checks=[cr_check()])])
    assert_not_merged(r, says="#5: no CI checks on this commit yet")
    assert "checks=1 pending=0 failed=0" in r.out and "reviewed=yes" in r.out, r


@case('select(.name!="Merge when clean" and (.name | endswith(" / Merge when clean") | not))',
      'select(.name!="Merge when clean")')
def own_merge_job_check_ignored(run):
    own = [check("Merge when clean / Merge when clean", "in_progress", None),
           check("merge / Merge when clean", "queued", None)]
    r = run([make_pr(5, checks=[check("CI")] + own)])
    assert r.merged == [5], r


@case('gh api --paginate "repos/$REPO/commits/$sha/check-runs', 'gh api "repos/$REPO/commits/$sha/check-runs')
def failed_check_on_second_page_not_merged(run):
    checks = [check("build"), check("lint"), check("e2e", conclusion="failure")]
    r = run([make_pr(5, checks=checks)])
    assert_not_merged(r, says="checks=3 pending=0 failed=1")


@case('map(max_by(.started_at))', 'map(min_by(.started_at))')
def latest_check_run_per_name_counts(run):
    checks = [check("CI", conclusion="failure", started="2026-10-26T09:00:00Z"),
              check("CI", conclusion="success", started="2026-10-26T10:00:00Z")]
    r = run([make_pr(5, checks=checks)])
    assert r.merged == [5], r


@case('[ "$bad" != 0 ] || ', '')
def other_status_not_green_not_merged(run):
    st = make_pr(5)["statuses"] + [status("ci/vercel", "pending", "vercel[bot]")]
    r = run([make_pr(5, statuses=st)])
    assert_not_merged(r, says="#5: not clean yet")


@case('map(sort_by(.created_at) | last)', 'map(sort_by(.created_at) | first)')
def latest_status_per_context_counts(run):
    st = [status("CodeRabbit", "pending", "coderabbitai[bot]", "Review in progress", "2026-10-26T09:00:00Z"),
          status("CodeRabbit", "success", "coderabbitai[bot]", "Review completed", "2026-10-26T10:00:00Z")]
    r = run([make_pr(5, statuses=st)])
    assert r.merged == [5], r


@case('if [ "$(jq -r .mergeable_state <<<"$j")" = "dirty" ]', 'if [ "$(jq -r .mergeable_state <<<"$j")" = "never" ]')
def merge_conflicts_not_merged(run):
    r = run([make_pr(5, mergeable_state="dirty")])
    assert_not_merged(r, says="#5: merge conflicts")


# Was it really reviewed?

@case('*"Review completed"*) reviewed=yes', '*) reviewed=yes')
def coderabbit_review_skipped_is_not_a_review(run):
    st = [status("CodeRabbit", "success", "coderabbitai[bot]", "Review skipped")]
    r = run([make_pr(5, statuses=st)])
    assert_not_merged(r, says="reviewed=no")


@case('case "$cr" in "success coderabbitai[bot] "', 'case "$cr" in "success "*" "')
def coderabbit_status_from_another_user_is_not_a_review(run):
    st = [status("CodeRabbit", "success", "mallory", "Review completed")]
    r = run([make_pr(5, statuses=st)])
    assert_not_merged(r, says="reviewed=no")


# CodeRabbit's review as a check run (v1.0.2)

@case('[ "$crc" = reviewed ] && reviewed=yes', 'true')
def coderabbit_check_run_review_merges(run):
    r = run([check_run_pr(5, cr_check())])
    assert r.rc == 0, r
    assert "reviewed=yes" in r.out, r
    assert r.merged == [5], r


@case('.conclusion=="success" and ((.output', '(.conclusion | IN("success","skipped")) and ((.output')
def coderabbit_check_run_skipped_is_not_a_review(run):
    # What CodeRabbit posts for lockfile-only PRs and for Dependabot PRs, then the same
    # conclusion under a summary that would pass, so the conclusion alone must stop it.
    for cr in [cr_skipped(CR_PATH_FILTERS), cr_skipped(CR_BOT_AUTHOR), cr_skipped("Review skipped"),
               cr_check("skipped")]:
        r = run([check_run_pr(5, cr)])
        assert_not_merged(r, says="reviewed=no")
        assert "checks=2 pending=0 failed=0" in r.out, r


@case('.conclusion=="success" and ((.output', '(.conclusion | IN("success","neutral")) and ((.output')
def coderabbit_check_run_neutral_is_not_a_review(run):
    r = run([check_run_pr(5, cr_check("neutral"))])
    assert_not_merged(r, says="reviewed=no")
    assert "checks=2 pending=0 failed=0" in r.out, r


@case('startswith("Result: Success - Review completed")', 'startswith("Result: Success")')
def coderabbit_check_run_without_review_completed_is_not_a_review(run):
    for summary in ["Result: Success - Review skipped", "Result: Success - Review rate limited",
                    "Result: Success", "", None]:
        r = run([check_run_pr(5, cr_check(summary=summary))])
        assert_not_merged(r, says="reviewed=no")


@case('startswith("Result: Success - Review completed")', 'contains("Review completed")')
def review_completed_must_start_the_summary(run):
    # Text further down a summary is not the result line.
    r = run([check_run_pr(5, cr_check(summary="Result: Success - Review skipped\nLast run: Review completed"))])
    assert_not_merged(r, says="reviewed=no")


@case(' and .app.id==347564 and .app.slug=="coderabbitai";', ';')
def coderabbit_check_run_from_another_app_is_not_a_review(run):
    # A PR workflow can create a check run named `CodeRabbit` through GITHUB_TOKEN. It
    # belongs to the `github-actions` app, so it is a CI check and never a review.
    r = run([check_run_pr(5, cr_check(app=ACTIONS_APP))])
    assert_not_merged(r, says="reviewed=no")
    r = run([check_run_pr(5, {k: v for k, v in cr_check().items() if k != "app"})])
    assert_not_merged(r, says="reviewed=no")


@case(' and .app.id==347564', '')
def coderabbit_check_run_app_id_is_pinned(run):
    r = run([check_run_pr(5, cr_check(app={"id": 999999, "slug": "coderabbitai"}))])
    assert_not_merged(r, says="reviewed=no")


@case(' and .app.slug=="coderabbitai"', '')
def coderabbit_check_run_app_slug_is_pinned(run):
    r = run([check_run_pr(5, cr_check(app={"id": 347564, "slug": "coderabbitai-clone"}))])
    assert_not_merged(r, says="reviewed=no")


@case('map(max_by(.started_at))', 'map(min_by(.started_at))')
def latest_coderabbit_check_run_counts(run):
    old = cr_check(started="2026-10-26T09:00:00Z")
    new = cr_skipped(CR_PATH_FILTERS)
    new["started_at"] = "2026-10-26T11:00:00Z"
    r = run([check_run_pr(5, old, new)])
    assert_not_merged(r, says="reviewed=no")


@case('group_by([.name, .app.id])', 'group_by(.name)')
def later_fake_check_run_does_not_hide_the_real_review(run):
    # `runs` keeps the latest run per name and app, so a same-named run from another app
    # can neither pass as the review nor replace CodeRabbit's own.
    fake = cr_check(app=ACTIONS_APP, started="2026-10-26T11:00:00Z")
    r = run([check_run_pr(5, cr_check(), fake)])
    assert r.merged == [5], r
    r = run([check_run_pr(5, cr_skipped(CR_BOT_AUTHOR), fake)])
    assert_not_merged(r, says="reviewed=no")


@case('group_by([.name, .app.id])', 'group_by(.name)')
def failed_same_named_check_from_another_app_blocks(run):
    # CodeRabbit's later green run must not hide a red run of the same name from a workflow.
    red = cr_check("failure", app=ACTIONS_APP, started="2026-10-26T09:00:00Z")
    r = run([check_run_pr(5, red, cr_check())])
    assert_not_merged(r, says="checks=3 pending=0 failed=1")
    assert "reviewed=yes" in r.out, r
    waiting = cr_check(None, app=ACTIONS_APP, status_="in_progress", started="2026-10-26T09:00:00Z")
    r = run([check_run_pr(5, waiting, cr_check())])
    assert_not_merged(r, says="checks=3 pending=1 failed=0")


@case('select(is_cr | not)', 'select(.name!="CodeRabbit")')
def same_named_check_from_another_app_is_ci(run):
    # A workflow job named `CodeRabbit` is CI like any other job, so it passes "a CI check ran".
    st = [status("review-failover", "success", OWNER, "critical=0 high=0 medium=0")]
    r = run([make_pr(5, statuses=st, checks=[cr_check(app=ACTIONS_APP)])])
    assert "checks=1 pending=0 failed=0" in r.out, r
    assert r.merged == [5], r


@case('.status=="completed" and .conclusion', '.conclusion')
def coderabbit_check_run_still_running_is_not_a_review(run):
    # GitHub clears the conclusion when a run restarts; this one kept it, so the status must stop it.
    r = run([check_run_pr(5, cr_check(status_="in_progress"))])
    assert_not_merged(r, says="reviewed=no")


@case('[ "$fo" = "success $OWNER" ] && reviewed=yes', 'true')
def owner_backup_review_success_counts(run):
    st = [status("review-failover", "success", OWNER, "no critical/high findings")]
    r = run([make_pr(5, statuses=st)])
    assert r.merged == [5], r


@case('[ "$fo" = "success $OWNER" ]', '[ "${fo%% *}" = success ]')
def backup_review_from_another_user_is_not_a_review(run):
    st = [status("review-failover", "success", "mallory", "looks fine")]
    r = run([make_pr(5, statuses=st)])
    assert_not_merged(r, says="reviewed=no")


@case(' || [ "$fo_open" = yes ]', '')
def backup_review_failure_blocks_after_coderabbit_completed(run):
    st = [status("CodeRabbit", "success", "coderabbitai[bot]", "Review completed"),
          status("review-failover", "failure", OWNER, "2 high findings")]
    r = run([make_pr(5, statuses=st)])
    assert_not_merged(r, says="#5: not clean yet")


@case('[ "$changes" != 0 ] || ', '')
def changes_requested_with_null_review_decision_blocks(run):
    r = run([make_pr(5, decision=None, opinions=["APPROVED", "CHANGES_REQUESTED"])])
    assert_not_merged(r, says="decision=NONE, changes requested=1")


@case('[ "$decision" = CHANGES_REQUESTED ] || ', '')
def review_decision_changes_requested_blocks(run):
    r = run([make_pr(5, decision="CHANGES_REQUESTED")])
    assert_not_merged(r, says="#5: not clean yet")


@case(' || [ "$unresolved" != 0 ]', '')
def unresolved_thread_blocks(run):
    r = run([make_pr(5, threads=[True, False])])
    assert_not_merged(r, says="unresolved threads=1")


@case('[ "$more" != false ] || ', '')
def more_than_100_threads_blocks(run):
    r = run([make_pr(5, threads=[True] * 100, threads_more=True)])
    assert_not_merged(r, says="(more=true)")


# Reads that fail turn the run red

@case('|| { echo "could not read the default branch; merging nothing"; exit 1; }', '|| true')
def default_branch_read_failure_exits_1(run):
    r = run([make_pr(5)], overrides={f"repos/{REPO}": {"error": "gh: Bad credentials (HTTP 401)"}})
    assert_not_merged(r, rc=1, says="could not read the default branch")


@case('echo "could not list open PRs; merging nothing"; exit 1', 'echo "could not list open PRs; merging nothing"; exit 0')
def pr_list_read_failure_exits_1(run):
    r = run([make_pr(5)], overrides={f"repos/{REPO}/pulls": {"error": "gh: API rate limit exceeded (HTTP 403)"}})
    assert_not_merged(r, rc=1, says="could not list open PRs")


def _one_read_fails(run, route):
    prs = [make_pr(3), make_pr(7)]
    r = run(prs, overrides={route.format(n=3, sha=prs[0]["sha"]): {"error": "gh: Server Error (HTTP 502)"}})
    assert r.rc == 1, r
    assert r.merged == [7], r
    assert "some PRs could not be read" in r.out, r


@case('echo "#$pr: could not read the PR"; read_failed=1;', 'echo "#$pr: could not read the PR";')
def per_pr_read_failure_exits_1(run):
    _one_read_fails(run, "repos/" + REPO + "/pulls/{n}")


@case('echo "#$pr: could not read the file list"; read_failed=1;', 'echo "#$pr: could not read the file list";')
def file_list_read_failure_exits_1(run):
    _one_read_fails(run, "repos/" + REPO + "/pulls/{n}/files")


@case('echo "#$pr: could not read checks"; read_failed=1;', 'echo "#$pr: could not read checks";')
def check_runs_read_failure_exits_1(run):
    _one_read_fails(run, "repos/" + REPO + "/commits/{sha}/check-runs")


@case('echo "#$pr: could not read statuses"; read_failed=1;', 'echo "#$pr: could not read statuses";')
def statuses_read_failure_exits_1(run):
    _one_read_fails(run, "repos/" + REPO + "/commits/{sha}/statuses")


@case('echo "#$pr: could not read reviews"; read_failed=1;', 'echo "#$pr: could not read reviews";')
def reviews_read_failure_exits_1(run):
    _one_read_fails(run, "graphql:{n}")


@case('--match-head-commit "$sha"; then', '--match-head-commit "$sha" || true; then')
def refused_merge_is_reported(run):
    r = run([make_pr(5)], overrides={"merge:5": {"error": "GraphQL: Head branch was modified"}})
    assert r.rc == 0, r
    assert "#5: GitHub refused the merge" in r.out, r
    assert "#5: merged" not in r.out, r


# After a merge: tell the default branch's workflows (v1.1.0)
#
# GitHub starts no `on: push` workflow from a merge made with GITHUB_TOKEN. The job sends one
# `repository_dispatch` per merge, and workflows that must run after a merge listen for it.

DISPATCH_DOWN = {"error": "gh: Server Error (HTTP 502)", "raw": ""}


@case('echo "#$pr: merged"; notify "$pr" "$sha"', 'echo "#$pr: merged"')
def merge_sends_one_repository_dispatch(run):
    r = run([make_pr(5)])
    assert r.rc == 0, r
    assert r.merged == [5], r
    assert len(r.dispatches) == 1, r
    call = r.dispatch_calls[0]
    assert call[call.index("-X") + 1] == "POST", r
    assert "sent repository_dispatch merge-when-clean" in r.out, r


@case('{event_type:"merge-when-clean",', '{event_type:"merged",')
def dispatch_event_type_is_merge_when_clean(run):
    # Callers filter on this name (`types: [merge-when-clean]`), so it is part of the contract.
    r = run([make_pr(5)])
    assert [d["event_type"] for d in r.dispatches] == ["merge-when-clean"], r


@case('client_payload:{pr:$pr, sha:$sha, head_sha:$head, base:$base}',
      'client_payload:{pr:$pr, sha:$head, head_sha:$head, base:$base}')
def dispatch_payload_names_the_pr_and_both_commits(run):
    r = run([make_pr(5)])
    assert [d["client_payload"] for d in r.dispatches] == [
        {"pr": 5, "sha": merge_sha(5), "head_sha": f"{5:040x}", "base": "main"}], r
    assert f"(merge commit {merge_sha(5)})" in r.out, r


@case('--argjson pr "$pr"', '--arg pr "$pr"')
def dispatch_payload_pr_is_a_number(run):
    r = run([make_pr(5)])
    assert r.dispatches and r.dispatches[0]["client_payload"]["pr"] == 5, r
    assert isinstance(r.dispatches[0]["client_payload"]["pr"], int), r


@case('echo "#$pr: merged"; notify "$pr" "$sha"', 'echo "#$pr: merged"; [ "$pr" != 3 ] || notify "$pr" "$sha"')
def each_merge_gets_its_own_dispatch_right_after_it(run):
    # One event per merge, sent before the next PR is looked at, the way a push follows each
    # merge by a person. The workflow then runs on that merge commit, not on a later one.
    r = run([make_pr(12), make_pr(3)])
    assert r.rc == 0, r
    assert r.order == ["merge 3", "dispatch 3", "merge 12", "dispatch 12"], r
    assert [d["client_payload"]["sha"] for d in r.dispatches] == [merge_sha(3), merge_sha(12)], r


@case('echo "#$pr: not clean yet"; return', 'echo "#$pr: not clean yet"; notify "$pr" "$sha"; return')
def no_dispatch_for_a_pr_that_is_not_merged(run):
    r = run([make_pr(5, checks=[check("CI", conclusion="failure")])])
    assert_not_merged(r, says="#5: not clean yet")
    assert r.dispatches == [], r


@case('--match-head-commit "$sha"; then', '--match-head-commit "$sha" || true; then')
def no_dispatch_when_github_refuses_the_merge(run):
    r = run([make_pr(5)], overrides={"merge:5": {"error": "GraphQL: Head branch was modified"}})
    assert r.rc == 0, r
    assert r.dispatches == [], r


@case("|| sha=\"\"\n", "|| return\n")
def dispatch_still_goes_out_when_the_merge_commit_cannot_be_read(run):
    # The merge is done either way. The event matters more than the sha in its payload.
    r = run([make_pr(5)], overrides={
        f"after-merge:repos/{REPO}/pulls/5": {"error": "gh: Server Error (HTTP 502)"}})
    assert r.rc == 0, r
    assert [d["client_payload"] for d in r.dispatches] == [
        {"pr": 5, "sha": "", "head_sha": f"{5:040x}", "base": "main"}], r
    assert "(merge commit unknown)" in r.out, r


@case("'select(.merged==true) | .merge_commit_sha // \"\"'", "'.merge_commit_sha // \"\"'")
def merge_commit_is_not_read_from_a_pr_github_does_not_show_as_merged(run):
    # Before the merge, `merge_commit_sha` is GitHub's test merge commit. It is not on the branch.
    r = run([make_pr(5)], overrides={f"after-merge:repos/{REPO}/pulls/5": {"json": {
        "number": 5, "merged": False, "merge_commit_sha": "7" * 40}}})
    assert r.rc == 0, r
    assert [d["client_payload"]["sha"] for d in r.dispatches] == [""], r


@case('for try in 1 2 3; do', 'for try in 1; do')
def failed_dispatch_is_tried_again(run):
    r = run([make_pr(5)], overrides={DISPATCHES: dict(DISPATCH_DOWN, fail_first=2)})
    assert r.rc == 0, r
    assert len(r.dispatch_calls) == 3, r
    assert r.sleeps == ["5", "5"], r
    assert "#5: sent repository_dispatch merge-when-clean" in r.out, r
    assert "failed 3 times" not in r.out, r


@case('echo "#$pr: sent repository_dispatch merge-when-clean (merge commit ${sha:-unknown})"; return',
      'echo "#$pr: sent repository_dispatch merge-when-clean (merge commit ${sha:-unknown})"')
def dispatch_is_sent_once_when_it_works(run):
    r = run([make_pr(5)])
    assert len(r.dispatch_calls) == 1, r
    assert r.sleeps == [], r
    assert "failed 3 times" not in r.out, r


@case('[ "$notify_failed" = 0 ] || exit 1', 'true')
def dispatch_that_keeps_failing_turns_the_run_red(run):
    # The PR is merged and nothing ran on the default branch: that must not look like success.
    r = run([make_pr(5)], overrides={DISPATCHES: DISPATCH_DOWN})
    assert r.rc == 1, r
    assert r.merged == [5], r
    assert len(r.dispatch_calls) == 3, r
    assert r.sleeps == ["5", "5"], r
    assert "#5: merged, but the repository_dispatch failed 3 times" in r.out, r
    assert "a merge could not start the default branch's workflows" in r.out, r


@case('notify_failed=1\n', 'exit 1\n')
def failed_dispatch_does_not_stop_the_next_pr(run):
    r = run([make_pr(3), make_pr(7)], overrides={DISPATCHES: dict(DISPATCH_DOWN, fail_first=3)})
    assert r.rc == 1, r
    assert r.merged == [3, 7], r
    assert r.order == ["merge 3", "dispatch 3", "dispatch 3", "dispatch 3", "merge 7", "dispatch 7"], r
    assert "#7: sent repository_dispatch merge-when-clean" in r.out, r


@case('if [ "$notify_failed" != 0 ]; then echo "a merge could not start', 'if false; then echo "a merge could not start')
def failed_dispatch_and_failed_read_are_both_reported(run):
    prs = [make_pr(3), make_pr(7)]
    r = run(prs, overrides={DISPATCHES: DISPATCH_DOWN,
                            f"repos/{REPO}/commits/{prs[1]['sha']}/statuses": {"error": "gh: Server Error (HTTP 502)"}})
    assert r.rc == 1, r
    assert r.merged == [3], r
    assert "a merge could not start the default branch's workflows" in r.out, r
    assert "some PRs could not be read" in r.out, r


# The watch list for Dependabot PRs (v1.2.0)
#
# `.github/dependabot-watch` on the default branch: one regex per line, matched against each
# package name that Dependabot writes in the PR. A match leaves the PR to a person.

WATCH = "# Sign-in and the web server.\n^next$\n^jose$\n# File storage.\n^@aws-sdk/\n"
UPDATES_REACT = "Updates `react` from 19.3.0 to 19.3.1\n"


def bump(number, name, **kw):
    """A Dependabot patch update of one package, named in the title, the body and the commit."""
    kw.setdefault("commits", [dep_commit(name)])
    return dependabot_pr(number, f"Bump {name} from 1.2.3 to 1.2.4",
                         f"Bumps [{name}](https://x) from 1.2.3 to 1.2.4.", **kw)


def group(number, body, commits):
    """A Dependabot group update. Its title names no package."""
    return dependabot_pr(number, GROUP_TITLE, body, commits=commits)


@case('if [ "$hits" != "ok:" ]; then', 'if false; then')
def watched_dependabot_group_skipped(run):
    # The shape of a real group PR: a table, one "Updates" line per package, and the commit's list.
    names = ["react", "jose", "vitest", "next"]
    body = ("Bumps the npm-minor group with 4 updates in the / directory:\n\n"
            "| Package | From | To |\n| --- | --- | --- |\n"
            + "".join(f"| [{n}](https://x/{n}) | `1.2.3` | `1.2.4` |\n" for n in names) + "\n\n"
            + "".join(f"Updates `{n}` from 1.2.3 to 1.2.4\n<details>\n<summary>Release notes</summary>\n</details>\n\n"
                      for n in names))
    r = run([group(5, body, [dep_commit(*names)])], watch=WATCH)
    assert_not_merged(r, says="#5: skip (Dependabot update of a watched package: jose, next; a person merges these)")
    assert "watch list: ^next$ ^jose$ ^@aws-sdk/" in r.out, r


@case('$n | test($re)', 'false')
def watched_single_update_skipped(run):
    r = run([bump(5, "next")], watch=WATCH)
    assert_not_merged(r, says="watched package: next;")


@case('$n | test($re)', 'true')
def unwatched_dependabot_pr_merges_with_a_watch_list(run):
    r = run([bump(5, "left-pad")], watch=WATCH)
    assert r.rc == 0, r
    assert r.merged == [5], r


@case('$n | test($re)', '$n | test($re | ltrimstr("^") | rtrimstr("$"))')
def watch_line_is_a_regex_not_a_substring(run):
    # `^next$` holds `next` only. It must not hold a package that has "next" in its name.
    r = run([bump(3, "eslint-config-next"), bump(4, "next-themes")], watch=WATCH)
    assert r.merged == [3, 4], r


# Where the names come from. In each case the watched name is in one source only, and another
# source names an unwatched package, so a lost source reads as "nothing watched" and merges.

@case("dependency-name:[[:space:]]*//p'", "no-such-key:[[:space:]]*//p'")
def watched_name_in_the_commit_message_only(run):
    r = run([group(5, UPDATES_REACT, [dep_commit("react", "next")])], watch=WATCH)
    assert_not_merged(r, says="watched package: next;")


@case('tr -d "\\"\'" | ', '')
def quoted_scoped_name_in_the_commit_message(run):
    r = run([group(5, UPDATES_REACT, [dep_commit("react", "@aws-sdk/client-s3")])], watch=WATCH)
    assert_not_merged(r, says="watched package: @aws-sdk/client-s3;")


@case("sed -nE 's/^Updates `", "sed -nE 's/^Never `")
def watched_name_in_an_updates_line_only(run):
    r = run([group(5, UPDATES_REACT + "Updates `next` from 16.4.5 to 16.4.6\n", [dep_commit("react")])],
            watch=WATCH)
    assert_not_merged(r, says="watched package: next;")


@case("sed -nE 's/^\\|[[:space:]]*\\[", "sed -nE 's/^!!\\|[[:space:]]*\\[")
def watched_name_in_a_table_row_only(run):
    body = ("| Package | From | To |\n| --- | --- | --- |\n"
            "| [react](https://x) | `19.3.0` | `19.3.1` |\n| [jose](https://x) | `6.2.12` | `6.2.18` |\n\n"
            + UPDATES_REACT)
    r = run([group(5, body, [dep_commit("react")])], watch=WATCH)
    assert_not_merged(r, says="watched package: jose;")


@case("grep -oE '\\[[^]]+\\]\\('", "grep -oE '\\[[^]]+\\]\\(' | head -n 1")
def watched_name_as_the_second_link_on_a_bumps_line(run):
    body = ("Bumps [react](https://x) and [next](https://x). These dependencies needed to be updated together.\n\n"
            + UPDATES_REACT)
    r = run([group(5, body, [dep_commit("react")])], watch=WATCH)
    assert_not_merged(r, says="watched package: next;")


@case("grep -E '[Bb]ump ' <<<\"$1\"", "grep -E 'no-such-word ' <<<\"$1\"")
def watched_name_in_the_title_only(run):
    r = run([dependabot_pr(5, "chore(deps): bump next from 16.4.5 to 16.4.6 in /web", "",
                           commits=[dep_commit("react")])], watch=WATCH)
    assert_not_merged(r, says="watched package: next;")


@case('gsub(/,? and |, /, "\\n")', 'gsub(/, /, "\\n")')
def watched_name_as_the_second_package_in_the_title(run):
    r = run([dependabot_pr(5, "build(deps): bump react and next", UPDATES_REACT,
                           commits=[dep_commit("react")])], watch=WATCH)
    assert_not_merged(r, says="watched package: next;")


@case('gh api --paginate "repos/$REPO/pulls/$pr/commits', 'gh api "repos/$REPO/pulls/$pr/commits')
def watched_name_in_a_commit_on_the_second_page(run):
    commits = [dep_commit("react"), dep_commit("left-pad"), dep_commit("jose")]
    r = run([group(5, UPDATES_REACT, commits)], watch=WATCH)
    assert_not_merged(r, says="watched package: jose;")


@case('if [ -z "$names" ]; then echo', 'if false; then echo')
def dependabot_pr_with_no_readable_name_skipped(run):
    # Fail closed: the check saw no name, so it cannot say that nothing is watched.
    r = run([dependabot_pr(5, "chore(deps): bump the lot from 1.0.0 to 1.0.1", "", commits=["Bump the lot"])],
            watch=WATCH)
    assert_not_merged(r, says="#5: skip (could not read which packages Dependabot updates")


@case('echo "#$pr: could not read the commits"; read_failed=1; return;', 'echo "#$pr: could not read the commits";')
def commit_list_read_failure_exits_1(run):
    # The watched name is in the commit only. Without the commits the title names `react` alone.
    prs = [dependabot_pr(3, "Bump react from 19.3.0 to 19.3.1", "", commits=[dep_commit("react", "next")]),
           make_pr(7)]
    r = run(prs, watch=WATCH, overrides={f"repos/{REPO}/pulls/3/commits": {"error": "gh: Server Error (HTTP 502)"}})
    assert r.rc == 1, r
    assert r.merged == [7], r
    assert "#3: could not read the commits" in r.out, r


# Which PRs and which file

@case('if [ "$author" = "dependabot[bot]" ] && [ -n "$watch" ]; then', 'if [ -n "$watch" ]; then')
def watch_list_does_not_hold_owner_prs(run):
    r = run([make_pr(5, title="security: bump next from 16.4.5 to 16.4.6")], watch=WATCH)
    assert r.merged == [5], r
    assert r.commit_reads == [], r


@case('if [ "$author" = "dependabot[bot]" ] && [ -n "$watch" ]; then', 'if [ "$author" = "dependabot[bot]" ]; then')
def no_commit_read_without_a_watch_list(run):
    r = run([bump(5, "next")])
    assert r.merged == [5], r
    assert r.commit_reads == [], r


@case('"$err"; then\n  watch=""\n', '"$err"; then\n  watch=""; watch_ok=no\n')
def missing_watch_list_holds_nothing(run):
    r = run([bump(5, "next")])
    assert r.rc == 0, r
    assert r.merged == [5], r


@case('.github/dependabot-watch?ref=$base"', '.github/dependabot-watch"')
def watch_list_is_read_from_the_default_branch(run):
    r = run([bump(5, "next")], watch=WATCH)
    reads = [c for c in r.calls if c[:1] == ["api"] and ".github/dependabot-watch" in c[1]]
    assert [c[1] for c in reads] == [f"repos/{REPO}/contents/.github/dependabot-watch?ref=main"], r


@case("| grep -vE '^(#|$)' || true)", ")")
def watch_comments_and_blank_lines_ignored(run):
    # As regexes, a blank line matches every name.
    r = run([bump(5, "left-pad")], watch="# ^left-pad$\n\n^next$\n")
    assert r.merged == [5], r
    assert "watch list: ^next$ \n" in r.out, r


@case("sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//' <<<\"$watch\"", 'cat <<<"$watch"')
def watch_lines_are_trimmed(run):
    # dependabot-heal strips each line, so a space or a CR at the end must not unwatch a package.
    for text in ["  ^next$  \n", "^next$\r\n^jose$\r\n", "\t# note\n\t^next$\n"]:
        r = run([bump(5, "next")], watch=text)
        assert_not_merged(r, says="watched package: next;")


@case('|^\\.github/dependabot-watch$', '')
def watch_list_file_skipped(run):
    # The list is a control. A PR must not take a package off it and then merge by itself.
    for files in [[[".github/dependabot-watch", ""]], [["notes/old-watch.txt", ".github/dependabot-watch"]]]:
        r = run([make_pr(5, files=files)], watch=WATCH)
        assert_not_merged(r, says="#5: skip (touches files the owner merges")


# A watch list that cannot be used: merge no Dependabot PR, and end red

WATCH_DOWN = {"error": "gh: Server Error (HTTP 500)"}


@case('watch=""; watch_ok=no', 'watch=""')
def unreadable_watch_list_merges_no_dependabot_pr(run):
    r = run([bump(3, "left-pad"), bump(4, "react")], watch=WATCH_DOWN)
    assert_not_merged(r, rc=1, says="could not read .github/dependabot-watch: gh: Server Error (HTTP 500); merging no Dependabot PR")
    assert "#3: skip (Dependabot PR, and the watch list could not be used)" in r.out, r
    assert "#4: skip (Dependabot PR, and the watch list could not be used)" in r.out, r


@case('if [ "$author" = "dependabot[bot]" ] && [ "$watch_ok" != yes ]; then', 'if [ "$watch_ok" != yes ]; then')
def unreadable_watch_list_does_not_stop_owner_prs(run):
    r = run([bump(3, "left-pad"), make_pr(7)], watch=WATCH_DOWN)
    assert r.merged == [7], r


@case('[ "$watch_ok" = yes ] || exit 1', 'true')
def unreadable_watch_list_turns_the_run_red(run):
    # Also with no Dependabot PR open: a list that cannot be read protects nothing.
    r = run([make_pr(7)], watch=WATCH_DOWN)
    assert r.rc == 1, r
    assert r.merged == [7], r


@case('if [ "$watch_ok" != yes ]; then echo "the watch list', 'if false; then echo "the watch list')
def unreadable_watch_list_is_reported_at_the_end(run):
    r = run([make_pr(7)], watch=WATCH_DOWN)
    assert r.out.rstrip().endswith("the watch list could not be used (see above); no Dependabot PR was merged"), r


BAD_WATCH = "^next$\n^docs/(\n"


@case('merging no Dependabot PR"; watch_ok=no; }', 'merging no Dependabot PR"; }')
def bad_watch_regex_merges_no_dependabot_pr(run):
    # jq fails on the bad line. That must not read as "no match".
    r = run([bump(3, "left-pad"), make_pr(7)], watch=BAD_WATCH)
    assert r.rc == 1, r
    assert r.merged == [7], r
    assert "bad regex in .github/dependabot-watch: jq: error" in r.out, r
    assert "#3: skip (Dependabot PR, and the watch list could not be used)" in r.out, r


@case('watch_hits <<<"probe" >/dev/null 2>"$err" \\\n', 'true \\\n')
def bad_watch_regex_is_found_with_no_dependabot_pr_open(run):
    # A broken list must not wait for the next Dependabot PR to be seen.
    r = run([make_pr(7)], watch=BAD_WATCH)
    assert r.rc == 1, r
    assert r.merged == [7], r
    assert "bad regex in .github/dependabot-watch" in r.out, r


@case('[$p[] | . as $re | $n | test($re)] | any', 'any($p[]; . as $re | $n | test($re))')
def bad_watch_regex_after_a_line_that_matches_is_found(run):
    # The first line matches every name. The bad line after it must still be tried.
    r = run([make_pr(7)], watch=".\n^docs/(\n")
    assert r.rc == 1, r
    assert "bad regex in .github/dependabot-watch" in r.out, r


@case('hits=$(watch_hits <<<"$names" 2>/dev/null)', 'hits=$(watch_hits <<<"$names" 2>/dev/null); hits=${hits:-ok:}')
def failed_watch_check_never_reads_as_no_match(run):
    # A fake jq fails for the per-PR check only: the start-of-run check of the list passes.
    r = run([bump(5, "left-pad")], watch=WATCH, jq_fails_on="left-pad")
    assert_not_merged(r, says="#5: skip (Dependabot update of a watched package: unknown, the check failed;")


@case('if [ "$author" = "dependabot[bot]" ] && is_major', 'if [ "$author" = "dependabot[bot]" ] && [ -z "$watch" ] && is_major')
def major_update_is_still_skipped_with_a_watch_list(run):
    r = run([dependabot_pr(5, "Bump left-pad from 1.3.0 to 2.0.0", "Bumps [left-pad](https://x) from 1.3.0 to 2.0.0.",
                           commits=[dep_commit("left-pad")])], watch=WATCH)
    assert_not_merged(r, says="#5: skip (Dependabot major update")


# ---------- runners ----------

@pytest.mark.parametrize("name", list(CASES))
def test_case(name, tmp_path):
    fn, _, _ = CASES[name]
    fn(Runner(tmp_path, SCRIPT))


@pytest.mark.parametrize("name", list(CASES))
def test_case_catches_mutant(name, tmp_path):
    fn, old, new = CASES[name]
    assert SCRIPT.count(old) == 1, f"mutant for {name} must match the script exactly once: {old!r}"
    with pytest.raises(AssertionError):
        fn(Runner(tmp_path, SCRIPT.replace(old, new)))


def test_workflow_is_reusable_and_pins_nothing_from_the_caller():
    text = WORKFLOW.read_text()
    assert "\n  workflow_call:\n" in text
    assert "runs-on: ${{ fromJSON(inputs.runs-on) }}" in text
    assert "default: '\"ubuntu-latest\"'" in text
    # The script is inline: no checkout, no `uses:` step, so callers need nothing else.
    job = text.split("\njobs:", 1)[1].split("run: |", 1)[0]
    assert not re.search(r"^\s*(-\s*)?uses:", job, re.M)


def test_script_matches_template_v7_except_known_changes():
    """The logic is template v7; only the own-check filter, the protected path list, the
    CodeRabbit check-run review, the dispatch after a merge and the watch list changed.

    v1.0.1 added the zizmor config to the protected paths. v1.0.2 counts CodeRabbit's
    check-run review, stops that check run from counting as "a CI check ran", and keeps the
    latest check run per name and app, not per name. v1.1.0 sends a `repository_dispatch`
    after each merge and turns the run red when that fails. v1.2.0 reads the repo's
    `.github/dependabot-watch`, leaves a Dependabot PR that names a watched package to a
    person, and adds that file to the protected paths."""
    template = HERE / "fixtures/merge-when-clean-v7.yml"
    v7 = extract_script(template.read_text())
    v7 = v7.replace('select(.name!="Merge when clean")',
                    'select(.name!="Merge when clean" and (.name | endswith(" / Merge when clean") | not))')
    v7 = v7.replace(r'^\.github/workflows/merge-when-clean\.yml$|',
                    r'^\.github/workflows/(reusable-)?merge-when-clean\.yml$|')
    v7 = v7.replace(r'|^\.github/merge-hold-paths$' + "'",
                    r'|^\.github/merge-hold-paths$|^(\.github/)?zizmor\.ya?ml$' + "'")
    for old, new in V102_CHANGES + V110_CHANGES + V120_CHANGES:
        assert v7.count(old) == 1, old
        v7 = v7.replace(old, new)
    assert v7 == SCRIPT


# v1.0.2, as (v7 text, new text).
V102_CHANGES = [
    ("""check_pr() {
  local pr=$1 j sha title body summary author labels changed files paths rc runs total pending """,
     """# CodeRabbit's own check run: by name and by app (id 347564). A PR workflow can create a
# check run with any name through GITHUB_TOKEN, but only as the `github-actions` app.
is_cr='def is_cr: .name=="CodeRabbit" and .app.id==347564 and .app.slug=="coderabbitai";'

check_pr() {
  local pr=$1 j sha title body summary author labels changed files paths rc runs total ci pending """),
    (" fo fo_open cr reviewed gql ", " fo fo_open cr crc reviewed gql "),
    ("""  runs=$(gh api --paginate""",
     """  # Latest run per name and app: a run from one app must not hide a same-named run from another.
  runs=$(gh api --paginate"""),
    ("group_by(.name)", "group_by([.name, .app.id])"),
    ("""  total=$(jq length <<<"$runs")
""",
     """  total=$(jq length <<<"$runs")
  # CodeRabbit's check run is the review, not CI: alone it must not pass "a CI check ran".
  ci=$(jq "$is_cr"'[.[] | select(is_cr | not)] | length' <<<"$runs")
"""),
    ("""  reviewed=no
""",
     """  # CodeRabbit now reports its review as a check run. Its latest run must be `success` and
  # say "Review completed"; `skipped` (path filters, bot author) and `neutral` runs are
  # green checks, not reviews.
  crc=$(jq -r "$is_cr"'[.[] | select(is_cr)][0]
      | if . == null then "none"
        elif .status=="completed" and .conclusion=="success" and ((.output.summary // "") | startswith("Result: Success - Review completed")) then "reviewed"
        else "no" end' <<<"$runs")
  reviewed=no
"""),
    ("""*"Review completed"*) reviewed=yes;; esac
""",
     """*"Review completed"*) reviewed=yes;; esac
  [ "$crc" = reviewed ] && reviewed=yes
"""),
    ('if [ "$total" = 0 ]; then echo "#$pr: no CI', 'if [ "$ci" = 0 ]; then echo "#$pr: no CI'),
]


# v1.1.0, as (v7 text after the v1.0.2 changes, new text).
V110_CHANGES = [
    ("""check_pr() {
""",
     """# GitHub starts no `on: push` workflow from a merge made with GITHUB_TOKEN, so the default
# branch would get no CI run and no deploy. `repository_dispatch` is one of the two events
# the token may start. Workflows that must run after a merge listen for this type and run
# on the default branch's newest commit.
notify() {
  local pr=$1 head=$2 sha body try
  # The merge commit, for the payload only. Empty when it cannot be read.
  sha=$(gh api "repos/$REPO/pulls/$pr" --jq 'select(.merged==true) | .merge_commit_sha // ""') || sha=""
  body=$(jq -nc --argjson pr "$pr" --arg sha "$sha" --arg head "$head" --arg base "$base" \\
    '{event_type:"merge-when-clean", client_payload:{pr:$pr, sha:$sha, head_sha:$head, base:$base}}')
  for try in 1 2 3; do
    if gh api -X POST "repos/$REPO/dispatches" --input - <<<"$body" >/dev/null; then
      echo "#$pr: sent repository_dispatch merge-when-clean (merge commit ${sha:-unknown})"; return
    fi
    [ "$try" = 3 ] || sleep 5
  done
  echo "#$pr: merged, but the repository_dispatch failed 3 times; the workflows of $base did not start"
  notify_failed=1
}

check_pr() {
"""),
    ("""  gh pr merge "$pr" --repo "$REPO" --squash --delete-branch --match-head-commit "$sha" \\
    && echo "#$pr: merged" || echo "#$pr: GitHub refused the merge"
""",
     """  if gh pr merge "$pr" --repo "$REPO" --squash --delete-branch --match-head-commit "$sha"; then
    echo "#$pr: merged"; notify "$pr" "$sha"
  else
    echo "#$pr: GitHub refused the merge"
  fi
"""),
    ("""read_failed=0
""",
     """read_failed=0
notify_failed=0
"""),
    ("""if [ "$read_failed" != 0 ]; then echo "some PRs could not be read (see above); they were not merged"; exit 1; fi
""",
     """if [ "$notify_failed" != 0 ]; then echo "a merge could not start the default branch's workflows (see above); run them by hand"; fi
if [ "$read_failed" != 0 ]; then echo "some PRs could not be read (see above); they were not merged"; exit 1; fi
[ "$notify_failed" = 0 ] || exit 1
"""),
]


# v1.2.0, as (v7 text after the v1.1.0 changes, new text).
V120_CHANGES = [
    (r"""# 0 when any "from A to B" in the text changes the major version (or the minor of a 0.x).
""",
     r"""# Optional per-repo watch list for Dependabot PRs: one regex per line, matched against each
# package name that Dependabot writes in the PR. dependabot-heal reads the same file. Read
# from the default branch, never from the PR. Missing means no list. Unreadable, or a bad
# regex, means merge no Dependabot PR: owner PRs still go on, and the run ends red.
watch_ok=yes
if watch=$(gh api "repos/$REPO/contents/.github/dependabot-watch?ref=$base" \
             -H "Accept: application/vnd.github.raw" 2>"$err"); then
  watch=$(sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//' <<<"$watch" | grep -vE '^(#|$)' || true)
elif grep -q 'HTTP 404' "$err"; then
  watch=""
else
  echo "could not read .github/dependabot-watch: $(head -c 200 "$err"); merging no Dependabot PR"
  watch=""; watch_ok=no
fi
# Prints "ok:" and the names on stdin that match a line of the watch list: "ok:a, b", or "ok:"
# alone when none does. Prints nothing and fails on a bad regex. Every line is tried on every
# name. jq's regex engine reads `^next$`, `^@aws-sdk/` and `\d` the way dependabot-heal's
# does; grep -E does not.
watch_hits() {
  jq -Rrn --arg pats "$watch" '($pats | split("\n")) as $p
    | [inputs | select(length > 0)] | unique
    | map(select(. as $n | [$p[] | . as $re | $n | test($re)] | any)) | "ok:" + join(", ")'
}
if [ -n "$watch" ]; then
  echo "watch list: $(tr '\n' ' ' <<<"$watch")"
  # Try every line once now, so a bad regex shows in a run that checks only owner PRs too.
  watch_hits <<<"probe" >/dev/null 2>"$err" \
    || { echo "bad regex in .github/dependabot-watch: $(head -c 200 "$err"); merging no Dependabot PR"; watch_ok=no; }
fi

# Every package name that Dependabot writes for a PR, one per line. $1 is the title; stdin is
# the PR body and the commit messages. Sources: `dependency-name:` in the commit message, the
# "Updates `x`" lines, the rows of a group's table, each link on a "Bumps" line, and the title.
dep_names() {
  local text; text=$(cat)
  {
    sed -nE 's/^[[:space:]]*-?[[:space:]]*dependency-name:[[:space:]]*//p' <<<"$text" | tr -d "\"'" | sed -E 's/[[:space:]]+$//'
    sed -nE 's/^Updates `([^`]+)`.*/\1/p' <<<"$text"
    sed -nE 's/^\|[[:space:]]*\[([^]]+)\]\(.*/\1/p' <<<"$text"
    grep -E '^Bumps ' <<<"$text" | grep -oE '\[[^]]+\]\(' | sed -E 's/^\[//; s/\]\($//'
    # "bump a from 1 to 2" and "Bump a and b". Not "bump the x group": a name has no space.
    grep -E '[Bb]ump ' <<<"$1" | sed -E 's/^.*[Bb]ump //; s/ (from|in|across|with) .*$//' \
      | awk '{gsub(/,? and |, /, "\n"); print}' | grep -vE '[[:space:]]'
  } | grep . | sort -u
}

# 0 when any "from A to B" in the text changes the major version (or the minor of a 0.x).
"""),
    (" author labels changed files ", " author labels msgs names hits changed files "),
    (r"""|^(\.github/)?zizmor\.ya?ml$'""", r"""|^(\.github/)?zizmor\.ya?ml$|^\.github/dependabot-watch$'"""),
    (r"""    echo "#$pr: skip (Dependabot major update; a person merges these)"; return
  fi
""",
     r"""    echo "#$pr: skip (Dependabot major update; a person merges these)"; return
  fi
  if [ "$author" = "dependabot[bot]" ] && [ "$watch_ok" != yes ]; then
    echo "#$pr: skip (Dependabot PR, and the watch list could not be used)"; return
  fi
  if [ "$author" = "dependabot[bot]" ] && [ -n "$watch" ]; then
    msgs=$(gh api --paginate "repos/$REPO/pulls/$pr/commits?per_page=100" --jq '.[].commit.message') \
      || { echo "#$pr: could not read the commits"; read_failed=1; return; }
    names=$(dep_names "$title" <<<"$body"$'\n'"$msgs")
    # Fail closed: no name read means the check saw nothing, not that nothing is watched.
    if [ -z "$names" ]; then echo "#$pr: skip (could not read which packages Dependabot updates; the repo has a watch list)"; return; fi
    # Only "ok:" alone lets the PR go on. A watched name stops it, and so does a check that
    # printed nothing, so a failed check never reads as "no match".
    hits=$(watch_hits <<<"$names" 2>/dev/null)
    if [ "$hits" != "ok:" ]; then
      hits=${hits#ok:}
      echo "#$pr: skip (Dependabot update of a watched package: ${hits:-unknown, the check failed}; a person merges these)"; return
    fi
  fi
"""),
    (r"""if [ "$read_failed" != 0 ]; then echo "some PRs could not be read (see above); they were not merged"; exit 1; fi
[ "$notify_failed" = 0 ] || exit 1
""",
     r"""if [ "$watch_ok" != yes ]; then echo "the watch list could not be used (see above); no Dependabot PR was merged"; fi
if [ "$read_failed" != 0 ]; then echo "some PRs could not be read (see above); they were not merged"; exit 1; fi
[ "$notify_failed" = 0 ] || exit 1
[ "$watch_ok" = yes ] || exit 1
"""),
]
