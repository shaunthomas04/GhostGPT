"""
GhostGPT CLI entry point.

Usage:
    ghostgpt              # start chat session
    ghostgpt --reauth     # force re-authentication
"""

import asyncio
import sys
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from ghostgpt.agent import create_agent
from ghostgpt.audit import JsonlAuditLogger
from ghostgpt.auth import authenticate, is_token_expired, load_tokens, refresh_access_token
from ghostgpt.bungie_service import BungieService
from ghostgpt.config import settings
from ghostgpt.manifest import ManifestService
from ghostgpt.tools import SessionContext, create_tools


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


async def _chat_turn(agent: Any, config: dict[str, Any], user_input: str) -> None:
    final_text = ""
    async for update in agent.astream(
        {"messages": [HumanMessage(content=user_input)]},
        config,
        stream_mode="updates",
    ):
        for node, payload in update.items():
            if not isinstance(payload, dict):
                continue
            messages = payload.get("messages") or []
            if not messages:
                if node == "build_optimization":
                    print("  ⋯ running build optimizer")
                continue
            last = messages[-1]
            if isinstance(last, AIMessage):
                if last.tool_calls:
                    names = ", ".join(tc["name"] for tc in last.tool_calls)
                    print(f"  ⋯ {names}")
                elif last.content:
                    final_text = str(last.content)
    print(f"\nGhost: {final_text or '(no response)'}\n")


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
        agent = create_agent(ctx, tools, checkpointer=MemorySaver())
        config: dict[str, Any] = {"configurable": {"thread_id": "cli-session"}}

        print(f"Ghost online. Guardian {tokens.get('display_name', '')} connected.")
        print("Try: \"where is my Gjallarhorn?\", \"build me a Grandmaster Arc Titan\".")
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
            except Exception as e:  # keep the session alive on transient API errors
                print(f"\nGhost: Something went wrong: {e}\n")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
