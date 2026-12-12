#!/usr/bin/env python3
"""Refuse a commit subject whose scope names a workflow but whose type is not ci."""

import re
import subprocess
import sys
from pathlib import Path

# Not configurable: a second branch would be a second base.
BASE_BRANCH = "main"

WORKFLOW_DIR = ".github/workflows"


class GateError(Exception):
    """This run could not establish the answer, and says so instead."""


def git(root, *arguments, what):
    # A non-zero status is a refusal, never an empty answer read as clean. surrogateescape: `ls-tree
    # -z` prints non-UTF-8 filename bytes raw, and subprocess re-encodes arguments the same way, so
    # `cat-file blob HEAD:<path>` reads the same bytes back.
    command = ("git", "-C", str(root)) + arguments
    done = subprocess.run(command, capture_output=True, text=True,
                          errors="surrogateescape")
    if done.returncode != 0:
        detail = done.stderr.strip() or "no output"
        raise GateError(
            f"cannot {what}: `{' '.join(command)}` exited {done.returncode}: {detail}")
    return done.stdout


# Only a plain block mapping entry at column 0 is read: a guessed name fails silently, so every
# other shape is refused.

MAPPING = re.compile(r"^(?P<key>[A-Za-z_][A-Za-z0-9_.-]*):(?:[ \t]+(?P<value>.*))?$")

# First characters of a non-plain scalar (quoted, anchored, aliased, tagged, block, flow): `name:
# "tests"` must not enter the set carrying its quotes.
NOT_PLAIN = re.compile(r"""["'|>&*![\]{}]""")

# A space before `#` starts a comment in a plain scalar, and a stripped one cannot be told from a
# name containing space-hash at line granularity.
TRAILING_COMMENT = re.compile(r"\s#")


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def skippable(line):
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def tracked_files(root):
    # -z: newline-separated output is git's C-quoted display form under the
    # default core.quotePath, which misses the filter below and drops the
    # workflow from the set. Paths stay raw, decoded byte-exact.
    return tuple(f for f in
                 git(root, "ls-tree", "-z", "-r", "--name-only", "--full-tree", "HEAD",
                     what="list the tracked tree").split("\0") if f)


def workflow_files(files):
    return sorted(f for f in files
                  if f.startswith(WORKFLOW_DIR + "/")
                  and (f.endswith(".yml") or f.endswith(".yaml")))


def refuse_name(workflow, reason):
    raise GateError(
        f"{workflow}: {reason} The workflow-name set would be incomplete, and "
        f"an incomplete set is a green over a gate that was never checked: "
        f"spell the name as a plain top-level `name:` line, or teach this "
        f"check the shape.")


def workflow_name(workflow, text):
    # Column 0 only: a job's or step's `name:` is indented and not the workflow's name.
    lines = text.splitlines()
    tops = [index for index, line in enumerate(lines)
            if not skippable(line) and indent_of(line) == 0
            and (header := MAPPING.match(line)) is not None
            and header["key"] == "name"]
    if len(tops) == 0:
        refuse_name(
            workflow,
            "has no top-level `name:` this reader can read, so the workflow "
            "it defines is unnamed")
    if len(tops) != 1:
        raise GateError(
            f"{workflow} has {len(tops)} top-level `name:` mappings this "
            f"reader can read, and which one names the workflow cannot be "
            f"established")
    at = tops[0]
    # A second match call on the same line reads as a fresh Optional to the type checker.
    header = MAPPING.match(lines[at])
    value = ((header["value"] if header is not None else "") or "").strip()
    if not value:
        refuse_name(workflow, f"the top-level `name:` at line {at + 1} carries no value")
    if NOT_PLAIN.match(value[0]):
        refuse_name(
            workflow,
            f"the top-level `name:` at line {at + 1} is {value!r}, which is "
            f"not a plain scalar")
    if TRAILING_COMMENT.search(value):
        refuse_name(
            workflow,
            f"the top-level `name:` at line {at + 1} carries a trailing "
            f"comment, and where the name ends cannot be read at this line's "
            f"granularity")
    for line in lines[at + 1:]:
        if skippable(line):
            continue
        if indent_of(line) > 0:
            refuse_name(
                workflow,
                f"the top-level `name:` at line {at + 1} continues onto an "
                f"indented line")
        break
    return value


def workflow_name_set(root):
    files = tracked_files(root)
    if not files:
        raise GateError("HEAD tracks no files, so there are no workflows to read")
    names = set()
    for workflow in workflow_files(files):
        names.add(workflow_name(
            workflow,
            git(root, "cat-file", "blob", f"HEAD:{workflow}",
                what=f"read {workflow}")))
    if not names:
        raise GateError(
            f"no workflow under {WORKFLOW_DIR}/ carries a readable `name:`, "
            f"so the workflow-name set is empty and no subject can be judged")
    return names


