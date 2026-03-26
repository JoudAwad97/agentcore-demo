import json
import logging

import boto3
import asyncio
from bedrock_agentcore import BedrockAgentCoreApp
from bedrock_agentcore.memory import MemorySessionManager
from bedrock_agentcore.memory.constants import ConversationalMessage, MessageRole

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# MCP (Model Context Protocol) Client
# ─────────────────────────────────────────────────────────────────────────────
# MCP is an open protocol that standardizes how AI models interact with tools.
# Think of it like USB for AI tools — any MCP-compatible client can talk to
# any MCP-compatible server, regardless of who built them.
#
# We use two things from the MCP SDK:
#   - ClientSession: manages the MCP connection lifecycle (init, list tools, call tools)
#   - streamable_http_client: the transport layer — connects to the gateway over HTTP
# ─────────────────────────────────────────────────────────────────────────────


# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────
bedrock = boto3.client("bedrock-runtime", region_name="us-east-2")
MODEL_ID = "us.anthropic.claude-sonnet-4-6"

# AgentCore Memory — stores conversation history and long-term memories
MEMORY_ID = "customer_support_memory-Xv6xe5BAHB"
memory_manager = MemorySessionManager(memory_id=MEMORY_ID, region_name="us-east-2")

# Memory strategy IDs — these are pre-configured extraction strategies in AgentCore
# that automatically derive preferences and summaries from conversation history
PREFERENCES_MEMORY_ID = "preference_builtin_05gc4-240Zp4FJMQ"
SUMMARIZATION_MEMORY_ID = "summary_builtin_05gc4-dhvCKt3Fu2"

SYSTEM_PROMPT = """You are a friendly customer support agent for "ShopWave".
You help customers with order inquiries, returns, and general questions.
Always be polite, concise, and helpful."""

CUSTOMER_ID="CUSTOMER_1"

# ─────────────────────────────────────────────────────────────────────────────
# AgentCore Gateway URL (MCP endpoint)
# ─────────────────────────────────────────────────────────────────────────────
# The Gateway acts as a centralized router for MCP tools. Instead of connecting
# to each tool server individually, our agent connects to ONE gateway URL.
# The gateway handles:
#   - Tool discovery: aggregates tools from all registered "targets" (Lambda, ECS, etc.)
#   - Tool routing: when we call a tool, the gateway routes it to the correct target
#   - Auth & security: centralizes access control for all downstream tools
#
# Tool names from the gateway are prefixed with the target name, e.g.:
#   "target-quick-start-wqmrcn___lookupOrder"
#    ^^^^^^^^^^^^^^^^^^^^^^^^    ^^^^^^^^^^^
#    target name (auto-generated)   actual tool name
# ─────────────────────────────────────────────────────────────────────────────
GATEWAY_URL = "https://gateway-quick-start-c02bec-ivsvo7curf.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp"

app = BedrockAgentCoreApp()


# =============================================================================
# MCP Tool Discovery & Execution Loop
# =============================================================================
# This is the core of the agent's tool-use capability. The flow is:
#
#   1. Connect to the AgentCore Gateway via MCP
#   2. Discover all available tools (list_tools)
#   3. Send the user's message + tool definitions to Claude (Bedrock Converse API)
#   4. If Claude decides to use a tool → call it via MCP → send result back to Claude
#   5. Repeat step 4 until Claude produces a final text response (agentic loop)
#
# This is a synchronous wrapper around the async MCP session.
# =============================================================================
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

def discover_and_call_tools(user_message: str, enriched_system: str, conversation_history: list = None) -> str:
    """Connect to the gateway via MCP, discover tools, call the LLM, and handle tool use.

    Why asyncio.run()?
    The MCP Python SDK is built entirely on async/await — the HTTP transport,
    session management, and tool calls are all async coroutines. However, the
    AgentCore entrypoint (on_invoke) is a synchronous function. asyncio.run()
    bridges these two worlds by creating an event loop, running the async MCP
    session to completion, and returning the result synchronously.
    """
    return asyncio.run(_mcp_tool_loop(user_message, enriched_system, conversation_history or []))


