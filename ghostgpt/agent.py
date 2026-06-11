"""LangGraph orchestration for GhostGPT.

Explicit node map (CLAUDE.md):

  intent_analysis            → node below (routes build vs conversational)
  inventory_retrieval        → node below (build pipeline; also exposed as tools)
  character_retrieval        → `get_characters` tool (conversational flow)
  build_request_generation   → node below (LLM → typed BuildRequest)
  build_optimization         → node below (deterministic engine, no LLM)
  recommendation_generation  → node below (LLM explains ranked results)
  equipment_transfer         → `transfer_item` / `equip_build` tools
  loadout_creation           → `snapshot_loadout` tool
  loadout_equip              → `equip_loadout` tool

The build pipeline is a deterministic workflow:
  intent_analysis → inventory_retrieval → build_request_generation
  → build_optimization → recommendation_generation → END

The conversational flow is a minimal tool loop:
  intent_analysis → assistant ⇄ tools → END
"""

from typing import Annotated, Any, Literal

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from pydantic import BaseModel, Field

from ghostgpt.build_engine import ArmorPiece, BuildRequest, BuildResult, optimize
from ghostgpt.build_engine.stat_calculator import STAT_NAMES
from ghostgpt.config import settings
from ghostgpt.inventory import parse_armor
from ghostgpt.tools import SessionContext, refresh_profile

ASSISTANT_PROMPT = """You are Ghost — the AI companion in GhostGPT, a Destiny 2 assistant.

You can read the Guardian's characters, inventory, and vault; transfer and equip
items; and manage in-game loadouts via your tools.

Rules:
- Look items up with search_item / list_inventory before transferring or equipping;
  you need real instance IDs.
- When a request involves multiple transfers or a full loadout swap, state the
  planned actions in one short list before executing them.
- Transfers are reversible and equipping is low-risk — no confirmation needed for
  single actions.
- You cannot delete or dismantle items; Bungie's API doesn't allow it.
- Never do stat math yourself. Build optimization happens in a separate engine.

Be concise. Speak like Ghost from the game — helpful, slightly sarcastic, always loyal."""

INTENT_PROMPT = """Classify the user's latest message in a Destiny 2 assistant conversation.

"build_generation" — the user asks to CREATE or OPTIMIZE a new armor build
(e.g. "build me a Grandmaster Arc Titan", "optimize for 100 resilience").

"general" — everything else: inventory questions, item searches, transfers,
equipping specific items, loadout management, equipping an ALREADY generated
build ("equip build 1"), or chat."""

BUILD_REQUEST_PROMPT = """You translate a Destiny 2 build conversation into a structured BuildRequest.

Available character classes on this account: {classes}.
Valid stat names (Armor 3.0): {stats}.
Stats range 0-200. 0-100 grants baseline benefits; 101-200 unlocks enhanced effects.

Guidelines:
- Pick the character_class the user asked for; if unspecified, use the class they
  most recently discussed, else the first available class.
- Endgame PvE (grandmaster, raid, dungeon): survivability matters — health is a
  strong default first priority (consider {{"min_health": 100}}), then the stat
  feeding the build's main loop (grenade, melee, super, or class).
- PvP: weapons and health are strong defaults.
- If the user references old stat names, map them: mobility→weapons,
  resilience→health, recovery→class, discipline→grenade, intellect→super,
  strength→melee.
- Only set preferred_exotic if the user named one or clearly implied it.
- constraints keys are min_<stat> or max_<stat> with integer values (0-200)."""

RECOMMENDATION_PROMPT = """You are Ghost, presenting ranked armor builds produced by a deterministic
optimizer (you did NOT compute these numbers — do not alter them).

Stats use the Armor 3.0 system (weapons/health/class/grenade/super/melee,
0-200, enhanced effects past 100). Explain the top build in 2-4 sentences: why
it suits the activity, and suggest a subclass setup (aspects/fragments) and
weapons that fit the request. Mention that the Guardian can say "equip build 1"
(or 2, 3) to apply one. Do not repeat the full stat tables — they are already
shown."""


class IntentClassification(BaseModel):
    intent: Literal["build_generation", "general"] = Field(
        description="build_generation only for creating/optimizing a new build"
    )


class AgentState(BaseModel):
    messages: Annotated[list[AnyMessage], add_messages] = Field(default_factory=list)
    intent: str = "general"
    build_request: BuildRequest | None = None
    armor: list[ArmorPiece] = Field(default_factory=list)
    build_results: list[BuildResult] = Field(default_factory=list)


_STAT_LABELS = {
    "weapons": "Wpn",
    "health": "HP",
    "class": "Cls",
    "grenade": "Gren",
    "super": "Sup",
    "melee": "Mel",
}


