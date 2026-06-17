"""LangChain tools available to the GhostGPT agent.

Tools close over a SessionContext holding the live BungieService, the manifest,
and the per-session item index. Every tool returns a plain string for the LLM.

"Remove" means transfer to the vault — Bungie's API cannot dismantle or delete
items. Equipped items cannot be transferred at all, so they are always skipped.

Node mapping (CLAUDE.md):
  character_retrieval → get_characters
  inventory_retrieval → list_inventory / list_vault / list_postmaster /
                        search_item / inspect_item
  equipment_transfer  → remove_item / remove_all_items / move_item /
                        pull_from_postmaster
  world_state         → weekly_activities / activity_modifiers
"""

import asyncio
import datetime
import difflib
import re
from typing import Any

from langchain_core.tools import tool

from ghostgpt.bungie_service import BungieAPIError
from ghostgpt.config import settings
from ghostgpt.inventory import (
    VAULT,
    CharacterInfo,
    IndexedItem,
    PostmasterItem,
    SessionContext,
    refresh_profile,
)
from ghostgpt.manifest import ITEM_TYPE_ARMOR, ITEM_TYPE_WEAPON

_MAX_LIST_LINES = 120
_FUZZY_CUTOFF = 0.5   # difflib floor when guessing a misheard/mistyped item or class
_PERK_CUTOFF = 0.6    # slightly stricter for perks (more, shorter candidates)

# Bungie signals a full destination either by error code or message text.
_NO_ROOM_CODES = {1642}  # PlatformErrorCodes.DestinyNoRoomInDestination
_NO_ROOM_HINTS = ("no room", "no spaces", "no space")

# Words that mean "the guardian I'm currently playing" / "every character".
_ACTIVE_ALIASES = {
    "me", "current", "active", "self", "mine", "my guardian", "current guardian",
    "this one", "this guardian", "this character",
}
_ALL_ALIASES = {
    "all", "everyone", "everywhere", "all characters", "all guardians",
    "every character", "all my characters", "all my guardians",
}

_CATEGORY_TYPES: dict[str, set[int]] = {
    "armor": {ITEM_TYPE_ARMOR},
    "weapon": {ITEM_TYPE_WEAPON},
    "weapons": {ITEM_TYPE_WEAPON},
    "all": {ITEM_TYPE_ARMOR, ITEM_TYPE_WEAPON},
}


def _fuzzy_resolve(query: str, names: list[str]) -> str | None:
    """Match a (possibly mistyped/voice-transcribed) query to one of `names`.
    Tiers: exact → substring → closest fuzzy match. Returns the canonical name."""
    term = query.strip().casefold()
    if not term:
        return None
    norm_to_name: dict[str, str] = {}
    for name in names:
        norm_to_name.setdefault(name.casefold(), name)

    if term in norm_to_name:
        return norm_to_name[term]

    substrings = [norm for norm in norm_to_name if term in norm or norm in term]
    if len(substrings) == 1:
        return norm_to_name[substrings[0]]

    pool = substrings or list(norm_to_name)
    best = difflib.get_close_matches(term, pool, n=1, cutoff=_FUZZY_CUTOFF)
    return norm_to_name[best[0]] if best else None


def _resolve_item_name(ctx: SessionContext, query: str) -> str | None:
    """Best-effort match of a query to an item the Guardian owns (weapons and
    armor alike)."""
    return _fuzzy_resolve(query, [entry.name for entry in ctx.item_index.values()])


def _active_character(ctx: SessionContext) -> CharacterInfo | None:
    """The guardian the user is currently playing (most recently played)."""
    return ctx.characters.get(ctx.active_character_id)


def _resolve_class(ctx: SessionContext, query: str) -> CharacterInfo | None:
    """Resolve a class reference to one of the Guardian's characters. Handles
    "me"/"current" (the active guardian), then fuzzy class names ("titn" → titan):
    exact → substring → closest fuzzy match."""
    q = query.strip().casefold()
    if not q:
        return None
    if q in _ACTIVE_ALIASES:
        return _active_character(ctx)
    by_name = {c.class_name: c for c in ctx.characters.values()}
    if q in by_name:
        return by_name[q]
    subs = [name for name in by_name if q in name or name in q]
    if len(subs) == 1:
        return by_name[subs[0]]
    best = difflib.get_close_matches(q, list(by_name), n=1, cutoff=_FUZZY_CUTOFF)
    return by_name[best[0]] if best else None


