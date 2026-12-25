#!/usr/bin/env python3
"""The release model: its scripts' decisions, and the workflows wired to them."""
import importlib.util
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(sys.argv[1])


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, path
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read(relative):
    path = root / relative
    if not path.exists():
        raise SystemExit(f"{relative}: missing")
    return path.read_text(encoding="utf-8")


def exactly_one(text, needle, where):
    count = text.count(needle)
    if count != 1:
        raise SystemExit(f"{where}: expected exactly one {needle!r}, found {count}")
    return text.index(needle)


gate = load("release_gate", root / "scripts/ci/release_gate.py")
dispatch = load("release_dispatch", root / "scripts/ci/release_dispatch.py")
guard = load("version_guard", root / "scripts/ci/version_guard.py")


# PR-only rows (the "gate" context) are not waited on by a release.
rules = [
    {"type": "deletion"},
    {"type": "required_status_checks",
     "parameters": {"required_status_checks": [
         {"context": "shellcheck"}, {"context": "actionlint"}, {"context": "gate"}]}},
]
required = gate.required_contexts(rules)
assert required == {"shellcheck", "actionlint"}, required
assert "gate" not in required
try:
    gate.required_contexts({"not": "an array"})
    raise SystemExit("release_gate: a non-array rules document was accepted")
except ValueError:
    pass
try:
    gate.required_contexts([{"type": "required_status_checks",
                             "parameters": {"required_status_checks": [{}]}}])
    raise SystemExit("release_gate: a contextless required check was accepted")
except ValueError:
    pass


# The producing run decides which rows a release judges, not the check name.
SHA = "a" * 40
OTHER = "b" * 40


def check(name, status, conclusion, url, app="github-actions"):
    return {"name": name, "status": status, "conclusion": conclusion,
            "html_url": url, "app": {"slug": app}}


def run(number, event, path, sha=SHA):
    return {"id": number, "event": event, "path": path, "head_sha": sha}


# A /claim publishes a claim row on the default branch tip, and an
# issue_comment run vouches for nothing here; actions/check-runs says so.
runs = [
    run(1, "push", ".github/workflows/tests.yml"),
    run(2, "pull_request", ".github/workflows/tests.yml"),
    run(3, "issue_comment", ".github/workflows/claim.yml"),
    run(4, "push", ".github/workflows/release.yml"),
    run(5, "push", ".github/workflows/actionlint.yml", sha=OTHER),
    run(6, "pull_request_target", ".github/workflows/pr-gate.yml"),
]
checks = [
    check("shellcheck", "completed", "success", "https://x/actions/runs/1/job/1"),
    check("actionlint", "in_progress", None, "https://x/actions/runs/2/job/2"),
    check("claim", "completed", "failure", "https://x/actions/runs/3/job/3"),
    check("release", "completed", "failure", "https://x/actions/runs/4/job/4"),
    check("suites (ubuntu-latest)", "completed", "failure",
          "https://x/actions/runs/5/job/5"),
    check("plan", "completed", "failure", "https://x/actions/runs/6/job/6"),
    check("comment-share", "completed", "success",
          "https://x/actions/runs/2/job/7", app="other-app"),
]
rows, notes = gate.select(checks, runs, SHA, "4", "release", ".github/workflows/release.yml",
                          {"shellcheck", "actionlint", "comment-share", "size-baseline"})
names = [line.split("\t")[2] for line in rows]
assert names == ["shellcheck", "actionlint", "comment-share",
                 "comment-share", "size-baseline"], names
assert any("this job" in note for note in notes), notes
assert any("issue_comment" in note for note in notes), notes
assert rows[1].split("\t")[0] == "in_progress"
assert [line.split("\t")[0] for line in rows[3:]] == ["pending", "pending"]

assert gate.unmet_required(
    ["completed\tfailure\tshellcheck\tgithub-actions"], {"shellcheck"}) == []
assert gate.unmet_required([], {"size-baseline"})
assert not gate.unmet_required(
    ["completed\tsuccess\tshellcheck\tgithub-actions"], {"shellcheck"})


