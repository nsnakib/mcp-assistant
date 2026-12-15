"""Claude service used by the chat app.

There are two ways to reach Claude:

1. Anthropic API: used when ANTHROPIC_API_KEY is set in .env (the course's original behaviour).
2. Claude Code bridge: used when ANTHROPIC_API_KEY is empty and CLAUDE_BRIDGE_URL is set.
   It was added because no API key is available (see "Claude Code bridge mode" below).

Environment variables read by this module:

    ANTHROPIC_API_KEY       API key. If set, the bridge is never used.
    CLAUDE_BRIDGE_URL       Base URL of the bridge, e.g. http://127.0.0.1:8791.
    CLAUDE_BRIDGE_EFFORT    Optional effort level sent to the bridge (default "low").
"""

import itertools
import json
import os
import re
import urllib.error
import urllib.request
from types import SimpleNamespace

from anthropic import Anthropic
from anthropic.types import Message

# ======================================================================================
# Claude Code bridge mode (used when there is no API key)
#
# How it works:
#   chat() sends the conversation to the bridge (POST <CLAUDE_BRIDGE_URL>/generate)
#   instead of the Anthropic API. The bridge runs Claude Code with its own tools turned
#   off and returns JSON that matches a schema. Because Claude cannot call MCP tools
#   directly here, it asks for them in that JSON ("action": "tool"), and this module
#   turns the JSON back into the tool_use blocks that core/chat.py expects.
#
# The bridge is a separate program that is NOT part of this repository. It must be
# running before the chat app starts (see the README).
# ======================================================================================

BRIDGE_ENDPOINT = "/generate"
BRIDGE_TIMEOUT_SECONDS = 300
# Claude Code sometimes tries to call an MCP tool itself (it has none in this setup) and then
# answers "No such tool available". That is not a real answer, so we ask again a few times.
MAX_BRIDGE_ATTEMPTS = 3
GAVE_UP_ON_TOOL_PATTERN = re.compile(
    r"no such tool|(isn't|is not|wasn't|not) (available|enabled)", re.IGNORECASE
)
# "Use the 'X' tool" makes Claude Code try a built-in call to X, so user text is reworded
# to "the 'X' app action" before it is sent.
TOOL_PHRASE_PATTERN = re.compile(r"(?:the )?'(\w+)' tool")

# Added to the system prompt in bridge mode. It tells Claude to ask the chat app to run MCP
# tools by replying with JSON, instead of trying to call them itself.
BRIDGE_RULES = """You are the assistant inside a document chat app. The app can run the actions listed in the prompt for you.
IMPORTANT: the ONLY tool you may ever call is StructuredOutput (to give your JSON reply). Names like read_doc_contents or edit_document are NOT tools for you: they are app actions. A message that says "use the X tool" means: reply with JSON that asks the app to run action X. Never try to call X yourself, and never retry a call to X: just ask for it in the JSON.
Answer ONLY with JSON that matches the schema.
- To run an app action: set action to "tool", set tool_name, and set tool_input to an object that matches the action's input_schema. text may hold one short note.
- Ask for at most one action per reply.
- When you have what you need, or no action is needed, set action to "answer" and put the final reply in text.
- If the user's message already contains the document text, do not ask for an action to read it.
- If an action result says there was an error, explain it briefly in the answer instead of retrying again and again.
- Never invent document content."""


class BridgeMessage(SimpleNamespace):
    """A reply from the bridge, shaped like an Anthropic Message.

    core/chat.py only reads `.content` (a list of blocks with `.type`, and for tool calls
    `.id`, `.name` and `.input`) and `.stop_reason`, so this small stand-in lets the rest
    of the app work unchanged.
    """


# --- Turning the conversation into prompt text -----------------------------------------


def _field(block, key: str):
    """Read `key` from a content block that may be a plain dict or an object with attributes."""
    return block.get(key) if isinstance(block, dict) else getattr(block, key, None)


