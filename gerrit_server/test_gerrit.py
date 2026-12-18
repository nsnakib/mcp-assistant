"""Scripted check for the Gerrit server (gerrit_server.py: 10 tools, 4 resources, 5 prompts).

Part 1 starts a small fake Gerrit on this computer (same ")]}'" prefix and "/a/" login paths as the real one),
starts gerrit_server.py against it over stdio and checks every tool, resource and prompt, plus the error cases.
No VPN, no password and no network are needed for Part 1.

Part 2 is an optional live check against the real Gerrit in .env.gerrit (read-only). It is skipped when
.env.gerrit is missing or Gerrit cannot be reached (for example when the VPN is off).

Run from the project folder:   uv run python gerrit_server/test_gerrit.py
"""
import asyncio
import base64
import json
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
SERVER = str(HERE / "gerrit_server.py")
USER, PASSWORD = "tester", "s3cret-Pass+word"
TOOLS = {"what_needs_my_attention", "what_changed_since", "search_changes", "get_change", "get_commit_message",
         "get_change_files", "list_change_comments", "check_if_ready_to_merge", "suggest_reviewers", "edit_commit_message"}
READ_TOOLS = TOOLS - {"edit_commit_message"}   # the 9 read-only tools, used by the prompts
PROMPTS = {"start_my_day", "standup_report", "review_checklist", "explain_change",
           "prepare_to_merge"}
failures: list[str] = []
total = 0
REQUESTS: list[tuple[str, str, bool]] = []   # (path, query, had_login_header)
WRITES: list[str] = []                       # any write other than the one allowed PUT (must stay empty)
PUTS: list[tuple[str, dict]] = []            # the PUT /changes/N/message calls of edit_commit_message


def check(name: str, ok: bool, detail: str = "") -> None:
    global total
    total += 1
    print(f"PASS  {name}" if ok else f"FAIL  {name}  {detail}")
    if not ok:
        failures.append(name)


# ---------- fake Gerrit ----------

def acct(name, i):
    return {"_account_id": i, "name": name, "username": name.lower().replace(" ", ".")}


ME, R1, R2 = acct("Nazmus Sakib", 1000), acct("Reviewer One", 7), acct("Reviewer Two", 8)


def ago(h):
    return (datetime.now(timezone.utc) - timedelta(hours=h)).strftime("%Y-%m-%d %H:%M:%S.000000000")


def mk(n, subject, status="NEW", owner=ME, project="p_demo", **extra):
    return {"_number": n, "project": project, "branch": "main", "status": status, "subject": subject, "owner": owner,
            "updated": "2026-12-08 10:00:00.000000000", "created": "2026-12-01 09:00:00.000000000",
            "insertions": 4, "deletions": 1, "labels": {"Code-Review": {}, "Verified": {}}, "reviewers": {}, "messages": [], **extra}


CHANGES = {c["_number"]: c for c in [
    mk(100, "Fix login crash (refs 12345)", status="MERGED", submitted="2026-12-02 10:00:00.000000000",
       labels={"Code-Review": {"approved": R1, "all": [{**R1, "value": 2}]}, "Verified": {"approved": R1}}),
    mk(101, "Add settings page PRJ-77"),
    mk(102, "Review me please", owner=R2),
    *[mk(200 + i, f"bulk change {i}", status="MERGED", project="p_bulk") for i in range(25)],
]}
COMMITS = {100: {"subject": "Fix login crash (refs 12345)", "author": {"name": "Nazmus Sakib"},
                 "message": "Fix login crash (refs 12345)\n\n- check the user for null\nBug: 777\n\nChange-Id: I0123456789abcdef\n"},
           101: {"subject": "Add settings page PRJ-77", "author": {"name": "Nazmus Sakib"},
                 "message": "Add settings page PRJ-77\n\nUTF-8 everywhere\n\nChange-Id: Iabc\n"}}
FILES = {100: {"/COMMIT_MSG": {"status": "A", "lines_inserted": 7}, "src/Login.java": {"lines_inserted": 1, "lines_deleted": 1},
               "lib/core.jar": {"status": "A", "binary": True}, "docs/read me.txt": {"status": "A", "lines_inserted": 2},
               "big/Huge.java": {"lines_inserted": 900}}}