# A dispatch run is recorded against the branch tip, so a listing filtered by head SHA lacks it:
# with no path given, resolve it by run id. A row whose run cannot be read is judged, not shed.
nothing, _ = gate.select([check("release (verify)", "completed", "failure",
                                "https://x/actions/runs/4/job/4")],
                         runs, SHA, "4", "release", None, set())
assert nothing == [], nothing
unread, _ = gate.select([check("release", "completed", "failure",
                               "https://x/actions/runs/9/job/9")],
                        runs, SHA, "4", "release", None, set())
assert [line.split("\t")[2] for line in unread] == ["release"], unread

dispatch_runs = [run(7, "workflow_dispatch", ".github/workflows/tests.yml"),
                 run(8, "workflow_dispatch", ".github/workflows/scorecard.yml"),
                 run(1, "push", ".github/workflows/tests.yml")]
rows, _ = gate.select(
    [check("dispatch gate", "completed", "success", "https://x/actions/runs/7/job/1"),
     check("other dispatch", "completed", "failure", "https://x/actions/runs/8/job/1")],
    dispatch_runs, SHA, None, "release", None, set())
assert [line.split("\t")[2] for line in rows] == ["dispatch gate"], rows

assert dispatch.decide("3.1.0", False, False).ok
assert not dispatch.decide("3.1.0", True, False).ok
assert not dispatch.decide("3.1.0", False, True).ok
assert not any(dispatch.decide(bad, False, False).ok for bad in ("3.1", "v3.1.0", "3.1.0-dev"))


# The tree version must name nothing published.
assert guard.decide("3.1.0-dev", False).ok
assert not guard.decide("3.1.0-dev", True).ok
assert not guard.decide("3.1.0", True).ok
assert guard.decide("3.1.0", False).ok
assert not guard.decide("v3.1.0-dev", False).ok


version = read("VERSION").strip()
assert version.endswith("-dev") or os.environ.get("GITHUB_EVENT_NAME") != "pull_request", (
    f"VERSION is {version!r}: merging must cut no release until it loses -dev")
assert guard.decide(version, False).ok

release = read(".github/workflows/release.yml")
for line in ("workflows: [tests]", "contents: write", "checks: read",
             "actions: read", "queue: max", ".github/scripts/retry.sh?ref=$CLAIM_SELECTOR_SHA",
             "not at $CLAIM_SHA — failing closed", 'gh release create "$CLAIM_TAG"',
             '--target "$CLAIM_SHA"', "--jq .target_commitish"):
    exactly_one(release, line, "release.yml")
lines = release.splitlines()


def holds(condition, facts):
    # GitHub compares strings case-blind and reads an unset value as ''; a shape beyond `||` of `&&`
    # of comparisons is refused rather than guessed.
    def compare(term):
        match = re.fullmatch(r"([\w.]+) (==|!=) '([^']*)'", term)
        assert match, f"release.yml: an `if:` term this model cannot decide: {term!r}"
        return (facts.get(match[1], "").casefold() == match[3].casefold()) == (match[2] == "==")
    arms = (arm[1:-1] if arm[:1] + arm[-1:] == "()" else arm for arm in condition.split(" || "))
    return any(all(map(compare, arm.split(" && "))) for arm in arms)


def step(name, within=lines):
    block = list(itertools.takewhile(lambda line: not line.startswith("      - "),
                                     within[within.index(f"      - name: {name}") + 1:]))
    script = block[block.index("        run: |") + 1:]
    return (next((line[12:] for line in block if line.startswith("        if: ")), None),
            "".join(line[10:] + "\n" for line in script if not line or line.startswith(" " * 10)))


