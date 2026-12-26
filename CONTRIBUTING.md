# Contributing to claim

Issues and pull requests are welcome — especially ones that show the action
assigning, refusing or announcing something other than what `README.md` says it
does. This action runs with a token that can write to an issue tracker, driven
by a comment body a stranger wrote, so a report that says "this treats X as a
command and it should not, here is the body" is the most valuable thing you can
send.

## LLM and agent contributions are welcome

You may use an LLM or a coding agent to write your contribution. There is no
penalty, no separate review queue, and no expectation that you rewrite its
output by hand. Much of this repo is written that way.

Two conditions, and they are about honesty rather than provenance:

1. **Disclose the model** with a trailer on each commit it authored:

   ```
   Co-Authored-By: <Model Name> <noreply@example.com>
   ```

   e.g. `Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>`. The plain
   model name — a context-window suffix like `(1M context)` is not part of it.
   One primary-author trailer per commit.

   Before pushing, inspect every outgoing commit rather than checking only the
   tip:

   ```bash
   git log --format='%h %(trailers:key=Co-Authored-By,valueonly)' origin/main..HEAD
   ```

   A present trailer is not enough: its value must exactly match the model's
   standardized identity. For GPT-6 Astra that identity is
   `GPT-6 Astra <noreply@openai.com>`; slug, case, and hyphen variants such as
   `gpt-6-astra` and `GPT-6-Astra` are not equivalent.

2. **Do not submit claims you have not verified.** Paste the command and its
   real output. "Tests pass" without the run is not evidence. A stub that
   answers every call the same way passes a suite that proves nothing.

If a maintainer's reply reads like it was drafted by an agent, it probably was.
That is fine in both directions.

## A new file is invisible until you name it

`.gitignore` denies by default: it starts with `*` and names back exactly what
the repository ships. A file you create is **untracked and unstaged and will
not appear in `git status`** until it is named there. Git never looks inside a
directory it has already ignored, so re-open the directory before naming its
contents:

```
*
!tests/
tests/*
!tests/*.sh
```

Prove a change to it rather than reading it: seed a junk file in the directory
you changed, check `git check-ignore -v` refuses that file, and check
`git status --porcelain` is clean with every shipped file tracked.

## Getting it running

You need `shellcheck`, a Python 3.15 interpreter, and the suite's runner,
pytest with pytest-xdist, which `.github/scripts/pytest.sh` installs
hash-pinned into a venv of its own. The action needs `bash` and `gh` on the
runner and provisions a CPython 3.15.x for itself through
`actions/setup-python`: the one in the runner's tool
cache, so the patch level follows the runner image, or else a download of
the newest 3.15.x the versions manifest lists (`macos-latest` downloads, as
of 2026-11). CI runs the suite through `Nitjsefnie-Actions/test-ratchet` on
3.14 and 3.15, so put a 3.15 (or 3.14) `python3` first on your PATH.
The action's Python uses only the standard library.

```bash
python3 --version     # 3.15 (or 3.14)
RUNNER_TEMP="$(mktemp -d)" .github/scripts/pytest.sh -n auto tests/   # the exit status is the verdict
shellcheck tests/*.sh
python3 -m py_compile claim.py
```

The suite runs `claim.py` as a real subprocess with a stub `gh` earliest on
`PATH`, so a case can assert both the API calls that were made and the ones
that were not. Each case is a bash function in `tests/run.sh`, listed in its
`cases` array, and `tests/test_run.py` runs each one as a pytest test in a
bash of its own; if a case needs a new fixture, add it beside the others.

You cannot exercise the action end to end without a repository to install it
in. Point a scratch repository's workflow at your branch —
`uses: <your-fork>/claim@<your-branch>` — and comment on a real issue there.

## The coverage floor

The `tests` workflow runs the suite through `Nitjsefnie-Actions/test-ratchet`,
whose `report` job combines the shards' coverage and gates it against a
committed floor that only rises: `coverage.python` in
`.github/ci-thresholds.json`, beside `measured`, on the ubuntu-latest 3.15
cell. On a push to main, when the figure exceeds the recorded `measured` by
more than the 1.5-point hysteresis, `report` sets `measured` to the figure
and `floor` to the figure minus the 1.5-point gap, rounded down to one
decimal, unless the old floor is higher, and commits the raised records.
A pull request that lowers a floor in its own thresholds file is still
gated by its base's. Raise coverage by writing tests; never edit a floor to
fit a result.

