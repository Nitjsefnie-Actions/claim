#!/usr/bin/env python3
"""Handle exact issue-assignment commands, using gh for transport."""

from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
import time


# GitHub refuses a comment body over 65,536 characters. say() replaces a longer reply rather than
# posting it, so a reply quoting an unbounded slice of the commenter's body cannot be sized by the
# commenter, for any reply added later too.
MAX_COMMENT = 65536

# An App installation token (the default `${{ github.token }}`) is refused by `GET /user` with HTTP
# 403 "Resource not accessible by integration" (verified on an Actions runner), while a user token
# gets 200. Only this verified refusal earns the None below; any other failure raises, because
# folding it into the same answer would silently switch the self-account guard off.
#
# Matched in gh's MESSAGE LINE on stderr: the same text also sits in the JSON error body on stdout
# (gh 2.98.0), so matching the body would call a healthy 200 a refusal.
INSTALLATION_REFUSAL = "Resource not accessible by integration"

# The `assigner` of this action's assignments with the default token.
INSTALLATION_ACCOUNT = "github-actions[bot]"

# Transient failures (HTTP 5xx, 429, a connection cut mid-answer) are retried. gh sets no time
# limit, so three attempts of 30s with pauses of 2s then 4s hold one call to 96s, inside the
# five-minute job timeout.
GH_ATTEMPTS = 3
GH_RETRY_WAIT = 2
GH_TIMEOUT = 30


class IssueDeletedError(Exception):
    """The issue no longer exists, so there is nothing left to act on."""


def read_stderr(probe):
    # GH_DEBUG or DEBUG puts gh's log before its own message. At `api`, gh 2.98.0 logs this line for
    # a cut-off body, right after the headers, and can exit 0. A body it printed can hold it too.
    log, _, message = probe.stderr.rpartition("\n* Request took ")
    cut_off = re.search(r"\n< .*\n\n\* cannot read body: .*\Z", log)
    return bool(cut_off) and not log.endswith("\n" + probe.stdout), message


def transient_failure(head, message):
    status = re.match(r"HTTP/\S+ (\d{3})", head)
    if status:
        # gh 2.98.0 writes a `gh: ` line for every error answer it can read. Without one the body
        # was cut off, corrupted or not the JSON it claims, whatever the status.
        return status[1] == "429" or status[1][0] == "5" or not re.search("(?m)^gh: ", message)
    # No answer: only Go's url.Error rendering (`METHOD "url": cause`) or gh's shorter DNS
    # diagnostic count, with or without a `gh: ` prefix. Everything else is decisive, such as gh's
    # exit-4 advice.
    return re.search(r'(?m)^(?:gh: )?(?:[A-Za-z]+ "https?://[^"\n]+": |error connecting to \S+)',
                     message) is not None


def _gh_call(argv, stdin=None):
    # `head` is any status line and headers, probe.stdout the body. OSError (no gh) propagates.
    attempts = 0
    while True:
        attempts += 1
        try:
            probe = subprocess.run([*argv, "--include"], check=False, capture_output=True,
                                   text=True, input=stdin, timeout=GH_TIMEOUT)
            head, _, probe.stdout = probe.stdout.partition("\n\n")
            cut_off, message = read_stderr(probe)
            probe.returncode = probe.returncode or int(cut_off)
            final = probe.returncode == 0 or not (cut_off or transient_failure(head, message))
        except subprocess.TimeoutExpired:
            # 124 is the exit status timeout(1) gives a command it ended.
            probe = subprocess.CompletedProcess(
                argv, 124, "", f"gh did not finish within {GH_TIMEOUT} seconds\n")
            head, final = "", False
        if final or attempts >= GH_ATTEMPTS:
            return probe, head, attempts
        time.sleep(GH_RETRY_WAIT * 2 ** (attempts - 1))