def execute(name, answers=(), within=lines, **given):
    # `answers` is (substring, output, status); any gh call they miss fails.
    with tempfile.TemporaryDirectory() as cell:
        arms = ""
        for index, (needle, output, status) in enumerate(answers):
            Path(cell, f"gh.{index}").write_text(output)
            arms += (f'*{shlex.quote(needle)}*) cat "$0.{index}" >&{1 + bool(status)}; '
                     f'exit {status};;\n')
        gh = f'case "$*" in\n{arms}*) echo "unmodelled gh $*" >&2; exit 99;;\nesac'
        timeout = '[ "$1 $2 $3" = "-k 5 60" ] || exit 125; shift 3; exec "$@"'
        for stub, text in (("gh", gh), ("sleep", ":"), ("timeout", timeout)):
            Path(cell, stub).write_text(f"#!/bin/sh\n{text}\n")
            Path(cell, stub).chmod(0o755)
        shutil.copy(root / ".github/scripts/retry.sh", cell)
        finished = subprocess.run(("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c",
                                   step(name, within)[1]), cwd=cell, capture_output=True, env={
            **os.environ, "PATH": f"{cell}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": cell, "GITHUB_OUTPUT": f"{cell}/out", "CLAIM_REPO": "o/r",
            "CLAIM_SHA": SHA, "CLAIM_TAG": "v9.9.9", **given}, text=True, check=False, timeout=60)
        written = Path(cell, "out")
        return (finished.returncode, finished.stdout + finished.stderr,
                written.read_text() if written.exists() else "")


job_if = " ".join(line.strip() for line in itertools.takewhile(
    lambda line: line.startswith("      "), lines[lines.index("    if: >-") + 1:]))
for case, cuts in ((("push", "main", "success"), True), (("push", "x", "success"), False),
                   (("pull_request", "main", "success"), False),
                   (("push", "main", "failure"), False), (("push", "main", "cancelled"), False)):
    fields = {f"github.event.workflow_run.{key}": value
              for key, value in zip(("event", "head_branch", "conclusion"), case)}
    assert holds(job_if, {"github.event_name": "workflow_run", **fields}) is cuts, case

for content, prerelease in (("3.1.0-dev\n", "dev"), ("3.1.0\n", "")):
    code, printed, out = execute("Read and validate VERSION",
                                 [(f"contents/VERSION?ref={SHA}", content, 0)])
    assert code == 0 and f"prerelease={prerelease}\n" in out, (printed, out)
    fields = {"github.event_name": "workflow_run", "steps.version.outputs.prerelease": prerelease}
    assert holds(step("Create the release")[0], fields) == (prerelease == ""), prerelease

for ref, code in (("refs/heads/main", 0), ("refs/heads/feature", 1)):
    assert execute("Refuse a dispatch that is not on main", CLAIM_REF=ref)[0] == code, ref
TAG, NOTE = "git/ref/tags/v9.9.9", "releases/tags/v9.9.9"
for replies, expected, said in (([(TAG, "HTTP 404", 1), (NOTE, "HTTP 404", 1)], 0, "is free"),
                                ([(TAG, "{}", 0)], 1, "Tag v9.9.9 already exists"),
                                ([(TAG, "HTTP 404", 1), (NOTE, "{}", 0)], 1, "Release v9.9.9 al"),
                                ([(TAG, "HTTP 502", 1)], 1, "could not verify the tag probe")):
    code, printed, _ = execute("Refuse to re-release an existing tag", replies)
    assert code == expected and said in printed, (replies, printed)

# The wait runs the selector the workflow's own commit carries.
for rows, expected, said in (
        ((("shellcheck", "success"), ("actionlint", "skipped"), ("codeql", "neutral")), 0,
         ["Every check passed"]),
        ((("shellcheck", "success"), ("actionlint", "failure")), 1,
         ["did not pass:\n    completed\tfailure\tactionlint"]),
        ((("shellcheck", "success"),), 1, ["pending\t-\tactionlint", "Timed out waiting"])):
    code, printed, _ = execute("Wait for the gates on this commit", [
        (f"contents/scripts/ci/release_gate.py?ref={OTHER}", read("scripts/ci/release_gate.py"), 0),
        ("rules/branches/main", json.dumps(rules), 0),
        (f"commits/{SHA}/check-runs", json.dumps({"check_runs": [check(name, "completed", verdict,
         "https://x/actions/runs/1/job/1") for name, verdict in rows]}), 0),
        (f"runs?head_sha={SHA}", json.dumps({"workflow_runs": runs}), 0)],
        CLAIM_SELF_JOB="release", CLAIM_SELF_RUN_ID="4", CLAIM_SELECTOR_SHA=OTHER,
        CLAIM_SELF_WORKFLOW_REF="o/r/.github/workflows/release.yml@refs/heads/main",
        CLAIM_RELEASE_WAIT_SECONDS="2")
    assert code == expected and all(part in printed for part in said), (rows, printed)