## CI conventions

The required checks in `tests.yml` include a full-history secret scan on
pull requests and pushes to main. The separate daily scan covers skipped
commits without starting a second scan for every push.

The local commit check allows `fix(claim)` because `claim` names both the
script and a workflow. The shared commit-scopes action would reject that
subject. The check stays in the existing job, since a new job would be a
new required status context.

The audit covers the requirements files at the root and under
`.github/workflows/`. The pip-audit manifest pins the tool but lets its
dependencies resolve afresh. Retrying the whole install covers errors
such as HTTP 504 that pip's retry list misses.

The actionlint job keeps curl's timeouts in `download.sh`, verifies the
archive checksum and uses the same install backoff as the `suites` job of
`tests.yml` via `retry.sh`. The shared `.github/workflows/requirements.txt`
lets the `suites` job extract Ruff with its hashes from the same file. A
zizmor audit error (exit 1), such as a failed GitHub API call, gets up to
three attempts with waits of 15 and 30 seconds. Findings (exits 11–14) and
other errors fail immediately.

actionlint accepts workflows, not a composite action as a top-level file,
so the job reads `action.yml` with the runner's `yq` and copies its steps
into a generated workflow that is linted and never executed. `yq` writes
JSON, which is valid YAML, so the job needs no YAML library.

The push trigger's `paths-ignore` is a deny-list because an allow-list
would silently skip a new path the job should read. It names only files
the job never reads. The pull request trigger has no path filter: the
check is required, and GitHub would wait forever for a run that a filter
skipped.

## House style

- **Comments explain why, not what.** The checks in `claim.py` defend against
  something invisible from the code — GitHub silently
  ignoring an assignee it will not accept, a comment body carrying carriage
  returns from a Windows client, a `DELETE` that must name exactly one login so
  a second assignee survives. If you change such a line, change the comment
  with it.
- **The comment body is data, never program text.** It reaches the script
  through the environment and is never interpolated into a shell command or
  into a `run:` block. A patch that puts `${{ github.event.comment.body }}`
  inside a `run:` will be refused whatever else it does.
- **Tests pin behaviour, not implementation.** A test that would still pass
  with the bug reintroduced is not worth adding. Break the line you are
  protecting, watch the case fail, restore it — and say in the pull request
  which case failed and what it printed.

## Commit messages

Conventional Commits, and the scope is **required** rather than optional:

```
<type>(<scope>): <summary>

<body — why the previous behaviour was wrong>

Co-Authored-By: <Model Name> <noreply@example.com>
```

The summary is imperative, lower case, no trailing full stop, and fits in 72
characters. The body is where the reasoning goes; a one-line commit is fine
when the summary genuinely says everything.

**Types**

| Type | For |
|---|---|
| `feat` | new behaviour a caller can observe |
| `fix` | a defect in behaviour a caller can observe |
| `docs` | documentation only |
| `test` | the suite and its stub only |
| `ci` | workflows, Dependabot, repository automation |
| `refactor` | no observable change in behaviour |
| `perf` | faster, with the measurement in the body |
| `chore` | housekeeping that fits nothing above |
| `revert` | undoing an earlier commit, which it names |

**Scopes** — the SUBJECT of the change, not the directory it landed in. That
distinction is what stops every scope collapsing into its type: `test(claim)`
adds a case for the script, while `test(harness)` changes the machinery that
runs the cases, and a directory-named scope could not tell those apart.

| Scope | Subject |
|---|---|
| `action` | the action's interface — the inputs and the step in `action.yml` |
| `claim` | the decision itself, in `claim.py`; with type `ci`, the `claim` workflow |
| `harness` | the test machinery — `tests/test_run.py`, the case helpers in `tests/run.sh` and the `gh` stub |
| workflow name | the workflow with that name, such as `claim`, `codeql`, `actionlint`, `tests`, or `scorecard` |
| `deps` | a dependency bump; what Dependabot is configured to emit |
| `readme` | the installation and usage guide in `README.md` |
| `contributing` | the contribution guide in `CONTRIBUTING.md` |
| `security` | the vulnerability reporting policy in `SECURITY.md`, not script hardening |
| `coc` | the community conduct policy in `CODE_OF_CONDUCT.md` |
| `templates` | the issue and pull-request forms |
| `repo` | repository furniture — `LICENSE`, `.gitignore`, repository settings |

