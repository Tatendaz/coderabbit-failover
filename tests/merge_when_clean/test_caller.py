"""Static checks for the `workflow_run` trigger of the caller.

zizmor flags `workflow_run` (dangerous-triggers). A job that this event starts holds a write
token, and such a job is unsafe when it runs code or files from the pull request, or puts event
text in a shell line. These checks hold the facts that make the trigger safe here:

- the shared job is one inline script: no `uses:` step, so no checkout and no download,
- it reads 4 fixed values from GitHub and nothing from the event,
- this repo's caller lists the workflows that run on a pull request, and never itself,
- .github/zizmor.yml allows one line of one file, the `workflow_run:` line of the caller.

Each check takes the file text. test_check_catches_break applies one small break to that text
and checks that the check then fails, so a check that cannot fail is caught.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
WORKFLOWS = ROOT / ".github/workflows"
SHARED = (WORKFLOWS / "reusable-merge-when-clean.yml").read_text()
CALLER = (WORKFLOWS / "merge-when-clean.yml").read_text()
ZIZMOR = (ROOT / ".github/zizmor.yml").read_text()

# The only values the shared job may read from a GitHub context.
ALLOWED_EXPRESSIONS = {
    "fromJSON(inputs.runs-on)",
    "github.token",
    "github.repository",
    "github.repository_owner",
}
# Commands that would bring code or files from a pull request onto the runner.
FETCHES = re.compile(
    r"\bgit\s+(clone|fetch|pull|checkout|switch|worktree|submodule)\b"
    r"|\bgh\s+(pr\s+(checkout|diff)|run\s+download|repo\s+clone|release\s+download)\b"
    r"|\b(curl|wget)\b|/zipball|/tarball|/actions/artifacts"
)


def code(text):
    """The text without comment lines."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def on_block(text):
    """The lines of the top-level `on:` map."""
    lines = code(text).splitlines()
    start = lines.index("on:")
    end = next(i for i in range(start + 1, len(lines)) if lines[i] and not lines[i].startswith(" "))
    return lines[start + 1:end]


def triggers(text):
    return [l.strip().split(":")[0] for l in on_block(text) if re.match(r"  [a-z_]+:", l)]


def pull_request_workflows():
    """Names of the workflows in this repo that run on a pull request."""
    names = []
    for f in sorted(WORKFLOWS.glob("*.y*ml")):
        text = f.read_text()
        if "pull_request" in triggers(text):
            names.append(re.search(r"^name: (.+)$", text, re.M).group(1).strip("'\""))
    return names


def listed_workflows(caller):
    block = "\n".join(on_block(caller))
    m = re.search(r"^  workflow_run:\n    workflows: \[(.*)\]\n    types: \[completed\]$", block, re.M)
    assert m, "the caller has no `workflow_run` trigger with `types: [completed]`"
    return [n.strip().strip("'\"") for n in m.group(1).split(",")]


def check_shared_job_has_one_inline_script(shared):
    body = code(shared)
    assert not re.search(r"^\s*(-\s*)?uses:", body, re.M), "a `uses:` step can check out or download code"
    assert len(re.findall(r"^\s*- name:", body, re.M)) == 1
    assert len(re.findall(r"^\s*run: \|", body, re.M)) == 1


def check_shared_job_fetches_nothing(shared):
    found = FETCHES.search(code(shared))
    assert not found, f"the script fetches code or files: {found.group(0)}"


def check_shared_job_reads_nothing_from_the_event(shared):
    body = code(shared)
    assert set(re.findall(r"\$\{\{\s*(.*?)\s*\}\}", body)) == ALLOWED_EXPRESSIONS
    for name in ("github.event", "github.head_ref", "github.ref_name", "GITHUB_EVENT_PATH", "GITHUB_HEAD_REF"):
        assert name not in body, f"the job reads {name}"


def check_caller_wakes_when_ci_ends(caller):
    listed = listed_workflows(caller)
    assert sorted(listed) == sorted(pull_request_workflows())
    name = re.search(r"^name: (.+)$", caller, re.M).group(1)
    assert name not in listed, "a workflow that listens for its own runs loops"


def check_caller_skips_events_that_did_not_pass(caller):
    cond = " ".join(code(caller).split("    if: >-\n", 1)[1].split("\n    uses:", 1)[0].split())
    assert cond == (
        "(github.event_name != 'status' || github.event.state == 'success') && "
        "(github.event_name != 'workflow_run' || github.event.workflow_run.conclusion == 'success') && "
        "(github.event_name != 'check_run' || github.event.check_run.conclusion == 'success')"
    )


def check_caller_has_no_other_flagged_trigger(caller):
    assert sorted(triggers(caller)) == sorted(
        ["schedule", "status", "pull_request_review", "workflow_run", "check_run", "workflow_dispatch"])


def check_caller_only_calls_the_shared_job(caller):
    body = code(caller)
    assert re.findall(r"^\s*(?:-\s*)?uses: (.+)$", body, re.M) == [
        "Tatendaz/coderabbit-failover/.github/workflows/reusable-merge-when-clean.yml@merge-when-clean-v1"]
    assert not re.search(r"^\s*(-\s*)?(steps|run):", body, re.M), "the caller runs a step of its own"