def fetch_base(root):
    # actions/checkout fetches one commit of one ref, so a main that moved
    # since is absent. Anonymous: checkouts set persist-credentials: false
    # and the repository is public.
    # --unshallow: the grafted boundary hides the head's own ancestry, so a
    # range against a base git cannot see into reports commits the head
    # carries.
    arguments = ["fetch", "--no-tags", "--quiet"]
    if git(root, "rev-parse", "--is-shallow-repository",
           what="ask whether the checkout is shallow").strip() == "true":
        arguments.append("--unshallow")
    arguments += ["origin", f"+refs/heads/{BASE_BRANCH}:refs/remotes/origin/{BASE_BRANCH}"]
    git(root, *arguments, what=f"fetch origin/{BASE_BRANCH}")


# Types are not enumerated; check() looks only at workflow-name scopes.
SUBJECT = re.compile(
    r"^(?P<type>[a-z]+)!?\((?P<scope>[^()]+)\)!?:\s?(?P<summary>\S.*)?$")


def outgoing_commits(root, base):
    listing = git(root, "log", "--format=%H%x09%s", f"{base}..HEAD",
                  what="list the outgoing commits")
    commits = []
    for line in listing.split("\n"):
        if not line.strip():
            continue
        sha, _, subject = line.partition("\t")
        commits.append((sha.strip(), subject.strip()))
    return commits


def check(root):
    fetch_base(root)
    base = git(root, "rev-parse", "--verify",
               f"refs/remotes/origin/{BASE_BRANCH}^{{commit}}",
               what=f"resolve origin/{BASE_BRANCH}").strip()
    names = workflow_name_set(root)
    commits = outgoing_commits(root, base)

    examined = 0
    unexamined = []
    violations = []
    for sha, subject in commits:
        match = SUBJECT.match(subject)
        if match is None:
            # Not a failure: guessing a scope would gate a parse the contributor never wrote.
            # Counted and listed instead.
            unexamined.append((sha, subject))
            continue
        examined += 1
        scope, commit_type = match["scope"], match["type"]
        # `claim` is both a workflow name and the script's scope, so the type rule skips it; a
        # second shared name needs CONTRIBUTING's sentence.
        if scope in names and commit_type != "ci" and scope != "claim":
            violations.append((sha, subject, scope, commit_type))

    if violations:
        plural = "s" if len(violations) != 1 else ""
        verb = "pair" if len(violations) != 1 else "pairs"
        print(f"{len(violations)} commit{plural} in origin/main..HEAD {verb} a "
              f"workflow-name scope with a type other than `ci`:")
        for sha, subject, scope, commit_type in violations:
            print(f"  {sha} {subject}")
            print(f"    scope `{scope}` is the name of a workflow under "
                  f"{WORKFLOW_DIR}/; type `{commit_type}` is not `ci`.")
        print("A workflow's name is a scope only with the `ci` type: use the "
              "`ci` type on that scope, or take a scope that names what the "
              "commit is actually about.")
        return 1

    plural = "s" if examined != 1 else ""
    print(f"Examined {examined} commit subject{plural} in origin/main..HEAD; "
          f"{len(unexamined)} not examined.")
    # The green line states its own reach so it never over-claims.
    print("  Only the OUTGOING range is examined: history already merged into")
    print("  main — the two fix(tests) commits from issue #78 (9c794f8,")
    print("  9b6aa2b) — is never re-judged, and a subject that does not parse")
    print("  (a merge commit, a non-conforming subject) is listed below and is")
    print("  never a failure:")
    for sha, subject in unexamined:
        print(f"    {sha} {subject}")
    print("No commit pairs a workflow-name scope with a type other than `ci`.")
    return 0


def main(argv):
    root = Path(__file__).resolve().parent.parent
    rest = list(argv[1:])
    while rest:
        argument = rest.pop(0)
        if argument == "--root":
            if not rest:
                print("usage: commit_scopes.py [--root DIR]", file=sys.stderr)
                return 2
            root = Path(rest.pop(0))
        else:
            print(f"unknown argument: {argument}", file=sys.stderr)
            print("usage: commit_scopes.py [--root DIR]", file=sys.stderr)
            return 2
    try:
        return check(root)
    except GateError as refusal:
        print(f"commit scopes: {refusal}", file=sys.stderr)
        return 1
    except OSError as failure:
        # git is absent from the runner image, or the argument list is past what the kernel will
        # exec.
        print(f"commit scopes: cannot run git: {failure}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