For a workflow change, use type `ci` and that workflow's **name** as the scope
(the top-level `name:` in its YAML), not `ci`. The type disambiguates shared
names: `ci(claim)` changes the workflow, while `fix(claim)` fixes the script.
The harness has its own scope rather than sharing the `tests` workflow's
name, so `ci(tests)` and `test(harness)` can never be confused for one
another. Dependency bumps are the exception: use `ci(deps)`, including
bumps inside workflows, to match Dependabot. Repository automation that is not
a workflow uses its subject, such as `ci(templates)` or `ci(repo)`.

A change to `tests/` machinery with no workflow involved never takes scope
`tests`: `tests` names the tests workflow, so a `fix(tests)` subject for such a
change reads as a workflow change, and a contributor copying it repeats the
mistake. Changes to `tests/commit_scopes.py` take scope `harness` — the
subject is the test machinery — and only a change to the `tests` workflow
itself is `ci(tests)`.

Scopes identify commit subjects more precisely than the broader `area:` issue
labels (`action`, `ci`, `claim`, `docs`, `repo`, `tests`); they need not match
one-to-one, so the four document scopes all fall under `area: docs`.

A change that genuinely spans two scopes is usually two commits. Where it is
not, name the scope the change is *about*, not the largest directory it
touched.

**Breaking changes carry a footer.** This action is consumed by commit SHA, so
a caller upgrades deliberately and reads what changed on the way. Anything that
removes or renames an input, changes an input's default, or changes what the
action does to an issue is breaking, and says so:

```
feat(action)!: take the commenter's type as an input

BREAKING CHANGE: a caller that pinned an earlier SHA and passes inputs
positionally must now pass actor-type, or the bot check is inert.
```

The `!` and the `BREAKING CHANGE:` footer are both required — the marker is
what a reader skimming `git log --oneline` sees, and the footer is what tells
them whether it affects them.

Examples of ordinary ones:

```
fix(claim): confirm the assignment instead of assuming it
test(claim): pin that a DELETE names exactly one login
test(harness): let the gh stub answer by request, not by sequence
ci(codeql): analyse the actions language as well
docs(readme): say why the caller keeps its own prefilter
ci(deps): bump github/codeql-action/init from 4.37.7 to 4.37.9
```

That last one is not hand-written: `.github/dependabot.yml` configures the
prefix, so Dependabot's own pull requests arrive in this form and nobody has to
rewrite them.

**Releases follow semantic versioning.** A release containing any breaking
commit bumps the major version (`v1.1.0` → `v2.0.0`). Otherwise a release with
a `feat` commit bumps the minor version, and any other release bumps the patch
version. The `!` marker is what decides it, so a breaking change never ships
as a minor release.

### Cutting a release

`VERSION` at the repository root carries the next version. Between releases it
keeps a `-dev` suffix (`3.1.0-dev`), and a release is that suffix being
dropped: `.github/workflows/release.yml` waits for the contexts the branch
rules require on the pushed commit, then tags `v<VERSION>` and publishes the
release with generated notes. Consumers pin the action by commit SHA — the
release's target commit — so the tag names what they already use.

The shared release-dispatch action tags an already tested head. Here the
dispatch first writes `VERSION`, so the release waits for checks on that
new commit. Starting from a tag push would create the tag before those
checks passed.

`release.yml` is one job with a `sha` input, not separate build and
publish jobs with a `replace` input: a release here attaches no files, so
there is nothing to build or replace, and `sha` lets a dispatch name the
commit to release.

