# MCP Assistant

**Ask Claude about your documents and your Gerrit code reviews, in plain English.**

Two [Model Context Protocol](https://modelcontextprotocol.io) servers, built for the BJIT Academy course *Introduction to MCP* (tasks T1 to T4).

---

## At a glance

| Part | What it is | Offers | Tests |
|---|---|---|---|
| **DocumentMCP** (T1 to T3) | A document server, an MCP client and a terminal chat app | 2 tools, 2 resources, 2 prompts | 13/13 scripted |
| **GerritMCP** (T4) | A code-review assistant for your Gerrit changes | 10 tools, 4 resources, 5 prompts | 83/83 scripted, 36/36 Inspector, 19/19 Claude chats |

### Assignment checklist

Each task of *Introduction to MCP*, its pass test, and where this README shows it.

| Task | Requirement | Pass test | Result |
|:-:|---|---|---|
| **T1** | A server with 2+ tools that read and edit data | Both tools pass in the Inspector; bad input gives a clear error | Passed, see section 4 |
| **T2** | A client connects and calls the tools | A scripted run lists and calls each tool correctly | Passed, 13/13, see section 5 |
| **T3** | 1 direct and 1 templated resource, 1 prompt | The client reads both and runs the prompt end to end | Passed, see section 7 |
| **T4** | The server extended to a real use case, connected to Claude | A live demo of a task a colleague would recognise | Passed: GerritMCP, daily code review, see section 8 |

- **Design choices** (why each item is a tool, resource or prompt): section 10.
- **No secrets:** settings files are git-ignored; only templates with placeholders are committed (sections 5.3, 8.2 and 13).
- **Own work:** GerritMCP is a use case of its own, not taken from the course.

---

## Contents

1. How it works
2. Before you start
3. Quick start (5 minutes)
4. T1: Tools
5. T2: Client and chat app
6. The Claude Code bridge
7. T3: Resources and prompts
8. T4: GerritMCP
9. Testing
10. Design: tool, resource or prompt?
11. The write tool: edit_commit_message
12. Troubleshooting
13. Project layout

---

## 1. How it works

### 1.1 Block diagram

![Block diagram: Claude Code and the chat app connect over MCP to DocumentMCP and GerritMCP](docs/images/block_diagram.png)

- **Hosts** start the servers and talk to them over **stdio**, using MCP.
    - **Claude Code** runs GerritMCP.
    - **The chat app** (`main.py`) runs DocumentMCP.
- **DocumentMCP** keeps 6 short documents in memory.
- **GerritMCP** reads live data from your Gerrit, with your own login.

### 1.2 Flow diagram

![Flow diagram: one question from the user to Gerrit and back](docs/images/flow_diagram.png)

1. You ask a question.
2. Claude picks a tool.
3. The server calls Gerrit.
4. Claude answers from the result.

---

## 2. Before you start

Install only what the tasks you want to run need. To install uv: `pip install uv`.

| You need | For | Check it |
|---|---|---|
| **Python 3.10 to 3.13** | Everything | `python3 --version` |
| **[uv](https://docs.astral.sh/uv/)** | Everything: it installs and runs the project | `uv --version` |
| **[Node.js](https://nodejs.org/) 18+** | The MCP Inspector (T1, T3, T4) | `node --version` |
| **An Anthropic API key**, *or* the **Claude Code bridge** | The chat app (T2, T3) | See section 5.3 and section 6 |
| **[Claude Code](https://docs.claude.com/en/docs/claude-code) CLI**, signed in | Chatting with GerritMCP (T4) and running the bridge | `claude --version` |
| **A Gerrit account**, its **HTTP password**, and the **company VPN** | GerritMCP with real data (T4) | See section 8.2 |

> **Important:** Run every command in this README **from the project folder**: the folder that holds `main.py`.

---

## 3. Quick start (5 minutes)

> **Tip:** This part needs no API key, no Gerrit and no network.

**Step 1: Get the code and install it**

```bash
git clone <this-repo-url> mcp-assistant
cd mcp-assistant
uv sync
```

`uv sync` creates `.venv` and installs the exact versions in `uv.lock`.

**Step 2: Run the tests**

```bash
uv run scripts/test_client.py                  # T1 to T3
uv run python gerrit_server/test_gerrit.py     # T4
```

**Expected result**

```
13 of 13 checks passed.
69/69 checks passed
```

- Each check prints `PASS` or `FAIL`. A failing check makes the script exit with code 1.
- The T4 test uses a **mock Gerrit**: a small local copy of Gerrit's API, so the result is the same everywhere.
- With a real Gerrit set up (section 8.2), the same command also runs a live, read-only part: **83/83**.

---

## 4. T1: Tools

> **Requirement:** A server with 2+ tools that read and edit data.
>
> **Pass test:** Both tools pass in the Inspector; bad input gives a clear error.
>
> **How this project passes:** Read, edit and read back in the Inspector (Step 2); unknown ids and bad edits give a clear error.

**You need:** Node.js 18+, for the Inspector.

| Tool | What it does |
|---|---|
| `read_doc_contents` | Returns the text of a document |
| `edit_document` | Replaces a piece of text in a document |

**Documents:** `deposition.md`, `report.pdf`, `financials.docx`, `outlook.pdf`, `plan.md` and `spec.txt`. They live in memory, so each start begins from the same text.

**Step 1: Open the server in the MCP Inspector**

```bash
uv run mcp dev mcp_server.py
```

- Open the address it prints, then press **Connect**.
- Open the **Tools** tab.

**Step 2: Read, edit, read back**

In the **Tools** tab, run these four checks in order. For each one: click the tool name, type the inputs, then press **Execute Tool**.

1. **Read the document**
    - Tool: `read_doc_contents`
    - Input: `doc_id` = `deposition.md`
    - You should see: "This deposition covers the testimony of Angela Smith, P.E."

2. **Edit the document**
    - Tool: `edit_document`
    - Input: `doc_id` = `deposition.md`, `old_str` = `This`, `new_str` = `A report`
    - You should see: an empty result. This means the edit worked.

3. **Read it again to confirm the edit**
    - Tool: `read_doc_contents`
    - Input: `doc_id` = `deposition.md`
    - You should see: the text now starts with "A report" instead of "This".

4. **Try a document that does not exist**
    - Tool: `read_doc_contents`
    - Input: `doc_id` = `nope.md`
    - You should see: the error "Doc with id nope.md not found". The server keeps running.

> **Tip:** The documents live in memory. Restart the server to get the original text back.

---

## 5. T2: Client and chat app

> **Requirement:** A client connects and calls the tools.
>
> **Pass test:** A scripted run lists and calls each tool correctly.
>
> **How this project passes:** `scripts/test_client.py` lists both tools and calls each one: 13/13. The chat app also lets Claude call them.

**You need:** nothing for 5.1 and 5.2; an Anthropic API key **or** the bridge for the chat in 5.3.

### 5.1 Run the client

```bash
uv run mcp_client.py
```

**Expected:** the client starts the server, connects, and prints both tools with their descriptions and input fields.

### 5.2 Run the scripted test

```bash
uv run scripts/test_client.py
```

**Expected:** `13 of 13 checks passed.` The script talks to the server directly, so it needs no Claude and no bridge.

### 5.3 Chat with Claude

**Step 1: Create the settings file**

```bash
cp .env.example .env
```

**Step 2: Choose how to reach Claude**

Pick **one** option and put its lines in `.env`.

**Option A: Anthropic API key**

- Use it when: you have an API key.
- Set in `.env`:

```bash
ANTHROPIC_API_KEY="sk-ant-..."
```

**Option B: Claude Code bridge**

- Use it when: you have no API key, but you have Claude Code.
- Set in `.env`:

```bash
ANTHROPIC_API_KEY=""
CLAUDE_BRIDGE_URL=http://127.0.0.1:8791
```

- Start the bridge first: see section 6.

> **Note:** `CLAUDE_MODEL` is already set in `.env.example`. If both options are set, the API key wins. `.env` is git-ignored, so it never reaches the repository.

**Step 3: Start the chat**

```bash
uv run main.py
```

At the `>` prompt, type:

```
What is the contents of the report.pdf document?
```

**Expected:**

- Claude calls `read_doc_contents`.
- It answers from the document text, which describes a 20m condenser tower.
- Leave the chat with `Ctrl+C`.

---

## 6. The Claude Code bridge

The bridge lets the chat app use Claude **without an API key**. It sends each request through your own signed-in Claude Code instead.

> **Note:** The bridge is a small separate tool, kept in its own folder (`fir-claude-bridge`). **It is not part of this repository**: get the folder from the project owner.

### 6.1 How it works

```
 chat app (main.py, core/claude.py)
     |  1. POST /generate: tools, conversation, reply schema
     v
 bridge.py  (127.0.0.1:8791)
     |  2. runs claude -p once, with your Claude Code login
     v
 Claude Code
     |  3. replies with JSON: action "tool" or action "answer"
     v
 chat app
        4. "tool": runs the MCP tool, sends the result back, repeats
           "answer": shows the reply
```

1. **The chat app sends one request.** `core/claude.py` sends a single prompt to `CLAUDE_BRIDGE_URL/generate`. It holds the list of MCP tools, the conversation so far and a JSON schema for the reply.
2. **The bridge runs Claude Code.** `bridge.py` runs `claude -p` once, using your Claude Code login.
    - Claude Code's own tools are turned off.
    - It runs in `/tmp`, so it cannot read or change your files.
3. **Claude replies with JSON.** Claude cannot call MCP tools from there, so it asks for one in the JSON:
    - `"action": "tool"`, with the tool name and its input, or
    - `"action": "answer"`, with the final reply.
4. **The chat app runs the tool.**
    - `core/claude.py` turns a tool request into a normal tool call.
    - The chat app runs it on the MCP server and sends the result back.
    - This repeats until Claude answers.

The rest of the chat app works the same either way: steps 1 to 4 replace a direct API call.

### 6.2 Start it

You need Python 3.10+ and the Claude Code CLI, signed in. Use **two terminals**.

**Step 1: Start the bridge (Terminal 1, bridge folder)**

```bash
./start-bridge.sh
```

- You should see: `Claude Code bridge on http://127.0.0.1:8791`
- Leave this terminal running.

**Step 2: Check the bridge (Terminal 2, bridge folder)**

```bash
./check-bridge.sh
```

- You should see: `health: {"ok": true}`, then a short test reply.

**Step 3: Start the chat (Terminal 2, project folder)**

```bash
uv run main.py
```

- You should see: the chat starts.
- Option B must be set in `.env` (see section 5.3, Step 2).

### 6.3 Good to know

> **Warning:** The bridge has **no password**. Anyone who can reach its port can use your Claude plan. Keep it on `127.0.0.1`.

- **Usage limits.** Calls count against your Claude plan's usage, like typing in Claude Code.
- **For development only.** It is meant for your own development and testing, not for serving other users.

---

## 7. T3: Resources and prompts

> **Requirement:** 1 direct and 1 templated resource, 1 prompt.
>
> **Pass test:** The client reads both and runs the prompt end to end.
>
> **How this project passes:** The scripted test reads both resources and gets the prompt; in the chat, `@` attaches a resource and `/format` runs the prompt end to end.

**You need:** Node.js 18+ for the Inspector; an API key or the bridge for the chat.

**Resources** (data at an address, read only)

- `docs://documents`: the list of the 6 document ids. This is the **direct** resource.
- `docs://documents/{doc_id}`: the text of one document. This is the **templated** resource.

**Prompts** (ready-made instructions; each takes a `doc_id`)

- `format`: rewrites a document in Markdown, using `edit_document`.
- `summarize`: summarizes a document in at most 5 bullets, without changing it.

### 7.1 In the MCP Inspector

```bash
uv run mcp dev mcp_server.py
```

Open the address it prints and press **Connect**. Then run these four checks:

1. **List the documents**
    - Tab: **Resources**
    - Try: `docs://documents`
    - You should see: the 6 document ids.

2. **Read one document**
    - Tab: **Resources**
    - Try: `docs://documents/{doc_id}`, with `doc_id` = `report.pdf`
    - You should see: the text of report.pdf.

3. **Get the format prompt**
    - Tab: **Prompts**
    - Try: `format`, with `doc_id` = `outlook.pdf`
    - You should see: a message asking Claude to rewrite the document in Markdown.

4. **Get the summarize prompt**
    - Tab: **Prompts**
    - Try: `summarize`, with `doc_id` = `report.pdf`
    - You should see: a message asking for at most 5 bullets.

### 7.2 In the chat app

Start the chat as in section 5.3, then type:

1. **Ask about a document (resource)**
    - Type: `Whats in the @report.pdf document?`
    - You should see: typing `@` offers the document ids. The chosen document is attached as a resource, and Claude answers from it.

2. **Format a document (prompt)**
    - Type: `/format plan.md`
    - You should see: the `format` prompt runs. Press `Tab` to complete commands.

3. **Summarize a document (prompt)**
    - Type: `/summarize deposition.md`
    - You should see: the `summarize` prompt runs, giving at most 5 bullets.

4. **Bad input**
    - Type: `/format`
    - You should see: a clear message that asks for a document id.

---

## 8. T4: GerritMCP

> **Requirement:** The server extended to a real use case, connected to Claude.
>
> **Pass test:** A live demo of a task a colleague would recognise.
>
> **How this project passes:** GerritMCP handles a developer's daily code review in Gerrit, from Claude Code, with live data.

**You need:** a Gerrit account with its HTTP password, the company VPN, Node.js and Claude Code.

| Moment | Before | With GerritMCP |
|---|---|---|
| **Start of day** | Six Gerrit searches: reviews waiting, comments, bad votes, conflicts, ready, stale | *"What needs my attention today?"* |
| **After a meeting** | Open every change again to find what is new | *"Anything new since this morning?"* |
| **Before merge** | Check every vote, read the threads, look for a conflict | *"Can change 12345 be merged yet?"* |
| **Find a reviewer** | Guess, or search old changes | *"Who should review change 12345?"* |
| **Stand-up** | Recall the work and write it by hand | `/mcp__gerrit__standup_report 1` |

### 8.1 What it offers

#### Tools (10)

Claude decides when to call them.

| Tool | What it does |
|---|---|
| `what_needs_my_attention` | Six lists: reviews waiting for me, unanswered comments, bad votes, merge conflicts, ready to merge, stale |
| `what_changed_since` | New comments, votes and build results from other people in the last N hours (1 to 720) |
| `search_changes` | Any Gerrit search, with a project filter and paging |
| `get_change` | One change in plain facts: owner, status, votes, size, open comments, link |
| `get_commit_message` | The full commit message, and the ticket numbers found in it |
| `get_change_files` | The files a change touches, with lines added and removed |
| `list_change_comments` | Review threads with file, line and status; open ones first |
| `check_if_ready_to_merge` | A clear yes or no, and exactly what is missing |
| `suggest_reviewers` | Ranks people who reviewed the same files before; never the author |
| `edit_commit_message` | **The only write:** changes the message of your own open change, after a preview (section 11) |

#### Resources (4)

Data at a fixed address, which you can attach to a chat.

| Resource | What it holds |
|---|---|
| `gerrit://waiting-for-me` | Other people's open changes that wait for your review, with a count |
| `gerrit://my-open-changes` | Your changes that are not merged yet, with a count |
| `gerrit://change/{number}` | One change in short: status, owner, size, votes, link |
| `gerrit://change/{number}/commit-message` | What one change does and why, as plain text |

#### Prompts (5)

Routines you start. Each one tells Claude which tools to use.

| Prompt | What it does |
|---|---|
| `start_my_day` | Morning briefing: what needs you today and what changed since yesterday |
| `standup_report` (`days`, default `1`) | Done, In progress and Waiting on me, for 1 day (or 7 for a weekly report) |
| `review_checklist` (`number`) | Reads the message, files and threads of a change, then gives a checklist before you vote |
| `explain_change` (`number`) | Explains a change in plain words for someone new to the code |
| `prepare_to_merge` (`number`) | What is still missing before your change can merge, and who to ask |

A change number can be given as `12345`, `#12345` or the change's Gerrit link.

### 8.2 Connect it to your Gerrit

This is a one-time setup.

> **Important**
>
> - **Turn on the company VPN** if your Gerrit is internal.
> - Use a Gerrit **HTTP password**, not your login password. In Gerrit, open **Settings > HTTP Credentials** and generate one.

**Step 1: Create the settings file**

```bash
cp gerrit_server/.env.gerrit.example gerrit_server/.env.gerrit
```

**Step 2: Fill in your values**

```ini
GERRIT_URL=https://your-gerrit-host:port
GERRIT_USER=your.username
GERRIT_HTTP_PASSWORD=your-http-password
```

- Real environment variables with the same names win over the file.
- If your Gerrit uses a company certificate, set `GERRIT_CA_FILE` to its path.

> **Warning:** `.env.gerrit` holds your password. It is git-ignored: never commit it.

**Step 3: Check the connection**

```bash
uv run python gerrit_server/test_gerrit.py
```

- **Expected:** `83/83 checks passed`. The live part runs too, and it only reads.
- If it prints `SKIP  cannot use the real Gerrit`, the rest of the line says why: the VPN, the URL or the login.

### 8.3 Try it in the MCP Inspector

If an old Inspector is still running, free its ports first (Linux and macOS). It prints nothing when no old Inspector is running:

```bash
kill $(lsof -t -i:6274 -i:6275 -i:6278) 2>/dev/null
```

Then start the Inspector:

```bash
npx @modelcontextprotocol/inspector uv run mcp run gerrit_server/gerrit_server.py
```

- Open the printed address and press **Connect**.
- **Expected:** **GerritMCP**, with Tools (10), Resources (4) and Prompts (5).

#### Examples to try

These are some examples. The other tools, resources and prompts work the same way.

1. **Your to-do list**
    - Tab: **Tools**
    - Try: `what_needs_my_attention`, no input
    - You should see: six lists with a summary.

2. **Can a change merge?**
    - Tab: **Tools**
    - Try: `check_if_ready_to_merge`, with your change number
    - You should see: yes or no, and what is missing.

3. **Bad input**
    - Tab: **Tools**
    - Try: `get_change`, with `99999999`
    - You should see: a clear message, change not found.

4. **Read one change (resource)**
    - Tab: **Resources**
    - Try: `gerrit://change/{number}`, with a change number
    - You should see: status, owner, votes and link.

5. **Weekly stand-up (prompt)**
    - Tab: **Prompts**
    - Try: `standup_report`, with `days` = `7`
    - You should see: the steps Claude follows for a weekly report.

### 8.4 Chat with it in Claude Code

**Option 1: Start Claude Code with only this server**

```bash
command claude --strict-mcp-config --mcp-config '{"mcpServers":{"gerrit":{"command":"uv","args":["run","mcp","run","gerrit_server/gerrit_server.py"]}}}'
```

> **Tip:** Paste this command as **one line**. A line break inside it breaks the path.

**Option 2: Add the server once, then start Claude Code as usual**

Use this if you do not want to paste the long command of Option 1 every time. Run both steps from the project folder.

**Step 1: Add the server (one time only)**

```bash
command claude mcp add gerrit -- uv run mcp run gerrit_server/gerrit_server.py
```

- If it says `MCP server gerrit already exists`, it is already added. Go to Step 2.

**Step 2: Start Claude Code**

```bash
command claude
```

- Claude Code now has the Gerrit server. This works in this folder every time, so you only repeat Step 2.
- To remove the server later: `command claude mcp remove gerrit`.

> **Note:** The word `command` makes the shell run the real `claude` program, not an old shortcut (alias). If your `claude` already works, you can leave `command` out.

**Then type inside the chat.** Leave with `/exit`.

| Type in the chat | Claude uses |
|---|---|
| `What needs my attention in Gerrit today?` | Tool |
| `Can change 202440 be merged yet? What is missing?` | Tool |
| `Who should I ask to review change 202440?` | Tool |
| `Read gerrit://change/202440/commit-message. Does it name a ticket?` | Resource |
| `/mcp__gerrit__start_my_day` | Prompt |
| `/mcp__gerrit__standup_report 7` | Prompt |

- Replace `202440` with one of your change numbers, or paste its Gerrit link.
- The first time Claude uses a tool, Claude Code asks for your permission.

**Option 3: Use the chat app instead (Gerrit tools only)**

You can also use GerritMCP from the chat app in section 5.3. Do the setup in section 5.3 first. Then start the chat app with the Gerrit server added:

```bash
uv run main.py gerrit_server/gerrit_server.py
```

When you see the `>` prompt, ask a Gerrit question:

```
Can change 202440 be merged yet? What is missing?
```

- **Expected:** Claude answers from your live Gerrit data and gives a link to the change.
- **Gerrit tools only.** The Gerrit prompts and resources do not show up in the chat app. To use them, choose Option 1 or Option 2.

---

## 9. Testing

| Test | How to run it | Needs | Passed |
|---|---|---|---|
| **DocumentMCP**: tools, resources, prompts, errors | `uv run scripts/test_client.py` | Nothing | 13/13 |
| **GerritMCP**: every feature and safety rule, on the mock Gerrit | `uv run python gerrit_server/test_gerrit.py` | Nothing | 69/69 |
| **GerritMCP**: the same, plus live read-only checks | `uv run python gerrit_server/test_gerrit.py` | `.env.gerrit` and the VPN | 83/83 |
| **GerritMCP**: every feature in the Inspector | By hand, as in section 8.3 | Real Gerrit | 36/36 |
| **GerritMCP**: real chats in Claude Code | By hand, as in section 8.4 | Real Gerrit | 19/19 |

- The 19 chats used all 10 tools, 4 resources and 5 prompts.
- Every wrong input gave a clear message; none crashed the server.
- The mock Gerrit is used only by the automated test.
- The Inspector and Claude chat tests use the real Gerrit.

---

## 10. Design: tool, resource or prompt?

| Type | Use it when | Examples here |
|---|---|---|
| **Tool** | Claude has to decide when to use it, or work out what to ask from your question, or the action changes something | `check_if_ready_to_merge` works out a fresh answer each time. `edit_document` and `edit_commit_message` change something, so Claude must call them on purpose |
| **Resource** | The information always sits at the same address, and you (or the app) add it to the chat. Claude does not decide | `docs://documents/{doc_id}` gives one document when you type `@`. `gerrit://my-open-changes` gives your open changes before a stand-up |
| **Prompt** | A routine you start yourself, with the same steps and the same layout every time | `/format` and `/summarize`. `start_my_day` and `standup_report` |

- Every Gerrit tool has a short description in plain words, with an example question.
- This helps Claude choose the right tool by itself. It did so in all 19 chat tests.

---

## 11. The write tool: `edit_commit_message`

![Write flow: every check must pass before edit_commit_message writes](docs/images/write_flow.png)

- **Use it to** fix the commit message of your own open change from the chat, for example to add a ticket number.
- **Checks, in order:** (1) the text is not empty and not too long, (2) the change is open, (3) it is your change, (4) the `Change-Id` stays the same.
- **After writing,** the server reads the message back, so the answer shows what Gerrit really holds.

> **Note:** **Two steps, always.** First a preview, which writes nothing. It writes only when called again with `confirm` set to true, after you say yes.

---

## 12. Troubleshooting

| You see | Cause | Fix |
|---|---|---|
| `Command 'mcp' not found` | `mcp` is installed inside `.venv` | Prefix with `uv run`, for example `uv run mcp dev mcp_server.py` |
| `Error: CLAUDE_MODEL cannot be empty` | No `.env` file | `cp .env.example .env` |
| `Error: set ANTHROPIC_API_KEY, or CLAUDE_BRIDGE_URL` | Neither option is set | Choose option A or B in section 5.3 |
| `ConnectionRefusedError` when chatting | Option B is set, but the bridge is not running | Start the bridge first (section 6.2), or use option A |
| `./check-bridge.sh: No such file or directory` | Run from the project folder | Run it from inside the bridge folder |
| `GERRIT_URL is not set` | No `.env.gerrit` file | Create it as in section 8.2 |
| `Cannot reach Gerrit. Are you connected to the company VPN...` | VPN off, or wrong URL | Connect the VPN and check `GERRIT_URL` |
| `Gerrit refused the login` | The login password was used | Use the **HTTP password** from Gerrit > Settings > HTTP Credentials |
| Inspector says `PORT IS IN USE (6274)` | An old Inspector is still running | Stop it with `Ctrl+C` in its terminal |
| `claude: No such file or directory` | A shell alias points to an old Claude Code install | Run `command claude ...`, or fix the alias in `~/.bashrc` |
| `MCP config file not found`, or a broken path | The command was split across lines when copied | Paste it as one line |

---

## 13. Project layout

```
.
|-- main.py                  # chat app: starts DocumentMCP, connects the client, runs the chat
|-- mcp_server.py            # DocumentMCP: 2 tools, 2 resources, 2 prompts (T1, T3)
|-- mcp_client.py            # MCP client over stdio: tools, resources, prompts (T2)
|-- core/
|   |-- claude.py            # talks to Claude: Anthropic API, or the Claude Code bridge
|   |-- chat.py, cli_chat.py # chat loop, @ mentions and / commands
|   |-- cli.py               # terminal interface and auto-complete
|   `-- tools.py             # runs Claude's tool calls through the MCP clients
|-- scripts/
|   `-- test_client.py       # scripted checks for T1 to T3
|-- gerrit_server/           # GerritMCP (T4)
|   |-- gerrit_server.py     # 10 tools, 4 resources, 5 prompts
|   |-- test_gerrit.py       # scripted tests: mock Gerrit, plus an optional live part
|   `-- .env.gerrit.example  # settings template (copy to .env.gerrit)
|-- .env.example             # chat app settings template (copy to .env)
|-- pyproject.toml, uv.lock  # dependencies
`-- README.md
```

### No secrets

- `.env` and `gerrit_server/.env.gerrit` hold your API key and your Gerrit password. Both are git-ignored and never committed.
- Only the templates `.env.example` and `gerrit_server/.env.gerrit.example` are committed, with placeholder values.
- An API key is optional. With the Claude Code bridge (section 6), `ANTHROPIC_API_KEY` stays empty.
- Your Gerrit password stays on your machine. GerritMCP sends it only to Gerrit, and `test_gerrit.py` checks that it never appears in any answer.

Check it yourself. Both commands must print nothing:

```bash
git ls-files | grep -E '(^|/)\.env$|\.env\.gerrit$'     # no settings file is tracked
git log --all -p | grep -E 'sk-ant-[A-Za-z0-9]'          # no real API key in any commit
```

### Commit history

Oldest first. Run `git log --oneline` to see it yourself.

1. **Course starter** (9 Dec, `a60360d`): the unmodified Claude Academy starter code.
2. **Claude Code bridge** (15 Dec, `ce9a171`): lets the chat app use Claude without an API key.
3. **T1: Tools** (15 Dec, `74b6f7d`): `read_doc_contents` and `edit_document`.
4. **T2: Client** (15 Dec, `6f0a6ec`): the client lists and calls the tools, plus `scripts/test_client.py`.
5. **T3: Resources and prompts** (15 Dec, `c72bc4d`): the two document resources and the `format` and `summarize` prompts.
6. **Fixes for T1 and T3** (15 Dec, `c0f68f1`): empty edits are rejected, and `/format` checks its input.
7. **More tests for T1 to T3** (15 Dec, `aa0f04a`): tool errors, resources and prompts.
8. **T4: GerritMCP** (18 Dec, `d40654a`): the Gerrit review assistant, with 10 tools, 4 resources and 5 prompts, plus its tests.
9. **README** (21 Dec, `cd697f5`): the README rewritten for this project, with run steps for T1 to T4.
10. **README diagrams and history** (21 Dec): the three diagrams the README shows, and this list.
