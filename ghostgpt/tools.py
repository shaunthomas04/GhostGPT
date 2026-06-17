"""LangChain tools available to the GhostGPT agent.

Tools close over a SessionContext holding the live BungieService, the manifest,
and the per-session item index. Every tool returns a plain string for the LLM.

"Remove" means transfer to the vault — Bungie's API cannot dismantle or delete
items. Equipped items cannot be transferred at all, so they are always skipped.

Node mapping (CLAUDE.md):
  character_retrieval → get_characters
  inventory_retrieval → list_inventory / list_vault / search_item
  equipment_transfer  → remove_item / remove_all_items
"""

import asyncio
import difflib
from typing import Any

from langchain_core.tools import tool

from ghostgpt.bungie_service import BungieAPIError
from ghostgpt.config import settings
from ghostgpt.inventory import (
    VAULT,
    IndexedItem,
    SessionContext,
    character_by_class,
    refresh_profile,
)
from ghostgpt.manifest import ITEM_TYPE_ARMOR, ITEM_TYPE_WEAPON

_MAX_LIST_LINES = 120
_FUZZY_CUTOFF = 0.5  # difflib ratio floor when guessing a misheard/mistyped name

_CATEGORY_TYPES: dict[str, set[int]] = {
    "armor": {ITEM_TYPE_ARMOR},
    "weapon": {ITEM_TYPE_WEAPON},
    "weapons": {ITEM_TYPE_WEAPON},
    "all": {ITEM_TYPE_ARMOR, ITEM_TYPE_WEAPON},
}


def _resolve_item_name(ctx: SessionContext, query: str) -> str | None:
    """Best-effort match of a (possibly mistyped or voice-transcribed) query to an
    item the Guardian actually owns. Tiers: exact name → substring → closest fuzzy
    match. Returns the canonical owned name, or None if nothing is close."""
    term = query.strip().casefold()
    if not term:
        return None
    norm_to_name: dict[str, str] = {}
    for entry in ctx.item_index.values():
        norm_to_name.setdefault(entry.name.casefold(), entry.name)

    if term in norm_to_name:
        return norm_to_name[term]

    substrings = [norm for norm in norm_to_name if term in norm or norm in term]
    if len(substrings) == 1:
        return norm_to_name[substrings[0]]

    pool = substrings or list(norm_to_name)
    best = difflib.get_close_matches(term, pool, n=1, cutoff=_FUZZY_CUTOFF)
    return norm_to_name[best[0]] if best else None


def _location_label(ctx: SessionContext, location: str) -> str:
    if location == VAULT:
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


async def _transfer_to_vault(ctx: SessionContext, entry: IndexedItem) -> None:
    """Move one item to the vault, honoring Bungie throttle requests with retry."""
    for attempt in range(settings.transfer_max_retries + 1):
        try:
            await ctx.service.transfer_item(
                entry.item_hash,
                entry.instance_id,
                entry.location,
                ctx.membership_type,
                to_vault=True,
            )
            return
        except BungieAPIError as exc:
            if exc.is_throttled and attempt < settings.transfer_max_retries:
                wait = max(exc.throttle_seconds, settings.transfer_delay_seconds) * (attempt + 1)
                await asyncio.sleep(wait)
                continue
            raise


async def _move_many_to_vault(
    ctx: SessionContext, entries: list[IndexedItem]
) -> tuple[list[str], list[str]]:
    """Transfer many items to the vault, pacing between calls to respect rate
    limits. Returns (moved names, "name: reason" failures)."""
    moved: list[str] = []
    failed: list[str] = []
    for i, entry in enumerate(entries):
        if i > 0:
            await asyncio.sleep(settings.transfer_delay_seconds)
        try:
            await _transfer_to_vault(ctx, entry)
            entry.location = VAULT
            entry.equipped = False
            moved.append(entry.name)
        except BungieAPIError as exc:
            failed.append(f"{entry.name}: {exc}")
    return moved, failed