It never edits `VERSION` itself. Whether the next release is a patch, a minor
or a major is a judgement about what changed, and a workflow that guessed it
would be wrong exactly where it matters. To release, run
`.github/workflows/release-dispatch.yml` with the version to cut: it refuses a
version that is already tagged or already published, pushes that version to
`main`, and the test run the push starts hands the commit to `release.yml`.
When the release lands, the same workflow raises `VERSION` to the next
development version (`3.1.0` → `3.1.1-dev`, the patch raised by one), so
`main` never keeps naming a spent version. A minor or major release starts
from a `VERSION` a human has already raised; the successor is only the safe
default.

Two refusals keep a wrong version from shipping. The `tests` workflow refuses
a pull request whose `VERSION` names a tag that already exists, so a spent
version reds where it is written. `release-dispatch.yml` refuses the same
version at the point of release. Neither needs anything from a contributor
who is not cutting a release: with the `-dev` suffix in place, merging cuts
nothing.

## Issues

Use the [issue form](.github/ISSUE_TEMPLATE/issue.md). Its section order is
fixed and its **Description is observed behaviour only** — what is actually
wrong, not the mechanism and not the fix. A proved mechanism still goes under
Suggested Fix, marked unverified. That is not pedantry: a report whose
description is a hypothesis sends the reader to the wrong place when the
hypothesis is wrong, and it often is.

Not reliably reproducible? Drop the Reproduction Steps section entirely and say
so in the description, rather than writing steps that do not trigger it.

Something exploitable — a body this action treats as a command when it should
not, a way to make it write to an issue the commenter should not reach — goes
to a [security advisory](https://github.com/Nitjsefnie-Actions/claim/security/advisories/new),
not the tracker.

### Claim it before you start

Comment `/claim` on an open, unassigned issue and this repository's own
[`claim` workflow](.github/workflows/claim.yml) assigns you, no write access
needed. It runs this action against this repository, so a claim that does not
work is itself a bug report.

The body must be the command after trimming, optionally followed by the
issue's number with or without `#`. "I'll `/claim` this one" is not an
attempt to run a command — no line of it starts with one — so it gets no
reply; a line that does start with a command word but is not exactly one
command is declined with a comment on the issue and a failed run, as are a
wrong carried number, a closed issue and a pull request. A bot's comment is
declined in the run log only, and an issue somebody already holds is
answered without changing assignments — unless its claim has expired
(see “Claim expiry” in the README), in which case `/claim` may take it
over. Re-read the issue afterwards and
confirm your login is in `assignees`: a posted comment is not a claim.

Release an issue you stop working, before the merge that closes it — the action
acts on open issues only, so a stale assignment on a closed one can no longer
be removed.

## One maintainer, on purpose

One person maintains this project,
[@Nitjsefnie](https://github.com/Nitjsefnie), and that is the shape it is meant
to have rather than a stage it is passing through. It is written down here so a
contributor does not have to infer it from how long a pull request sits.

As of 2026-10-02 there was no second maintainer to fall back on: the
organisation had one member, the repository one collaborator holding admin and
push, no teams, no CODEOWNERS file, and none of the three rulesets named a
bypass actor. That is a reading of the repository on that date rather than a
promise that it holds after it, so re-check it before treating it as current:

```bash
gh api orgs/Nitjsefnie-Actions/members --jq '.[].login'
gh api repos/Nitjsefnie-Actions/claim/collaborators \
  --jq '.[] | "\(.login) admin=\(.permissions.admin) push=\(.permissions.push)"'
gh api orgs/Nitjsefnie-Actions/teams --jq 'length'
git ls-files | grep -i codeowners
gh api repos/Nitjsefnie-Actions/claim/rulesets --jq '.[].id' |
  while read -r id; do
    gh api "repos/Nitjsefnie-Actions/claim/rulesets/$id" --jq '.bypass_actors'
  done
```

[SECURITY.md](SECURITY.md) says what that means for someone reporting a
vulnerability: the response times it promises, and the explanation of a delay,
are one person's.

## Pull requests

Small and single-purpose beats large and comprehensive. One logical change per
commit, in the form the [Commit messages](#commit-messages) section sets out.

Claim the issue before you start, then name it in the pull request's
**Related Issues and Pull Requests** section.

In the description, include what changed, why, and the actual output of the
tests you ran.

If you find a second defect while fixing the first, **file it** rather than
folding it in. A commit that fixes two things is a commit that cannot be
reverted for one of them.
