"""LangChain tools available to the GhostGPT agent.

Tools close over a SessionContext holding the live BungieService, the manifest,
and per-session caches. Every tool returns a plain string for the LLM.

CLAUDE.md node mapping for conversational operations:
  character_retrieval → get_characters
  inventory_retrieval → list_inventory / list_vault / search_item
  equipment_transfer  → transfer_item / equip_build
  loadout_creation    → snapshot_loadout
  loadout_equip       → equip_loadout
"""

from dataclasses import dataclass, field
from typing import Any

from langchain_core.tools import tool

from ghostgpt.build_engine.models import BuildResult
from ghostgpt.bungie_service import (
    CLASS_NAMES,
    FULL_PROFILE_COMPONENTS,
    BungieAPIError,
    BungieService,
)
from ghostgpt.inventory import STAT_HASHES
from ghostgpt.manifest import ITEM_TYPE_ARMOR, ITEM_TYPE_WEAPON, TIER_NAMES, ManifestService

_MAX_LIST_LINES = 120


@dataclass(slots=True)
class CharacterInfo:
    character_id: str
    class_name: str  # "titan" | "hunter" | "warlock"
    light: int
    stats: dict[str, int]


@dataclass(slots=True)
class IndexedItem:
    instance_id: str
    item_hash: int
    name: str
    location: str  # "vault" or character_id
    equipped: bool
    item_type: int
    item_type_name: str
    tier_name: str


@dataclass
class SessionContext:
    service: BungieService
    manifest: ManifestService
    membership_type: int
    membership_id: str
    characters: dict[str, CharacterInfo] = field(default_factory=dict)
    item_index: dict[str, IndexedItem] = field(default_factory=dict)
    last_build_results: list[BuildResult] = field(default_factory=list)
    last_build_class: str = ""


async def refresh_profile(ctx: SessionContext) -> dict[str, Any]:
    """Fetch the full profile and rebuild the character + item caches."""
    raw: dict[str, Any] = await ctx.service.get_profile(
        ctx.membership_type, ctx.membership_id, FULL_PROFILE_COMPONENTS
    )

    ctx.characters = {}
    for char_id, char in raw.get("characters", {}).get("data", {}).items():
        char_stats = {
            STAT_HASHES[int(h)]: v
            for h, v in char.get("stats", {}).items()
            if int(h) in STAT_HASHES
        }
        ctx.characters[char_id] = CharacterInfo(
            character_id=char_id,
            class_name=CLASS_NAMES.get(char.get("classType", -1), "unknown").lower(),
            light=char.get("light", 0),
            stats=char_stats,
        )

    ctx.item_index = {}

    def index_items(items: list[dict[str, Any]], location: str, equipped: bool) -> None:
        for item in items:
            instance_id = item.get("itemInstanceId")
            if not instance_id:
                continue
            definition = ctx.manifest.item(item["itemHash"])
            ctx.item_index[instance_id] = IndexedItem(
                instance_id=instance_id,
                item_hash=item["itemHash"],
                name=definition.name if definition else f"[{item['itemHash']}]",
                location=location,
                equipped=equipped,
                item_type=definition.item_type if definition else 0,
                item_type_name=definition.item_type_name if definition else "",
                tier_name=TIER_NAMES.get(definition.tier_type, "") if definition else "",
            )

    index_items(raw.get("profileInventory", {}).get("data", {}).get("items", []), "vault", False)
    for char_id, inv in raw.get("characterInventories", {}).get("data", {}).items():
        index_items(inv.get("items", []), char_id, False)
    for char_id, inv in raw.get("characterEquipment", {}).get("data", {}).items():
        index_items(inv.get("items", []), char_id, True)

    return raw


def character_by_class(ctx: SessionContext, class_name: str) -> CharacterInfo | None:
    wanted = class_name.strip().casefold()
    for char in ctx.characters.values():
        if char.class_name == wanted:
            return char
    return None


def _location_label(ctx: SessionContext, location: str) -> str:
    if location == "vault":
        return "Vault"
    char = ctx.characters.get(location)
    return char.class_name.title() if char else location


