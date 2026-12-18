"""T4 (Gerrit): an MCP server for daily code review in Gerrit, with 10 tools, 4 resources and 5 prompts.

One self-contained file: settings, helper functions, tools, resources and prompts. It never posts comments,
votes or submits. Its ONLY write is edit_commit_message, which shows a preview first and writes only when
confirm is true.

Tools (10)   what_needs_my_attention, what_changed_since, search_changes, get_change, get_commit_message,
             get_change_files, list_change_comments, check_if_ready_to_merge, suggest_reviewers,
             edit_commit_message (the only tool that writes)
Resources    gerrit://waiting-for-me, gerrit://my-open-changes (direct),
             gerrit://change/{number}, gerrit://change/{number}/commit-message (templated)
Prompts      start_my_day, standup_report, review_checklist, explain_change,
             prepare_to_merge

Settings (environment variables, or the git-ignored file .env.gerrit next to this file):
  GERRIT_URL            base address, for example https://review2.bjitgroup.com:8443
  GERRIT_USER           your Gerrit user name
  GERRIT_HTTP_PASSWORD  your HTTP password (Gerrit > Settings > HTTP Credentials), never your login password
Never use print() in this file: the server talks to the client over stdout.
"""
# =====================================================================================================
# HOW THIS FILE IS BUILT
#   1. imports and settings          (top)
#   2. helper functions (_name)      small private helpers; the AI client never calls them directly
#   3. tools (@mcp.tool)             actions the AI can call, for example get_change
#   4. resources (@mcp.resource)     read-only data items the user attaches to a chat
#   5. prompts (@mcp.prompt)         ready-made instructions (text) that tell the AI which tools to use
#   6. the last lines                start the server
# All examples in the comments use made-up values.
# =====================================================================================================
# re = search text with patterns, ssl = secure (https) connection
import base64
import json
import os
import re
import ssl
# urllib = send the web request to Gerrit (error classes, address building, the request itself)
import urllib.error
import urllib.parse
import urllib.request
# datetime tools for dates and times, Path for file paths, Annotated to attach extra rules to a type
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

# Imports from outside libraries: FastMCP builds the MCP server, base gives the message type used by the
# prompts, and pydantic's Field / BeforeValidator describe and check the inputs of the tools.
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.prompts import base
from pydantic import BeforeValidator, Field


# Create the MCP server. The name "GerritMCP" is what the client shows. log_level="ERROR" keeps it quiet,
# because normal output must stay free for the MCP messages.
mcp = FastMCP("GerritMCP", log_level="ERROR")


# The same description for every "number" input.
NUMBER_HELP = "The change: its number (for example 203036 or #203036) or the link copied from your browser."

# Settings that never change while the server runs (constants)
# Settings that never change while the server runs (constants)
# VERSION: shown in the User-Agent header that is sent to Gerrit, so admins can see which tool calls them.
VERSION = "1.2.0"
# ENV_FILE: the path of the file .env.gerrit, which lies in the same folder as this file.
ENV_FILE = Path(__file__).resolve().parent / ".env.gerrit"
# TIMEOUT: how many seconds we wait for Gerrit before giving up.
TIMEOUT = 20
# MAX_LIMIT: the highest number of items any "limit" input may ask for.
MAX_LIMIT = 50
# MAX_MESSAGE: the longest comment text we return; longer texts are cut (see _clip).
MAX_MESSAGE = 400  # characters kept from one comment or review message
# STATUSES: the status words Gerrit knows. _search uses this list to catch typing mistakes like status:opne.
STATUSES = {"open", "new", "pending", "reviewed", "closed", "merged", "abandoned", "submitted"}


# A text field that also accepts a plain integer (some clients send 203036 instead of "203036").
# The schema stays "string", so MCP Inspector shows a normal text box.
# Example: Text turns the number 203036 into the text "203036"; the text "203036" stays as it is.
# (isinstance(v, int) means "v is a whole number"; the "not bool" part keeps True/False out of it.)
Text = Annotated[str, BeforeValidator(lambda v: str(v) if isinstance(v, int) and not isinstance(v, bool) else v)]


# Helper: _load_env_file
# What it does: reads the file .env.gerrit (if it exists) and puts every KEY=VALUE line into the settings.
# Example: the file has the line   GERRIT_USER=sakib.nazmus
#          after this runs, os.getenv("GERRIT_USER") returns "sakib.nazmus"
# If GERRIT_USER was already set in the real environment, the real value stays (setdefault does not overwrite).
def _load_env_file() -> None:
    """Read KEY=VALUE lines from .env.gerrit. Real environment variables win."""
    # No file means nothing to read, so stop here.
    if not ENV_FILE.exists():
        return
    # Go through the file line by line.
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        # Remove spaces and the line break at both ends:  "  A=1 \n"  becomes  "A=1".
        line = line.strip()
        # Use only lines that are not empty, do not start with # (a note) and contain an equal sign.
        if line and not line.startswith("#") and "=" in line:
            # Cut at the FIRST equal sign only:  "GERRIT_USER=sakib=nazmus"  becomes  key "GERRIT_USER", value "sakib=nazmus".
            key, value = line.split("=", 1)
            # Save it as a setting, but only if that name is not set yet (real environment variables win).
            os.environ.setdefault(key.strip(), value.strip())


# Run the loader once, right now, when the file is started, so the settings are ready for every tool.
_load_env_file()


# ---------- talking to Gerrit and small helpers ----------

# Helper: _settings
# What it does: gives back (url, user, password) from the settings. Stops with a clear message if the URL is missing.
# Example: GERRIT_URL="https://review.example.com/"  ->  ("https://review.example.com", "sakib.nazmus", "secret")
def _settings() -> tuple[str, str, str]:
    # Read GERRIT_URL, remove spaces and a closing slash, so "https://x.com/" and "https://x.com" are the same.
    url = os.getenv("GERRIT_URL", "").strip().rstrip("/")
    # An empty URL cannot work, so tell the user how to fix it.
    if not url:
        raise ValueError("GERRIT_URL is not set. Put it in .env.gerrit or in the environment.")
    # Return the three values. The user name has spaces removed; the password is kept exactly as typed.
    return url, os.getenv("GERRIT_USER", "").strip(), os.getenv("GERRIT_HTTP_PASSWORD", "")


# Our own error type for "Gerrit did not understand the search (HTTP 400)". It is a ValueError, so a tool can
# catch just this kind (see what_needs_my_attention) and still show the other lists.
# Example: search "owner:("  ->  BadRequest "Gerrit did not understand that (line 1:6 no viable
# alternative at input '('). For searches use words like status:open, owner:self, project:name."
class BadRequest(ValueError):
    """Gerrit did not understand the request (HTTP 400), for example a search with wrong syntax."""


# Helper: _get  (the ONLY function that talks to Gerrit; every tool and resource goes through it)
# What it does: sends one GET request to Gerrit and gives back the answer as Python data (dict or list).
# Input:  path = "/changes/123456/detail"
# Output: {"_number": 123456, "subject": "Fix login bug", "status": "NEW", ...}
# Every failure becomes a ValueError with a plain message (wrong login, no VPN, bad certificate, not found ...).
# Example: path "/changes/203036/detail"  ->  {"_number": 203036, "project": "p1044_super_battery", "status": "MERGED", ...}
def _get(path: str, params: list[tuple[str, str]] | None = None):
    """GET one Gerrit REST path and return the parsed JSON. Raises ValueError with a clear message."""
    # Get the address and login settings.
    url, user, password = _settings()
    # We count as logged in only if both user name and password are set.
    logged_in = bool(user and password)
    # Build the full address. Gerrit wants "/a" in front of the path for logged-in calls:
    #   https://review.example.com/a/changes/123456/detail
    full = url + ("/a" if logged_in else "") + path
    # Add the search options after a question mark, for example ?q=status%3Aopen&n=5
    if params:
        full += "?" + urllib.parse.urlencode(params)
    # Headers tell Gerrit: "send JSON" and "this is gerrit-mcp-server, read-only".
    headers = {"Accept": "application/json", "User-Agent": f"gerrit-mcp-server/{VERSION} (read-only)"}
    # Add the login header only when we have a user and password. "Basic" login = base64 of "user:password".
    # (The password only travels in this header. It is never printed or returned.)
    if logged_in:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    # Make a secure connection. Certificates are always checked; GERRIT_CA_FILE can name a company certificate file.
    context = ssl.create_default_context(cafile=os.getenv("GERRIT_CA_FILE") or None)
    # Try the web request. If it fails, the except parts below turn the failure into a clear message.
    try:
        # Send the request (waiting at most TIMEOUT seconds) and read the answer as text.
        with urllib.request.urlopen(urllib.request.Request(full, headers=headers), timeout=TIMEOUT, context=context) as r:
            body = r.read().decode("utf-8", errors="replace")
    # Gerrit answered, but with an error code. Choose the message by the code:
    except urllib.error.HTTPError as e:
        # 401 or 403 = wrong or missing login.
        if e.code in (401, 403):
            raise ValueError("Gerrit refused the login. Check GERRIT_USER and GERRIT_HTTP_PASSWORD "
                             "(Gerrit > Settings > HTTP Credentials).") from None
        # 400 = Gerrit did not understand the request, for example a search with wrong words.
        if e.code == 400:
            # Try to read the short reason that Gerrit sends and keep at most 200 characters of it.
            try:
                detail = " ".join(e.read().decode("utf-8", errors="replace").split()).strip('"')[:200]
            # If even that cannot be read, continue without the reason.
            except OSError:
                detail = ""
            # Raise our BadRequest error with the reason and a hint about correct search words.
            raise BadRequest("Gerrit did not understand that" + (f" ({detail})" if detail else "") +
                             ". For searches use words like status:open, owner:self, project:name.") from None
        # 404 = that change or path does not exist.
        if e.code == 404:
            raise ValueError("Gerrit could not find that change or path. Check the change number.") from None
        # Any other code: show the number, for example "Gerrit answered with HTTP 500."
        raise ValueError(f"Gerrit answered with HTTP {e.code}.") from None
    # The https certificate is not trusted (typical inside a company network).
    except ssl.SSLError:
        raise ValueError("The Gerrit certificate is not trusted. Set GERRIT_CA_FILE to your company CA file.") from None
    # Gerrit cannot be reached at all: no VPN, wrong address or too slow.
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ValueError("Cannot reach Gerrit. Are you connected to the company VPN, and is GERRIT_URL right?") from None
    # Gerrit starts every JSON answer with the safety line )]}' ; remove that first line so the rest is plain JSON.
    if body.startswith(")]}'"):  # Gerrit puts this safety prefix on the first line of every JSON answer
        body = body.split("\n", 1)[1] if "\n" in body else ""
    # Turn the text into Python data. An empty answer becomes None (nothing).
    try:
        return json.loads(body) if body.strip() else None
    except json.JSONDecodeError:
        raise ValueError("Gerrit sent an answer that is not JSON. Is GERRIT_URL the Gerrit address?") from None