assert (release.count("releases/tags/$CLAIM_TAG"), release.count("HTTP 404")) == (2, 3)

dispatched = read(".github/workflows/release-dispatch.yml")
for line in ("\n  validate:\n", "\n  bump:\n", "\n  decide:\n", "\n  successor:\n", "queue: max",
             "workflows: [release]", "chore(version): Release $CLAIM_VERSION",
             "chore(version): Raise VERSION to $CLAIM_SUCCESSOR", "expected released",
             "needs.decide.result == 'success'",
             "CLAIM_RELEASE_TITLE: ${{ github.event.workflow_run.display_title }}"):
    exactly_one(dispatched, line, "release-dispatch.yml")
assert dispatched.count("environment: main-push") == 2

# SHA is the release commit and main's tip; OTHER's release run started while SHA was the tip.
title = next(line[10:] for line in lines if line.startswith("run-name: "))
source, = {line[21:] for line in lines if line.startswith("          CLAIM_SHA: ")}
for main, commit, ended, tag, note, expected, said in (
        ("9.9.9", OTHER, "success", 1, 1, 0, "Another commit introduced"),
        ("9.9.9", OTHER, "skipped", 1, 1, 0, "Another commit introduced"),
        ("9.9.9", SHA, "skipped", 1, 1, 1, "the release run concluded skipped"),
        ("9.9.9", SHA, "success", 1, 0, 1, "the release for v9.9.9 did not happen"),
        ("9.9.9", SHA, "success", 0, 1, 1, "the release for v9.9.9 did not happen"),
        ("9.9.9", SHA, "success", 0, 0, 0, "version=9.9.9\nsuccessor=9.9.10-dev\n"),
        ("9.9.10-dev", SHA, "success", 0, 0, 0, "no release in flight")):
    code, printed, out = execute("Verify the release and decide its successor", [
        (f"release_dispatch.py?ref={OTHER}", read("scripts/ci/release_dispatch.py"), 0),
        ("VERSION?ref=refs/heads/main", main, 0), (f"VERSION?ref={SHA}", "9.9.9", 0),
        ("commits?path=VERSION", SHA, 0), (TAG, "HTTP 404", tag), (NOTE, "HTTP 404", note)],
        dispatched.splitlines(), CLAIM_RELEASE_TITLE=title.replace(source, commit),
        CLAIM_RELEASE_CONCLUSION=ended, CLAIM_SELECTOR_SHA=OTHER)
    assert code == expected and said in (out or printed), (commit, ended, printed, out)

tests = read(".github/workflows/tests.yml")
for line in ("scripts/ci/version_guard.py decide", 'core="${version%%-*}"', "HTTP 404",
             'git/ref/tags/v$core', "could not verify the tag probe for v$core — failing closed"):
    exactly_one(tests, line, "tests.yml")

# No workflow runs gitleaks itself: the scan is the secret-scan action.
for workflow in sorted((root / ".github/workflows").glob("*.yml")):
    assert "gitleaks detect" not in workflow.read_text(), (
        f"{workflow.name} runs gitleaks itself instead of the shared scan")

config = read(".gitleaks.toml")
assert "useDefault = true" in config
sections = [line for line in config.splitlines() if line.startswith("[")]
assert sections == ["[extend]"], (
    f".gitleaks.toml adds a section beside [extend]: {sections}")

print("release model: decisions and wiring pinned")