def _scope_characters(ctx: SessionContext, character_class: str) -> tuple[set[str], str] | str:
    """Resolve a character-scope argument to (character_ids, label). Empty = the
    current guardian; "all"/"everywhere" = every character; else a fuzzy class.
    Returns an error string if it can't be resolved."""
    scope = character_class.strip().casefold()
    if scope in _ALL_ALIASES:
        return {c.character_id for c in ctx.characters.values()}, "all your characters"
    if not scope:
        char = _active_character(ctx)
        if char is None:
            return "I can't tell which guardian you're on. Name a class, or say 'all characters'."
        return {char.character_id}, f"your current {char.class_name.title()}"
    char = _resolve_class(ctx, character_class)
    if char is None:
        return f"No character matching '{character_class}' found."
    return {char.character_id}, f"your {char.class_name.title()}"


def _clean_desc(text: str) -> str:
    """Strip Bungie's dynamic templating tokens (e.g. '{var:123}') for readability."""
    return re.sub(r"\s*\{var:\d+\}\s*", " ", text).strip()


def _reset_countdown(end_dates: list[str]) -> str:
    """Human 'reset in Xd Yh' line from the soonest future milestone end date."""
    now = datetime.datetime.now(datetime.timezone.utc)
    future: list[datetime.datetime] = []
    for raw in end_dates:
        try:
            dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt > now:
            future.append(dt)
    if not future:
        return ""
    nxt = min(future)
    delta = nxt - now
    return (
        f"Weekly reset in {delta.days}d {delta.seconds // 3600}h "
        f"({nxt:%a %b %d, %H:%M UTC})."
    )


def _weekly_modifiers_by_name(
    ctx: SessionContext, data: dict[str, Any]
) -> dict[str, set[int]]:
    """Map each named weekly activity to the union of its modifier hashes."""
    by_name: dict[str, set[int]] = {}
    for milestone_hash, milestone in data.items():
        activities = milestone.get("activities") or []
        if not activities:
            continue
        name = ctx.manifest.milestone_name(int(milestone_hash))
        if name.startswith("["):  # unresolved hash — skip
            continue
        mods = by_name.setdefault(name, set())
        for activity in activities:
            mods.update(activity.get("modifierHashes") or [])
    return by_name


def _perk_matches(perk_term: str, perks: list[str]) -> bool:
    """True if a (possibly garbled) perk query matches any socketed perk name,
    by substring or fuzzy similarity."""
    if not perk_term:
        return True
    if any(perk_term in p for p in perks):
        return True
    return bool(difflib.get_close_matches(perk_term, perks, n=1, cutoff=_PERK_CUTOFF))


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


def _is_no_room(exc: BungieAPIError) -> bool:
    """Whether a transfer failed because the destination (vault/character) is full."""
    if exc.status in _NO_ROOM_CODES:
        return True
    message = str(exc).casefold()
    return any(hint in message for hint in _NO_ROOM_HINTS)


async def _transfer(
    ctx: SessionContext, entry: IndexedItem, character_id: str, to_vault: bool
) -> None:
    """One TransferItem call, honoring Bungie throttle requests with retry."""
    for attempt in range(settings.transfer_max_retries + 1):
        try:
            await ctx.service.transfer_item(
                entry.item_hash,
                entry.instance_id,
                character_id,
                ctx.membership_type,
                to_vault=to_vault,
            )
            return
        except BungieAPIError as exc:
            if exc.is_throttled and attempt < settings.transfer_max_retries:
                wait = max(exc.throttle_seconds, settings.transfer_delay_seconds) * (attempt + 1)
                await asyncio.sleep(wait)
                continue
            raise