def create_tools(ctx: SessionContext) -> list[Any]:
    @tool
    async def get_characters() -> str:
        """List the Guardian's characters: class, power level, and character IDs."""
        await refresh_profile(ctx)
        lines = [
            f"{c.class_name.title()} — power {c.light} — id:{c.character_id}"
            for c in ctx.characters.values()
        ]
        return "\n".join(lines) or "No characters found."

    @tool
    async def search_item(name: str) -> str:
        """Find an item anywhere (characters or vault) by name. Partial,
        case-insensitive match. Returns each match's exact name, location, and
        instance id. Use this to confirm an item's exact name before removing it."""
        await refresh_profile(ctx)
        term = name.strip().casefold()
        matches = [e for e in ctx.item_index.values() if term in e.name.casefold()]
        if not matches:
            return f"No item matching '{name}' found on any character or in the vault."
        matches.sort(key=lambda e: (e.name, e.location))
        return "\n".join(_item_line(ctx, e) for e in matches[:50])

    @tool
    async def list_inventory(character_class: str = "", filter_term: str = "") -> str:
        """List items on characters (equipped and unequipped). Optionally limit to one
        class ("titan"/"hunter"/"warlock") and/or filter by a term matched against
        item name or type. Without a filter, only weapons and armor are shown."""
        await refresh_profile(ctx)
        term = filter_term.strip().casefold()
        wanted = character_class.strip().casefold()
        lines: list[str] = []
        for char in ctx.characters.values():
            if wanted and char.class_name != wanted:
                continue
            entries = [e for e in ctx.item_index.values() if e.location == char.character_id]
            if term:
                entries = [
                    e for e in entries
                    if term in e.name.casefold() or term in e.item_type_name.casefold()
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
        type. The vault is large — always prefer a filter term."""
        await refresh_profile(ctx)
        term = filter_term.strip().casefold()
        entries = [e for e in ctx.item_index.values() if e.location == VAULT]
        if term:
            entries = [
                e for e in entries
                if term in e.name.casefold() or term in e.item_type_name.casefold()
            ]
        entries.sort(key=lambda e: (e.item_type_name, e.name))
        lines = [f"  {_item_line(ctx, e)}" for e in entries[:_MAX_LIST_LINES]]
        if len(entries) > _MAX_LIST_LINES:
            lines.append(f"  ...and {len(entries) - _MAX_LIST_LINES} more. Narrow the filter.")
        if not entries:
            return "No matching vault items."
        return f"Vault ({len(entries)} matching items):\n" + "\n".join(lines)

    @tool
    async def remove_item(name: str, perk: str = "") -> str:
        """Remove an item by name — i.e. move it from a character to the vault.
        Pass your best guess of the name; matching is tolerant of typos and
        voice-to-text errors and resolves to the closest item the Guardian owns.
        It then moves EVERY item with that name, so "Fatebringer" removes all
        Fatebringers. If `perk` is given (e.g. "explosive payload"), only items
        with a matching socketed perk are moved. Items already in the vault are
        left alone; equipped items are skipped (Bungie can't transfer equipped
        gear)."""
        await refresh_profile(ctx)
        perk_term = perk.strip().casefold()

        resolved = _resolve_item_name(ctx, name)
        if resolved is None:
            return f"Couldn't find anything resembling '{name}' on your characters or in the vault."
        guess = "" if resolved.casefold() == name.strip().casefold() else f" (best match for '{name}')"

        matches = [e for e in ctx.item_index.values() if e.name == resolved]
        if perk_term:
            matches = [e for e in matches if any(perk_term in p for p in e.perks)]
            if not matches:
                return f"Found {resolved}{guess}, but none with a perk matching '{perk}'."

        already_vault = [e for e in matches if e.location == VAULT]
        equipped = [e for e in matches if e.equipped]
        movable = [e for e in matches if e.location != VAULT and not e.equipped]

        parts: list[str] = []
        if movable:
            moved, failed = await _move_many_to_vault(ctx, movable)
            if moved:
                parts.append(f"Moved {len(moved)} {resolved}{guess} to the vault.")
            if failed:
                parts.append("Failed: " + "; ".join(failed))
        if equipped:
            parts.append(
                f"Skipped {len(equipped)} equipped {resolved} (equip something else first to move "
                f"{'them' if len(equipped) > 1 else 'it'})."
            )
        if already_vault and not movable:
            parts.append(f"{resolved}{guess}: already in the vault ({len(already_vault)}).")
        return " ".join(parts) or "Nothing to move."

    @tool
    async def remove_all_items(category: str, character_class: str = "") -> str:
        """Move every item of a category from your characters to the vault and
        execute immediately. `category` is "armor", "weapons", or "all".
        Optionally scope to one class with `character_class`; default is all
        characters. Equipped items are always skipped (Bungie can't transfer
        equipped gear)."""
        cat = category.strip().casefold()
        wanted_types = _CATEGORY_TYPES.get(cat)
        if wanted_types is None:
            return "category must be 'armor', 'weapons', or 'all'."

        await refresh_profile(ctx)

        if character_class:
            char = character_by_class(ctx, character_class)
            if char is None:
                return f"No {character_class} character found."
            locations = {char.character_id}
            scope_label = f"your {char.class_name.title()}"
        else:
            locations = {c.character_id for c in ctx.characters.values()}
            scope_label = "your characters"

        candidates = [
            e
            for e in ctx.item_index.values()
            if e.location in locations and not e.equipped and e.item_type in wanted_types
        ]
        if not candidates:
            return f"No unequipped {cat} items found on {scope_label} to move."

        candidates.sort(key=lambda e: e.name)
        moved, failed = await _move_many_to_vault(ctx, candidates)
        parts = [f"Moved {len(moved)} {cat} item(s) from {scope_label} to the vault."]
        if failed:
            parts.append(f"{len(failed)} failed: " + "; ".join(failed))
        return " ".join(parts)

    return [
        get_characters,
        search_item,
        list_inventory,
        list_vault,
        remove_item,
        remove_all_items,
    ]