async def _mcp_tool_loop(user_message: str, enriched_system: str, conversation_history: list) -> str:
    """Async MCP session that handles the full tool discovery and agentic tool-use loop."""

    # ── Open an MCP connection to the AgentCore Gateway ──
    # streamable_http_client creates a bidirectional HTTP stream to the gateway.
    # It returns (read_stream, write_stream, _session_info) — we use the streams
    # to create a ClientSession, which gives us high-level MCP operations.
    async with streamable_http_client(
        GATEWAY_URL,
    ) as (read_stream, write_stream, _):

        async with ClientSession(read_stream, write_stream) as session:
            # Initialize the MCP session — this performs the MCP handshake
            # where client and server agree on protocol version and capabilities
            await session.initialize()

            # ── Step 1: Discover tools from the gateway ──
            # list_tools() asks the gateway "what tools are available?"
            # The gateway aggregates tools from all registered targets (Lambda functions,
            # ECS services, etc.) and returns them with prefixed names.
            mcp_tools_response = await session.list_tools()
            mcp_tools = mcp_tools_response.tools
            logger.info("Discovered %d tools from gateway: %s", len(mcp_tools), [t.name for t in mcp_tools])

            # ── Step 2: Convert MCP tools to Bedrock Converse API format ──
            # MCP and Bedrock use different schemas for tool definitions.
            # MCP tools have: { name, description, inputSchema }
            # Bedrock Converse expects: { toolSpec: { name, description, inputSchema: { json: ... } } }
            # We need to bridge these two formats so Claude knows what tools are available.
            converse_tools = []
            for tool in mcp_tools:
                converse_tools.append({
                    "toolSpec": {
                        "name": tool.name,
                        "description": tool.description or "",
                        "inputSchema": {
                            "json": tool.inputSchema
                        },
                    }
                })

            # ── Step 3: Send message + tools to Claude via Bedrock Converse ──
            # We include conversation history so Claude has context from prior turns,
            # then append the current user message at the end.
            messages = list(conversation_history)
            messages.append({"role": "user", "content": [{"text": user_message}]})
            response = call_bedrock(messages, system=enriched_system, tools=converse_tools or None)

            stop_reason = response["stopReason"]
            logger.info("Initial stop reason: %s", stop_reason)

            # ── Step 4: Agentic tool-use loop ──
            # When Claude decides it needs to use a tool, it returns stopReason="tool_use"
            # along with the tool name and input arguments. We then:
            #   a) Call the tool via MCP (the gateway routes it to the right target)
            #   b) Send the tool result back to Claude
            #   c) Check if Claude wants to call another tool or is ready to respond
            # This loop continues until Claude returns stopReason="end_turn" (final answer).
            # -- Agentic Loop --
            # Keep looping as long as Claude's response indicates it wants to call a tool.
            # Each iteration: extract the tool call -> execute it via MCP -> feed the result back to Claude.
            while stop_reason == "tool_use":

                # Step 1: Get the full content array from Claude's response message.
                # This array can contain text blocks, tool_use blocks, etc.
                assistant_content = response["output"]["message"]["content"]

                # Step 2: Find the first tool_use block in Claude's response.
                # Claude tells us which tool it wants to call and with what arguments.
                tool_block = next((b for b in assistant_content if "toolUse" in b), None)

                # Safety check: if Claude said "tool_use" but we can't find the block, bail out.
                if not tool_block:
                    logger.warning("stop_reason was tool_use but no toolUse block found")
                    break

                # Step 3: Extract the tool name and input arguments from the block.
                tool_use = tool_block["toolUse"]
                logger.info("Claude requested tool: %s with input: %s", tool_use["name"], json.dumps(tool_use["input"]))

                # Step 4: Execute the tool call through MCP (Model Context Protocol).
                # session.call_tool() sends a tools/call JSON-RPC request to the MCP gateway.
                # The gateway looks at the tool name prefix to route the request
                # to the correct backend target (e.g., a Lambda function).
                try:
                    mcp_result = await session.call_tool(
                        tool_use["name"],        # The full tool name including the target prefix
                        arguments=tool_use["input"],  # The arguments Claude chose for this tool
                    )
                except Exception as e:
                    # If the MCP call itself fails (network error, timeout, etc.), log and exit the loop.
                    logger.error("MCP tool call '%s' failed: %s", tool_use["name"], e)
                    break

                # Step 5: Check if the tool executed but returned an error from the backend.
                # This is different from the exception above — here the call succeeded
                # but the target service reported an error in its response.
                if mcp_result.isError:
                    logger.error("MCP tool '%s' returned error: %s", tool_use["name"], mcp_result.content)

                # Step 6: Parse the tool result content.
                # MCP results come back as a list of content blocks (text, images, etc.).
                # We try to parse text blocks as JSON so Claude gets structured data back.
                tool_result = {}
                if mcp_result.content:
                    for content_block in mcp_result.content:
                        # Only process text-based content blocks
                        if hasattr(content_block, "text"):
                            logger.info("Tool '%s' raw result: %s", tool_use["name"], content_block.text[:500])
                            try:
                                # Try to parse the text as JSON for structured data
                                tool_result = json.loads(content_block.text)
                            except json.JSONDecodeError:
                                # If it's not valid JSON, wrap the raw text in a dict
                                tool_result = {"text": content_block.text}
                else:
                    # The tool returned successfully but with an empty response body
                    logger.warning("Tool '%s' returned no content", tool_use["name"])

                # Send the tool result back to Claude
                # Bedrock Converse requires a specific message format for tool results:
                #   1. Append Claude's assistant message (which contains the toolUse block)
                #   2. Append a "user" message with a toolResult block that references
                #      the toolUseId — this links the result to the correct tool call
                messages.append({"role": "assistant", "content": assistant_content})
                messages.append({
                    "role": "user",
                    "content": [{
                        "toolResult": {
                            "toolUseId": tool_use["toolUseId"],
                            "content": [{"json": tool_result}],
                        }
                    }],
                })

                # Call Claude again with the tool result — it may request another tool
                # or produce a final text response
                response = call_bedrock(messages, system=enriched_system, tools=converse_tools)
                stop_reason = response["stopReason"]

            # ── Step 5: Extract the final text response ──
            # Once Claude stops requesting tools (stopReason="end_turn"), we extract
            # the text content from its response to return to the user.
            output_content = response["output"]["message"]["content"]
            return next(
                (b["text"] for b in output_content if "text" in b),
                "I'm sorry, I couldn't process that request.",
            )