async def _relocate(ctx: SessionContext, entry: IndexedItem, dest: str) -> None:
    """Move one item to `dest` (VAULT or a character_id), routing character →
    character through the vault as Bungie requires. Updates the index in place."""
    if entry.location == dest:
        return
    if dest == VAULT:
        await _transfer(ctx, entry, entry.location, to_vault=True)
        entry.location = VAULT
        return
    # Destination is a character: ensure the item is in the vault, then pull it.
    if entry.location != VAULT:
        await _transfer(ctx, entry, entry.location, to_vault=True)
        entry.location = VAULT
    await _transfer(ctx, entry, dest, to_vault=False)
    entry.location = dest


async def _move_many(
    ctx: SessionContext, entries: list[IndexedItem], dest: str
) -> tuple[list[str], list[str], bool]:
    """Relocate many items to `dest`, pacing between calls to respect rate limits.
    Stops early if the destination fills up. Returns (moved names, failures,
    destination_full)."""
    moved: list[str] = []
    failed: list[str] = []
    paced = False
    for entry in entries:
        if paced:
            await asyncio.sleep(settings.transfer_delay_seconds)
        paced = True
        try:
            await _relocate(ctx, entry, dest)
            entry.equipped = False
            moved.append(entry.name)
        except BungieAPIError as exc:
            if _is_no_room(exc):
                return moved, failed, True
            failed.append(f"{entry.name}: {exc}")
    return moved, failed, False


async def _pull_one(ctx: SessionContext, item: PostmasterItem) -> None:
    """Pull one Postmaster item, honoring Bungie throttle requests with retry."""
    for attempt in range(settings.transfer_max_retries + 1):
        try:
            await ctx.service.pull_from_postmaster(
                item.item_hash,
                item.instance_id,
                item.character_id,
                ctx.membership_type,
                item.quantity,
            )
            return
        except BungieAPIError as exc:
            if exc.is_throttled and attempt < settings.transfer_max_retries:
                wait = max(exc.throttle_seconds, settings.transfer_delay_seconds) * (attempt + 1)
                await asyncio.sleep(wait)
                continue
            raise


async def _pull_many(
    ctx: SessionContext, items: list[PostmasterItem]
) -> tuple[list[str], list[str], bool]:
    """Pull many Postmaster items, paced. A full destination bucket fails just that
    item (others may have room), so we keep going. Returns (pulled, failures,
    any_bucket_full)."""
    pulled: list[str] = []
    failed: list[str] = []
    any_full = False
    paced = False
    for item in items:
        if paced:
            await asyncio.sleep(settings.transfer_delay_seconds)
        paced = True
        try:
            await _pull_one(ctx, item)
            pulled.append(item.name)
        except BungieAPIError as exc:
            if _is_no_room(exc):
                any_full = True
                failed.append(f"{item.name}: that inventory slot is full")
            else:
                failed.append(f"{item.name}: {exc}")
    return pulled, failed, any_full