COMMENTS = {100: {"src/Login.java": [
    {"id": "c1", "line": 21, "author": R1, "patch_set": 1, "unresolved": True, "updated": "2026-12-02 09:00:00.000000000", "message": "Why null here?"},
    {"id": "c2", "in_reply_to": "c1", "line": 21, "author": ME, "patch_set": 1, "unresolved": True, "updated": "2026-12-02 09:10:00.000000000", "message": "Fixed in the next patch set."},
    {"id": "c3", "line": 5, "author": R2, "patch_set": 1, "unresolved": True, "updated": "2026-12-02 08:00:00.000000000", "message": "Typo"},
    {"id": "c4", "in_reply_to": "c3", "line": 5, "author": ME, "patch_set": 1, "unresolved": False, "updated": "2026-12-02 08:30:00.000000000", "message": "Done"}]}}
MESSAGES = {101: [{"author": R1, "date": ago(2), "message": "Patch Set 1: Code-Review-1"}]}


class FakeGerrit(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, data=None):
        body = b")]}'\n" + (json.dumps(data).encode() if data is not None else b"")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        WRITES.append(self.command + " " + self.path)
        self.reply(405)

    do_DELETE = do_PATCH = do_POST

    def do_PUT(self):
        m = re.fullmatch(r"/a/changes/(\d+)/message", urlparse(self.path).path)
        if not m or self.headers.get("Authorization", "") != "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode():
            WRITES.append("PUT " + self.path)
            return self.reply(405)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        PUTS.append((self.path, body))
        if "REJECT" in body["message"]:
            return self.reply(409)
        COMMITS[int(m.group(1))]["message"] = body["message"]
        self.reply(200)

    def do_GET(self):
        url = urlparse(self.path)
        auth = self.headers.get("Authorization", "")
        REQUESTS.append((url.path, url.query, bool(auth)))
        if not url.path.startswith("/a/") or auth != "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode():
            return self.reply(401)
        path, q = url.path[2:], parse_qs(url.query)
        if path == "/changes/":
            query = q.get("q", [""])[0]
            rows = list(CHANGES.values())
            if "project:" in query:
                rows = [c for c in rows if c["project"] == query.split("project:")[1].split()[0]]
            if "-owner:self" in query:
                rows = [c for c in rows if c["owner"] is not ME]
            elif "owner:self" in query:
                rows = [c for c in rows if c["owner"] is ME]
            if "status:merged" in query:
                rows = [c for c in rows if c["status"] == "MERGED"]
            if "status:open" in query:
                rows = [c for c in rows if c["status"] == "NEW"]
            if 'message:"' in query:
                rows = [c for c in rows if query.split('message:"')[1].split('"')[0] in c["subject"]]
            if 'path:"' in query or "is:submittable" in query or "-is:mergeable" in query or "has:unresolved" in query:
                rows = []
            start, size = int(q.get("S", ["0"])[0]), int(q.get("n", ["10"])[0])
            page = [dict(c) for c in rows[start:start + size]]
            if page and start + size < len(rows):
                page[-1]["_more_changes"] = True
            return self.reply(200, page)
        if path == "/accounts/self":
            return self.reply(200, {"_account_id": 1000, "name": "Nazmus Sakib", "username": "sakib.nazmus"})
        parts = path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] == "changes" and parts[1].isdigit():
            n, rest = int(parts[1]), "/".join(parts[2:])
            if n not in CHANGES:
                return self.reply(404)
            if rest in ("", "detail"):
                return self.reply(200, CHANGES[n])
            if rest == "revisions/current/commit":
                return self.reply(200, COMMITS.get(n, {"subject": CHANGES[n]["subject"], "message": CHANGES[n]["subject"]}))
            if rest == "revisions/current/files":
                return self.reply(200, FILES.get(n, {}))
            if rest == "comments":
                return self.reply(200, COMMENTS.get(n, {}))
            if rest == "messages":
                return self.reply(200, MESSAGES.get(n, []))
            if rest == "revisions/current/mergeable":
                return self.reply(200, {"mergeable": True})
        self.reply(404)


# ---------- helpers ----------

def text_of(result) -> str:
    return "".join(c.text for c in result.content if hasattr(c, "text"))