# Helper: _number
# What it does: finds the change number in whatever the user typed.
# Examples: 203036  -> 203036      "#203036" -> 203036      "change 203036" -> 203036
#           "https://review.example.com/c/my_project/+/203036" -> 203036
#           "abc" -> error: 'abc' is not a change number ...
# Example: "https://review2.bjitgroup.com:8443/c/p0965_super_speed_android/+/202440/2"  ->  202440
def _number(value: str | int) -> int:
    """Accept 203036, #203036, 'change 203036' or the link of the change copied from the browser."""
    # Make it text and remove spaces around it.
    text = str(value).strip()
    # If it starts with http it is a link, so look for the number inside the link.
    if text.lower().startswith("http"):
        # Two link styles: .../+/203036 (new) or https://host/203036 (short). The first one that matches is used.
        link = re.search(r"/\+/(\d+)", text) or re.match(r"https?://[^/]+/(\d+)/?$", text)
        # A match was found: its first group of digits is the number.
        if link:
            return int(link.group(1))
    # Not a link: remove the word "change" at the start (any capital letters), then a "#", then spaces.
    text = re.sub(r"^change\s*", "", text, flags=re.I).lstrip("#").strip()
    # What is left must be only digits, otherwise stop with a friendly message.
    if not text.isdigit():
        raise ValueError(f"'{value}' is not a change number. Use a number like 203036, or paste the link of the change from Gerrit.")
    # Give back the number as an integer.
    return int(text)