def call_bedrock(messages, system=None, tools=None):
    """Call the Bedrock Converse API with optional system prompt and tool definitions."""
    kwargs = {
        "modelId": MODEL_ID,
        "messages": messages,
        "system": [{"text": system or SYSTEM_PROMPT}],
    }
    if tools:
        kwargs["toolConfig"] = {"tools": tools}
    return bedrock.converse(**kwargs)


# =============================================================================
# AgentCore Memory — Short-term & Long-term
# =============================================================================
# AgentCore Memory provides two types of memory:
#
# Short-term memory (conversation history):
#   - Stores recent message turns (user + assistant pairs)
#   - Retrieved with get_last_k_turns() to give Claude conversational context
#
# Long-term memory (extracted insights):
#   - AgentCore automatically extracts structured insights from conversations
#   - "Summarization" strategy: creates conversation summaries per session
#   - "Preferences" strategy: extracts user preferences across all sessions
#   - Retrieved with search_long_term_memories() using semantic search
# =============================================================================

def save_conversation_to_memory(customer_id, session_id, user_message, assistant_message):
    """Save a full conversation turn (user + assistant) to short-term memory."""
    try:
        memory_manager.add_turns(
            actor_id=customer_id,
            session_id=session_id,
            messages=[
                ConversationalMessage(user_message, MessageRole.USER),
                ConversationalMessage(assistant_message, MessageRole.ASSISTANT),
            ]
        )
    except Exception as e:
        print(f"Error saving conversation to memory: {e}")

def load_conversation_from_memory(customer_id, session_id):
    """Load the last 5 conversation turns from short-term memory."""
    try:
        turns = memory_manager.get_last_k_turns(
            actor_id=customer_id,
            session_id=session_id,
            k=5
        )
        return turns
    except Exception as e:
        print(f"Error loading conversation from memory: {e}")
        return []

def get_conversation_summary(customer_id, session_id, query):
    """Search long-term memory for conversation summaries relevant to the query."""
    try:
        summary = memory_manager.search_long_term_memories(
           namespace_prefix = f"/strategies/{SUMMARIZATION_MEMORY_ID}/actors/{customer_id}/sessions/{session_id}/",
           query=query
        )
        return summary
    except Exception as e:
        print(f"Error getting conversation summary: {e}")
        return "No summary available"

def get_user_preferences(customer_id, query):
    """Search long-term memory for user preferences relevant to the query."""
    try:
        preferences = memory_manager.search_long_term_memories(
           namespace_prefix = f"/strategies/{PREFERENCES_MEMORY_ID}/actors/{customer_id}/",
           query=query,
           top_k=3
        )
        return preferences
    except Exception as e:
        print(f"Error getting user preferences: {e}")
        return "No preferences available"


# =============================================================================
# Agent Entrypoint
# =============================================================================
# This is the main handler invoked by the AgentCore runtime when a request
# comes in via POST /invocations. The flow is:
#
#   1. Parse the incoming payload for prompt and session_id
#   2. Load short-term memory (recent conversation turns)
#   3. Load long-term memory (summaries + preferences) to enrich the system prompt
#   4. Run the MCP tool loop (discover tools, call Claude, handle tool use)
#   5. Save the new turn to memory for future conversations
# =============================================================================

@app.entrypoint
def on_invoke(payload, context=None):
    logger.info("Received payload type: %s, value: %s", type(payload).__name__, payload)
    if not isinstance(payload, dict):
        payload = {"prompt": str(payload)}
    prompt = payload.get("prompt", "No prompt provided")
    session_id = payload.get("session_id", "default_session")

    # ── Load short-term memory: recent conversation history ──
    messages = []
    conversation_messages = load_conversation_from_memory(CUSTOMER_ID, session_id)
    for turn in conversation_messages:
        for msg in turn:
            messages.append({
                "role": msg.role.lower(),
                "content": [
                    {"text": msg["content"]["text"]}
                ]
            })

    # ── Load long-term memory: summaries and preferences ──
    # These are automatically extracted by AgentCore's memory strategies
    # and injected into the system prompt so Claude has richer context.
    conversation_summary = get_conversation_summary(CUSTOMER_ID, session_id, prompt)
    user_preferences = get_user_preferences(CUSTOMER_ID, prompt)

    enriched_system = f"""{SYSTEM_PROMPT}

## Conversation Summary
{conversation_summary}

## User Preferences
{user_preferences}"""

    # ── Run the MCP tool loop: discover tools, call Claude, handle tool use ──
    final_text = discover_and_call_tools(prompt, enriched_system, messages)

    # ── Save this turn to short-term memory for future conversations ──
    save_conversation_to_memory(CUSTOMER_ID, session_id, prompt, final_text)

    return final_text

if __name__ == "__main__":
    app.run(port=8080)