async def open_session(stack, env):
    params = StdioServerParameters(command=sys.executable, args=[SERVER], env=env)
    read, write = await stack.enter_async_context(stdio_client(params))
    session = await stack.enter_async_context(ClientSession(read, write))
    await session.initialize()
    return session


async def call(s, tool, args):
    r = await s.call_tool(tool, args)
    return r, text_of(r)


async def expect_error(s, tool, args, must_contain, name):
    r, msg = await call(s, tool, args)
    check(name, bool(r.isError) and must_contain.lower() in msg.lower(), f"got: {msg[:160]!r}")


# ---------- part 1: fake Gerrit ----------

async def part1(url: str):
    from contextlib import AsyncExitStack
    env = {"GERRIT_URL": url, "GERRIT_USER": USER, "GERRIT_HTTP_PASSWORD": PASSWORD}
    seen: list[str] = []
    async with AsyncExitStack() as stack:
        s = await open_session(stack, env)

        print("\n== what the server offers ==")
        tools = (await s.list_tools()).tools
        check("10 tools listed", {t.name for t in tools} == TOOLS, str(sorted(t.name for t in tools)))
        res = sorted(str(r.uri) for r in (await s.list_resources()).resources)
        check("2 direct resources", res == ["gerrit://my-open-changes", "gerrit://waiting-for-me"], str(res))
        tpl = sorted(t.uriTemplate for t in (await s.list_resource_templates()).resourceTemplates)
        check("2 template resources", tpl == ["gerrit://change/{number}", "gerrit://change/{number}/commit-message"], str(tpl))
        prompts = (await s.list_prompts()).prompts
        check("5 prompts listed", {p.name for p in prompts} == PROMPTS, str(sorted(p.name for p in prompts)))
        check("every tool has a description with an example question (Ask: ...)",
              all("Ask:" in t.description and len(t.description) > 60 for t in tools))
        check("every input of every tool explains itself",
              all(v.get("description") for t in tools for v in t.inputSchema.get("properties", {}).values()))
        check("every resource and prompt has a description",
              all(r.description for r in (await s.list_resources()).resources) and all(p.description for p in prompts))

        print("\n== search_changes ==")
        _, t = await call(s, "search_changes", {"query": "status:merged", "project": "p_bulk", "limit": 10})
        d = json.loads(t); seen.append(t)
        check("first page: 10 changes, more_available, next_skip 10",
              d["returned"] == 10 and d["more_available"] is True and d["next_skip"] == 10, t[:160])
        check("the project filter is added to the search", d["query"] == "status:merged project:p_bulk", d["query"])
        _, t = await call(s, "search_changes", {"query": "status:merged", "project": "p_bulk", "limit": 10, "skip": 20})
        d = json.loads(t)
        check("last page: 5 changes, no more pages", d["returned"] == 5 and d["more_available"] is False and d["next_skip"] is None, t[:160])
        check("pages do not overlap", d["changes"][0]["number"] == 220, t[:160])
        _, t = await call(s, "search_changes", {"query": 'message:"PRJ-77"'})
        check("text search in commit messages (message:\"...\")", [c["number"] for c in json.loads(t)["changes"]] == [101], t[:160])
        _, t = await call(s, "search_changes", {})
        check("empty input means status:open", json.loads(t)["query"] == "status:open", t[:120])
        c = json.loads(t)["changes"][0]
        check("each change has number, link, owner, age and votes", all(k in c for k in ("number", "link", "owner", "age", "votes")), str(c)[:160])
        await expect_error(s, "search_changes", {"query": "status:opne"}, "Unknown status", "a mistyped status is explained")
        await expect_error(s, "search_changes", {"limit": 0}, "between 1 and 50", "limit 0 is refused")
        await expect_error(s, "search_changes", {"limit": 51}, "between 1 and 50", "limit 51 is refused")
        await expect_error(s, "search_changes", {"skip": -1}, "skip must be", "a negative skip is refused")

        print("\n== get_commit_message ==")
        _, t = await call(s, "get_commit_message", {"number": "100"})
        d = json.loads(t); seen.append(t)
        check("the whole message is returned", "check the user for null" in d["message"], t[:200])
        check("the Change-Id line is removed", "Change-Id" not in d["message"], d["message"])
        check("bug numbers are found (refs 12345, Bug: 777)", d["bug_ids"] == ["#12345", "#777"], str(d["bug_ids"]))
        check("subject, author and link are given", d["subject"].startswith("Fix login") and d["author"] == "Nazmus Sakib" and d["link"].endswith("/+/100"), t[:200])
        _, t = await call(s, "get_commit_message", {"number": "#101"})
        check("ticket keys are found and UTF-8 is not a ticket", json.loads(t)["bug_ids"] == ["PRJ-77"], t[:200])
        _, t = await call(s, "get_commit_message", {"number": 101})
        check("a plain integer is accepted as the number", json.loads(t)["number"] == 101, t[:120])
        await expect_error(s, "get_commit_message", {"number": "abc"}, "not a change number", "a non-number is refused")
        await expect_error(s, "get_commit_message", {"number": "999999"}, "could not find", "an unknown change is explained")

        print("\n== list_change_comments ==")
        _, t = await call(s, "list_change_comments", {"number": "100"})
        d = json.loads(t); seen.append(t)
        check("4 comments become 2 threads", d["threads_total"] == 2 and len(d["threads"]) == 2, t[:200])
        first = d["threads"][0]
        check("a reply is inside its thread, oldest first",
              [c["message"] for c in first["comments"]] == ["Why null here?", "Fixed in the next patch set."], str(first)[:200])
        check("a thread is open when its newest comment is unresolved", first["unresolved"] is True and d["threads"][1]["unresolved"] is False, t[:300])
        check("open threads come first, with file, line and who started it",
              first["file"] == "src/Login.java" and first["line"] == 21 and first["started_by"] == "Reviewer One", str(first)[:200])
        check("unresolved_threads counts the open threads", d["unresolved_threads"] == 1, t[:200])
        _, t = await call(s, "list_change_comments", {"number": "101"})
        check("a change without comments gives 0 threads", json.loads(t)["threads_total"] == 0, t[:120])

        print("\n== the six tools reused from version 1 ==")
        _, t = await call(s, "get_change", {"number": "100"})
        check("get_change works", json.loads(t)["status"] == "MERGED", t[:120])
        _, t = await call(s, "get_change_files", {"number": "100"})
        check("get_change_files works (no /COMMIT_MSG)", "src/Login.java" in t and "/COMMIT_MSG" not in t, t[:120])
        _, t = await call(s, "check_if_ready_to_merge", {"number": "100"})
        check("check_if_ready_to_merge works", "Already merged" in json.loads(t)["verdict"], t[:160])
        _, t = await call(s, "suggest_reviewers", {"number": "100"})
        check("suggest_reviewers works", "suggested_reviewers" in json.loads(t), t[:160])
        _, t = await call(s, "what_needs_my_attention", {})
        check("what_needs_my_attention works", "summary" in json.loads(t), t[:160])
        _, t = await call(s, "what_changed_since", {"hours": 24})
        check("what_changed_since works", "summary" in json.loads(t), t[:160])

        print("\n== edit_commit_message (the only tool that writes) ==")
        NEWMSG = "Add settings page PRJ-77\n\nNow with a clear title (refs 4242)."
        _, t = await call(s, "edit_commit_message", {"number": "101", "new_message": NEWMSG})
        d = json.loads(t)
        check("without confirm it only previews", d["applied"] is False and "Nothing was changed" in d["note"], t[:200])
        check("the preview shows the old and the new message", "UTF-8 everywhere" in d["old_message"] and "refs 4242" in d["new_message"], t[:300])
        check("the Change-Id line is kept but not shown", "Change-Id" not in d["new_message"], d["new_message"])
        check("the preview wrote nothing", PUTS == [], str(PUTS))
        _, t = await call(s, "edit_commit_message", {"number": "101", "new_message": NEWMSG, "confirm": True})
        d = json.loads(t)
        check("with confirm true the message is written", d["applied"] is True and len(PUTS) == 1, t[:200])
        check("the write goes to /changes/101/message and keeps the original Change-Id",
              PUTS[0][0] == "/a/changes/101/message" and PUTS[0][1]["message"].rstrip().endswith("Change-Id: Iabc"), str(PUTS))
        check("the answer shows what Gerrit has now", "refs 4242" in d["message_now_in_gerrit"], t[:300])
        _, t = await call(s, "get_commit_message", {"number": "101"})
        check("get_commit_message now shows the new message and its bug number", "#4242" in json.loads(t)["bug_ids"], t[:300])
        _, t = await call(s, "edit_commit_message", {"number": "101", "new_message": NEWMSG, "confirm": True})
        check("the same message again is not written twice", json.loads(t)["applied"] is False and len(PUTS) == 1, t[:200])
        await expect_error(s, "edit_commit_message", {"number": "100", "new_message": "x", "confirm": True}, "MERGED", "a merged change is refused")
        await expect_error(s, "edit_commit_message", {"number": "102", "new_message": "x", "confirm": True}, "not to you", "another person's change is refused")
        await expect_error(s, "edit_commit_message", {"number": "101", "new_message": "  "}, "is empty", "an empty message is refused")
        await expect_error(s, "edit_commit_message", {"number": "101", "new_message": "x" * 5001}, "too long", "a very long message is refused")
        await expect_error(s, "edit_commit_message", {"number": "101", "new_message": "Hi\n\nChange-Id: Iother"}, "different Change-Id", "a different Change-Id is refused")
        await expect_error(s, "edit_commit_message", {"number": "101", "new_message": "REJECT me", "confirm": True}, "did not accept", "a Gerrit refusal is explained")
        check("refused calls wrote nothing (still 2 PUTs: the good one and the rejected one)", len(PUTS) == 2 and PUTS[1][1]["message"].startswith("REJECT"), str(PUTS))
        _, t = await call(s, "edit_commit_message", {"number": "101", "new_message": "S" * 80 + "\n\nbody"})
        check("a subject over 72 characters gives a warning", bool(json.loads(t)["warnings"]), t[:200])

        print("\n== resources ==")
        r = await s.read_resource("gerrit://waiting-for-me")
        d = json.loads(r.contents[0].text)
        check("gerrit://waiting-for-me lists reviews of other people, with title, count and owner",
              d["title"] == "Reviews waiting for me" and d["count"] == 1 and [x["number"] for x in d["changes"]] == [102] and d["changes"][0]["owner"] == "Reviewer Two", str(d)[:300])
        r = await s.read_resource("gerrit://my-open-changes")
        d = json.loads(r.contents[0].text)
        check("gerrit://my-open-changes lists my open changes with a title and a count",
              d["title"] == "My open changes" and d["count"] == 1 and [x["number"] for x in d["changes"]] == [101], str(d)[:300])
        r = await s.read_resource("gerrit://change/100")
        d = json.loads(r.contents[0].text)
        check("gerrit://change/100 gives a headline and the summary", d["number"] == 100 and d["headline"].startswith("Change 100 is MERGED, owned by Nazmus Sakib"), str(d)[:300])
        r = await s.read_resource("gerrit://change/100/commit-message")
        txt = r.contents[0].text
        check("gerrit://change/100/commit-message is plain text with the message and the bug numbers",
              r.contents[0].mimeType == "text/plain" and txt.startswith("Change 100: Fix login crash") and "Tickets and bugs: #12345, #777" in txt and "check the user for null" in txt, txt[:300])

        print("\n== prompts ==")
        texts = {}
        for p in PROMPTS:
            args = {"days": "7"} if p == "standup_report" else {} if p == "start_my_day" else {"number": "100"}
            texts[p] = (await s.get_prompt(p, args)).messages[0].content.text
        named = {p: set(re.findall(r"'([a-z_]+)'", t)) for p, t in texts.items()}
        check("every prompt names only tools that exist", all(n <= TOOLS for n in named.values()), str(named))
        check("together the prompts use all 9 read-only tools", set().union(*named.values()) == READ_TOOLS, str(READ_TOOLS - set().union(*named.values())))
        check("standup_report puts the days in the search", "-age:7d" in texts["standup_report"], texts["standup_report"][:200])
        check("review_checklist reads the message, the files and the threads",
              {"get_change_files", "list_change_comments", "get_commit_message"} <= named["review_checklist"])
        check("the prompts near voting or merging say they never post, vote or submit",
              all("never" in texts[p].lower() for p in ("review_checklist", "prepare_to_merge")))

        print("\n== safety ==")
        check("the only write ever sent is the confirmed edit_commit_message PUT (no POST, DELETE or other PUT)", WRITES == [], str(WRITES))
        check("every request used the login path /a/ and a login header", all(p.startswith("/a/") and h for p, _, h in REQUESTS))
        check("the password never appears in an edit answer", PASSWORD not in t)
        check("the password never appears in an answer", all(PASSWORD not in t for t in seen))

    async with AsyncExitStack() as stack:
        s = await open_session(stack, {"GERRIT_URL": "", "GERRIT_USER": "", "GERRIT_HTTP_PASSWORD": "", "HOME": "/nonexistent"})
        r, msg = await call(s, "search_changes", {})
        check("missing settings give a clear message", bool(r.isError) and "GERRIT_URL" in msg, msg[:140])