# Helper: _ago
# What it does: turns a Gerrit time into a friendly "how long ago" text.
# Example: now = 2026-09-18 09:38 and stamp = "2026-09-15 09:38:52.000000000"  ->  "3 days ago"
# Other results: "less than an hour ago", "5 hours ago", "1 day ago", "4 months ago", or None if no time was given.
def _ago(stamp: str | None) -> str | None:
    """'3 days ago' from a Gerrit time like 2026-09-15 09:38:52 (UTC)."""
    # Read the first 19 characters (date and time, no fraction) as a UTC time.
    try:
        then = datetime.strptime((stamp or "")[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    # Missing or unreadable time: answer None instead of crashing.
    except ValueError:
        return None
    # Seconds between now and then.
    secs = (datetime.now(timezone.utc) - then).total_seconds()
    # Less than 60 minutes.
    if secs < 3600:
        return "less than an hour ago"
    # Less than 24 hours: show whole hours.
    if secs < 86400:
        return f"{int(secs // 3600)} hours ago"
    # Otherwise count whole days.
    days = int(secs // 86400)
    # Up to 59 days show days ("1 day", "3 days"); after that show months (30 days each).
    return f"{days} day{'s' if days != 1 else ''} ago" if days < 60 else f"{days // 30} months ago"


# Helper: _iso
# What it does: changes Gerrit's time into the standard ISO form, always UTC.
# Example: "2026-09-15 09:38:52.000000000"  ->  "2026-09-15T09:38:52Z"     (missing time -> None)
# Example: the merge time of change 203036 is shown as "2026-09-15T09:38:52Z".
def _iso(stamp: str | None) -> str | None:
    """Gerrit time '2026-09-15 09:38:52.000000000' (UTC) as ISO 8601: '2026-09-15T09:38:52Z'."""
    # Keep the first 19 characters: "2026-09-15 09:38:52".
    text = (stamp or "")[:19]
    # Put a T between date and time and a Z (= UTC) at the end. A text that is not 19 characters gives None.
    return text.replace(" ", "T") + "Z" if len(text) == 19 else None


# Helper: _link
# What it does: builds the web address of a change.
# Example: GERRIT_URL = "https://review.example.com", project "my_project", number 123456
#          -> "https://review.example.com/c/my_project/+/123456"
# Example: project "p1044_super_battery", number 203036  ->  "https://review2.bjitgroup.com:8443/c/p1044_super_battery/+/203036"
def _link(change: dict) -> str:
    # _settings()[0] is the base address (the first of the three values).
    return f"{_settings()[0]}/c/{change.get('project')}/+/{change.get('_number')}"


# Helper: _limit
# What it does: checks that a "limit" input is between 1 and MAX_LIMIT (50) and gives it back.
# Examples: _limit(10) -> 10      _limit(0) -> error "limit must be between 1 and 50."
# Example: input limit 0  ->  error "limit must be between 1 and 50."
def _limit(value: int) -> int:
    # Outside 1 to 50: refuse with a clear message.
    if not 1 <= value <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}.")
    # Fine: give the same number back.
    return value


# Helper: _clip
# What it does: shortens a very long comment so it does not flood the answer.
# Examples: "  Looks good  "  ->  "Looks good"        a text of 1000 characters  ->  its first 400 characters + " ..."
def _clip(text: str | None) -> str:
    # No text becomes "", and spaces at both ends are removed.
    text = (text or "").strip()
    # Short enough: keep it. Too long: keep the first MAX_MESSAGE characters and add " ..." to show it was cut.
    return text if len(text) <= MAX_MESSAGE else text[:MAX_MESSAGE] + " ..."


# Helper: _who
# What it does: gets a readable person name from a Gerrit account.
# Examples: {"name": "Nazmus Sakib", "username": "sakib.nazmus"} -> "Nazmus Sakib"
#           {"email": "nazmus@example.com"}                   -> "nazmus@example.com"
#           None                                            -> "unknown"
def _who(account: dict | None) -> str:
    # No account at all becomes an empty dictionary, so the lines below cannot fail.
    account = account or {}
    # Use the first one that exists: name, then username, then email, then the word "unknown".
    return account.get("name") or account.get("username") or account.get("email") or "unknown"


# Helper: _votes
# What it does: turns the votes of a change into short, readable text, one entry per label.
#
# Background (for beginners):
#   - In Gerrit, reviewers give a "vote" on a change. Each kind of vote is called a LABEL.
#       Code-Review: a person reads the code and votes -2, -1, 0, +1 or +2.
#                    +2 means "I approve", -1 means "please fix something", -2 means "do not merge".
#       Verified:    usually the build system votes -1 (build failed), 0 (not tested) or +1 (build passed).
#   - Gerrit sends the votes inside the change data under the key "labels". It can send them in two shapes:
#       Shape 1, every single vote (a list called "all"):
#           {"Code-Review": {"all": [{"name": "Nazmus Sakib", "value": 2},
#                                    {"name": "Ben Jones",  "value": -1},
#                                    {"name": "Carl Brown", "value": 0}]},
#            "Verified":    {"all": []}}
#       Shape 2, only a short summary word (no list of people):
#           {"Code-Review": {"approved": {...}}, "Verified": {"rejected": {...}}}   or   {"Code-Review": {}}
#     (The detail call of get_change gives shape 1. A search that only asks for LABELS often gives shape 2.)
#
# Example 1 (shape 1): the input above
#          ->  {"Code-Review": "Nazmus Sakib +2, Ben Jones -1", "Verified": "none"}
#     Carl voted 0 (no opinion), so he is left out. Nobody voted on Verified, so it says "none".
# Example 2 (shape 2): {"Code-Review": {"approved": {...}}, "Verified": {"rejected": {...}}}
#          ->  {"Code-Review": "approved", "Verified": "rejected"}
# Example 3: {"Code-Review": {}}  ->  {"Code-Review": "none"}
# Example 4 (both shapes in one change, and a label without data):
#   Input:   {"labels": {
#              "Code-Review": {"all": [{"name": "Nazmus Sakib", "value": 2},
#                                      {"name": "Ben Jones",    "value": -1},
#                                      {"name": "Ali",          "value": 0}]},
#              "Verified":    {"approved": {"name": "Build Bot"}},
#              "Trivial":     {}
#            }}
#   Output:  {
#              "Code-Review": "Nazmus Sakib +2, Ben Jones -1",
#              "Verified": "approved",
#              "Trivial": "none"
#            }
#   Ali voted 0 (no vote), so he is left out. "Verified" has only the word "approved", and "Trivial" has no data.
def _votes(change: dict) -> dict:
    """Show each label (Code-Review, Verified) as the real votes, or approved / rejected / none."""
    # The answer is a dictionary: label name -> text. It starts empty and gets one entry per label.
    result = {}
    # Take the "labels" part of the change. "or {}" means: if the change has no labels at all, use an empty
    # dictionary, so the loop simply runs zero times instead of crashing.
    # .items() gives pairs: label = the name, for example "Code-Review"; info = its details (shape 1 or 2).
    for label, info in (change.get("labels") or {}).items():
        # Shape 1: the key "all" exists, so Gerrit sent the list of every single vote.
        if "all" in info:
            # Build a list of short texts, one per real vote. Read it as: for each vote v in the list,
            # if v has a value that is not 0 (v.get("value") is 0 or missing for "no vote"), write
            # "<name> <value>". _who(v) gives the name. {v['value']:+d} prints the number WITH its sign:
            # 2 becomes "+2", -1 stays "-1". Example result: ["Nazmus Sakib +2", "Ben Jones -1"].
            given = [f"{_who(v)} {v['value']:+d}" for v in info["all"] if v.get("value")]
            # Join the texts with a comma and a space: "Nazmus Sakib +2, Ben Jones -1".
            # If the list is empty, the join gives "" (empty text), and "or" then uses "none" instead.
            result[label] = ", ".join(given) or "none"
        # Shape 2: there is no "all" list, only a summary word (or nothing).
        else:
            # Pick one word: "approved" if the key "approved" exists, else "rejected" if the key "rejected"
            # exists, else "none". (Read it from left to right; the first true condition wins.)
            result[label] = "approved" if "approved" in info else "rejected" if "rejected" in info else "none"
    # Give back the dictionary with one text per label, for example {"Code-Review": "approved", ...}.
    return result


# Helper: _summary
# What it does: turns the big Gerrit answer for one change into a small, tidy dictionary. Most tools use it.
# Example output (made-up values):
#   {"number": 123456, "project": "my_project", "branch": "main", "status": "NEW", "subject": "Fix login bug",
#    "link": "https://review.example.com/c/my_project/+/123456", "owner": "Nazmus Sakib",
#    "updated": "2026-09-15T09:38:52Z", "age": "3 days ago", "lines_added": 12, "lines_removed": 3,
#    "votes": {"Code-Review": "Ben Jones +1"}}
# Example (change 203036):
#   {"number": 203036, "project": "p1044_super_battery", "branch": "sb_docomo_studio", "status": "MERGED",
#    "subject": "Merge branch 'sb_docomo_new_sdk_integration' into sb_docomo_studio",
#    "link": "https://review2.bjitgroup.com:8443/c/p1044_super_battery/+/203036", ...}
def _summary(change: dict) -> dict:
    # Each key below takes one field from Gerrit's answer; .get() gives None instead of an error if it is missing.
    # Ready-made helpers fill some of them: _link, _who, _iso, _ago and _votes.
    return {
        "number": change.get("_number"),
        "project": change.get("project"),
        "branch": change.get("branch"),
        "status": change.get("status"),
        "subject": change.get("subject"),
        "link": _link(change),
        "owner": _who(change.get("owner")),
        "updated": _iso(change.get("updated")),
        "age": _ago(change.get("updated")),
        "lines_added": change.get("insertions"),
        "lines_removed": change.get("deletions"),
        "votes": _votes(change),
    }


# Helper: _brief
# What it does: a shorter version of _summary (no status, size or votes). Used in the "attention" lists.
# Example output: {"number": 123456, "project": "my_project", "subject": "Fix login bug", "owner": "Nazmus Sakib",
#                  "updated": "2026-09-15T09:38:52Z", "age": "3 days ago", "link": "https://review.example.com/..."}
def _brief(change: dict) -> dict:
    # Same style as _summary, only fewer fields.
    return {"number": change.get("_number"), "project": change.get("project"), "subject": change.get("subject"),
            "owner": _who(change.get("owner")), "updated": _iso(change.get("updated")),
            "age": _ago(change.get("updated")), "link": _link(change)}


# Helper: _page
# What it does: runs one Gerrit search and gives one page of changes, and says whether more pages exist. skip = how many to jump over.
# Example: _page("status:merged owner:self", 100, 100)  ->  ([changes 101 to 200], True)
#          True means "there are more changes after these".
def _page(q: str, limit: int, skip: int) -> tuple[list[dict], bool]:
    """One page of changes starting after `skip`. Returns (raw changes, are_there_more)."""
    # A negative skip makes no sense.
    if skip < 0:
        raise ValueError("skip must be 0 or more.")
    # q = the search words, n = the most results, and the two "o" options ask Gerrit to also include the votes (LABELS)
    # and the full person details such as name and username (DETAILED_ACCOUNTS).
    params = [("q", q), ("n", str(limit)), ("o", "LABELS"), ("o", "DETAILED_ACCOUNTS")]
    # S is Gerrit's "start at this position" option; only add it when we really skip something.
    if skip:
        params.append(("S", str(skip)))
    # Ask Gerrit; no answer becomes an empty list.
    changes = _get("/changes/", params) or []
    # Return the changes and a True/False flag. Gerrit marks the LAST change with _more_changes when there is more.
    return changes, bool(changes and changes[-1].get("_more_changes"))


# Helper: _attention_lists
# What it does: defines the six lists of the morning to-do. Each entry is (name, Gerrit search words, what to do).
# Example entry: ("my_changes_needing_rebase", "status:open owner:self -is:mergeable", "They have a merge conflict: ...")
# stale_days is put into the last search, for example age:14d.
def _attention_lists(stale_days: int) -> list[tuple[str, str, str]]:
    # The six lists, in the order they are shown.
    return [
        ("waiting_for_my_review", "status:open reviewer:self -owner:self",
         "Read them and give your vote. The ones waiting longest are first."),
        ("my_changes_with_unresolved_comments", "status:open owner:self has:unresolved",
         "Answer the comments, then upload a new patch set."),
        ("my_changes_with_negative_votes", "status:open owner:self (label:Code-Review<0 OR label:Verified<0)",
         "Fix what the reviewer or the build asked for."),
        ("my_changes_needing_rebase", "status:open owner:self -is:mergeable",
         "They have a merge conflict: rebase them on the target branch."),
        ("my_changes_ready_to_merge", "status:open owner:self is:submittable", "Everything is approved: submit them."),
        ("my_stale_changes", f"status:open owner:self age:{stale_days}d",
         f"Nobody touched them for {stale_days} days: push them forward or abandon them."),
    ]


# Helper: _blockers
# What it does: makes the list of reasons why a change cannot be merged yet. Empty list = nothing blocks it.
# Example output: ["Code-Review is not approved yet.", "2 unresolved comment(s) must be answered."]
# Example: change 202440  ->  ["Verified is not approved yet.", "Code-Review is not approved yet."]
#
# Flow:
#   START: a change, and its number n
#           |
#           v
#     reasons = [ ]                      (an empty list)
#           |
#           v
#     Marked "work in progress"? ---- yes --> add "It is marked work in progress."
#           |no
#           v
#     Does Gerrit already say "submittable"?
#           |                        |
#          yes                       no
#     (votes are fine,               |
#      skip the vote check)          v
#           |              For each label (Code-Review, Verified ...):
#           |                 - someone rejected it?  -> add "<label> was rejected by <name>."
#           |                 - not approved, and the label is not optional?
#           |                                         -> add "<label> is not approved yet."
#           |                         |
#           +-----------<-------------+
#           |
#           v
#     Any unresolved comments? ------ yes --> add "N unresolved comment(s) must be answered."
#           |no
#           v
#     Ask Gerrit: can it merge without a conflict?
#           |
#           +-- "no, conflict" --> add "It has a merge conflict: rebase it."
#           +-- Gerrit can't answer --> skip this check, keep the others
#           +-- "yes" --> nothing added
#           |
#           v
#     Gerrit says "not submittable", but the list is still empty?
#           |yes                              |no
#           v                                 |
#     add "Gerrit says a submit rule          |
#          is not met yet."                   |
#           |                                 |
#           +---------------<-----------------+
#           |
#           v
#     END: give back the list of reasons
#          empty list  = nothing blocks the merge
#          not empty   = each line is one thing to fix
def _blockers(change: dict, n: int) -> list[str]:
    # The list of reasons starts empty.
    out = []
    # Reason 1: marked "work in progress".
    if change.get("work_in_progress"):
        out.append("It is marked work in progress.")
    # If Gerrit itself says "submittable", the votes are fine, so skip the vote check.
    if change.get("submittable") is not True:  # when Gerrit itself says yes, its labels are fine
        # Check every label (Code-Review, Verified ...).
        for label, info in (change.get("labels") or {}).items():
            # Someone rejected it (for example voted -2).
            if "rejected" in info:
                out.append(f"{label} was rejected by {_who(info['rejected'])}.")
            # Not approved yet, and the label is not optional: it is still needed.
            elif "approved" not in info and not info.get("optional"):
                out.append(f"{label} is not approved yet.")
    # Reason 3: comments that nobody has resolved yet (missing number counts as 0).
    unresolved = change.get("unresolved_comment_count") or 0
    if unresolved:
        out.append(f"{unresolved} unresolved comment(s) must be answered.")
    # Reason 4: ask Gerrit if the change can still be merged without conflict.
    try:
        if (_get(f"/changes/{n}/revisions/current/mergeable") or {}).get("mergeable") is False:
            out.append("It has a merge conflict: rebase it on the target branch.")
    # Some Gerrit servers do not answer this; then skip this check and keep the others.
    except ValueError:
        pass  # not every Gerrit answers this; the other checks still count
    # Gerrit says "not submittable" but we found no reason: say that a submit rule is not met.
    if change.get("submittable") is False and not out:
        out.append("Gerrit says a submit rule is not met yet.")
    # Give back the list of reasons.
    return out


# ---------- tools: my day, one change and merging ----------

# TOOL: what_needs_my_attention
# What it does: the morning to-do list in six short lists (reviews waiting for me, comments to answer,
# bad votes, merge conflicts, ready to merge, stale changes).
# Example: input limit=5, stale_days=14
#          output {"summary": "7 change(s) need your attention.",
#                  "waiting_for_my_review": {"shown": 2, "more_available": false, "what_to_do": "Read them ...",
#                                            "changes": [ ... ]}, ... five more lists ...}
# Example: input limit=5, stale_days=14
#   output {"summary": "7 change(s) need your attention.",
#           "waiting_for_my_review": {"shown": 0, "more_available": false,
#               "what_to_do": "Read them and give your vote. The ones waiting longest are first.", "changes": []},
#           "my_changes_with_unresolved_comments": {"shown": ...}, ... four more lists ...}
# Another example: input limit=3, stale_days=30  ->  "summary": "5 change(s) need your attention."
@mcp.tool(
    name="what_needs_my_attention",
    description=(
        "Your morning to-do list for Gerrit, in six short lists: reviews waiting for you (the longest waiting first), "
        "your changes with unanswered comments, your changes with a bad vote, your changes with a merge conflict, "
        "your changes that are ready to merge, and your changes nobody has touched for a while. "
        "Every change comes with a link. Ask: \"What needs my attention today?\""
    ),
)
def what_needs_my_attention(
    limit: int = Field(default=5, description="How many changes to show in each list (1 to 50). Leave it at 5 for a short answer."),
    stale_days: int = Field(default=14, description="After how many days without any activity a change counts as stale (1 to 365). Leave it at 14 for two weeks."),
) -> str:
    # Check the limit (1 to 50).
    max_items = _limit(limit)
    # stale_days must be 1 to 365.
    if not 1 <= stale_days <= 365:
        raise ValueError("stale_days must be between 1 and 365.")
    # sections collects the answer of each list; total counts all changes shown.
    sections, total = {}, 0
    # Go through the six lists: key = name, q = search words, todo = advice text.
    for key, q, todo in _attention_lists(stale_days):
        # Only the "waiting for my review" list is sorted oldest first.
        oldest_first = key == "waiting_for_my_review"
        # Try this list. One list can fail without stopping the others.
        try:
            # For the review list ask for 50 changes (so we can sort them), for the other lists only as many as wanted.
            rows, more = _page(q, MAX_LIMIT if oldest_first else max_items, 0)
        # This Gerrit cannot answer this search: remember the reason and go on with the next list.
        except BadRequest as e:  # one list this Gerrit cannot answer must not hide the others
            sections[key] = {"unavailable": str(e)}
            continue
        # Sort by update time, so the review that waited longest comes first, then keep only the wanted number.
        if oldest_first:  # a review that waited longest should be on top
            rows.sort(key=lambda c: c.get("updated") or "")
            more = more or len(rows) > max_items
            rows = rows[:max_items]
        # Add the number of changes in this list to the total.
        total += len(rows)
        # Save this list: how many shown, if more exist, what to do, and the short change entries.
        sections[key] = {"shown": len(rows), "more_available": more, "what_to_do": todo,
                         "changes": [_brief(c) for c in rows]}
    # One sentence for the top of the answer.
    summary = f"{total} change(s) need your attention." if total else "Nothing needs your attention right now."
    # Return the sentence plus all six lists as JSON text.
    return json.dumps({"summary": summary, **sections}, indent=2)


# TOOL: what_changed_since
# What it does: shows new comments, votes and build results that OTHER people wrote on my changes and on changes
# I review, during the last N hours. My own messages are left out.
# Example: input hours=8
#          output {"summary": "1 change(s) have news from other people in the last 8 hour(s).",
#                  "since": "2026-12-13T01:00:00Z", "more_changes_not_checked": false,
#                  "changes": [{"number": 123456, ...,
#                               "news": [{"author": "Ben Jones", "when": "...", "message": "Looks good"}]}]}
# Example: input hours=24, limit=10
#   output {"summary": "Nothing new from other people in the last 24 hour(s).", "since": "2026-12-10T03:28:17Z",
#           "more_changes_not_checked": false, "changes": []}
@mcp.tool(
    name="what_changed_since",
    description=(
        "Helps you catch up on what you missed: the new comments, votes and build results that other people wrote on your "
        "changes and on the changes you review. Your own messages are left out. "
        "Ask: \"Is there anything new since this morning?\""
    ),
)
def what_changed_since(
    hours: int = Field(default=8, description="How far back to look, in hours (1 to 720). 8 means since this morning, 24 means since yesterday."),
    limit: int = Field(default=10, description="How many changes to show (1 to 50)."),
) -> str:
    # hours must be 1 to 720 (30 days).
    if not 1 <= hours <= 720:
        raise ValueError("hours must be between 1 and 720.")
    # Check the limit.
    max_items = _limit(limit)
    # The start time in Gerrit's format: now minus the hours, for example "2026-12-13 01:00:00".
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    # Find changes that I own or review and that changed after that time.
    changes, more = _page(f'(owner:self OR reviewer:self) after:"{since}"', max_items, 0)
    # Ask Gerrit who I am, so my own messages can be skipped. If that fails to return data, use an empty dictionary.
    me = (_get("/accounts/self") or {}).get("_account_id")
    # rows will hold only the changes that really have news.
    rows = []
    # Look at each found change.
    for c in changes:
        # Read the messages of the change and keep the ones newer than the start time and NOT written by me.
        news = [m for m in (_get(f"/changes/{c.get('_number')}/messages") or [])
                if (m.get("date") or "") >= since and (m.get("author") or {}).get("_account_id") != me]
        # Only changes with news are listed.
        if news:
            # Short change info plus its status, and the last 5 news messages (author, time, cut text).
            rows.append({**_brief(c), "status": c.get("status"),
                         "news": [{"author": _who(m.get("author")), "when": _iso(m.get("date")),
                                   "message": _clip(m.get("message"))} for m in news[-5:]]})
    # Newest news first.
    rows.sort(key=lambda r: r["news"][-1]["when"], reverse=True)
    # A sentence for the top: how many changes have news, or "nothing new".
    summary = (f"{len(rows)} change(s) have news from other people in the last {hours} hour(s)." if rows
               else f"Nothing new from other people in the last {hours} hour(s).")
    # Return the sentence, the start time, a flag if more changes were not checked, and the changes.
    return json.dumps({"summary": summary, "since": _iso(since), "more_changes_not_checked": more, "changes": rows}, indent=2)


# TOOL: check_if_ready_to_merge
# What it does: a clear yes or no: can this change be merged now? It only checks, it never merges.
# Example: input number "123456"
#          output {"number": 123456, "subject": "Fix login bug", "link": "...", "status": "NEW", "ready_to_merge": false,
#                  "blockers": ["Code-Review is not approved yet."], "verdict": "Not ready: 1 thing(s) missing."}
# Examples:
#   input number "203036"  ->  {"number": 203036, "subject": "Merge branch 'sb_docomo_new_sdk_integration' into sb_docomo_studio",
#                               "link": "https://review2.bjitgroup.com:8443/c/p1044_super_battery/+/203036",
#                               "status": "MERGED", "ready_to_merge": false, "verdict": "Already merged on 2026-09-15."}
#   input number "202440"  ->  {"number": 202440, "subject": "[DOCOMO][Super Speed] Enable log to check authentication",
#                               "link": "https://review2.bjitgroup.com:8443/c/p0965_super_speed_android/+/202440",
#                               "status": "NEW", "ready_to_merge": false, "blockers": ["Verified is not approved yet.", ...]}
@mcp.tool(
    name="check_if_ready_to_merge",
    description=(
        "Tells you if a change can be merged yet, with a clear yes or no. If it is not ready, it lists exactly what is "
        "missing: an approval, an unanswered comment, a merge conflict or work still in progress. "
        "It only checks, it never merges anything. Ask: \"Can change 202440 be merged yet?\""
    ),
)
def check_if_ready_to_merge(
    number: Text = Field(description=NUMBER_HELP),
) -> str:
    # Find the change number in the input.
    n = _number(number)
    # Get the change, and ask Gerrit to also say if it is submittable.
    change = _get(f"/changes/{n}/detail", [("o", "SUBMITTABLE")])
    # Start the answer with the basic facts.
    result = {"number": n, "subject": change.get("subject"), "link": _link(change), "status": change.get("status")}
    # Already merged: no need to check anything.
    if change.get("status") == "MERGED":
        result.update(ready_to_merge=False, verdict=f"Already merged on {(change.get('submitted') or change.get('updated') or '')[:10]}.")
    # Abandoned: it must be restored in Gerrit first.
    elif change.get("status") == "ABANDONED":
        result.update(ready_to_merge=False, verdict="It was abandoned. Restore it in Gerrit first.")
    # Normal open change: collect the blockers; ready only if there are none.
    else:
        # Ask _blockers for the list of reasons.
        blockers = _blockers(change, n)
        # "not blockers" is True when the list is empty. The verdict says "Ready to merge." or how many things are missing.
        result.update(ready_to_merge=not blockers, blockers=blockers,
                      verdict="Ready to merge." if not blockers else f"Not ready: {len(blockers)} thing(s) missing.")
    # Return the answer as JSON text.
    return json.dumps(result, indent=2)


# TOOL: get_change
# What it does: explains one change in plain facts: owner, status, votes, reviewers, size, open comments, newest messages.
# Example: input number "#123456", messages 5
#          output {"number": 123456, "subject": "Fix login bug", "status": "NEW", "reviewers": ["Ben Jones"],
#                  "total_comments": 4, "unresolved_comments": 1, "messages_total": 9, "latest_messages": [ ... ], ...}
# Example: input number "203036"
#   output {"number": 203036, "project": "p1044_super_battery", "branch": "sb_docomo_studio", "status": "MERGED",
#           "subject": "Merge branch 'sb_docomo_new_sdk_integration' into sb_docomo_studio",
#           "link": "https://review2.bjitgroup.com:8443/c/p1044_super_battery/+/203036", ... votes, reviewers, ISO times, latest_messages ...}
# Another example: input number "abc"  ->  error "'abc' is not a change number. Use a number like 203036, or paste the link of the change from Gerrit."
@mcp.tool(
    name="get_change",
    description=(
        "Explains one change in plain facts: who owns it, its status, who voted what, who reviews it, how big it is, "
        "how many comments are still open, a link to open it, and the latest review messages. "
        "Ask: \"What is change 203036?\" You can give the number or paste the link from your browser."
    ),
)
def get_change(
    number: Text = Field(description=NUMBER_HELP),
    messages: int = Field(default=5, description="How many of the newest review messages to show (1 to 50). Leave it at 5, or use 50 to see the whole story."),
) -> str:
    # Find the change number (accepts 123456, #123456 or a link).
    n = _number(number)
    # Check how many messages to show (1 to 50).
    max_messages = _limit(messages)
    # Get the full change details from Gerrit.
    change = _get(f"/changes/{n}/detail")
    # All review messages (an empty list if there are none).
    all_messages = change.get("messages") or []
    # Start with the standard summary.
    result = _summary(change)
    # Add more information to the summary. Created and submitted times are made ISO; reviewers are unique names
    # in A-Z order; the comment counts come from Gerrit; latest_messages shows the newest messages only.
    result.update({
        "created": _iso(change.get("created")),
        "submitted": _iso(change.get("submitted")),
        "reviewers": sorted({_who(r) for r in (change.get("reviewers") or {}).get("REVIEWER", [])}),
        "total_comments": change.get("total_comment_count", 0),
        "unresolved_comments": change.get("unresolved_comment_count", 0),
        "messages_total": len(all_messages),
        "latest_messages": [
            {"author": _who(m.get("author")), "date": _iso(m.get("date")), "message": _clip(m.get("message"))}
            for m in all_messages[-max_messages:]
        ],
    })
    # Return the answer as JSON text.
    return json.dumps(result, indent=2)


# TOOL: get_change_files
# What it does: lists the files a change touches and how many lines were added or removed in each one.
# Example: input number "123456"
#          output [{"file": "src/login.py", "status": "M", "lines_added": 10, "lines_removed": 2}]
#          (status: M = modified, A = added, D = deleted, R = renamed)
# Example: input number "201046"
#   output [{"file": "app/build.gradle", "status": "M", "lines_added": 17, "lines_removed": 3},
#           {"file": "app/libs/debug/dAccountConnectSDK_debug.aar", "status": "A", "lines_added": 0, "lines_removed": 0}, ...]
@mcp.tool(
    name="get_change_files",
    description=(
        "Shows which files a change touches and how many lines were added or removed in each one, so you can judge how big "
        "a review is. Ask: \"Which files did change 203031 touch?\""
    ),
)
def get_change_files(
    number: Text = Field(description=NUMBER_HELP),
) -> str:
    # Find the change number.
    n = _number(number)
    # Get the files of the newest version (patch set) of the change.
    files = _get(f"/changes/{n}/revisions/current/files") or {}
    # Build one row per file: name, status (M if Gerrit does not say), lines added and lines removed.
    rows = [
        {"file": path, "status": info.get("status", "M"),
         "lines_added": info.get("lines_inserted", 0), "lines_removed": info.get("lines_deleted", 0)}
        for path, info in files.items() if path != "/COMMIT_MSG"
    ]
    # Return at most 200 files, as JSON text.
    return json.dumps(rows[:200], indent=2)


# TOOL: suggest_reviewers
# What it does: suggests who to ask for a review. It looks at who reviewed earlier merged changes to the same files
# and ranks the people by how often they did. It never suggests the author.
# Example: input number "123456", limit 5
#          output {"change": 123456, "compared_with": "12 earlier merged change(s) that touched src/login.py",
#                  "suggested_reviewers": [{"name": "Ben Jones", "username": "ben.jones", "reviews_of_these_files": 7,
#                                           "last_seen": "2026-11-30T10:00:00Z", "example_changes": [120001, 119500]}]}
# Example: input number "202440", limit 3
#   output {"change": 202440, "compared_with": "32 earlier merged change(s) that touched
#           app/src/main/java/com/sourcenext/android/superspeed/activity/AuthSugotokuActivity.java, ...",
#           "suggested_reviewers": [{"name": "<reviewer name>", "reviews_of_these_files": ..., "last_seen": ..., "example_changes": [...]}]}
@mcp.tool(
    name="suggest_reviewers",
    description=(
        "Suggests who to ask for a review. It looks at who reviewed earlier changes to the same files and ranks the people "
        "by how often they did. It never suggests the author of the change. Ask: \"Who should review change 202440?\""
    ),
)
def suggest_reviewers(
    number: Text = Field(description=NUMBER_HELP),
    limit: int = Field(default=5, description="How many people to suggest (1 to 50). Leave it at 5."),
) -> str:
    # Find the change number.
    n = _number(number)
    # Check the limit.
    max_items = _limit(limit)
    # Get the change details (we need its owner and project).
    change = _get(f"/changes/{n}/detail")
    # The author's account id, so the author is never suggested.
    author = (change.get("owner") or {}).get("_account_id")
    # The files of the change.
    files = _get(f"/changes/{n}/revisions/current/files") or {}
    # Pick the 3 files with the most changed lines (added + removed), but skip special files that start with "/"
    # and names containing a quote (they would break the search).
    biggest = sorted(((p, (i.get("lines_inserted") or 0) + (i.get("lines_deleted") or 0)) for p, i in files.items()
                      if not p.startswith("/") and '"' not in p), key=lambda x: -x[1])[:3]
    # No ordinary files: nothing to compare with, so return an empty list and a note.
    if not biggest:
        return json.dumps({"change": n, "suggested_reviewers": [],
                           "note": "This change has no ordinary source files to compare with."}, indent=2)
    # people collects each possible reviewer by account id.
    people: dict[int, dict] = {}
    # used counts how many earlier changes we looked at.
    used = 0
    # Do the same steps for each of the 3 biggest files.
    for path, _ in biggest:
        # Find up to 20 merged changes in the same project that touched this file, with their detailed votes.
        past = _get("/changes/", [("q", f'project:{change.get("project")} status:merged path:"{path}"'), ("n", "20"),
                                  ("o", "DETAILED_LABELS"), ("o", "DETAILED_ACCOUNTS")]) or []
        # Look at each earlier change.
        for old in past:
            # Skip the change itself.
            if old.get("_number") == n:
                continue
            # Count this earlier change as "used".
            used += 1
            # Look at every Code-Review vote on it.
            for vote in ((old.get("labels") or {}).get("Code-Review") or {}).get("all", []):
                # The id of the person who voted.
                who = vote.get("_account_id")
                # Skip votes of 0, votes without a person, and votes of the author.
                if not vote.get("value") or who is None or who == author:
                    continue
                # Find this person's entry, or create a new one the first time.
                entry = people.setdefault(who, {"name": _who(vote), "username": vote.get("username"),
                                                "reviews": 0, "last_review": "", "examples": []})
                # One more review by this person.
                entry["reviews"] += 1
                # Remember the latest date they reviewed (max picks the later text date).
                entry["last_review"] = max(entry["last_review"], old.get("updated") or "")
                # Keep up to 2 example change numbers, without repeating one.
                if len(entry["examples"]) < 2 and old.get("_number") not in entry["examples"]:
                    entry["examples"].append(old.get("_number"))
    # Sort the people: most reviews first, and for the same count the most recent first.
    ranked = sorted(people.values(), key=lambda e: (e["reviews"], e["last_review"]), reverse=True)  # most reviews, then most recent
    # Build the answer: which changes we compared with, and the first "limit" people with their numbers.
    result = {"change": n, "compared_with": f"{used} earlier merged change(s) that touched {', '.join(p for p, _ in biggest)}",
              "suggested_reviewers": [{"name": e["name"], "username": e["username"], "reviews_of_these_files": e["reviews"],
                                       "last_seen": _iso(e["last_review"]), "example_changes": e["examples"]}
                                      for e in ranked[:max_items]]}
    # Nobody voted before: add a note.
    if not ranked:
        result["note"] = "Nobody except the author voted on earlier changes to these files. Ask your team lead."
    # Otherwise, if even the newest review is more than a year old, warn that these people may have left the team.
    elif max(e["last_review"] for e in ranked) < (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%d"):
        result["note"] = "All of these reviews are over a year old. Check last_seen: some of these people may have left the team."
    # Return the answer as JSON text.
    return json.dumps(result, indent=2)


# The longest commit message kept (characters).
MAX_COMMIT = 3000


# ---------- tool: search_changes ----------

# TOOL: search_changes (any Gerrit search, with pages)
# What it does: any Gerrit search, one page at a time.
# Example: input query "status:merged owner:self", limit 2, skip 0
#          output {"query": "status:merged owner:self", "returned": 2, "skip": 0, "more_available": true,
#                  "next_skip": 2, "changes": [ ... 2 changes ... ]}
@mcp.tool(
    name="search_changes",
    description=(
        "Finds code reviews (changes) in Gerrit and shows one page at a time. How to fill it in: "
        "Query = what to look for. Use one or more of these words, separated by a space: "
        "status:open (open changes), status:merged (merged changes), status:abandoned (abandoned changes), "
        "owner:self (my changes), owner:john.smith (someone else's changes), reviewer:self (changes I review), "
        "branch:main (one branch), message:\"PRJ-77\" (text in the commit message, such as a ticket number), "
        "-age:7d (changed in the last 7 days). Example: status:merged owner:self -age:7d. "
        "Project = one project name, for example p0965_super_speed_android. Leave it empty to search all projects. "
        "Limit = how many changes to show on one page (1 to 50). "
        "Skip = 0 for the first page. If the answer says more_available is true, run it again with Skip set to next_skip. "
        "Ask: \"Show my merged changes from the last week.\""
    ),
)
def search_changes(
    query: str = Field(default="status:open", description="What to look for, in Gerrit search words, for example: status:merged owner:self, or message:\"PRJ-77\". Leave it at status:open for all open changes."),
    project: str | None = Field(default=None, description="Only look in this project. Leave empty to search all projects."),
    limit: int = Field(default=10, description="How many changes to show on one page (1 to 50)."),
    skip: int = Field(default=0, description="How many changes to skip, to see the next page. Use next_skip from the last answer. Leave it at 0 for the first page."),
) -> str:
    # An empty search means "all open changes".
    q = query.strip() or "status:open"
    # A status word Gerrit does not know is a typing mistake: explain it instead of returning nothing.
    for word in re.findall(r"\bstatus:(\w+)", q, flags=re.I):
        if word.lower() not in STATUSES:
            raise ValueError(f"Unknown status '{word}'. Use status:open, status:merged or status:abandoned.")
    # Add the project filter if one was given.
    if project and project.strip():
        q += f" project:{project.strip()}"
    # Get one page (the limit and skip are checked by the helpers).
    changes, more = _page(q, _limit(limit), skip)
    # Answer with the page and where the next page starts.
    return json.dumps({"query": q, "returned": len(changes), "skip": skip, "more_available": more,
                       "next_skip": skip + len(changes) if more else None,
                       "changes": [_summary(c) for c in changes]}, indent=2)


# ---------- tool: get_commit_message ----------

# Words that look like ticket keys but are not (for example "UTF-8").
_NOT_TICKETS = {"UTF", "ISO", "SHA", "MD", "RFC", "TLS", "SSL", "API", "SDK", "MP"}


# Helper: _bug_ids
# What it does: finds bug and ticket numbers in a commit message.
# Example: "Fix crash (refs 12345)\n\nBug: 777\nSee PRJ-77" -> ["#12345", "#777", "PRJ-77"]
def _bug_ids(message: str) -> list[str]:
    found = []
    # Ticket keys like PRJ-77 or ABC-1234 (letters, a dash, digits).
    for key in re.findall(r"\b([A-Z][A-Z0-9]{1,9}-\d+)\b", message):
        if key.split("-")[0] not in _NOT_TICKETS:
            found.append(key)
    # Numbers after a word like bug, issue, redmine, refs, fixes or closes ("refs 12345", "Bug: 777").
    for number in re.findall(r"(?i)\b(?:bug|issue|ticket|redmine|refs?|fix(?:es|ed)?|close[sd]?)\b[\s:#]*(\d{3,})", message):
        found.append("#" + number)
    # Numbers written with a hash, like #12345 (at least 3 digits).
    for number in re.findall(r"(?<![\w/&])#(\d{3,})\b", message):
        found.append("#" + number)
    # Keep each one once, in the order found.
    return list(dict.fromkeys(found))


# TOOL: get_commit_message
# What it does: the full commit message of a change (what it does and why), plus the bug and ticket numbers in it.
# Example: input number "123456"
#          output {"number": 123456, "subject": "Fix crash on start", "author": "Nazmus Sakib", "bug_ids": ["#12345"],
#                  "message": "Fix crash on start\n\n- check for null ...", "link": "https://.../+/123456"}
@mcp.tool(
    name="get_commit_message",
    description=(
        "Shows the full commit message of one change, which says what the change does and why, and lists the bug or ticket "
        "numbers found in it (like #12345 or PRJ-77). Ask: \"What does change 202440 do, and which ticket does it fix?\""
    ),
)
def get_commit_message(number: Text = Field(description=NUMBER_HELP)) -> str:
    # Find the change number in the input.
    n = _number(number)
    # The change itself, for its subject and link.
    change = _get(f"/changes/{n}") or {}
    # The commit of the newest patch set holds the message.
    commit = _get(f"/changes/{n}/revisions/current/commit") or {}
    # Remove the technical "Change-Id: I..." line that Gerrit adds at the end.
    message = "\n".join(l for l in (commit.get("message") or "").splitlines() if not l.startswith("Change-Id:")).strip()
    # Answer with the message (cut if very long) and the numbers found in it.
    return json.dumps({"number": n, "subject": commit.get("subject") or change.get("subject"),
                       "author": (commit.get("author") or {}).get("name"), "bug_ids": _bug_ids(message),
                       "message": message if len(message) <= MAX_COMMIT else message[:MAX_COMMIT] + " ...",
                       "link": _link(change)}, indent=2)


# ---------- tool: list_change_comments ----------

# TOOL: list_change_comments (comments grouped into threads)
# What it does: the review comments of a change as threads (a comment + its replies), open threads first.
# Example: input number "123456"
#          output {"number": 123456, "threads_total": 2, "unresolved_threads": 1,
#                  "threads": [{"file": "src/login.py", "line": 42, "unresolved": true, "started_by": "Ben Jones",
#                               "comments": [{"author": "Ben Jones", "when": "...", "message": "Please add a test."}]}, ...]}
@mcp.tool(
    name="list_change_comments",
    description=(
        "Shows the review comments of one change as threads (a comment and its replies), with the file, the line and "
        "whether the thread is still unresolved. Unresolved threads come first. Ask: \"Which review threads are still "
        "open on change 201046?\""
    ),
)
def list_change_comments(
    number: Text = Field(description=NUMBER_HELP),
) -> str:
    # Find the change number.
    n = _number(number)
    # Gerrit gives the comments grouped by file: {"src/login.py": [comment, ...], ...}.
    by_file = _get(f"/changes/{n}/comments") or {}
    # Put every comment in one list, remembering its file.
    comments = [dict(c, file=path) for path, cs in by_file.items() for c in cs]
    by_id = {c.get("id"): c for c in comments}

    # Follow the "in_reply_to" links up to the first comment of the thread (the one that answers nobody).
    def root_id(c):
        while c.get("in_reply_to") in by_id:
            c = by_id[c["in_reply_to"]]
        return c.get("id")

    # Group the comments by thread, oldest first.
    grouped = {}
    for c in sorted(comments, key=lambda c: c.get("updated") or ""):
        grouped.setdefault(root_id(c), []).append(c)
    threads = []
    for thread in grouped.values():
        # The first comment starts the thread; the thread is open when its newest comment is marked unresolved.
        root, last = thread[0], thread[-1]
        threads.append({"file": root["file"], "line": root.get("line"), "patch_set": root.get("patch_set"),
                        "unresolved": bool(last.get("unresolved")), "started_by": _who(root.get("author")),
                        "last_update": _iso(last.get("updated")),
                        "comments": [{"author": _who(c.get("author")), "when": _iso(c.get("updated")),
                                      "message": _clip(c.get("message"))} for c in thread]})
    # Open threads first; inside each group the oldest first.
    threads.sort(key=lambda t: (not t["unresolved"], t["last_update"] or ""))
    return json.dumps({"number": n, "threads_total": len(threads), "unresolved_threads": sum(t["unresolved"] for t in threads),
                       "threads": threads[:MAX_LIMIT]}, indent=2)


# ---------- tool: edit_commit_message (the only tool that writes) ----------

# The longest commit message accepted (characters).
MAX_NEW_MESSAGE = 5000
# The technical footer line Gerrit uses to recognise a change, for example "Change-Id: I0123abcd...".
_CHANGE_ID = re.compile(r"^Change-Id:\s*(\S+)\s*$", re.M)


# Helper: _put
# What it does: sends one PUT request with a JSON body to Gerrit and gives back the answer (like _get, but for writing).
# Example: _put("/changes/123456/message", {"message": "Fix crash\n\nChange-Id: I01ab"})  ->  None (Gerrit answers 200 and nothing)
def _put(path: str, body: dict):
    # Get the address and login settings (a write always needs a login).
    url, user, password = _settings()
    if not (user and password):
        raise ValueError("Editing needs a login. Set GERRIT_USER and GERRIT_HTTP_PASSWORD in .env.gerrit.")
    headers = {"Accept": "application/json", "Content-Type": "application/json; charset=UTF-8",
               "User-Agent": f"gerrit-mcp-server/{VERSION} (edit-commit-message)",
               "Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}
    request = urllib.request.Request(url + "/a" + path, data=json.dumps(body).encode(), headers=headers, method="PUT")
    context = ssl.create_default_context(cafile=os.getenv("GERRIT_CA_FILE") or None)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=context) as r:
            text = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        # 401 or 403 = wrong login, or this account may not edit the change.
        if e.code in (401, 403):
            raise ValueError("Gerrit refused this edit. Check GERRIT_USER and GERRIT_HTTP_PASSWORD, and that your account may edit "
                             "this change. Nothing was changed.") from None
        # Any other refusal: show the short reason from Gerrit (at most 200 characters).
        detail = " ".join(e.read().decode("utf-8", errors="replace").split())[:200]
        raise ValueError(f"Gerrit did not accept the new message (HTTP {e.code}{': ' + detail if detail else ''}). Nothing was changed.") from None
    except ssl.SSLError:
        raise ValueError("The Gerrit certificate is not trusted. Set GERRIT_CA_FILE to your company CA file.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ValueError("Cannot reach Gerrit. Are you connected to the company VPN, and is GERRIT_URL right?") from None
    if text.startswith(")]}'"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
    return json.loads(text) if text.strip() else None


# TOOL: edit_commit_message
# What it does: changes the commit message of ONE OF YOUR OWN open changes. This creates a new patch set in Gerrit.
# Safety: by default it only shows old and new message (a preview). It writes only when confirm is true.
#         It refuses changes of other people and changes that are merged or abandoned.
# Example: input number "123456", new_message "Fix crash on start\n\nCheck for null (refs 12345).", confirm false
#          output {"applied": false, "old_message": "...", "new_message": "...", "note": "Nothing was changed. ..."}
#          the same with confirm true -> {"applied": true, "note": "The commit message was changed (new patch set 3)."}
@mcp.tool(
    name="edit_commit_message",
    description=(
        "Changes the commit message of one of YOUR OWN open changes (this WRITES to Gerrit and makes a new patch set). "
        "Without confirm it only shows the old and the new message and changes nothing; call it again with confirm true "
        "to apply. Write the whole new message (the first line is the subject). The Change-Id line is kept for you. "
        "Merged, abandoned and other people's changes are refused. Show the preview to the user and get a clear yes "
        "before using confirm true. Ask: \"Change the commit message of 202440 to mention ticket PRJ-77.\""
    ),
)
def edit_commit_message(
    number: Text = Field(description=NUMBER_HELP),
    new_message: str = Field(description="The complete new commit message: subject on the first line, a blank line, then the details."),
    confirm: bool = Field(default=False, description="false = only preview (nothing is changed). true = really change the message in Gerrit. Use true only after the user has seen the preview and said yes."),
) -> str:
    n = _number(number)
    new = new_message.strip()
    # Check the new text before asking Gerrit anything.
    if not new:
        raise ValueError("new_message is empty. Give the complete new commit message.")
    if len(new) > MAX_NEW_MESSAGE:
        raise ValueError(f"new_message is too long (more than {MAX_NEW_MESSAGE} characters).")
    # Only an open change of mine may be edited.
    change = _get(f"/changes/{n}/detail") or {}
    if change.get("status") != "NEW":
        raise ValueError(f"Change {n} is {change.get('status', 'not open')}, so its message cannot be edited. Only open changes can be edited.")
    me = _get("/accounts/self") or {}
    if (change.get("owner") or {}).get("_account_id") != me.get("_account_id"):
        raise ValueError(f"Change {n} belongs to {_who(change.get('owner'))}, not to you. You can only edit your own changes.")
    # The current message, and its Change-Id line (Gerrit needs it to stay the same).
    commit = _get(f"/changes/{n}/revisions/current/commit") or {}
    old = (commit.get("message") or "").strip()
    old_id = _CHANGE_ID.search(old)
    new_id = _CHANGE_ID.search(new)
    if old_id and new_id and old_id.group(1) != new_id.group(1):
        raise ValueError("The new message has a different Change-Id line. Remove it: the tool keeps the original one.")
    if old_id and not new_id:
        new = f"{new}\n\nChange-Id: {old_id.group(1)}"
    if new == old:
        return json.dumps({"number": n, "applied": False, "note": "The new message is the same as the current one. Nothing to change."}, indent=2)
    # Gentle hints (not errors).
    subject = new.splitlines()[0]
    warnings = ["The subject is longer than 72 characters."] if len(subject) > 72 else []
    shown = lambda text: "\n".join(l for l in text.splitlines() if not l.startswith("Change-Id:")).strip()
    result = {"number": n, "link": _link(change), "old_message": shown(old), "new_message": shown(new), "warnings": warnings}
    if not confirm:
        return json.dumps({**result, "applied": False,
                           "note": "Nothing was changed. This is only a preview. To apply it, ask the user to confirm, then call again with confirm true."}, indent=2)
    # The real write.
    _put(f"/changes/{n}/message", {"message": new + "\n"})
    # Read it back, so the answer shows what Gerrit really has now.
    after = _get(f"/changes/{n}/revisions/current/commit") or {}
    return json.dumps({**result, "applied": True, "message_now_in_gerrit": shown(after.get("message") or ""),
                       "note": "The commit message was changed. Gerrit made a new patch set."}, indent=2)


# ---------- resources ----------

# Helper: _change_list_resource
# What it does: runs a Gerrit search and answers {title, count, note, changes}. The note says in words when the list is empty.
# Example: title "Reviews waiting for me", nobody waits  ->  {"title": "Reviews waiting for me", "count": 0,
#          "note": "Nothing is waiting for your review right now.", "changes": []}
def _change_list_resource(title: str, query: str, empty_note: str) -> dict:
    changes = _get("/changes/", [("q", query), ("n", "25"), ("o", "DETAILED_ACCOUNTS")]) or []
    result = {"title": title, "count": len(changes), "changes": [_brief(c) for c in changes]}
    if not changes:
        result["note"] = empty_note
    return result


# RESOURCE (direct): the open changes waiting for my review.
# What it is: a ready-made page of data with a fixed address. A client attaches it to a chat, so Claude sees it at once.
# It needs no input, because the address never changes.
# Example: attach gerrit://waiting-for-me  ->  {"title": "Reviews waiting for me", "count": 1,
#          "changes": [{"number": 102, "project": "p_demo", "subject": "Review me please", "owner": "Reviewer Two", ...}]}
#          (count 0 comes with a note "Nothing is waiting for your review right now.")
@mcp.resource("gerrit://waiting-for-me", name="Reviews waiting for me", mime_type="application/json",
              description="The open changes of other people that wait for your review, with a count. Attach it to a chat to keep your review queue in view.")
def waiting_for_me() -> dict:
    # Open changes where I am a reviewer (reviewer:self) and the owner is somebody else (-owner:self).
    return _change_list_resource("Reviews waiting for me", "status:open reviewer:self -owner:self",
                                 "Nothing is waiting for your review right now.")


# RESOURCE (direct): my own open changes.
# What it is: a fixed page with my own work that is not merged yet. Attach it before a stand-up.
# Example: attach gerrit://my-open-changes  ->  {"title": "My open changes", "count": 1,
#          "changes": [{"number": 101, "project": "p_demo", "subject": "Add settings page", "age": "3 days ago", ...}]}
@mcp.resource("gerrit://my-open-changes", name="My open changes", mime_type="application/json",
              description="Your own changes that are not merged yet, with a count. Attach it to a chat before a stand-up.")
def my_open_changes() -> dict:
    # Open changes owned by me (owner:self).
    return _change_list_resource("My open changes", "status:open owner:self", "You have no open changes.")


# RESOURCE (template): one change by number.
# What it is: an address with a blank, {number}. The client fills the blank, so one resource covers every change.
# Example: gerrit://change/123456  ->  {"headline": "Change 123456 is MERGED, owned by Nazmus Sakib, in my_project (3 months ago)",
#          "number": 123456, "project": "my_project", "status": "MERGED", "subject": "Fix crash", ...}
@mcp.resource("gerrit://change/{number}", name="One change by number", mime_type="application/json",
              description="One change in short: status, owner, size, votes and link. Type its number in place of {number}.")
def change_resource(number: str) -> dict:
    # _number finds the change number in the text (123456, #123456 or a link), _get asks Gerrit for the change.
    summary = _summary(_get(f"/changes/{_number(number)}/detail"))
    headline = (f"Change {summary['number']} is {summary['status']}, owned by {summary['owner']}, "
                f"in {summary['project']} ({summary['age']})")
    return {"headline": headline, **summary}


# RESOURCE (template): the commit message of one change.
# What it is: a document (plain text), not a data table: easy to read for a person and for Claude.
# Example: gerrit://change/123456/commit-message  ->
#          Change 123456: Fix crash on start
#          Author: Nazmus Sakib
#          Tickets and bugs: #12345
#          Link: https://.../+/123456
#
#          Fix crash on start
#
#          - check for null
@mcp.resource("gerrit://change/{number}/commit-message", name="Commit message of a change", mime_type="text/plain",
              description="What one change does and why, as plain text, with the bug or ticket numbers found in it. Type its number in place of {number}.")
def commit_message_resource(number: str) -> str:
    # The tool answers with JSON text; json.loads turns it into a dict, and the dict is written out as plain text.
    data = json.loads(get_commit_message(number))
    tickets = ", ".join(data["bug_ids"]) or "none found"
    return (f"Change {data['number']}: {data['subject']}\nAuthor: {data['author']}\nTickets and bugs: {tickets}\n"
            f"Link: {data['link']}\n\n{data['message']}\n")


# ---------- prompts ----------

# PROMPT: the morning briefing (uses what_needs_my_attention, what_changed_since, check_if_ready_to_merge, get_change).
@mcp.prompt(name="start_my_day",
            description="Your morning briefing: a to-do list of what needs you in Gerrit today and what changed since yesterday, most urgent first. Just run it, nothing to type.")
def start_my_day() -> list[base.Message]:
    prompt = """
Your goal is to give me my Gerrit to-do list for today.

Steps:
1. Use the 'what_needs_my_attention' tool.
2. Use the 'what_changed_since' tool with hours 16 to see what other people did since yesterday.
3. For each of my changes in "my_changes_ready_to_merge", use 'check_if_ready_to_merge' to confirm it.
4. If a change needs a closer look, use 'get_change' for it.

Answer as a short to-do list in the order I should do it, most urgent first. For each item give the number,
project, subject and link, and say what to do (review, answer comments, rebase, fix, merge, or push forward).
Add a short "News since yesterday" part from step 2. If nothing needs attention, say so in one sentence.
"""
    return [base.UserMessage(prompt)]


# PROMPT: stand-up or weekly update (uses search_changes three times).
@mcp.prompt(name="standup_report",
            description="Writes your stand-up or weekly update from your real Gerrit work: what you finished, what is in progress and what is waiting on you.")
def standup_report(
    days: str = Field(default="1", description="How many days back to report on: 1 for a daily stand-up, 7 for a weekly report."),
) -> list[base.Message]:
    prompt = f"""
Your goal is to write my update for the last {days} day(s) from my Gerrit work.

Steps:
1. Use the 'search_changes' tool with query "status:merged owner:self -age:{days}d" for what I finished.
2. Use the 'search_changes' tool with query "status:open owner:self" for what I am still working on.
3. Use the 'search_changes' tool with query "status:open reviewer:self -owner:self" for reviews I still owe.

Write exactly three short sections: "Done", "In progress", "Waiting on me".
Give each change as: number, project, subject. If a section is empty, write "nothing".
Use only what the tools return.
"""
    return [base.UserMessage(prompt)]


# PROMPT: review someone's change (uses get_change, get_commit_message, get_change_files, list_change_comments).
@mcp.prompt(name="review_checklist",
            description="Helps you review someone's change: reads its message, its files and the review threads, and gives a checklist before you vote. It only reads, it never votes.")
def review_checklist(number: str = Field(description=NUMBER_HELP)) -> list[base.Message]:
    prompt = f"""
Your goal is to help me review code change {number} before I vote on it.

Steps:
1. Use the 'get_change' tool with number "{number}" to see the status, votes and reviewers.
2. Use the 'get_commit_message' tool to learn what the change should do and which ticket it is for.
3. Use the 'get_change_files' tool to see which files changed and how many lines each one has.
4. Use the 'list_change_comments' tool to see what other reviewers already wrote.

Write a checklist in exactly this format:
## Review checklist for change {number}: <subject>
- What it does: one sentence (and the ticket, if any)
- Look closely at: up to 5 bullets, each with the file or thread, and why
- Risks: anything that could break (large changes, deleted code, binary libraries, threads nobody answered)
- Open threads: <count and the main point>
- Suggested vote: Code-Review +1, 0 or -1, with one sentence of reason

Use only what the tools return. You only read: never post or vote anything.
"""
    return [base.UserMessage(prompt)]


# PROMPT: explain a change in plain words (uses get_change, get_commit_message, get_change_files).
@mcp.prompt(name="explain_change",
            description="Explains one change in plain words, for someone who has not seen the code: what it does, why, which files and how risky it is.")
def explain_change(number: str = Field(description=NUMBER_HELP)) -> list[base.Message]:
    prompt = f"""
Your goal is to explain code change {number} in plain words to a colleague who has not seen it.

Steps:
1. Use the 'get_change' tool with number "{number}" for the status, owner, size and votes.
2. Use the 'get_commit_message' tool for what the change does, why, and its ticket.
3. Use the 'get_change_files' tool to see which files changed and how many lines each one has.

Answer in at most 8 short lines:
- What it does (one sentence, no jargon)
- Why (the reason or the ticket)
- Where (the main files)
- How big and how risky (small / medium / large, and why)
- Status (merged, waiting for review, blocked) and who owns it

Use only what the tools return.
"""
    return [base.UserMessage(prompt)]


# PROMPT: what is left before a merge (uses check_if_ready_to_merge, list_change_comments, suggest_reviewers).
@mcp.prompt(name="prepare_to_merge",
            description="Tells you exactly what is still missing before your change can be merged, and who to ask. It only checks, it never submits.")
def prepare_to_merge(number: str = Field(description=NUMBER_HELP)) -> list[base.Message]:
    prompt = f"""
Your goal is to get my change {number} ready to merge.

Steps:
1. Use the 'check_if_ready_to_merge' tool with number "{number}".
2. If unresolved comments are a blocker, use 'list_change_comments' to list the threads that are still open.
3. If an approval is missing, use 'suggest_reviewers' to find who to ask.

Answer with a numbered action list, most important first (for example: answer 2 threads in file X,
ask <name> for Code-Review, rebase). If it is ready, say "Ready to merge" and nothing else.
If it is already merged or abandoned, say so in one sentence. Never submit anything.
"""
    return [base.UserMessage(prompt)]


# This runs only when you start the file yourself: python gerrit_server.py
# When Claude or the Inspector starts it with "mcp run", this part is skipped.
if __name__ == "__main__":
    mcp.run(transport="stdio")