def gh_answer(*args, stdin=None):
    # A POST retried after a lost answer can apply twice: GitHub may have acted on a request whose
    # reply was cut off, and no retry can tell that from one that never happened.
    argv = ["gh", "api", *args]
    probe, head, attempts = _gh_call(argv, stdin=stdin)
    if probe.returncode != 0:
        # Whole stderr, not the first line: it was captured, so the run log has it only from here.
        sys.stderr.write(probe.stderr)
        if "This issue was deleted (HTTP 410)" in read_stderr(probe)[1]:
            # A bare 410 does not establish deletion; GitHub's message does.
            raise IssueDeletedError
        if attempts > 1:
            sys.stderr.write(f"{' '.join(argv)} failed after {attempts} attempts\n")
        raise subprocess.CalledProcessError(probe.returncode, argv)
    # Captured to be classified; a warning on a healthy call still reaches the log.
    sys.stderr.write(probe.stderr)
    return head, probe.stdout


def gh(*args, stdin=None):
    return gh_answer(*args, stdin=stdin)[1]


def own_identity():
    # None only for the nonzero exit whose message carries INSTALLATION_REFUSAL, because the caller
    # skips the self-account guard on None. Every other failure raises, a 200 with an unreadable
    # body included.
    probe, _, attempts = _gh_call(["gh", "api", "user"])
    if probe.returncode != 0:
        if INSTALLATION_REFUSAL in read_stderr(probe)[1]:
            return None
        # Whole stderr: the second line of gh's advice to an unauthenticated caller names the fix.
        # With one attempt the message stays byte-for-byte what the identity table pins.
        retried = "" if attempts == 1 else f", after {attempts} attempts"
        raise ValueError("cannot establish which account this token posts as: the /user lookup "
                         "failed for a reason other than the documented installation-token refusal"
                         f"{retried}, and reported: "
                         + (probe.stderr.strip() or f"nothing, exit status {probe.returncode}"))
    identity = json.loads(probe.stdout)
    if not isinstance(identity, dict) or not isinstance(identity.get("login"), str):
        raise ValueError("identity snapshot must contain a login string")
    return identity["login"]


def assignee_logins(issue):
    if not isinstance(issue, dict) or not isinstance(issue.get("state"), str):
        raise ValueError("issue snapshot must contain a state string")
    if not isinstance(issue.get("assignees"), list):
        raise ValueError("issue snapshot must contain an assignees array")
    for assignee in issue["assignees"]:
        if not isinstance(assignee, dict) or not isinstance(assignee.get("login"), str):
            raise ValueError("issue snapshot assignees must be objects with string logins")
    return [assignee["login"] for assignee in issue["assignees"]]


def snapshot(endpoint):
    return json.loads(gh(endpoint))


def open_claims(repo, actor):
    result = json.loads(gh("-X", "GET", "search/issues", "-f",
                           f"q=repo:{repo} is:issue is:open assignee:{actor}"))
    # A missing, string or bool total is unreadable: proceeding would compare the cap against an
    # unestablished number. Verified live with the default token: total_count carries the full count
    # without pagination, `assignee:` matches case-insensitively, and collaborators/permission
    # answers 200 for an outsider (role_name "read") as for the owner.
    if not isinstance(result, dict):
        raise ValueError("search snapshot must contain a total_count integer")
    total = result.get("total_count")
    if isinstance(total, bool) or not isinstance(total, int):
        raise ValueError("search snapshot must contain a total_count integer")
    return total


def actor_role(repo, actor):
    result = json.loads(gh(f"repos/{repo}/collaborators/{actor}/permission"))
    if not isinstance(result, dict):
        raise ValueError("role snapshot must contain a role_name string")
    role = result.get("role_name")
    if not isinstance(role, str):
        raise ValueError("role snapshot must contain a role_name string")
    # A custom role reports its own name here and the endpoint exposes its base only through the
    # folded `permission` field (triage folds to read, maintain to write), so it counts as that base
    # level (README).
    if role in ("read", "triage", "write", "maintain", "admin"):
        return role
    base = result.get("permission")
    if base not in ("read", "triage", "write", "maintain", "admin"):
        raise ValueError("role snapshot must give a readable role")
    return base


