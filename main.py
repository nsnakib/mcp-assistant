"""Entry point of the MCP chat app.

Run it with:  uv run main.py [extra_server.py ...]

What it does:
  1. Reads its settings from the .env file (see "Configuration" below).
  2. Starts the document MCP server (mcp_server.py) and connects an MCP client to it.
     Any extra server scripts given on the command line are started and connected too.
  3. Opens the interactive command-line chat, where Claude can use the servers' tools,
     resources and prompts.

Configuration (environment variables, normally set in .env):
    CLAUDE_MODEL          Required. The Claude model to use.
    ANTHROPIC_API_KEY     Reach Claude through the Anthropic API.
    CLAUDE_BRIDGE_URL     Reach Claude through the Claude Code bridge instead (no API key needed).
                          Set at least one of ANTHROPIC_API_KEY or CLAUDE_BRIDGE_URL.
                          If both are set, the API key is used (see core/claude.py).
    USE_UV                "1" to start the MCP server with `uv run`; otherwise `python` is used.
"""

import asyncio
import sys
import os
from dotenv import load_dotenv
from contextlib import AsyncExitStack

from mcp_client import MCPClient
from core.claude import Claude

from core.cli_chat import CliChat
from core.cli import CliApp

# Load the variables from .env into the environment (.env is git-ignored because it can hold a secret).
load_dotenv()

# --- Configuration ---------------------------------------------------------------------
claude_model = os.getenv("CLAUDE_MODEL", "")
anthropic_api_key = os.getenv("ANTHROPIC_API_KEY", "")
# Base URL of the locally running Claude Code bridge, e.g. http://127.0.0.1:8791.
# The course starter required an API key; now either an API key or a bridge URL is enough.
claude_bridge_url = os.getenv("CLAUDE_BRIDGE_URL", "")

# Fail early, with a clear message, if the app cannot reach Claude at all.
assert claude_model, "Error: CLAUDE_MODEL cannot be empty. Update .env"
assert anthropic_api_key or claude_bridge_url, (
    "Error: set ANTHROPIC_API_KEY, or CLAUDE_BRIDGE_URL (Claude Code bridge), in .env"
)


async def main():
    """Start the MCP server(s), connect the clients, and run the chat until the user quits."""
    claude_service = Claude(model=claude_model)

    # Optional extra MCP server scripts passed on the command line: `uv run main.py other_server.py`.
    server_scripts = sys.argv[1:]
    clients = {}

    # How to launch the document server: through `uv` (uses the project's virtual environment) or plain python.
    command, args = (
        ("uv", ["run", "mcp_server.py"])
        if os.getenv("USE_UV", "0") == "1"
        else ("python", ["mcp_server.py"])
    )

    # AsyncExitStack closes every client (and stops its server process) when the chat ends or fails.
    async with AsyncExitStack() as stack:
        # The document client is required: the chat uses it for documents, resources and prompts.
        doc_client = await stack.enter_async_context(
            MCPClient(command=command, args=args)
        )
        clients["doc_client"] = doc_client

        # One extra client per additional server script, keyed so each can be told apart.
        for i, server_script in enumerate(server_scripts):
            client_id = f"client_{i}_{server_script}"
            client = await stack.enter_async_context(
                MCPClient(command="uv", args=["run", server_script])
            )
            clients[client_id] = client

        # The chat object ties Claude and the MCP clients together; CliApp is the terminal interface.
        chat = CliChat(
            doc_client=doc_client,
            clients=clients,
            claude_service=claude_service,
        )

        cli = CliApp(chat)
        await cli.initialize()
        await cli.run()


if __name__ == "__main__":
    # On Windows, asyncio needs this event-loop policy to start subprocesses (the MCP servers).
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(main())