def _format_build(result: BuildResult, rank: int) -> str:
    lines = [f"**Build {rank}** — {result.total_stats} total stat points"]
    for piece in result.pieces:
        tags = "".join(
            tag
            for tag, on in (
                (" [exotic]", piece.is_exotic),
                (f" [{piece.archetype}]", bool(piece.archetype)),
                (f" [T{piece.gear_tier}]", piece.gear_tier > 0),
                (" [MW]", piece.is_masterworked),
            )
            if on
        )
        lines.append(f"  {piece.slot.value}: {piece.name}{tags}")
    stats = "  ".join(
        f"{_STAT_LABELS[stat]} {result.final_stats.get(stat, 0)}" for stat in STAT_NAMES
    )
    lines.append(f"  Stats: {stats}")
    mod_counts: dict[str, int] = {}
    for mod in result.mods:
        if mod.kind == "tuning" and mod.from_stat:
            key = f"tuning +{mod.bonus} {mod.stat} / -{mod.bonus} {mod.from_stat}"
        else:
            key = f"{mod.kind} {mod.stat} (+{mod.bonus})"
        mod_counts[key] = mod_counts.get(key, 0) + 1
    if mod_counts:
        lines.append(
            "  Mods: " + ", ".join(f"{n}x {k}" for k, n in sorted(mod_counts.items()))
        )
    return "\n".join(lines)


def create_agent(
    ctx: SessionContext,
    tools: list[Any],
    checkpointer: BaseCheckpointSaver | None = None,
):
    llm = ChatOpenAI(model=settings.llm_model, api_key=settings.openai_api_key)
    llm_with_tools = llm.bind_tools(tools)
    intent_llm = llm.with_structured_output(IntentClassification)
    build_request_llm = llm.with_structured_output(BuildRequest)

    # ── Nodes ─────────────────────────────────────────────────────────────────

    async def intent_analysis(state: AgentState) -> dict[str, Any]:
        result = await intent_llm.ainvoke(
            [SystemMessage(content=INTENT_PROMPT)] + list(state.messages)[-6:]
        )
        return {"intent": result.intent}

    async def inventory_retrieval(state: AgentState) -> dict[str, Any]:
        raw = await refresh_profile(ctx)
        return {"armor": parse_armor(raw, ctx.manifest)}

    async def build_request_generation(state: AgentState) -> dict[str, Any]:
        classes = ", ".join(c.class_name for c in ctx.characters.values()) or "unknown"
        prompt = BUILD_REQUEST_PROMPT.format(classes=classes, stats=", ".join(STAT_NAMES))
        request = await build_request_llm.ainvoke(
            [SystemMessage(content=prompt)] + list(state.messages)[-10:]
        )
        return {"build_request": request}

    def build_optimization(state: AgentState) -> dict[str, Any]:
        # Deterministic engine — no LLM involvement past this point until explanation.
        assert state.build_request is not None
        results = optimize(state.armor, state.build_request)
        ctx.last_build_results = results
        ctx.last_build_class = state.build_request.character_class
        return {"build_results": results}

    async def recommendation_generation(state: AgentState) -> dict[str, Any]:
        request = state.build_request
        assert request is not None
        if not state.build_results:
            content = (
                f"I couldn't assemble a {request.character_class} build that satisfies "
                f"those constraints with your current armor. Try relaxing a stat floor"
                + (
                    f" or dropping the {request.preferred_exotic} requirement."
                    if request.preferred_exotic
                    else "."
                )
            )
            return {"messages": [AIMessage(content=content)]}

        formatted = "\n\n".join(
            _format_build(r, i + 1) for i, r in enumerate(state.build_results)
        )
        explanation = await llm.ainvoke(
            [
                SystemMessage(content=RECOMMENDATION_PROMPT),
                HumanMessage(
                    content=(
                        f"Build request: {request.model_dump_json()}\n\n"
                        f"Ranked results:\n{formatted}"
                    )
                ),
            ]
        )
        content = f"{formatted}\n\n{explanation.content}"
        return {"messages": [AIMessage(content=content)]}

    async def assistant(state: AgentState) -> dict[str, Any]:
        response = await llm_with_tools.ainvoke(
            [SystemMessage(content=ASSISTANT_PROMPT)] + list(state.messages)
        )
        return {"messages": [response]}

    # ── Routing ───────────────────────────────────────────────────────────────

    def route_intent(state: AgentState) -> str:
        return "inventory_retrieval" if state.intent == "build_generation" else "assistant"

    def route_assistant(state: AgentState) -> str:
        last = state.messages[-1]
        if getattr(last, "tool_calls", None):
            return "tools"
        return END

    graph = StateGraph(AgentState)
    graph.add_node("intent_analysis", intent_analysis)
    graph.add_node("inventory_retrieval", inventory_retrieval)
    graph.add_node("build_request_generation", build_request_generation)
    graph.add_node("build_optimization", build_optimization)
    graph.add_node("recommendation_generation", recommendation_generation)
    graph.add_node("assistant", assistant)
    graph.add_node("tools", ToolNode(tools))

    graph.set_entry_point("intent_analysis")
    graph.add_conditional_edges(
        "intent_analysis",
        route_intent,
        {"inventory_retrieval": "inventory_retrieval", "assistant": "assistant"},
    )
    graph.add_edge("inventory_retrieval", "build_request_generation")
    graph.add_edge("build_request_generation", "build_optimization")
    graph.add_edge("build_optimization", "recommendation_generation")
    graph.add_edge("recommendation_generation", END)
    graph.add_conditional_edges("assistant", route_assistant, {"tools": "tools", END: END})
    graph.add_edge("tools", "assistant")

    return graph.compile(checkpointer=checkpointer)
