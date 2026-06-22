"""GhostGPT terminal entry point.

Usage:
    python -m ghostgpt.cli        # start a chat session
    python -m ghostgpt.cli --reauth   # force re-authentication

A simple REPL: authenticate, load the manifest, then forward each line to the
agent and print Ghost's reply.
"""

import asyncio
import json
import sys
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from ghostgpt.agent import create_agent
from ghostgpt.audit import JsonlAuditLogger
from ghostgpt.auth import authenticate, is_token_expired, load_tokens, refresh_access_token
from ghostgpt.bungie_service import BungieService
from ghostgpt.config import settings
from ghostgpt.inventory import SessionContext
from ghostgpt.manifest import ManifestService
from ghostgpt.tools import create_tools, preload_fireteam


async def _resolve_tokens(force_reauth: bool) -> dict[str, Any]:
    tokens: dict[str, Any] | None = None if force_reauth else load_tokens()
    if tokens is None:
        return await authenticate()
    if is_token_expired(tokens):
        print("Refreshing access token...")
        try:
            return await refresh_access_token(tokens)
        except Exception:
            print("Token refresh failed. Re-authenticating...")
            return await authenticate()
    return tokens


def _render(final_text: str) -> str:
    """For an activity-lookup turn the agent's final answer is structured JSON (which
    the web UI renders into components); in the terminal we show its human-readable
    `summary` instead. Plain replies pass through unchanged."""
    try:
        payload = json.loads(final_text)
    except (ValueError, TypeError):
        return final_text
    if isinstance(payload, dict) and isinstance(payload.get("summary"), str):
        return payload["summary"]
    if isinstance(payload, list):  # multiple lookups (e.g. a comparison)
        summaries = [p["summary"] for p in payload
                     if isinstance(p, dict) and isinstance(p.get("summary"), str)]
        if summaries:
            return "\n\n".join(summaries)
    return final_text


async def _chat_turn(agent: Any, config: dict[str, Any], user_input: str) -> None:
    final_text = ""
    async for update in agent.astream(
        {"messages": [HumanMessage(content=user_input)]},
        config,
        stream_mode="updates",
    ):
        for payload in update.values():
            if not isinstance(payload, dict):
                continue
            for message in payload.get("messages") or []:
                if isinstance(message, AIMessage):
                    if message.tool_calls:
                        names = ", ".join(tc["name"] for tc in message.tool_calls)
                        print(f"  ⋯ {names}")
                    elif message.content:
                        final_text = str(message.content)
    print(f"\nGhost: {_render(final_text) or '(no response)'}\n")


async def run() -> None:
    force_reauth = "--reauth" in sys.argv
    tokens = await _resolve_tokens(force_reauth)

    print("Loading Destiny manifest...")
    manifest = ManifestService(settings.bungie_api_key, settings.ghostgpt_home / "manifest")
    await manifest.load()

    audit = JsonlAuditLogger(settings.ghostgpt_home / "audit.log")
    async with BungieService(
        tokens["access_token"], settings.bungie_api_key, audit=audit
    ) as service:
        ctx = SessionContext(
            service=service,
            manifest=manifest,
            membership_type=tokens["membership_type"],
            membership_id=tokens["membership_id"],
        )
        tools = create_tools(ctx)
        agent = create_agent(tools, checkpointer=MemorySaver())
        config: dict[str, Any] = {"configurable": {"thread_id": "cli-session"}}

        # Preload the most recent fireteam so teammates can be named immediately.
        roster = await preload_fireteam(ctx)

        print(f"\nGhost online. Guardian {tokens.get('display_name', '')} connected.")
        if roster is not None and roster.participants:
            mates = ", ".join(p.bungie_name for p in roster.participants)
            print(f"Last fireteam ({roster.activity_name}): {mates}")
        print('Try: "where is my Fatebringer?", "remove my Fatebringer", "remove all my Titan\'s armor".')
        print("Type 'exit' to quit.\n")

        while True:
            try:
                user_input = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGhost: Good hunting, Guardian.")
                break
            if not user_input:
                continue
            if user_input.lower() in ("exit", "quit"):
                print("Ghost: Good hunting, Guardian.")
                break
            try:
                await _chat_turn(agent, config, user_input)
            except Exception as e:  # keep the session alive on transient errors
                # Some exceptions (e.g. httpx timeouts) have an empty str(); fall back
                # to the type name so the message is never blank.
                print(f"\nGhost: Something went wrong: {e or type(e).__name__}\n")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