# ---------- part 2: real Gerrit (optional) ----------

async def part2():
    from contextlib import AsyncExitStack
    print("\n== live check against the real Gerrit (read-only) ==")
    if not (HERE / ".env.gerrit").exists():
        print("SKIP  .env.gerrit not found")
        return
    async with AsyncExitStack() as stack:
        s = await open_session(stack, {})
        r, t = await call(s, "search_changes", {"query": "status:merged owner:self", "limit": 5})
        if r.isError:
            print(f"SKIP  cannot use the real Gerrit: {t[:100]}")
            return
        d = json.loads(t)
        check("live: search_changes returns a page of my merged changes", d["returned"] == 5 and d["more_available"] is True, t[:160])
        _, t2 = await call(s, "search_changes", {"query": "status:merged owner:self", "limit": 5, "skip": 5})
        check("live: the next page is different", not ({c["number"] for c in d["changes"]} & {c["number"] for c in json.loads(t2)["changes"]}))
        _, t = await call(s, "search_changes", {"query": 'message:"5.4.15"'})
        check("live: text search finds change 202902", 202902 in [c["number"] for c in json.loads(t)["changes"]], t[:160])
        _, t = await call(s, "get_commit_message", {"number": "202902"})
        d = json.loads(t)
        check("live: commit message of 202902 says 5.4.15 and has no Change-Id", "5.4.15" in d["message"] and "Change-Id" not in d["message"], t[:200])
        _, t = await call(s, "list_change_comments", {"number": "201046"})
        d = json.loads(t)
        check("live: 201046 has review threads with file, line and status", d["threads_total"] >= 1 and all("unresolved" in x for x in d["threads"]), t[:200])
        _, t = await call(s, "get_change", {"number": "203036"})
        check("live: get_change 203036 is MERGED", json.loads(t)["status"] == "MERGED", t[:120])
        _, t = await call(s, "check_if_ready_to_merge", {"number": "203036"})
        check("live: check_if_ready_to_merge 203036 says already merged", "Already merged" in json.loads(t)["verdict"], t[:150])
        _, t = await call(s, "what_needs_my_attention", {})
        check("live: what_needs_my_attention answers", "summary" in json.loads(t), t[:120])
        for uri in ("gerrit://waiting-for-me", "gerrit://my-open-changes", "gerrit://change/203036",
                    "gerrit://change/202902/commit-message"):
            r = await s.read_resource(uri)
            check(f"live: resource {uri} answers", bool(r.contents[0].text))
            if uri == "gerrit://waiting-for-me":
                d = json.loads(r.contents[0].text)
                check("live: an empty review list says so in words", d["count"] > 0 or "Nothing is waiting" in d.get("note", ""), r.contents[0].text[:200])
        pw = dict(l.split("=", 1) for l in (HERE / ".env.gerrit").read_text().splitlines() if "=" in l).get("GERRIT_HTTP_PASSWORD", "")
        check("live: password never appears in a result", bool(pw) and pw not in t and pw not in t2)


async def main():
    server = HTTPServer(("127.0.0.1", 0), FakeGerrit)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        await part1(f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
    await part2()


asyncio.run(main())
print(f"\n{total - len(failures)}/{total} checks passed")
if failures:
    print("FAILED:", ", ".join(failures))
    sys.exit(1)