def _block_to_text(block) -> str:
    """Turn one content block (text, tool call or tool result) into plain text for the prompt."""
    kind = _field(block, "type")
    if kind == "text":
        return _field(block, "text") or ""
    if kind == "tool_use":
        return f"[tool call: {_field(block, 'name')} {json.dumps(_field(block, 'input'))}]"
    if kind == "tool_result":
        flag = " (error)" if _field(block, "is_error") else ""
        return f"[tool result{flag}: {_field(block, 'content')}]"
    return ""


def _content_to_text(content) -> str:
    """Turn a message's content (a string, one block, or a list of blocks) into plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict) or hasattr(content, "type"):
        return _block_to_text(content)
    return "\n".join(text for text in (_block_to_text(b) for b in content) if text)


def _transcript(messages) -> str:
    """Flatten the whole conversation into one "User: ... / Assistant: ..." text.

    The bridge takes a single prompt string, not a list of messages, so history is sent as text.
    """
    lines = []
    for message in messages:
        role = "User" if message["role"] == "user" else "Assistant"
        text = _content_to_text(message["content"])
        if role == "User":
            text = TOOL_PHRASE_PATTERN.sub(r"the '\1' app action", text)
        lines.append(f"{role}: {text}")
    return "\n\n".join(lines)


# --- Building the request to the bridge ------------------------------------------------


def _reply_schema(tools: list) -> dict:
    """JSON schema Claude must answer with: a final answer, or a request to run one MCP tool."""
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["tool", "answer"]},
            "text": {"type": "string"},
            "tool_name": {"type": "string", "enum": [t["name"] for t in tools] + [""]},
            "tool_input": {"type": "object", "additionalProperties": True},
        },
        "required": ["action", "text"],
        "additionalProperties": False,
    }


def _tool_request_example(tools: list) -> str:
    """A worked example (built from the first tool) that shows Claude what a tool request looks like."""
    if not tools:
        return ""
    properties = (tools[0].get("input_schema") or {}).get("properties") or {}
    return json.dumps(
        {
            "action": "tool",
            "text": "",
            "tool_name": tools[0]["name"],
            "tool_input": {name: "..." for name in properties},
        }
    )


def _build_prompt(messages, tools: list) -> str:
    """The single prompt sent to the bridge: the tool list, the conversation, and the reply rules."""
    return (
        f"Available tools (JSON):\n{json.dumps(tools, indent=1)}\n\n"
        f"Conversation so far:\n{_transcript(messages)}\n\n"
        "Reply with the next step as JSON. REMINDER: you cannot call tools yourself. "
        'To "use" a tool, reply with action "tool" and the tool name and input, for example: '
        f"{_tool_request_example(tools)}\n"
        "Do not call anything except StructuredOutput. Do not say an action is unavailable: the app will run it for you."
    )


# --- Parsing the reply from the bridge -------------------------------------------------


def _gave_up_on_tool(output: dict) -> bool:
    """True if Claude answered "no such tool" instead of asking the app to run one."""
    return output.get("action") == "answer" and bool(
        GAVE_UP_ON_TOOL_PATTERN.search(output.get("text", ""))
    )


class Claude:
    """Wrapper around Claude used by the chat app: the Anthropic API, or the Claude Code bridge."""

    def __init__(self, model: str):
        self.model = model
        self.bridge_url = os.getenv("CLAUDE_BRIDGE_URL", "").rstrip("/")
        # Bridge mode only when a bridge URL is set AND there is no API key (an API key always wins).
        self.use_bridge = bool(self.bridge_url) and not os.getenv("ANTHROPIC_API_KEY")
        # Anthropic() raises an error without an API key, so it is only created when not using the bridge.
        self.client = None if self.use_bridge else Anthropic()
        # Gives each bridge tool call a unique id: toolu_bridge_1, toolu_bridge_2, ...
        self._tool_ids = itertools.count(1)

    def add_user_message(self, messages: list, message):
        """Append a user turn to `messages`. `message` is a string, a list of blocks, or a reply object."""
        user_message = {
            "role": "user",
            "content": message.content
            if isinstance(message, (Message, BridgeMessage))
            else message,
        }
        messages.append(user_message)

    def add_assistant_message(self, messages: list, message):
        """Append an assistant turn to `messages`. Replies from the API or the bridge are unwrapped to their blocks."""
        assistant_message = {
            "role": "assistant",
            "content": message.content
            if isinstance(message, (Message, BridgeMessage))
            else message,
        }
        messages.append(assistant_message)

    def text_from_message(self, message: Message):
        """Return only the text parts of a reply, joined by newlines (tool calls are skipped)."""
        return "\n".join(
            [block.text for block in message.content if block.type == "text"]
        )

    def _post_to_bridge(self, body: dict) -> dict:
        """Send one request to the bridge and return the JSON object Claude answered with.

        Raises RuntimeError with a clear message if the bridge is down or returns an error.
        """
        request = urllib.request.Request(
            f"{self.bridge_url}{BRIDGE_ENDPOINT}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=BRIDGE_TIMEOUT_SECONDS) as response:
                return json.loads(response.read())["output"]
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Claude bridge error {e.code}: {e.read().decode()[:300]}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(
                f"Could not reach the Claude bridge at {self.bridge_url}. Start it first (./start-bridge.sh)."
            ) from e

    def _to_message(self, output: dict) -> BridgeMessage:
        """Convert the bridge's JSON reply into the content blocks the Anthropic API would return.

        Result: an optional text block, plus a tool_use block if Claude asked the app to run a tool.
        """
        blocks = []
        if output.get("text"):
            blocks.append(SimpleNamespace(type="text", text=output["text"]))

        if output.get("action") == "tool" and output.get("tool_name"):
            blocks.append(
                SimpleNamespace(
                    type="tool_use",
                    id=f"toolu_bridge_{next(self._tool_ids)}",
                    name=output["tool_name"],
                    input=output.get("tool_input") or {},
                )
            )
            return BridgeMessage(content=blocks, stop_reason="tool_use")

        return BridgeMessage(
            content=blocks or [SimpleNamespace(type="text", text="")],
            stop_reason="end_turn",
        )

    def _chat_via_bridge(self, messages, system, tools) -> BridgeMessage:
        """Get the next Claude reply from the bridge, in the shape core/chat.py expects."""
        tools = tools or []
        body = {
            "system": (system + "\n\n" if system else "") + BRIDGE_RULES,
            "prompt": _build_prompt(messages, tools),
            "schema": _reply_schema(tools),
            "effort": os.getenv("CLAUDE_BRIDGE_EFFORT", "low"),
        }

        for _ in range(MAX_BRIDGE_ATTEMPTS):
            output = self._post_to_bridge(body)
            if not _gave_up_on_tool(output):
                break
        return self._to_message(output)

    def chat(
        self,
        messages,
        system=None,
        temperature=1.0,
        stop_sequences=[],
        tools=None,
        thinking=False,
        thinking_budget=1024,
    ) -> Message:
        """Send the conversation to Claude and return its reply.

        Args:
            messages: Conversation so far, as a list of {"role", "content"} dicts.
            system: Optional system prompt.
            temperature: Sampling temperature (API mode only).
            stop_sequences: Strings that stop generation (API mode only).
            tools: Optional MCP tool definitions Claude may use.
            thinking: Turn on extended thinking (API mode only).
            thinking_budget: Token budget for extended thinking.

        Returns:
            A reply whose `.content` blocks are text and/or tool_use, and whose `.stop_reason`
            is "tool_use" when Claude wants a tool run. In bridge mode this is a BridgeMessage.
        """
        # No API key: route the request through the Claude Code bridge instead of the Anthropic API.
        if self.use_bridge:
            return self._chat_via_bridge(messages, system, tools)

        params = {
            "model": self.model,
            "max_tokens": 8000,
            "messages": messages,
            "temperature": temperature,
            "stop_sequences": stop_sequences,
        }

        if thinking:
            params["thinking"] = {
                "type": "enabled",
                "budget_tokens": thinking_budget,
            }

        if tools:
            params["tools"] = tools

        if system:
            params["system"] = system

        message = self.client.messages.create(**params)
        return message