def cap_reply(repo, actor, caps):
    # Both /claim paths (fresh, takeover) read their limit here so they cannot drift. A cap of 0
    # refuses before the search call.
    role = actor_role(repo, actor)
    cap = caps.get(role)
    if cap == 0:
        return (f"@{actor} claiming is disabled for your role ({role}) in "
                "this repository. A maintainer can still assign you by hand.")
    if cap is not None and cap > 0:
        total = open_claims(repo, actor)
        if total >= cap:
            claims = "claim" if total == 1 else "claims"
            return (f"@{actor} you already hold {total} open {claims} in "
                    f"this repository, and the cap for your role ({role}) is "
                    f"{cap}. Comment `/unclaim` (or `/release`) on one you "
                    "are giving up, then `/claim` again.")
    return None


def event_assigner(event):
    # On `assigned` and `unassigned` events `actor` is the assignee; only `assigner` names who made
    # the change.
    assigner = event.get("assigner") if isinstance(event, dict) else None
    if not isinstance(assigner, dict) or not isinstance(assigner.get("login"), str):
        return None
    return assigner["login"]


def claim_age_days(event):
    # None means the age was never established: the caller treats it as NOT expired.
    text = event.get("created_at") if isinstance(event, dict) else None
    if not isinstance(text, str):
        return None
    if text.endswith("Z"):
        # fromisoformat() reads a trailing Z only from Python 3.11, and a
        # runner can be older; "+00:00" parses everywhere.
        text = text[:-1] + "+00:00"
    try:
        created = datetime.fromisoformat(text)
    except ValueError:
        return None
    if created.tzinfo is None:
        return None
    return (datetime.now(timezone.utc) - created).total_seconds() / 86400


def expired_of(current, holders, limit):
    # Expiry is STRICTLY older than `limit` days; an unreadable age is never expired.
    expired = []
    unreadable = []
    for login in sorted(holders):
        age = claim_age_days(current.get(login))
        if age is None:
            unreadable.append(login)
        elif age > limit:
            expired.append((login, int(age)))
    return expired, unreadable


def assignments_are_ours(current, assignees, identity):
    # Only writes the action itself made are ever removed; the tie-break and both expiry paths share
    # this proof.
    assigners = {event_assigner(current[login])
                 for login in assignees if login in current}
    if any(login not in current for login in assignees) or len(assigners) != 1:
        return False
    (assigner,) = assigners
    own = identity if identity is not None else INSTALLATION_ACCOUNT
    return assigner is not None and assigner.casefold() == own.casefold()


def holders_text(expired):
    return " and ".join(
        f"@{login} (held {days} day(s))" for login, days in expired)


def holders_log(expired):
    return ", ".join(f"{login} (held {days} day(s))" for login, days in expired)


def takeover_reply(expired, actor):
    claim = "claim" if len(expired) == 1 else "claims"
    verb = "has" if len(expired) == 1 else "have"
    return (f"The expired {claim} of {holders_text(expired)} "
            f"{verb} been taken over by @{actor}.")


def release_reply(expired, actor):
    return (f"@{actor} has released "
            + " and ".join(f"@{login}'s expired claim (held {days} day(s))"
                           for login, days in expired)
            + ".")


def event_pages(endpoint):
    # One call per page, so GH_TIMEOUT bounds a page and a retry repeats only that page.
    page = f"{endpoint}/events?per_page=100"
    while page:
        head, body = gh_answer(page)
        yield json.loads(body)
        following = re.search('(?m)^Link: .*?<([^>]+)>; rel="next"', head)
        page = following and following[1]


def assignment_timeline(pages, relevant):
    # A field this function cannot read leaves a login out of the map rather than raise, so the
    # caller bails with an explanation instead of the whole issue going dark.
    current = {}
    # Logins are case-insensitive, so an unassigned event spelled differently from the issue payload
    # is the same signal; skipping it would leave a stale assigned to win and delete a live claim.
    # Keys use the issue payload's spelling, so the caller's lookups and its `assignees[]=` DELETE
    # name the spelling GitHub returned.
    spellings = {login.casefold(): login for login in relevant}
    events = []
    for page in pages:
        if not isinstance(page, list):
            raise ValueError("issue events must be an array of pages")
        for event in page:
            if not isinstance(event, dict):
                raise ValueError("issue events must contain event objects")
            if event.get("event") not in ("assigned", "unassigned"):
                continue
            assignee = event.get("assignee")
            if not isinstance(assignee, dict) or not isinstance(assignee.get("login"), str):
                continue
            login = spellings.get(assignee["login"].casefold())
            if login is None:
                continue
            identifier = event.get("id")
            if isinstance(identifier, bool) or not isinstance(identifier, int):
                continue
            events.append((identifier, event["event"], login, event))
    # A cycle ends at the LAST event for a login, hence the replay in id order.
    for _, kind, login, event in sorted(events, key=lambda entry: entry[0]):
        if kind == "assigned":
            current[login] = event
        else:
            current.pop(login, None)
    return current


