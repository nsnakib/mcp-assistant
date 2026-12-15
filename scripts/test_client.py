"""Scripted test of the DocumentMCP server through the project's MCP client.

T2 pass test: "Scripted run lists and calls each tool correctly"
  T2-B1  list_tools returns both tools
  T2-B2  read_doc_contents returns a document
  T2-B3  edit_document changes a document, and a read-back shows the change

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

REPORT_TEXT = "The report details the state of a 20m condenser tower."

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


async def main() -> int:
    try:
        async with server() as client:
            await run_checks(client)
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
