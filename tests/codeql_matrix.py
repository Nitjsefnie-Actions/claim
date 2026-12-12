#!/usr/bin/env python3
"""The CodeQL matrix pin, over .github/workflows/codeql.yml."""

from pathlib import Path
import re
import sys
from typing import NoReturn

# No YAML parser (CONTRIBUTING forbids package installs): the pin reads only the lines it depends
# on, and a `Refused` (exit 3) quotes the offending line. Values must be plain scalars. A block
# scalar anywhere and a tab in any indentation are refused file-wide: a block-scalar body can host a
# copy of a pinned line, and nothing about a line proves where the scalar begins.

FILE = ".github/workflows/codeql.yml"

# Indentation of every read line, fixed by the file's layout.
JOBS, JOB, NAME = 0, 2, 4
STRATEGY, STEPS, MATRIX, INCLUDE = 4, 4, 6, 8
STEP, STEP_KEY, WITH_KEY, ENTRY, ENTRY_KEY = 6, 8, 10, 10, 12

# A value starting with any of these is not a plain scalar: block, flow, anchor, alias, tag, quote
# or explicit key.
INDICATORS = "|>{[&*!'\"?"


class Refused(Exception):
    """The file carries a shape this pin does not model."""


def refuse(line, reason) -> NoReturn:
    # NoReturn lets the type checker narrow the optional a refuse() guard just refused on.
    raise Refused(f"{reason}: {line!r}")


def normalise(value):
    # Every `${{ … }}`, not only a wholly-expression value: the job name embeds one.
    return re.sub(r"\$\{\{.*?\}\}",
                  lambda m: "${{ " + m[0][3:-2].strip() + " }}", value)


def structural(lines):
    # A tab-led line counts as no indentation to lstrip(" ") but YAML forbids it, so it is refused
    # rather than read at the wrong column.
    kept = []
    for index, line in enumerate(lines):
        if line.strip() and not line.lstrip().startswith("#"):
            lead = line[:len(line) - len(line.lstrip())]
            if "\t" in lead:
                refuse(line, "a tab in a line's indentation, which YAML forbids")
            kept.append((index, len(line) - len(line.lstrip(" ")), line))
    return kept


def no_block_scalar(lines):
    # The one construct that can host a copy of a pinned line as inert text; the current file has
    # none, so none is admitted.
    for entry in lines:
        text = entry[2].strip()
        if text.startswith("- "):
            text = text[2:]
        # A header comment is legal after the indicator (`run: | # host: x`), so everything from `
        # #` on is dropped before the split; this also keeps a line whose comment carries `: |` from
        # refusing.
        text = text.split(" #")[0].rstrip()
        # The header is line-final, so the LAST colon separates it: a plain key may hold a colon
        # with no space after (`ru:n: |`).
        _, colon, value = text.rpartition(":")
        head = value.strip()[:1]
        if colon and head in ("|", ">"):
            refuse(entry[2], "a block scalar this pin does not model")


def plain(line, value, key):
    value = value.strip()
    if value[:1] in INDICATORS:
        refuse(line, f"`{key}` carries a value this pin does not model")
    if ": " in value:
        refuse(line, f"`{key}` carries two mappings on one line")
    if " #" in value:
        refuse(line, f"`{key}` carries a trailing comment this pin does not read")
    return normalise(value)


def exactly_one(lines, indent, pattern, what):
    # A duplicate key at one indentation is not YAML this pin can choose between.
    found = [entry for entry in lines
             if entry[1] == indent and re.fullmatch(pattern, entry[2].strip())]
    if len(found) != 1:
        refuse(f"[{len(found)} matching lines]",
               f"expected exactly one {what} at indent {indent}")
    return found[0]


def bare(lines, indent, key):
    # A value on an anchor line (`strategy: |`) would make every line the pin reads below it inert
    # scalar text: refused, never stepped over.
    found = [entry for entry in lines
             if entry[1] == indent
             and re.fullmatch(re.escape(key) + r".*", entry[2].strip())]
    if len(found) != 1:
        refuse(f"[{len(found)} matching lines]",
               f"expected exactly one bare `{key}` line at indent {indent}")
    entry = found[0]
    if entry[2].strip() != key:
        refuse(entry[2], f"`{key}` must be a bare key, not carry a value")
    return entry


def entry_pairing(lines, include, steps):
    # The include block is closed: every line is an entry or a continuation.
    entries = []
    current = None
    for index, indent, line in lines:
        if not (include[0] < index < steps[0]):
            continue
        text = line.strip()
        if indent == ENTRY and text.startswith("- "):
            current = {}
            entries.append(current)
            text = text[2:]
        elif indent != ENTRY_KEY:
            refuse(line, "a line inside the include block that is not an entry")
        if current is None:
            refuse(line, "a line under `include:` before the first entry")
        pair = re.fullmatch(r"(language|build-mode): (\S.*)", text)
        if not pair:
            refuse(line, "a matrix entry line this pin does not model")
        if pair[1] in current:
            refuse(line, f"a duplicate `{pair[1]}` in one matrix entry")
        current[pair[1]] = plain(line, pair[2], pair[1])
    return entries


