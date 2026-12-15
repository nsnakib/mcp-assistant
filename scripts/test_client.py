"""Scripted test of the DocumentMCP server through the project's MCP client.

T2 pass test: "Scripted run lists and calls each tool correctly"
  T2-B1  list_tools returns both tools
  T2-B2  read_doc_contents returns a document
  T2-B3  edit_document changes a document, and a read-back shows the change

More checks, so the other pass tests are repeatable too
  T1  "bad input gives a clear error"                    -> T1-02, T1-04, T1-05, T1-06
  T3  "client reads both [resources] and runs the prompt" -> T3-B1 .. T3-B5
  Chat code: starter bug fixed                            -> FIX-02

Run from the project folder:
    uv run scripts/test_client.py

Prints one PASS/FAIL line per check and exits with code 1 if any check fails.
No Claude and no bridge are needed: this talks to the MCP server directly.
"""

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mcp_client import MCPClient  # noqa: E402
# The chat code, for the starter-fix check
from core.cli_chat import CliChat  # noqa: E402

REPORT_TEXT = "The report details the state of a 20m condenser tower."
# The 6 document ids, for the T3 resource check
DOC_IDS = {"deposition.md", "report.pdf", "financials.docx", "outlook.pdf", "plan.md", "spec.txt"}

results: list[tuple[str, bool, str]] = []


def server() -> MCPClient:
    """Client for a fresh server process.

    The server runs with this same Python (the project's .venv), so the test works from
    any folder.
    """
    return MCPClient(command=sys.executable, args=[str(ROOT / "mcp_server.py")])


def check(test_id: str, description: str, passed: bool, detail: str = "") -> None:
    """Record and print one check."""
    results.append((test_id, passed, description))
    status = "PASS" if passed else "FAIL"
    line = f"{status}  {test_id:<6} {description}"
    if detail:
        line += f"  ->  {detail}"
    print(line)


def text_of(result) -> str:
    """First text block of a tool result ('' if there is none)."""
    return result.content[0].text if result and result.content else ""


async def run_checks(client: MCPClient) -> None:
    # ---------- T2: the client lists and calls each tool ----------
    tools = {tool.name for tool in await client.list_tools()}
    check("T2-B1", "list_tools returns both tools",
          tools == {"read_doc_contents", "edit_document"}, ", ".join(sorted(tools)))

    result = await client.call_tool("read_doc_contents", {"doc_id": "report.pdf"})
    check("T2-B2", "read_doc_contents(report.pdf) returns the document",
          not result.isError and text_of(result) == REPORT_TEXT, text_of(result))

    original = text_of(await client.call_tool("read_doc_contents", {"doc_id": "plan.md"}))
    edit = await client.call_tool(
        "edit_document", {"doc_id": "plan.md", "old_str": "plan", "new_str": "PLAN"})
    after = text_of(await client.call_tool("read_doc_contents", {"doc_id": "plan.md"}))
    check("T2-B3", "edit_document changes the text and the read-back shows it",
          not edit.isError and after == original.replace("plan", "PLAN"), after)
    # Restore, so later checks and repeated runs see the original text.
    await client.call_tool("edit_document", {"doc_id": "plan.md", "old_str": "PLAN", "new_str": "plan"})

    # T1 and T3 checks
    # ---------- T1: bad input gives a clear error ----------
    result = await client.call_tool("read_doc_contents", {"doc_id": "missing.md"})
    check("T1-02", "read_doc_contents with an unknown id gives a clear error",
          result.isError and "not found" in text_of(result), text_of(result))

    before = text_of(await client.call_tool("read_doc_contents", {"doc_id": "plan.md"}))
    result = await client.call_tool(
        "edit_document", {"doc_id": "plan.md", "old_str": "no such text", "new_str": "x"})
    unchanged = text_of(await client.call_tool("read_doc_contents", {"doc_id": "plan.md"})) == before
    check("T1-04", "edit_document with text not in the doc: clear error, doc unchanged",
          result.isError and "Text not found" in text_of(result) and unchanged, text_of(result))

    result = await client.call_tool("edit_document", {"doc_id": "plan.md", "old_str": "plan"})
    check("T1-05", "edit_document with a missing field gives a clear error",
          result.isError and "new_str" in text_of(result) and "required" in text_of(result),
          text_of(result).splitlines()[0] if text_of(result) else "")

    result = await client.call_tool("edit_document", {"doc_id": "plan.md", "old_str": "", "new_str": "#"})
    unchanged = text_of(await client.call_tool("read_doc_contents", {"doc_id": "plan.md"})) == before
    check("T1-06", "edit_document with an empty old_str: clear error, doc unchanged",
          result.isError and "must not be empty" in text_of(result) and unchanged, text_of(result))

    # ---------- T3: the client reads both resources and runs the prompt ----------
    ids = await client.read_resource("docs://documents")
    check("T3-B1", "direct resource docs://documents returns the 6 ids",
          isinstance(ids, list) and set(ids) == DOC_IDS, str(ids))

    text = await client.read_resource("docs://documents/report.pdf")
    check("T3-B2", "templated resource docs://documents/report.pdf returns the document",
          text == REPORT_TEXT, text)

    try:
        await client.read_resource("docs://documents/missing.md")
        check("T3-B3", "templated resource with an unknown id gives an error", False, "no error raised")
    except Exception as error:  # the SDK raises McpError for a failed read
        check("T3-B3", "templated resource with an unknown id gives an error",
              "not found" in str(error), str(error))

    prompts = {prompt.name for prompt in await client.list_prompts()}
    check("T3-B4", "list_prompts includes the format prompt",
          "format" in prompts, ", ".join(sorted(prompts)))

    messages = await client.get_prompt("format", {"doc_id": "plan.md"})
    body = messages[0].content.text if messages else ""
    check("T3-B5", "get_prompt(format, plan.md) returns one user message with the id",
          len(messages) == 1 and messages[0].role == "user"
          and "plan.md" in body and "edit_document" in body,
          f"{len(messages)} message(s), role={messages[0].role if messages else None}")


# Check that uses the chat code
async def check_command_without_document() -> None:
    """FIX-02: "/format" with no document id gives a usage message, not IndexError."""
    async with server() as client:
        chat = CliChat(doc_client=client, clients={"doc_client": client}, claude_service=None)
        try:
            await chat._process_command("/format")
            check("FIX-02", "/format with no document gives a clear message", False, "no error raised")
        except ValueError as error:
            check("FIX-02", "/format with no document gives a clear message",
                  "/format plan.md" in str(error) and chat.messages == [], str(error))
        except Exception as error:
            check("FIX-02", "/format with no document gives a clear message", False, repr(error))


async def main() -> int:
    try:
        async with server() as client:
            await run_checks(client)
        # The starter-fix check
        await check_command_without_document()
    except Exception as error:  # a crash is a failure, never a silent pass
        check("ERROR", "test run stopped unexpectedly", False, repr(error))

    failed = [test_id for test_id, passed, _ in results if not passed]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed.")
    if failed:
        print("FAILED: " + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    sys.exit(asyncio.run(main()))