def mention(logins):
    return ", ".join("@" + login for login in logins)


def control_escape(text):
    # ESC (U+001B) is the motivating case: the Actions run log renders ANSI sequences, so a raw
    # control character in a declined line recolours the log, and the reply carries it into the
    # posted comment.
    return re.sub(
        "[\x00-\x1f\x80-\x9f]",
        lambda found: f"\\x{ord(found.group()):02x}",
        text,
    )


def quote_attempt(text):
    # Backslash escapes do not work in a code span, and a span closes only at a backtick run of
    # exactly equal length, so a delimiter one longer than the longest run in the text cannot be
    # ended by it. A text with no backtick is quoted as `text`, the shape every existing decline
    # reply pins.
    longest = max(map(len, re.findall(r"`+", text)), default=0)
    if longest == 0:
        return f"`{text}`"
    run = "`" * (longest + 1)
    return f"{run} {text} {run}"


def input_env(name):
    # Keep direct callers working while the action uses repository-prefixed names;
    # presence matters because an explicitly empty input must still be validated.
    prefixed = f"CLAIM_{name}"
    if prefixed in os.environ:
        return os.environ[prefixed]
    return os.environ[name]


def main():
    # Keep shell command recognition: remove CR, then trim only ASCII whitespace.
    command = input_env("BODY").replace("\r", "").strip(" \t\n\r\v\f")

    actor_type = input_env("ACTOR_TYPE")
    if not actor_type:
        raise ValueError("invalid actor-type: expected a nonempty account type")
    if actor_type != "User":
        print("not a user: " + actor_type.splitlines()[0])
        return 0

    issue = input_env("ISSUE")
    repo = input_env("REPOSITORY")
    actor = input_env("ACTOR")

    # Every reply is authored by the token's account, so a user token would re-trigger this action
    # with its own replies (the Bot prefilter stops only accounts GitHub marks Bot) and a reply
    # quoting `/unclaim` would be answered with itself forever. `/user` is available before the
    # action has ever assigned on the issue, which the assignment-event attribution below is not, so
    # the loop is broken here, silently: a posted refusal would be the next turn.
    identity = own_identity()
    # identity is None only when `/user` refused an App installation token (the default `${{
    # github.token }}`), whose comments are Bot-typed and already refused by the User check above.
    # Every other `/user` failure ends the run inside own_identity, before anything is posted.
    # Logins are case-insensitive and the comment event and /user can differ in case, so both sides
    # fold.
    if identity is not None and actor.casefold() == identity.casefold():
        print("commenter is the token's own account: " + identity)
        return 0

    if not re.fullmatch(r"[0-9]+", issue):
        raise ValueError("invalid issue: expected digits")
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repo)
            or repo.split("/", 1)[1] in (".", "..")):
        raise ValueError("invalid repository: expected owner/name")

    raw = input_env("MAX_CLAIMS")
    # An unreadable value fails the run loudly rather than cap nothing, cap the wrong role, or let a
    # repeated entry win silently. -1 is the disabled default; otherwise a comma-separated map of
    # ROLE=CAP pairs.
    malformed = "invalid max-claims: expected -1 or comma-separated ROLE=CAP pairs"
    if raw == "-1":
        caps = None
    else:
        caps = {}
        for entry in raw.split(","):
            entry = entry.strip()
            if not re.fullmatch(r"[a-z]+=-?[0-9]+", entry):
                raise ValueError(malformed)
            role, _, cap_text = entry.partition("=")
            # Custom repository roles cannot be named (README: the fold to the base level), so these
            # five are the only keys.
            if role not in ("read", "triage", "write", "maintain", "admin"):
                raise ValueError(malformed)
            cap = int(cap_text)
            # Below -1 names no cap this action can act on, and a repeated role would make the cap
            # depend on entry order.
            if cap < -1 or role in caps:
                raise ValueError(malformed)
            caps[role] = None if cap == -1 else cap

    raw_expire = input_env("EXPIRE")
    # Same grammar as max-claims: -1 is the disabled default, so with nothing configured no expiry
    # code runs. The unit is days; 0 would expire every claim as it is made, so it is refused.
    malformed_expire = "invalid expire: expected -1 or a positive integer of days"
    if raw_expire == "-1":
        expire_days = None
    else:
        if not re.fullmatch(r"[0-9]+", raw_expire):
            raise ValueError(malformed_expire)
        expire_days = int(raw_expire)
        if expire_days == 0:
            raise ValueError(malformed_expire)

    endpoint = f"repos/{repo}/issues/{issue}"

    def say(body):
        # A reply too long for GitHub is replaced by one the commenter can act on: a reply cut where
        # it lands says less than none. This holds because only the two replies quoting the
        # commenter's own body can get this far; everything else say() is handed is bounded by
        # GitHub (`@{actor}` is at most 39 characters, the assignee list at most ten). Check that
        # before adding a reply built from anything a commenter could grow. The replacement is
        # bounded by construction.
        if len(body) > MAX_COMMENT:
            body = (f"I could not answer that here: the answer would be longer "
                    f"than GitHub allows in a comment ({MAX_COMMENT} "
                    f"characters). Comment `/claim`, `/unclaim` or `/release` "
                    f"on its own, optionally followed by the issue number, for "
                    f"example `/claim {issue}` or `/claim #{issue}`.")
        # The body travels on stdin: a maximum-size comment does not fit in an argument list, and
        # E2BIG would take the run down before any API call. That is separate from the length
        # ceiling above.
        gh(f"{endpoint}/comments", "--input", "-", "--silent",
           stdin=json.dumps({"body": body}))

    # The number must share the command's line: a newline makes it prose.
    match = re.fullmatch(r"(/claim|/unclaim|/release)(?:[ \t\v\f]+#?([0-9]+))?", command)
    if match is None:
        # An attempt is a line that STARTS with a command word, then whitespace or the end of the
        # line; a word inside a URL, path or sentence is a mention, and answering prose would draw a
        # reply to whatever line came first. CRs are gone above, so a Windows client's `/claim\r`
        # still ends with the word. Case-sensitive like the exact match. The topmost match wins as
        # the commenter's first attempt, and the reply names its line rather than the comment's
        # first line, which may hold no command word.
        for number, line in enumerate(command.split("\n"), 1):
            started = re.match(r"(/claim|/unclaim|/release)(?:[ \t\v\f]|$)", line)
            if started is None:
                continue
            word = started.group(1)
            # Two sinks render control characters instead of showing them: the run log executes ANSI
            # escapes, and the reply carries the line into the posted comment.
            escaped = control_escape(line)
            print(f"not a command: {word} on line {number}: {escaped}")
            quoted = quote_attempt(escaped)
            say(f"Not a command: `{word}` on line {number}: {quoted}. "
                "Comment one of `/claim`, `/unclaim` or `/release` on its "
                "own, optionally followed by the issue number, for example "
                f"`/claim {issue}` or `/claim #{issue}`.")
            return 1
        # Nothing here attempts a command; a reply would be a reply to prose.
        print("no line starts with a command word")
        return 0
    # Compare the digit strings, never through int(): a comment can carry more digits than int()
    # converts, and it must still get the mismatch reply.
    if match.group(2) is not None and match.group(2).lstrip("0") != issue.lstrip("0"):
        say(f"`{command}` names issue {match.group(2)}, but this comment is on "
            f"issue {issue}. Comment `{match.group(1)}` (or "
            f"`{match.group(1)} {issue}`) to act on this issue.")
        return 1
    command = match.group(1)

    initial = snapshot(endpoint)
    assignees = assignee_logins(initial)
    # A PR's assignees mean something else, and a closed issue cannot be worked.
    if initial.get("pull_request") is not None:
        say(f"This is a pull request, so `{command}` has no effect here.")
        return 1
    if initial["state"] != "open":
        say(f"This issue is not open, so `{command}` cannot act on it.")
        return 1

    if command in ("/unclaim", "/release"):
        if actor not in assignees:
            if expire_days is not None and assignees:
                # Privileged release of an expired claim: role first (the same lookup as the cap
                # path), then timeline, proof, expiry. Anyone below write, and an issue holding
                # nothing, gets the plain refusal with no timeline call.
                role = actor_role(repo, actor)
                if role in ("write", "maintain", "admin"):
                    current = assignment_timeline(event_pages(endpoint), assignees)
                    if assignments_are_ours(current, assignees, identity):
                        expired, unreadable = expired_of(current, assignees, expire_days)
                        if unreadable:
                            print("no readable age for: "
                                  + ", ".join(unreadable))
                        if expired:
                            for login, days in expired:
                                # DELETE names exactly one login so every
                                # other assignee stays; each is logged as made.
                                gh("-X", "DELETE", f"{endpoint}/assignees",
                                   "-f", f"assignees[]={login}", "--silent")
                                print("released expired claim of "
                                      + holders_log([(login, days)]))
                            say(release_reply(expired, actor))
                            return 0
            say(f"@{actor} you are not assigned to this issue, "
                "so there is nothing to give up.")
            return 0
        gh("-X", "DELETE", f"{endpoint}/assignees",
           "-f", f"assignees[]={actor}", "--silent")
        say(f"Unassigned @{actor}.")
        return 0

    if assignees:
        if actor in assignees:
            say(f"@{actor} you already have this one.")
            return 0
        # Takeover of an expired claim runs proof, expiry, cap, act. Proof first so an
        # unattributable issue is never touched, expiry second so an in-window claim costs no role
        # or search call, cap third so a takeover obeys the limits a fresh claim would.
        expired = []
        if expire_days is not None:
            current = assignment_timeline(event_pages(endpoint), assignees)
            if assignments_are_ours(current, assignees, identity):
                expired, unreadable = expired_of(current, assignees, expire_days)
                if unreadable:
                    print("no readable age for: " + ", ".join(unreadable))
        if not expired:
            say(f"This issue is already claimed by {mention(assignees)}. "
                "Comment `/unclaim` (or `/release`) if you are giving it up.")
            return 0
        refusal = cap_reply(repo, actor, caps) if caps is not None else None
        if refusal is not None:
            say(refusal)
            return 0
        for login, days in expired:
            gh("-X", "DELETE", f"{endpoint}/assignees", "-f", f"assignees[]={login}", "--silent")
            print("removed expired claim of " + holders_log([(login, days)]))
        # Only the POST's response says whether ITS assignment was accepted;
        # missing from the re-read alone, it was accepted and then removed.
        assigned = assignee_logins(json.loads(
            gh("-X", "POST", f"{endpoint}/assignees", "-f", f"assignees[]={actor}")))
        if actor not in assigned:
            say(f"GitHub would not accept @{actor} as an assignee here. "
                "GitHub assigns an issue to an account that has commented on "
                "that issue or has write access to the repository. Keep your "
                "comment on this issue and comment `/claim` again.")
            return 1
        if actor not in assignee_logins(snapshot(endpoint)):
            say(f"@{actor} you are not assigned to this issue any more.")
            return 0
        print("took over expired claim of " + holders_log(expired))
        say(takeover_reply(expired, actor))
        return 0

    # An unnamed role and an explicit -1 both mean unlimited, with no search call. The cap governs
    # only the /claim paths, never a manual assignment.
    refusal = cap_reply(repo, actor, caps) if caps is not None else None
    if refusal is not None:
        say(refusal)
        return 0

    # Assigning is additive, so two runs that both read an empty assignee list can both write and
    # leave the issue held twice. Only the POST's own body says whether THIS assignment was
    # accepted: a peer removing this login before the re-read looks the same as GitHub declining,
    # and the run would blame the commenter's account for a race it lost. The POST runs only when
    # the first snapshot held nobody, so every assignee confirmed below arrived after that read.
    assigned = assignee_logins(json.loads(
        gh("-X", "POST", f"{endpoint}/assignees", "-f", f"assignees[]={actor}")))
    if actor not in assigned:
        say(f"GitHub would not accept @{actor} as an assignee here. "
            "GitHub assigns an issue to an account that has commented on "
            "that issue or has write access to the repository. Keep your "
            "comment on this issue and comment `/claim` again.")
        return 1
    # A failed re-read must abort, never publish a rejection or success based
    # on an unreadable response.
    confirmed = assignee_logins(snapshot(endpoint))
    if confirmed == [actor]:
        say(f"Assigned to @{actor}.")
        return 0
    if not confirmed:
        # Somebody else removed every assignment this run can see.
        say(f"@{actor} nothing is assigned to this issue any more.")
        return 0
    # The order comes from the issue's events: the assignee list carries none ({alice, bob} and
    # {bob, alice} are the same list), and any rule over the list alone breaks one of two runs.
    # Every quantity below is a function of the whole confirmed set, never of which login is
    # running, so two runs reading the same state settle it the same way. If every confirmed
    # assignee's current assignment came from one assigner that is this action's own (the token's
    # account, or github-actions[bot] for the default token), the earliest wins; otherwise a write
    # this action cannot claim is among them and it does nothing. The earliest assignment is never
    # removed by any run; every later one is removed by a run that read it beside an earlier claim,
    # by its own run, or by whichever run reaches a re-read while the contest is live.
    current = assignment_timeline(event_pages(endpoint), confirmed)
    # One shared identity is not attribution: it must be THIS token's own write (the user identity
    # in either case, or for an installation token only the default token's account). A maintainer
    # who hand-assigned every holder inside the window shares an identity that is neither, and
    # nothing is removed. The tie-break and expiry paths prove this through the same helper.
    if not assignments_are_ours(current, confirmed, identity):
        # These writes cannot be attributed to this action; changing nothing cannot destroy an
        # assignment it did not make.
        others = [login for login in confirmed if login != actor]
        if actor in confirmed:
            advice = ("Comment `/unclaim` (or `/release`) if you are giving up "
                      "yours.")
        else:
            # `/unclaim` would only say there is nothing to give up.
            advice = "You are not assigned to this issue."
        say(f"@{actor} this issue is assigned to {mention(others)}. This run "
            f"could not prove every assignment on it was made by this "
            f"action, so no assignment was changed. {advice}")
        return 1

    # (id, login) is a total order, so two events sharing an id settle the same way in every run.
    def order(login):
        return (current[login]["id"], login)

    winner = min(confirmed, key=order)
    removed = sorted((login for login in confirmed if login != winner), key=order)
    for login in removed:
        gh("-X", "DELETE", f"{endpoint}/assignees",
           "-f", f"assignees[]={login}", "--silent")
    if winner != actor:
        say(f"You and @{winner} claimed this issue at the same time, and "
            f"@{winner} holds it, so your claim was released.")
        return 0
    # `removed` is never empty here (confirmed holds two or more, since `confirmed == [actor]`
    # returned above); the branch stays so a future narrowing that empties it posts no winner's
    # claim rather than one the issue does not have.
    if removed:
        were = "were" if len(removed) > 1 else "was"
        that = ("those assignments were" if len(removed) > 1
                else "that assignment was")
        say(f"Assigned to @{actor}. {mention(removed)} {were} assigned at the "
            f"same time, so {that} removed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except IssueDeletedError:
        print("issue was deleted; nothing was claimed")
        sys.exit(0)
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except json.JSONDecodeError as error:
        print(f"parse error: {error}", file=sys.stderr)
        sys.exit(1)
    except ValueError as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except OSError as error:
        # A failure to reach the API at all (no gh to execute, a closed descriptor) is reported like
        # the refusals above; it does not answer the comment.
        print(f"could not reach the API: {error}", file=sys.stderr)
        sys.exit(1)