def check_zizmor_allows_one_line(zizmor, caller=CALLER):
    block = code(zizmor).split("\n  dangerous-triggers:\n", 1)
    assert len(block) == 2, "no dangerous-triggers rule in .github/zizmor.yml"
    entries = re.findall(r"^      - (.+)$", block[1], re.M)
    assert len(entries) == 1, f"one ignored line, not {entries}"
    m = re.fullmatch(r"merge-when-clean\.yml:(\d+)", entries[0])
    assert m, f"the ignore must name one line of merge-when-clean.yml, not {entries[0]}"
    assert caller.splitlines()[int(m.group(1)) - 1] == "  workflow_run:"
    assert "disable: true" not in block[1]


SHARED_STEP = "      - name: Merge every clean PR\n"
CHECKOUT = "      - uses: actions/checkout@0000000000000000000000000000000000000000\n"
RUN_ID = "$" + "{{ github.event.workflow_run.id }}"

# (check, text, old, new): the check passes on the text and must fail once old becomes new.
BREAKS = {
    "a checkout step": (check_shared_job_has_one_inline_script, SHARED, SHARED_STEP, CHECKOUT + SHARED_STEP),
    "a second script": (check_shared_job_has_one_inline_script, SHARED, SHARED_STEP,
                        "      - name: Extra\n        run: |\n          true\n" + SHARED_STEP),
    "gh pr checkout": (check_shared_job_fetches_nothing, SHARED, "          set -uo pipefail\n",
                       "          set -uo pipefail\n          gh pr checkout 1\n"),
    "artifact download": (check_shared_job_fetches_nothing, SHARED, "          set -uo pipefail\n",
                          "          set -uo pipefail\n          gh run download \"$RUN\"\n"),
    "event text in env": (check_shared_job_reads_nothing_from_the_event, SHARED,
                          "      REPO: ${{ github.repository }}\n",
                          "      REPO: ${{ github.repository }}\n      RUN: " + RUN_ID + "\n"),
    "head ref in the script": (check_shared_job_reads_nothing_from_the_event, SHARED,
                               "          set -uo pipefail\n",
                               "          set -uo pipefail\n          echo \"$GITHUB_HEAD_REF\"\n"),
    "a workflow left out": (check_caller_wakes_when_ci_ends, CALLER,
                            "workflows: [Self-tests, zizmor]", "workflows: [Self-tests]"),
    "listens for itself": (check_caller_wakes_when_ci_ends, CALLER,
                           "workflows: [Self-tests, zizmor]", "workflows: [Self-tests, zizmor, Merge when clean]"),
    "wakes on a run that starts": (check_caller_wakes_when_ci_ends, CALLER,
                                   "    workflows: [Self-tests, zizmor]\n    types: [completed]",
                                   "    workflows: [Self-tests, zizmor]\n    types: [requested]"),
    "a failed run starts the job": (check_caller_skips_events_that_did_not_pass, CALLER,
                                    "github.event.workflow_run.conclusion == 'success'",
                                    "github.event.workflow_run.conclusion != ''"),
    "a failed check run starts the job": (check_caller_skips_events_that_did_not_pass, CALLER,
                                          " &&\n      (github.event_name != 'check_run' || github.event.check_run.conclusion == 'success')",
                                          ""),
    "pull_request_target": (check_caller_has_no_other_flagged_trigger, CALLER,
                            "  workflow_dispatch: {}\n", "  workflow_dispatch: {}\n  pull_request_target: {}\n"),
    "a step in the caller": (check_caller_only_calls_the_shared_job, CALLER,
                             "jobs:\n", "jobs:\n  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: 'true'\n"),
    "another shared job": (check_caller_only_calls_the_shared_job, CALLER,
                           "@merge-when-clean-v1", "@main"),
    "the whole file ignored": (check_zizmor_allows_one_line, ZIZMOR,
                               re.search(r"      - merge-when-clean\.yml:\d+", ZIZMOR).group(0),
                               "      - merge-when-clean.yml"),
    "a second ignored file": (check_zizmor_allows_one_line, ZIZMOR,
                              "    ignore:\n", "    ignore:\n      - selftest.yml\n"),
    "the wrong line": (check_zizmor_allows_one_line, ZIZMOR,
                       re.search(r"merge-when-clean\.yml:\d+", ZIZMOR).group(0), "merge-when-clean.yml:9"),
    "the rule turned off": (check_zizmor_allows_one_line, ZIZMOR,
                            "  dangerous-triggers:\n", "  dangerous-triggers:\n    disable: true\n"),
}

CHECKS = [
    (check_shared_job_has_one_inline_script, SHARED),
    (check_shared_job_fetches_nothing, SHARED),
    (check_shared_job_reads_nothing_from_the_event, SHARED),
    (check_caller_wakes_when_ci_ends, CALLER),
    (check_caller_skips_events_that_did_not_pass, CALLER),
    (check_caller_has_no_other_flagged_trigger, CALLER),
    (check_caller_only_calls_the_shared_job, CALLER),
    (check_zizmor_allows_one_line, ZIZMOR),
]


@pytest.mark.parametrize("check,text", CHECKS, ids=[c.__name__[len("check_"):] for c, _ in CHECKS])
def test_check(check, text):
    check(text)


@pytest.mark.parametrize("name", BREAKS)
def test_check_catches_break(name):
    check, text, old, new = BREAKS[name]
    assert text.count(old) == 1, f"the break does not apply once: {old!r}"
    with pytest.raises(AssertionError):
        check(text.replace(old, new))


def test_every_check_has_a_break():
    assert {c for c, _ in CHECKS} == {b[0] for b in BREAKS.values()}
