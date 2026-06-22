"""GhostGPT terminal entry point.

Usage:
    python -m ghostgpt.cli        # start a chat session
    python -m ghostgpt.cli --reauth   # force re-authentication

A simple REPL: authenticate, load the manifest, then forward each line to the
agent and print Ghost's reply.
"""

import asyncio
import sys
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from ghostgpt.agent import create_agent, lookup_payloads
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


async def _chat_turn(agent: Any, config: dict[str, Any], user_input: str) -> None:
    final_text = ""
    # Accumulate the turn's messages so we can pull any activity-lookup payload(s).
    turn_messages: list[Any] = [HumanMessage(content=user_input)]
    async for update in agent.astream(
        {"messages": [HumanMessage(content=user_input)]},
        config,
        stream_mode="updates",
    ):
        for payload in update.values():
            if not isinstance(payload, dict):
                continue
            for message in payload.get("messages") or []:
                turn_messages.append(message)
                if isinstance(message, AIMessage):
                    if message.tool_calls:
                        names = ", ".join(tc["name"] for tc in message.tool_calls)
                        print(f"  ⋯ {names}")
                    elif message.content:
                        final_text = str(message.content)

    # For an activity-lookup turn the web UI renders the structured payload as a card;
    # in the terminal we print its human-readable `summary`, then Ghost's prose take.
    summaries = [
        lk["summary"] for lk in lookup_payloads(turn_messages)
        if isinstance(lk.get("summary"), str)
    ]
    parts = [p for p in ["\n\n".join(summaries), final_text] if p]
    print(f"\nGhost: {chr(10).join(parts) if parts else '(no response)'}\n")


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