def _item_line(ctx: SessionContext, entry: IndexedItem) -> str:
    status = " [EQUIPPED]" if entry.equipped else ""
    tier = f" ({entry.tier_name})" if entry.tier_name == "Exotic" else ""
    return (
        f"{entry.name}{tier} — {entry.item_type_name} — "
        f"{_location_label(ctx, entry.location)}{status} — id:{entry.instance_id}"
    )


async def _find_entry(ctx: SessionContext, instance_id: str) -> IndexedItem | None:
    if instance_id not in ctx.item_index:
        await refresh_profile(ctx)
    return ctx.item_index.get(instance_id)


def create_tools(ctx: SessionContext) -> list[Any]:
    @tool
    async def get_characters() -> str:
        """List the Guardian's characters: class, power level, current stats,
        and character IDs."""
        await refresh_profile(ctx)
        lines = []
        for char in ctx.characters.values():
            stats = ", ".join(f"{k} {v}" for k, v in char.stats.items())
            lines.append(
                f"{char.class_name.title()} — power {char.light} — id:{char.character_id}\n  {stats}"
            )
        return "\n".join(lines) or "No characters found."

    @tool
    async def list_inventory(character_class: str = "", filter_term: str = "") -> str:
        """List items on characters (equipped and unequipped). Optionally limit to one
        character class ("titan"/"hunter"/"warlock") and/or filter by a term matched
        against item name or type (e.g. "rocket", "helmet", "exotic"). Without a
        filter, only weapons and armor are shown."""
        await refresh_profile(ctx)
        term = filter_term.strip().casefold()
        wanted = character_class.strip().casefold()
        lines: list[str] = []
        for char in ctx.characters.values():
            if wanted and char.class_name != wanted:
                continue
            entries = [
                e for e in ctx.item_index.values() if e.location == char.character_id
            ]
            if term:
                entries = [
                    e
                    for e in entries
                    if term in e.name.casefold()
                    or term in e.item_type_name.casefold()
                    or term in e.tier_name.casefold()
                ]
            else:
                entries = [e for e in entries if e.item_type in (ITEM_TYPE_ARMOR, ITEM_TYPE_WEAPON)]
            lines.append(f"\n=== {char.class_name.title()} ===")
            for e in sorted(entries, key=lambda e: (not e.equipped, e.item_type_name, e.name)):
                lines.append(f"  {_item_line(ctx, e)}")
        return "\n".join(lines) or "No matching items."

    @tool
    async def list_vault(filter_term: str = "") -> str:
        """List items in the vault, filtered by a term matched against item name or
        type (e.g. "auto rifle", "warlock", "exotic"). The vault is large — always
        prefer a filter term."""
        await refresh_profile(ctx)
        term = filter_term.strip().casefold()
        entries = [e for e in ctx.item_index.values() if e.location == "vault"]
        if term:
            entries = [
                e
                for e in entries
                if term in e.name.casefold()
                or term in e.item_type_name.casefold()
                or term in e.tier_name.casefold()
            ]
        entries.sort(key=lambda e: (e.item_type_name, e.name))
        lines = [f"  {_item_line(ctx, e)}" for e in entries[:_MAX_LIST_LINES]]
        if len(entries) > _MAX_LIST_LINES:
            lines.append(f"  ...and {len(entries) - _MAX_LIST_LINES} more. Narrow the filter.")
        return f"Vault ({len(entries)} matching items):\n" + "\n".join(lines) if entries else "No matching vault items."

    @tool
    async def search_item(name: str) -> str:
        """Find an item anywhere (characters or vault) by name. Partial,
        case-insensitive match. Returns locations and instance IDs."""
        await refresh_profile(ctx)
        term = name.strip().casefold()
        matches = [e for e in ctx.item_index.values() if term in e.name.casefold()]
        if not matches:
            return f"No item matching '{name}' found on any character or in the vault."
        matches.sort(key=lambda e: (e.name, e.location))
        return "\n".join(_item_line(ctx, e) for e in matches[:50])

    @tool
    async def get_item_details(instance_id: str) -> str:
        """Inspect a specific item instance: stats, energy, and socketed
        perks/mods. Requires an instance_id from another tool."""
        entry = await _find_entry(ctx, instance_id)
        if entry is None:
            return f"No item with id:{instance_id}. Use search_item or list_inventory first."
        raw = await ctx.service.get_item_instance(
            ctx.membership_type, ctx.membership_id, instance_id
        )
        lines = [f"{entry.name} ({entry.tier_name} {entry.item_type_name})"]

        instance = raw.get("instance", {}).get("data", {})
        primary = instance.get("primaryStat", {}).get("value")
        if primary:
            lines.append(f"Power: {primary}")
        energy = instance.get("energy", {}).get("energyCapacity")
        if energy is not None:
            lines.append(f"Energy: {energy}/10" + (" (masterworked)" if energy >= 10 else ""))

        stats = raw.get("stats", {}).get("data", {}).get("stats", {})
        if stats:
            stat_parts = [
                f"{ctx.manifest.stat_name(int(h))}: {s.get('value', 0)}" for h, s in stats.items()
            ]
            lines.append("Stats: " + ", ".join(stat_parts))

        sockets = raw.get("sockets", {}).get("data", {}).get("sockets", [])
        plugs = [
            ctx.manifest.item_name(s["plugHash"])
            for s in sockets
            if s.get("plugHash") and s.get("isVisible", True)
        ]
        if plugs:
            lines.append("Perks/Mods: " + ", ".join(plugs))
        return "\n".join(lines)

    @tool
    async def transfer_item(instance_id: str, destination: str) -> str:
        """Move an item. destination is "vault", "titan", "hunter", or "warlock".
        Character-to-character moves automatically route through the vault.
        Equipped items must be unequipped (equip a replacement) first."""
        entry = await _find_entry(ctx, instance_id)
        if entry is None:
            return f"No item with id:{instance_id}. Use search_item first."
        if entry.equipped:
            return (
                f"{entry.name} is currently equipped on "
                f"{_location_label(ctx, entry.location)} and cannot be transferred. "
                "Equip a replacement in that slot first."
            )

        dest = destination.strip().casefold()
        try:
            if dest == "vault":
                if entry.location == "vault":
                    return f"{entry.name} is already in the vault."
                await ctx.service.transfer_item(
                    entry.item_hash, instance_id, entry.location, ctx.membership_type, to_vault=True
                )
                entry.location = "vault"
                return f"{entry.name} moved to the vault."

            target = character_by_class(ctx, dest)
            if target is None:
                return f"Unknown destination '{destination}'. Use vault, titan, hunter, or warlock."
            if entry.location == target.character_id:
                return f"{entry.name} is already on your {dest.title()}."
            if entry.location != "vault":
                await ctx.service.transfer_item(
                    entry.item_hash, instance_id, entry.location, ctx.membership_type, to_vault=True
                )
            await ctx.service.transfer_item(
                entry.item_hash, instance_id, target.character_id, ctx.membership_type, to_vault=False
            )
            entry.location = target.character_id
            return f"{entry.name} moved to your {dest.title()}."
        except BungieAPIError as e:
            return f"Transfer of {entry.name} failed: {e}"

    @tool
    async def equip_item(instance_id: str, character_class: str = "") -> str:
        """Equip an item. If the item is in the vault or on another character,
        provide character_class so it can be transferred to that character first."""
        entry = await _find_entry(ctx, instance_id)
        if entry is None:
            return f"No item with id:{instance_id}. Use search_item first."
        if entry.equipped:
            return f"{entry.name} is already equipped."

        target_id = entry.location
        if entry.location == "vault" or character_class:
            target = character_by_class(ctx, character_class or "")
            if target is None:
                return (
                    f"{entry.name} is in {_location_label(ctx, entry.location)}. "
                    "Specify character_class (titan/hunter/warlock) to equip it."
                )
            if entry.location != target.character_id:
                move = await transfer_item.ainvoke(
                    {"instance_id": instance_id, "destination": target.class_name}
                )
                if "moved" not in move:
                    return move
            target_id = target.character_id

        try:
            await ctx.service.equip_item(instance_id, target_id, ctx.membership_type)
            entry.equipped = True
            return f"{entry.name} equipped on {_location_label(ctx, target_id)}."
        except BungieAPIError as e:
            return f"Could not equip {entry.name}: {e}"

    @tool
    async def list_loadouts(character_class: str) -> str:
        """List the saved in-game loadout slots for a character class."""
        raw = await refresh_profile(ctx)
        char = character_by_class(ctx, character_class)
        if char is None:
            return f"No {character_class} character found."
        loadouts = (
            raw.get("characterLoadouts", {})
            .get("data", {})
            .get(char.character_id, {})
            .get("loadouts", [])
        )
        lines = []
        for i, loadout in enumerate(loadouts):
            items = [it for it in loadout.get("items", []) if it.get("itemInstanceId")]
            if not items:
                continue
            name = ctx.manifest.loadout_name(loadout.get("nameHash", 0))
            lines.append(f"Slot {i + 1}: {name} ({len(items)} items)")
        return "\n".join(lines) or f"No saved loadouts on your {char.class_name.title()}."

    @tool
    async def equip_loadout(character_class: str, slot_number: int) -> str:
        """Apply a saved in-game loadout slot (1-based, from list_loadouts) to a character."""
        await refresh_profile(ctx)
        char = character_by_class(ctx, character_class)
        if char is None:
            return f"No {character_class} character found."
        try:
            await ctx.service.equip_loadout(
                slot_number - 1, char.character_id, ctx.membership_type
            )
            return f"Loadout slot {slot_number} applied to your {char.class_name.title()}."
        except BungieAPIError as e:
            return f"Could not equip loadout: {e}"

    @tool
    async def snapshot_loadout(character_class: str, slot_number: int) -> str:
        """Save the character's CURRENTLY EQUIPPED items into an in-game loadout
        slot (1-based). Overwrites whatever is in that slot — tell the user which
        slot you're writing to."""
        await refresh_profile(ctx)
        char = character_by_class(ctx, character_class)
        if char is None:
            return f"No {character_class} character found."
        name_hash, icon_hash, color_hash = ctx.manifest.loadout_default_identifiers()
        try:
            await ctx.service.snapshot_loadout(
                slot_number - 1,
                char.character_id,
                ctx.membership_type,
                name_hash=name_hash,
                icon_hash=icon_hash,
                color_hash=color_hash,
            )
            return (
                f"Current {char.class_name.title()} equipment saved to loadout slot {slot_number}."
            )
        except BungieAPIError as e:
            return f"Could not snapshot loadout: {e}"

    @tool
    async def equip_build(rank: int = 1) -> str:
        """Equip a build previously generated in this session (rank 1 = best).
        Transfers each armor piece to the character if needed, then equips all of them."""
        if not ctx.last_build_results:
            return "No generated builds in this session. Ask me to build something first."
        if not 1 <= rank <= len(ctx.last_build_results):
            return f"Pick a build rank between 1 and {len(ctx.last_build_results)}."

        build = ctx.last_build_results[rank - 1]
        await refresh_profile(ctx)
        char = character_by_class(ctx, ctx.last_build_class)
        if char is None:
            return f"No {ctx.last_build_class} character found."

        report: list[str] = []
        to_equip: list[str] = []
        for piece in build.pieces:
            entry = ctx.item_index.get(piece.instance_id)
            if entry is None:
                report.append(f"{piece.name}: no longer found in inventory — skipped.")
                continue
            if entry.location != char.character_id:
                move = await transfer_item.ainvoke(
                    {"instance_id": piece.instance_id, "destination": char.class_name}
                )
                report.append(move)
                if "moved" not in move:
                    continue
            to_equip.append(piece.instance_id)

        if to_equip:
            results = await ctx.service.equip_items(
                to_equip, char.character_id, ctx.membership_type
            )
            for r in results:
                entry = ctx.item_index.get(r.get("itemInstanceId", ""))
                item_name = entry.name if entry else r.get("itemInstanceId", "?")
                if r.get("equipStatus") == 1:
                    report.append(f"{item_name}: equipped.")
                else:
                    report.append(f"{item_name}: equip failed (code {r.get('equipStatus')}).")
        return "\n".join(report) or "Nothing to equip."

    return [
        get_characters,
        list_inventory,
        list_vault,
        search_item,
        get_item_details,
        transfer_item,
        equip_item,
        list_loadouts,
        equip_loadout,
        snapshot_loadout,
        equip_build,
    ]