def create_tools(ctx: SessionContext) -> list[Any]:
    @tool
    async def get_characters() -> str:
        """List the Guardian's characters: class, power level, and character IDs.
        Marks which one is current (the guardian being played right now)."""
        await refresh_profile(ctx)
        lines = [
            f"{c.class_name.title()} — power {c.light} — id:{c.character_id}"
            + (" (current)" if c.character_id == ctx.active_character_id else "")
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
        target_id = ""
        if character_class.strip():
            char = _resolve_class(ctx, character_class)
            if char is None:
                return f"No character matching '{character_class}' found."
            target_id = char.character_id
        lines: list[str] = []
        for char in ctx.characters.values():
            if target_id and char.character_id != target_id:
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
    async def remove_item(name: str = "", perk: str = "", instance_id: str = "") -> str:
        """Remove items to the vault. Pass `instance_id` (from inspect_item /
        search_item) to remove exactly ONE specific copy. Otherwise pass `name`
        (typo/voice tolerant) to move EVERY copy with that name — "Fatebringer"
        removes all Fatebringers; add `perk` (e.g. "explosive payload") to narrow.
        Items already in the vault are left alone; equipped items are skipped
        (Bungie can't transfer equipped gear)."""
        await refresh_profile(ctx)

        if instance_id.strip():
            entry = ctx.item_index.get(instance_id.strip())
            if entry is None:
                return f"No item with id:{instance_id}. Use search_item or inspect_item first."
            if entry.location == VAULT:
                return f"{entry.name} is already in the vault."
            if entry.equipped:
                return f"{entry.name} is equipped — equip something else first to move it."
            moved, failed, full = await _move_many(ctx, [entry], VAULT)
            if full:
                return "Your vault is full — free up space and try again."
            if failed:
                return "Failed: " + "; ".join(failed)
            return f"Moved {entry.name} to the vault."

        if not name.strip():
            return "Tell me which item to remove (a name, or an instance_id)."

        perk_term = perk.strip().casefold()

        resolved = _resolve_item_name(ctx, name)
        if resolved is None:
            return f"Couldn't find anything resembling '{name}' on your characters or in the vault."
        guess = "" if resolved.casefold() == name.strip().casefold() else f" (best match for '{name}')"

        matches = [e for e in ctx.item_index.values() if e.name == resolved]
        if perk_term:
            matches = [e for e in matches if _perk_matches(perk_term, e.perks)]
            if not matches:
                return f"Found {resolved}{guess}, but none with a perk matching '{perk}'."

        already_vault = [e for e in matches if e.location == VAULT]
        equipped = [e for e in matches if e.equipped]
        movable = [e for e in matches if e.location != VAULT and not e.equipped]

        parts: list[str] = []
        if movable:
            moved, failed, vault_full = await _move_many(ctx, movable, VAULT)
            if moved:
                parts.append(f"Moved {len(moved)} {resolved}{guess} to the vault.")
            if failed:
                parts.append("Failed: " + "; ".join(failed))
            if vault_full:
                parts.append("Your vault is full — free up space and try again.")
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
        """Move every item of a category from a character to the vault and execute
        immediately. `category` is "armor", "weapons", or "all". `character_class`
        scopes it: empty = your CURRENT guardian (default); "titan"/"hunter"/
        "warlock" (fuzzy) = that one; "all"/"everywhere" = every character.
        Equipped items are always skipped (Bungie can't transfer equipped gear)."""
        cat = category.strip().casefold()
        wanted_types = _CATEGORY_TYPES.get(cat)
        if wanted_types is None:
            return "category must be 'armor', 'weapons', or 'all'."

        await refresh_profile(ctx)

        scoped = _scope_characters(ctx, character_class)
        if isinstance(scoped, str):
            return scoped
        locations, scope_label = scoped

        candidates = [
            e
            for e in ctx.item_index.values()
            if e.location in locations and not e.equipped and e.item_type in wanted_types
        ]
        if not candidates:
            return f"No unequipped {cat} items found on {scope_label} to move."

        candidates.sort(key=lambda e: e.name)
        moved, failed, vault_full = await _move_many(ctx, candidates, VAULT)
        parts = [f"Moved {len(moved)} {cat} item(s) from {scope_label} to the vault."]
        if failed:
            parts.append(f"{len(failed)} failed: " + "; ".join(failed))
        if vault_full:
            parts.append("Your vault filled up before finishing — free up space and try again.")
        return " ".join(parts)

    @tool
    async def inspect_item(name: str) -> str:
        """List every copy of an item the Guardian owns, each with its instance id,
        location, and FULL perk/plug list (both columns). Use this to pinpoint the
        exact roll a user described by several perks, then act on the chosen
        instance id with move_item or remove_item (pass instance_id)."""
        await refresh_profile(ctx)
        resolved = _resolve_item_name(ctx, name)
        if resolved is None:
            return f"Couldn't find anything resembling '{name}' on your characters or in the vault."

        entries = [e for e in ctx.item_index.values() if e.name == resolved]
        entries.sort(key=lambda e: (e.location, e.instance_id))
        plural = "copy" if len(entries) == 1 else "copies"
        lines = [f"{resolved} — {len(entries)} {plural}:"]
        for e in entries:
            loc = _location_label(ctx, e.location) + (" [EQUIPPED]" if e.equipped else "")
            perks = ", ".join(e.perks) if e.perks else "no perk data"
            lines.append(f"  id:{e.instance_id} — {loc} — perks: {perks}")
        return "\n".join(lines)

    @tool
    async def move_item(
        destination: str = "", name: str = "", perk: str = "", instance_id: str = ""
    ) -> str:
        """Move ONE item to a character or the vault — use this to bring a specific
        weapon/armor piece to a Guardian. `destination` is "titan", "hunter",
        "warlock" (fuzzy), "vault", or "me"/empty for the CURRENT guardian (the one
        being played). To move a precisely identified roll, first call inspect_item
        and pass its `instance_id`. Otherwise pass `name` (typo/voice tolerant) with
        an optional `perk`, and the single best-matching copy is moved.
        Character→character routes through the vault; equipped items can't be moved."""
        await refresh_profile(ctx)

        dest_raw = destination.strip().casefold()
        if dest_raw == "vault":
            dest_id, dest_label = VAULT, "the vault"
        elif not dest_raw:
            target = _active_character(ctx)
            if target is None:
                return "I can't tell which guardian you're on. Name a class (titan/hunter/warlock)."
            dest_id, dest_label = target.character_id, f"your {target.class_name.title()}"
        else:
            target = _resolve_class(ctx, destination)
            if target is None:
                return f"No destination matching '{destination}'. Try titan, hunter, warlock, or vault."
            dest_id, dest_label = target.character_id, f"your {target.class_name.title()}"

        if instance_id.strip():
            chosen = ctx.item_index.get(instance_id.strip())
            if chosen is None:
                return f"No item with id:{instance_id}. Use inspect_item or search_item first."
            guess = ""
        else:
            if not name.strip():
                return "Tell me which item to move (a name, or an instance_id)."
            resolved = _resolve_item_name(ctx, name)
            if resolved is None:
                return f"Couldn't find anything resembling '{name}' on your characters or in the vault."
            guess = "" if resolved.casefold() == name.strip().casefold() else f" (best match for '{name}')"
            perk_term = perk.strip().casefold()
            candidates = [e for e in ctx.item_index.values() if e.name == resolved]
            if perk_term:
                candidates = [e for e in candidates if _perk_matches(perk_term, e.perks)]
                if not candidates:
                    return f"Found {resolved}{guess}, but none with a perk matching '{perk}'."
            movable = [e for e in candidates if not e.equipped and e.location != dest_id]
            if not movable:
                if any(e.location == dest_id for e in candidates):
                    return f"{resolved}{guess} is already on {dest_label}."
                if all(e.equipped for e in candidates):
                    return f"The only {resolved}{guess} is equipped — equip something else first."
                return f"No movable {resolved}{guess} found."
            # Prefer a vault copy (fewer hops); deterministic by instance id.
            movable.sort(key=lambda e: (e.location != VAULT, e.instance_id))
            chosen = movable[0]

        if chosen.equipped:
            return f"{chosen.name} is equipped — equip something else first to move it."
        if chosen.location == dest_id:
            return f"{chosen.name} is already on {dest_label}."

        _moved, failed, full = await _move_many(ctx, [chosen], dest_id)
        if full:
            return f"{dest_label[0].upper() + dest_label[1:]} is full — free up space and try again."
        if failed:
            return "Failed: " + "; ".join(failed)
        return f"Moved {chosen.name}{guess} to {dest_label}."

    @tool
    async def list_postmaster(character_class: str = "") -> str:
        """List what's waiting in the Postmaster (lost/earned items). `character_class`
        is empty for the CURRENT guardian (default), a class name, or "all"."""
        await refresh_profile(ctx)
        scoped = _scope_characters(ctx, character_class)
        if isinstance(scoped, str):
            return scoped
        char_ids, scope_label = scoped

        items = [p for p in ctx.postmaster if p.character_id in char_ids]
        if not items:
            return f"The Postmaster is empty on {scope_label}."
        items.sort(key=lambda p: (p.character_id, p.name))
        lines = [f"Postmaster — {scope_label} ({len(items)} item(s)):"]
        for p in items:
            tier = f" ({p.tier_name})" if p.tier_name == "Exotic" else ""
            qty = f" x{p.quantity}" if p.quantity > 1 else ""
            where = _location_label(ctx, p.character_id)
            ident = f" — id:{p.instance_id}" if p.instance_id else ""
            lines.append(f"  {p.name}{tier}{qty} — {p.item_type_name} — {where}{ident}")
        return "\n".join(lines)

    @tool
    async def pull_from_postmaster(
        name: str = "", character_class: str = "", instance_id: str = ""
    ) -> str:
        """Pull items out of the Postmaster onto a character. `character_class` is
        empty for the CURRENT guardian (default), a class name, or "all". With no
        `name` and no `instance_id`, pulls EVERYTHING; pass `name` (typo/voice
        tolerant) to pull matching items, or `instance_id` for one specific item.
        If the destination inventory is full, Bungie refuses that item."""
        await refresh_profile(ctx)
        scoped = _scope_characters(ctx, character_class)
        if isinstance(scoped, str):
            return scoped
        char_ids, scope_label = scoped

        items = [p for p in ctx.postmaster if p.character_id in char_ids]
        if not items:
            return f"The Postmaster is empty on {scope_label}."

        guess = ""
        if instance_id.strip():
            items = [p for p in items if p.instance_id == instance_id.strip()]
            if not items:
                return f"No Postmaster item with id:{instance_id} on {scope_label}."
        elif name.strip():
            resolved = _fuzzy_resolve(name, [p.name for p in items])
            if resolved is None:
                return f"No Postmaster item resembling '{name}' on {scope_label}."
            guess = "" if resolved.casefold() == name.strip().casefold() else f" (best match for '{name}')"
            items = [p for p in items if p.name == resolved]

        pulled, failed, any_full = await _pull_many(ctx, items)
        parts: list[str] = []
        if pulled:
            parts.append(f"Pulled {len(pulled)} item(s) from {scope_label}'s Postmaster{guess}.")
        if failed:
            parts.append("Failed: " + "; ".join(failed))
        if any_full:
            parts.append("Some slots were full — make room and pull the rest.")
        return " ".join(parts) or "Nothing to pull."

    @tool
    async def weekly_activities() -> str:
        """This week's featured/weekly activities (raids, dungeons, etc.) and time
        until the weekly reset. Public rotation data — reflects the current week."""
        data = await ctx.service.get_public_milestones()
        if not data:
            return "No weekly activity data is available right now."

        names: set[str] = set()
        end_dates: list[str] = []
        for milestone_hash, milestone in data.items():
            if not (milestone.get("activities") or []):
                continue  # engram/quest milestones with no activity
            name = ctx.manifest.milestone_name(int(milestone_hash))
            if name.startswith("["):
                continue
            names.add(name)
            if milestone.get("endDate"):
                end_dates.append(milestone["endDate"])

        if not names:
            return "No featured activities are listed this week."
        lines = ["This week's activities:"]
        lines += [f"  - {n}" for n in sorted(names)]
        reset = _reset_countdown(end_dates)
        if reset:
            lines.append(reset)
        return "\n".join(lines)

    @tool
    async def activity_modifiers(name: str) -> str:
        """Explain the modifiers active on a weekly activity (e.g. a raid) this week.
        Fuzzy-matches the activity name; lists each modifier with its description."""
        data = await ctx.service.get_public_milestones()
        by_name = _weekly_modifiers_by_name(ctx, data)
        if not by_name:
            return "No weekly activities with modifiers are available right now."

        resolved = _fuzzy_resolve(name, list(by_name))
        if resolved is None:
            return (
                f"No weekly activity resembling '{name}'. This week: "
                + ", ".join(sorted(by_name))
            )

        lines = [f"Modifiers on {resolved}:"]
        for modifier_hash in sorted(by_name[resolved]):
            entry = ctx.manifest.modifier(modifier_hash)
            if entry is None or not entry[0]:
                continue
            mod_name, mod_desc = entry
            mod_desc = _clean_desc(mod_desc)
            lines.append(f"  - {mod_name}: {mod_desc}" if mod_desc else f"  - {mod_name}")
        if len(lines) == 1:
            return f"{resolved} has no notable modifiers listed this week."
        return "\n".join(lines)

    return [
        get_characters,
        search_item,
        inspect_item,
        list_inventory,
        list_vault,
        list_postmaster,
        remove_item,
        remove_all_items,
        move_item,
        pull_from_postmaster,
        weekly_activities,
        activity_modifiers,
    ]