def guarded_step(lines, steps, action):
    # The codeql steps start with `- name:`, so `uses:` sits at STEP_KEY; only the checkout step
    # carries `uses:` on its dash. The step's dash is the last step-indent `- ` between `steps:` and
    # the uses line: other indent-6 dashes are `paths-ignore:` and `cron:` entries.
    prefix = f"github/codeql-action/{action}@"
    uses = [entry for entry in lines
            if entry[1] == STEP_KEY
            and re.fullmatch(r"uses: \S.*", entry[2].strip())
            and entry[2].strip()[len("uses:"):].strip().startswith(prefix)]
    if len(uses) != 1:
        refuse(f"[{len(uses)} matching lines]",
               f"expected exactly one github/codeql-action/{action} step, "
               f"found {len(uses)}: the job would analyse or file nothing")
    dash = [entry for entry in lines
            if steps[0] < entry[0] < uses[0][0] and entry[1] == STEP
            and entry[2].strip().startswith("- ")]
    if not dash:
        refuse(uses[0][2], f"the {action} step's `uses:` sits under no step")
    span = []
    for entry in lines:
        if entry[0] <= dash[-1][0]:
            continue
        if entry[1] < STEP or (entry[1] == STEP
                               and entry[2].strip().startswith("- ")):
            break
        span.append(entry)
    withs = [entry for entry in span
             if entry[1] == STEP_KEY and entry[2].strip() == "with:"]
    if len(withs) != 1:
        refuse(f"[{len(withs)} matching lines]",
               f"expected exactly one bare `with:` in the {action} step")
    return span, withs[0]


def with_value(span, withs, key):
    found = exactly_one(
        [entry for entry in span
         if withs[0] < entry[0] and entry[1] == WITH_KEY],
        WITH_KEY, rf"{key}: (\S.*)", f"`{key}:` under the step's `with:`")
    return plain(found[2], found[2].strip()[len(key) + 1:], key)


def covers_python(text):
    lines = structural(text.splitlines())

    # A same-shape line elsewhere would bind the pin to the wrong region.
    chain = [bare(lines, indent, key) for indent, key in
             ((JOBS, "jobs:"), (JOB, "analyze:"), (STRATEGY, "strategy:"),
              (MATRIX, "matrix:"), (INCLUDE, "include:"), (STEPS, "steps:"))]
    if [entry[0] for entry in chain] != sorted(entry[0] for entry in chain):
        refuse("<order>", "the anchor chain is out of order")
    _, job, _, _, include, steps = chain

    # The job is named for its language, so two entries land as two checks.
    name = exactly_one(lines, NAME, r"name: \S.*", "job `name:` line")
    if not (job[0] < name[0] < steps[0]):
        refuse(name[2], "the job `name:` must sit under the analyze job")
    named = plain(name[2], name[2].strip()[len("name:"):], "name")
    assert "${{ matrix.language }}" in named, (
        f"the analyze job is named {named!r}, which does not interpolate "
        "matrix.language, so every matrix entry would answer to one check "
        "name and none of them would land as its own check")

    # After the anchors, so a valued anchor keeps its own refusal naming the key.
    no_block_scalar(lines)

    entries = entry_pairing(lines, include, steps)
    assert entries, (
        "jobs.analyze.strategy.matrix.include declares no entries, so the "
        "job analyses no language at all")
    for number, entry in enumerate(entries):
        for key in ("language", "build-mode"):
            assert key in entry and entry[key].strip(), (
                f"matrix entry {number} declares no usable {key}: it holds "
                f"{sorted(entry)}, and init is handed an empty {key} for it")
    languages = {entry["language"] for entry in entries}
    assert "python" in languages, (
        "no matrix entry declares `language: python`, so claim.py -- the "
        "program that parses the untrusted comment body -- is never "
        f"analysed: the matrix names {sorted(languages)}")

    span, withs = guarded_step(lines, steps, "init")
    read = with_value(span, withs, "languages")
    assert read == "${{ matrix.language }}", (
        f"the init step's languages is {read!r}, not "
        "'${{ matrix.language }}': each matrix entry would otherwise reach "
        "the analysis of some default language set rather than its own")

    span, withs = guarded_step(lines, steps, "analyze")
    read = with_value(span, withs, "category")
    assert read == "/language:${{ matrix.language }}", (
        f"the analyze step's category is {read!r}, not "
        "'/language:${{ matrix.language }}': the SARIF would land with no "
        "category naming the language, so a run could not be found by the "
        "language it analysed")


def main():
    if len(sys.argv) != 2:
        print(f"usage: {Path(sys.argv[0]).name} <repository root>",
              file=sys.stderr)
        return 2
    path = Path(sys.argv[1]) / FILE
    if not path.is_file():
        print(f"codeql_matrix_covers_python: {FILE} must exist",
              file=sys.stderr)
        return 3
    try:
        covers_python(path.read_text())
    except Refused as refused:
        print(f"codeql_matrix_covers_python: {refused}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
