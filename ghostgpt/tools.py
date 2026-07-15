"""LangChain tools available to the GhostGPT agent.

Tools close over a SessionContext holding the live BungieService, the manifest,
and the per-session item index. Inventory/transfer tools return a plain string for
the LLM. The activity-lookup (player-scouting) tools instead return a JSON string —
a `ghostgpt.scouting_schemas` model carrying structured fields plus a `summary`
(the natural-language text). The agent surfaces that JSON to the caller verbatim
(see `ghostgpt.agent`), so the UI can render raid / PvP / Nightfall / etc. components
from a typed contract instead of parsing prose.

"Remove" means transfer to the vault — Bungie's API cannot dismantle or delete
items. Equipped items cannot be transferred at all, so they are always skipped.

Node mapping (CLAUDE.md):
  character_retrieval → get_characters
  inventory_retrieval → list_inventory / list_vault / list_postmaster /
                        search_item / inspect_item
  weapon_knowledge    → god_roll (light.gg community god-roll link)
  equipment_transfer  → remove_item / remove_all_items / move_item /
                        pull_from_postmaster
  player_scouting     → scout_players / analyze_player / raid_report /
                        dungeon_report / trials_report / activity_report /
                        rank_players
"""

import asyncio
import difflib
import re
from dataclasses import replace
from typing import Any, Literal

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from ghostgpt.build_engine.armor_adapter import (
    armor_pieces_from_profile,
    artifice_socket_info,
    equipped_exotic_armor,
    tuning_socket_options,
)
from ghostgpt.build_engine.optimizer import (
    BuildEngineError,
    BuildResult,
    StatOptimizationRequest,
    optimize,
)
from ghostgpt.build_engine.armor import ArmorPiece, slot_for_bucket
from ghostgpt.build_engine.mods import (
    artifice_plug_hashes,
    cosmetics_in_sockets,
    functional_mods_in_sockets,
    stat_mod_plug_hashes,
    stat_mod_socket_index,
    tuning_plug_hashes,
)
from ghostgpt.build_engine.stat_calculator import (
    STAT_NAMES,
    best_affordable_mod,
    stat_mod_cost,
)
from ghostgpt.bungie_service import (
    COMPONENT_CHARACTER_ACTIVITIES,
    COMPONENT_CHARACTER_EQUIPMENT,
    COMPONENT_CHARACTER_INVENTORIES,
    COMPONENT_CHARACTERS,
    COMPONENT_ITEM_SOCKETS,
    COMPONENT_METRICS,
    COMPONENT_PROFILE_INVENTORY,
    COMPONENT_STRING_VARIABLES,
    BungieAPIError,
)
from ghostgpt.config import settings
from ghostgpt.inventory import (
    VAULT,
    CharacterInfo,
    IndexedItem,
    PostmasterItem,
    SessionContext,
    refresh_profile,
)
from ghostgpt.manifest import ITEM_TYPE_ARMOR, ITEM_TYPE_WEAPON, TIER_NAMES
from ghostgpt.scouting_schemas import (
    ActivityResponse,
    ClearEntry,
    ClearReportResponse,
    CrucibleResponse,
    FullClearStatus,
    GambitResponse,
    LookupNotice,
    NightfallResponse,
    NightfallScore,
    NoticeStatus,
    PlayerAnalysisResponse,
    PlayerRankingResponse,
    PvPModeResponse,
    RankingEntry,
    ScoutParticipant,
    ScoutResponse,
    TrialsResponse,
    WeeklyActivityInfo,
    WeeklyModifierInfo,
    WeeklyResponse,
    WeeklyTierInfo,
)
from ghostgpt.weekly import highlight_modifiers, parse_weekly
from ghostgpt.scouting import (
    COMPETITIVE_MODE,
    GAMBIT_MODE,
    IRON_BANNER_MODE,
    ORDINALS,
    ClearReport,
    CrucibleReport,
    GambitReport,
    NightfallReport,
    Participant,
    PlayerExperience,
    ScoutedActivity,
    TrialsReport,
    aggregate_pvp_history,
    best_membership,
    build_clear_report,
    build_nightfall_report,
    build_trials_report,
    collect_cleared_instances,
    read_flawless,
    read_opponents_defeated,
    count_activity_completions,
    is_fireteam_request,
    parse_bungie_name,
    parse_competitive,
    parse_crucible,
    parse_experience,
    parse_gambit,
    parse_iron_banner,
    parse_pgcr,
    ranking_kind,
    participant_from_membership,
    pgcr_duration_seconds,
    pgcr_is_full_clear,
    rate_experience,
    resolve_mode,
)

_MAX_LIST_LINES = 120
_FUZZY_CUTOFF = 0.5   # difflib floor when guessing a misheard/mistyped item or class
_PERK_CUTOFF = 0.6    # slightly stricter for perks (more, shorter candidates)

# A weapon's light.gg database page — where the community-voted god rolls live.
_LIGHT_GG_ITEM_URL = "https://www.light.gg/db/items/{item_hash}"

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


def _weapon_family(name: str) -> str:
    """A weapon's family name with any variant suffix dropped — "The Messenger
    (Adept)" -> "the messenger" — so Adept/Timelost/Harrowed flavors group with
    their base weapon."""
    return name.split(" (")[0].strip().casefold()


# ── Stat-optimization parsing/formatting (build engine tool) ──────────────────


# The six Armor 3.0 stats as a literal, so the LLM's tool-call is schema-constrained to
# valid names (this list must match STAT_NAMES).
StatName = Literal["weapons", "health", "class", "grenade", "super", "melee"]


class StatGoal(BaseModel):
    """One ordered stat goal for optimize_stats: reach `value` on `stat`."""

    stat: StatName = Field(description="Which of the six armor stats to aim for.")
    value: int = Field(ge=0, le=200, description="Goal value to reach; use 200 to maximize.")


def _goal_pairs(targets: "list[StatGoal] | None") -> tuple[tuple[str, int], ...]:
    """Normalize the tool's structured targets to the engine's ((stat, value), ...),
    preserving priority order. Tolerates plain dicts as well as StatGoal instances."""
    out: list[tuple[str, int]] = []
    for goal in targets or []:
        if isinstance(goal, StatGoal):
            out.append((goal.stat, goal.value))
        elif isinstance(goal, dict):
            stat = str(goal.get("stat", "")).strip().casefold()
            value = goal.get("value")
            if stat in STAT_NAMES and isinstance(value, (int, float)) and not isinstance(value, bool):
                out.append((stat, max(0, min(200, int(value)))))
    return tuple(out)


def _resolve_armor_sets(
    requested: list[str], owned: dict[str, int]
) -> tuple[tuple[int, ...], list[str]]:
    """Fuzzy-match the user's set names against the sets they own pieces of
    (`owned`: canonical set name -> set hash). Returns (matched hashes in request
    order, unmatched names). Duplicate matches collapse to one."""
    hashes: list[int] = []
    unmatched: list[str] = []
    for name in requested:
        match = _fuzzy_resolve(name, list(owned))
        if match is None:
            unmatched.append(name)
        elif owned[match] not in hashes:
            hashes.append(owned[match])
    return tuple(hashes), unmatched


def _set_summary(
    build: BuildResult,
    set_names: dict[int, str],
    set_perks: dict[int, tuple[tuple[int, str, str], ...]] | None = None,
) -> str:
    """Describe how much of each requested set the build achieved, which bonus tiers
    that activates, and WHAT each bonus perk does (so the agent can explain them to
    the player) — including the graceful shortfall wording."""
    if not build.set_counts:
        return ""
    per_set_goal = 4 if len(build.set_counts) == 1 else 2
    lines = []
    for set_hash, count in build.set_counts:
        name = set_names.get(set_hash, f"[{set_hash}]")
        bonus = (
            "4-piece bonus active" if count >= 4
            else "2-piece bonus active" if count >= 2
            else "no set bonus"
        )
        note = f" — aimed for {per_set_goal}, this is the most your armor allows" if count < per_set_goal else ""
        line = f"{name} ×{count} ({bonus}{note})"
        for required, perk_name, description in (set_perks or {}).get(set_hash, ()):
            status = "active" if count >= required else "NOT active"
            line += f"\n  {required}-piece [{status}] {perk_name}: {description}"
        lines.append(line)
    return "Set pieces: " + "; ".join(lines)


def _format_equipped(
    class_name: str,
    locked_name: str,
    build: BuildResult,
    equipped: list[str],
    equip_problems: list[str],
    applied: list[str],
    problems: list[str],
    already: list[str] | None = None,
    set_summary: str = "",
) -> str:
    """Report the optimization plus what was equipped and what mods/look actually landed
    (confirmed by the reconciliation read)."""
    stats = build.stats.as_dict()
    stat_str = ", ".join(f"{name} {stats[name]}" for name in STAT_NAMES)
    lines = [
        f"Optimized your {class_name.title()} stats (kept {locked_name} equipped), "
        "equipped the best set, and carried over your mods and look.",
        f"Target stats: {stat_str} (total {build.stats.total()}).",
        # The engine only sees armor — subclass configuration is invisible to it.
        "Note: these numbers count armor, mods, and masterworks only — subclass "
        "aspects and fragments that modify stats aren't factored in, so in-game "
        "totals can differ.",
    ]
    if set_summary:
        lines.append(set_summary)
    lines += [
        f"Equipped: {', '.join(equipped) if equipped else 'no armor changes were needed'}.",
        f"Applied ({len(applied)}): {', '.join(applied) if applied else 'nothing new'}.",
    ]
    if already:
        lines.append(
            f"Already in place ({len(already)}): " + ", ".join(already) + "."
        )
    issues = equip_problems + problems
    if issues:
        lines.append(f"Couldn't apply ({len(issues)}): " + "; ".join(issues) + ".")
    # Legacy pieces with a still-locked artifice socket: upgrading is an in-game
    # material spend the API can't do, but it's a free +3 the player is leaving
    # on the table — worth telling them.
    upgradable = [p.name for p in build.pieces if p.artifice_locked]
    if upgradable:
        lines.append(
            f"Tip: {', '.join(upgradable)} still has a locked artifice socket — "
            "upgrade it in-game to unlock a free +3 stat for future optimizations."
        )
    return "\n".join(lines)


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


def _retryable_write(exc: BungieAPIError) -> bool:
    """Whether a failed write is worth retrying: Bungie throttles, and transient
    network errors (status 0 — the service layer's marker for a transport error or
    timeout). If a timed-out write actually LANDED server-side, the retry just fails
    with a state error ("item not there" / "already equipped"), which surfaces as a
    per-item problem instead of aborting the whole run — the reconcile/report steps
    keep the outcome honest either way."""
    return exc.is_throttled or exc.status == 0


async def _transfer(
    ctx: SessionContext, entry: IndexedItem, character_id: str, to_vault: bool
) -> None:
    """One TransferItem call, retrying throttles and transient network errors."""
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
            if _retryable_write(exc) and attempt < settings.transfer_max_retries:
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


async def _equip_set(ctx: SessionContext, instance_ids: list[str], character_id: str) -> dict:
    """Equip a set of items on a character in one EquipItems call, retrying throttles
    and transient network errors (EquipItems is idempotent — re-equipping an already
    equipped set is harmless). Returns Bungie's equip result."""
    for attempt in range(settings.transfer_max_retries + 1):
        try:
            return await ctx.service.equip_items(instance_ids, character_id, ctx.membership_type)
        except BungieAPIError as exc:
            if _retryable_write(exc) and attempt < settings.transfer_max_retries:
                wait = max(exc.throttle_seconds, settings.transfer_delay_seconds) * (attempt + 1)
                await asyncio.sleep(wait)
                continue
            raise
    return {}


async def _equip_build(
    ctx: SessionContext, character_id: str, pieces: list[IndexedItem]
) -> tuple[list[str], list[str]]:
    """Bring `pieces` onto the character (paced, throttle-aware) and equip them as one
    set. Returns (equipped names, problems). A piece that can't be moved (e.g. equipped
    on another character, or no room) is reported and left out of the equip."""
    problems: list[str] = []
    paced = False
    for entry in pieces:
        if entry.location == character_id:
            continue
        if paced:
            await asyncio.sleep(settings.transfer_delay_seconds)
        paced = True
        try:
            await _relocate(ctx, entry, character_id)
        except BungieAPIError as exc:
            reason = "it's equipped elsewhere — equip a replacement there first" if (
                "equip" in str(exc).casefold()
            ) else ("no room on the character" if _is_no_room(exc) else str(exc))
            problems.append(f"{entry.name}: {reason}")

    on_char = [e for e in pieces if e.location == character_id]
    if not on_char:
        return [], problems
    try:
        result = await _equip_set(ctx, [e.instance_id for e in on_char], character_id)
    except BungieAPIError as exc:
        problems.append(f"couldn't equip the set: {exc}")
        return [], problems

    # EquipItems reports per-item status (1 = equipped); flag any that didn't take.
    statuses = {
        str(r.get("itemInstanceId")): r.get("equipStatus", 1)
        for r in result.get("equipResults", [])
    }
    equipped: list[str] = []
    for entry in on_char:
        if statuses.get(entry.instance_id, 1) == 1:
            entry.equipped = True
            equipped.append(entry.name)
        else:
            problems.append(f"{entry.name}: Bungie wouldn't equip it (code {statuses[entry.instance_id]})")
    return equipped, problems


# Socket inserts are slow on Bungie's side and the response often times out even though
# the change lands, so we use a long timeout and verify by re-reading the socket.
_INSERT_TIMEOUT = 120.0
# Bungie "The request to modify an item failed. Refresh the item and try again." — a
# transient stale-item error (also what you get re-inserting a plug that's already there).
_STALE_ITEM = 1679
# Bungie is eventually-consistent: after a write, the item's state is briefly stale, so
# consecutive writes to the SAME piece 1679 and an immediate re-read sees the old plug.
# We pace writes and let the item settle before verifying whether a write landed.
_INSERT_PACE_SECONDS = 1.5
_SETTLE_SECONDS = 2.0
# A freshly transferred+equipped piece stays stale (1679s every socket write) for a while
# — so wait for the whole set to settle before we start socketing anything onto it.
_EQUIP_SETTLE_SECONDS = 10.0


async def _try_insert(
    ctx: SessionContext, instance_id: str, character_id: str, plug_hash: int, socket_index: int
) -> str | None:
    """Fire one socket insert, retrying only the transient stale-item/timeout/throttle
    errors with a plain backoff. We deliberately do NOT re-read the profile between
    attempts — hammering an item with read+write churn keeps it 'in flight' and stale
    (this is what made prior runs flaky). Whether each write actually landed is checked
    once at the end by `_reconcile`, since Bungie's writes are eventually consistent.
    Returns the last Bungie error message (so genuinely failed inserts can be explained
    in the report), or None if an attempt was accepted."""
    error: str | None = None
    for attempt in range(3):
        try:
            await ctx.service.insert_socket_plug_free(
                instance_id, plug_hash, socket_index, character_id, ctx.membership_type,
                timeout=_INSERT_TIMEOUT,
            )
            return None
        except BungieAPIError as exc:
            error = str(exc)
            if not (exc.status in (0, _STALE_ITEM) or exc.is_throttled):
                break  # e.g. "requirements not met" (energy) — retrying won't help
            await asyncio.sleep(_SETTLE_SECONDS * (attempt + 1))
    return error


async def _reconcile(
    ctx: SessionContext, plan: list[tuple[str, int, int, str]]
) -> tuple[list[str], list[str]]:
    """Confirm what actually landed by re-reading the profile and checking each planned
    (item, socket, plug) against the item's real current plug. Bungie's profile is
    eventually consistent, so a single read right after the writes still shows stale
    data — we POLL with growing waits, marking each plan entry applied as soon as the
    profile reflects it, until all are confirmed or we give up. Returns (applied, failed
    labels); failures here are genuine (the plug really isn't socketed).

    The read MUST include the inventory components alongside sockets: Bungie only
    populates itemComponents for items enumerated by an inventory component in the SAME
    request, so a sockets-only read comes back empty and would report every write as
    failed (verified live)."""
    components = [
        COMPONENT_PROFILE_INVENTORY,
        COMPONENT_CHARACTER_INVENTORIES,
        COMPONENT_CHARACTER_EQUIPMENT,
        COMPONENT_ITEM_SOCKETS,
    ]
    pending = list(plan)
    applied: list[str] = []
    for round_num in range(5):
        await asyncio.sleep(_SETTLE_SECONDS * (round_num + 1))  # 2,4,6,8,10s
        try:
            raw = await ctx.service.get_profile(
                ctx.membership_type, ctx.membership_id, components
            )
        except BungieAPIError:
            continue
        data = raw.get("itemComponents", {}).get("sockets", {}).get("data", {})
        still_pending: list[tuple[str, int, int, str]] = []
        for entry in pending:
            instance_id, socket_index, plug_hash, label = entry
            sockets = data.get(instance_id, {}).get("sockets", [])
            if socket_index < len(sockets) and sockets[socket_index].get("plugHash") == plug_hash:
                applied.append(label)
            else:
                still_pending.append(entry)
        pending = still_pending
        if not pending:
            break
    return applied, [label for *_, label in pending]


def _equipped_armor_by_slot(ctx: SessionContext, raw: dict[str, Any], character_id: str) -> dict[str, str]:
    """slot -> instance id of the armor currently equipped in that slot on the character
    (read from the pre-optimization profile, so it's the build being replaced)."""
    out: dict[str, str] = {}
    items = (
        raw.get("characterEquipment", {}).get("data", {})
        .get(character_id, {}).get("items", [])
    )
    for item in items:
        instance_id = item.get("itemInstanceId")
        definition = ctx.manifest.item(item["itemHash"])
        if instance_id and definition is not None and definition.item_type == ITEM_TYPE_ARMOR:
            slot = slot_for_bucket(definition.bucket_hash)
            if slot:
                out[slot] = instance_id
    return out


def _reserve_carried_mod_energy(
    ctx: SessionContext, raw: dict[str, Any], character_id: str, pieces: list[ArmorPiece]
) -> list[ArmorPiece]:
    """Make each slot's candidate pieces reserve the energy the old build's functional
    mods will consume once carried over — so the optimizer only fits a stat mod that
    leaves room for them (a piece with 3 surges = 9 energy can host at most a minor stat
    mod, not a major). Covers the exotic slot too: it can be swapped to a better-rolled
    copy that inherits the old exotic's mods."""
    sockets_data = raw.get("itemComponents", {}).get("sockets", {}).get("data", {})
    reserved: dict[str, int] = {}
    for slot, old_id in _equipped_armor_by_slot(ctx, raw, character_id).items():
        old_sockets = sockets_data.get(old_id, {}).get("sockets", [])
        reserved[slot] = sum(
            definition.energy_cost
            for _, plug_hash in functional_mods_in_sockets(old_sockets, ctx.manifest)
            if (definition := ctx.manifest.item(plug_hash)) is not None
        )
    return [
        replace(p, reserved_energy=reserved[p.slot]) if p.slot in reserved else p
        for p in pieces
    ]


async def _apply_build_mods(
    ctx: SessionContext, raw: dict[str, Any], character_id: str, build: BuildResult
) -> tuple[list[str], list[str]]:
    """Socket the stat mods, each piece's chosen tuning, and each artifice piece's +3
    Forged mod; carry over the old build's functional mods (within each new piece's
    leftover energy) and its shaders/ornaments; then reconcile against a fresh read. Builds a single insert PLAN, fires them sequentially with light retries, and
    reports what actually landed. `raw` is the PRE-equip profile — it holds the old
    equipped build's mods and every piece's socket layout (layouts don't change when a
    piece is equipped). A planned plug the piece ALREADY wears is not re-written (the
    writes are slow and re-inserting errors stale) — it's reported in the `already`
    list instead, so a resumed/re-run optimization reads as "done", not "failed".
    Returns (applied labels, already-in-place labels, problem labels)."""
    manifest = ctx.manifest
    sockets_data = raw.get("itemComponents", {}).get("sockets", {}).get("data", {})
    old_by_slot = _equipped_armor_by_slot(ctx, raw, character_id)

    plan: list[tuple[str, int, int, str]] = []  # (instance_id, socket_index, plug_hash, label)
    already: list[str] = []
    problems: list[str] = []

    def plan_insert(instance_id: str, index: int, plug_hash: int, label: str) -> None:
        """Queue one insert — unless the piece already wears that exact plug there."""
        current = sockets_data.get(instance_id, {}).get("sockets", [])
        if index < len(current) and current[index].get("plugHash") == plug_hash:
            already.append(label)
            return
        plan.append((instance_id, index, plug_hash, label))

    # 1) Stat mods — attribute each placement to a piece by mod capacity, socket at 0.
    plug_map = stat_mod_plug_hashes(manifest)
    by_capacity: dict[int, list[Any]] = {}
    for piece in build.pieces:
        mod = best_affordable_mod(piece.available_energy)
        by_capacity.setdefault(mod[0] if mod else 0, []).append(piece)
    stat_energy: dict[str, int] = {}
    for stat, value in build.mod_placements:
        candidates = by_capacity.get(value)
        if not candidates:
            problems.append(f"+{value} {stat}: no piece could host it")
            continue
        piece = candidates.pop()
        plug_hash = plug_map.get((stat, value))
        if plug_hash is None:
            problems.append(f"+{value} {stat}: no matching mod found")
            continue
        index = stat_mod_socket_index(
            sockets_data.get(piece.instance_id, {}).get("sockets", []), manifest
        )
        if index is None:
            problems.append(f"{piece.name}: couldn't locate its stat-mod socket")
            continue
        plan_insert(piece.instance_id, index, plug_hash, f"+{value} {stat} on {piece.name}")
        stat_energy[piece.instance_id] = stat_energy.get(piece.instance_id, 0) + stat_mod_cost(value == 10)

    # 1b) Tuning — socket each piece's chosen tuning plug (0 energy, so no budget math).
    tuning_plugs = tuning_plug_hashes(manifest)
    piece_names = {p.instance_id: p.name for p in build.pieces}
    for instance_id, plus, minus in build.tuning_placements:
        name = piece_names.get(instance_id, instance_id)
        key = (plus, minus) if plus and minus else None
        label = (
            f"Balanced Tuning → {name}" if key is None
            else f"+{plus} / -{minus} tuning → {name}"
        )
        plug_hash = tuning_plugs.get(key)
        if plug_hash is None:
            problems.append(f"{label}: no matching tuning plug in the manifest")
            continue
        socket = tuning_socket_options(manifest, raw.get("itemComponents", {}), instance_id)
        if socket is None:
            problems.append(f"{name}: couldn't locate its tuning socket")
            continue
        plan_insert(instance_id, socket[0], plug_hash, label)

    # 1c) Artifice — socket each artifice piece's chosen +3 Forged mod (also 0 energy).
    artifice_plugs = artifice_plug_hashes(manifest)
    for instance_id, stat in build.artifice_placements:
        name = piece_names.get(instance_id, instance_id)
        label = f"+3 {stat} (artifice) → {name}"
        plug_hash = artifice_plugs.get(stat)
        if plug_hash is None:
            problems.append(f"{label}: no matching Forged plug in the manifest")
            continue
        socket = artifice_socket_info(manifest, raw.get("itemComponents", {}), instance_id)
        if socket is None:
            problems.append(f"{name}: couldn't locate its artifice socket")
            continue
        plan_insert(instance_id, socket[0], plug_hash, label)

    # 2) Carry over functional mods (within leftover energy) + cosmetics, for swapped slots.
    for piece in build.pieces:
        old_id = old_by_slot.get(piece.slot)
        if old_id is None or old_id == piece.instance_id:
            continue  # nothing swapped in this slot → its mods/look are already in place
        old_sockets = sockets_data.get(old_id, {}).get("sockets", [])
        budget = piece.energy_capacity - stat_energy.get(piece.instance_id, 0)
        used = 0
        for index, plug_hash in functional_mods_in_sockets(old_sockets, manifest):
            definition = manifest.item(plug_hash)
            cost = definition.energy_cost if definition else 0
            name = manifest.item_name(plug_hash)
            if used + cost > budget:
                problems.append(f"{piece.name} ({name}): not enough energy — skipped")
                continue
            used += cost
            plan_insert(piece.instance_id, index, plug_hash, f"{name} → {piece.name}")
        # Carry set-specific ornaments (a piece's own set appearance) on EVERY slot,
        # not just universal ornaments — when a slot swaps within the same armor set
        # the appearance carries cleanly, and a cross-set attempt is rejected by
        # Bungie harmlessly and reported with its reason. For the exotic slot, carry
        # the exotic's own ornament too — a swap there is always another copy of the
        # same exotic (matched by item hash), so the ornament is guaranteed to fit.
        cosmetics = cosmetics_in_sockets(
            old_sockets,
            manifest,
            include_set_ornament=True,
            include_exotic_ornament=piece.is_exotic,
        )
        for index, plug_hash in cosmetics:
            plan_insert(
                piece.instance_id, index, plug_hash, f"{manifest.item_name(plug_hash)} → {piece.name}"
            )

    # 3) Fire the inserts sequentially (light retry, paced), then reconcile once.
    # Keep each insert's last Bungie error so a genuine failure can say WHY.
    insert_errors: dict[str, str] = {}
    for i, (instance_id, socket_index, plug_hash, label) in enumerate(plan):
        if i:
            await asyncio.sleep(_INSERT_PACE_SECONDS)
        error = await _try_insert(ctx, instance_id, character_id, plug_hash, socket_index)
        if error:
            insert_errors[label] = error

    applied, failed = await _reconcile(ctx, plan)
    failed = [
        f"{label} ({insert_errors[label]})" if label in insert_errors else label
        for label in failed
    ]
    return applied, already, problems + failed


async def _pull_one(ctx: SessionContext, item: PostmasterItem) -> None:
    """Pull one Postmaster item, retrying throttles and transient network errors."""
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
            if _retryable_write(exc) and attempt < settings.transfer_max_retries:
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


# ── Player Scouting helpers ──────────────────────────────────────────────────


def _normalize_handle(name: str) -> str:
    """Casefold a Bungie handle and collapse separator runs (spaces, underscores,
    hyphens) to single spaces, so "vault goblin" matches "vault_goblin_the_loot_hoarder"."""
    return re.sub(r"[\s_\-]+", " ", name.casefold()).strip()


def _resolve_participant(roster: ScoutedActivity, query: str) -> Participant | None:
    """Pick a participant from a cached roster by Bungie name, by position
    ("second", "3"), or "last" — so follow-ups like "analyze the second player"
    work without re-fetching the activity."""
    parts = roster.participants
    if not parts:
        return None
    q = query.strip().casefold()
    if not q:
        return None
    if q in ("last", "final"):
        return parts[-1]
    if q in ORDINALS and ORDINALS[q] < len(parts):
        return parts[ORDINALS[q]]
    if q.isdigit():
        index = int(q) - 1
        if 0 <= index < len(parts):
            return parts[index]
    # Fuzzy by full Bungie name, then by the name part before the "#1234" tag
    # (separator-normalized: exact, then substring, then edit distance).
    full_names = [p.bungie_name for p in parts]
    resolved = _fuzzy_resolve(query, full_names)
    if resolved is not None:
        return next(p for p in parts if p.bungie_name == resolved)
    by_handle = {_normalize_handle(p.bungie_name.split("#")[0]): p for p in parts}
    q_handle = _normalize_handle(q)
    if q_handle in by_handle:
        return by_handle[q_handle]
    if len(q_handle) >= 3:  # substring tier; too-short queries would match anyone
        for handle, participant in by_handle.items():
            if q_handle in handle:
                return participant
    best = difflib.get_close_matches(q_handle, list(by_handle), n=1, cutoff=_FUZZY_CUTOFF)
    return by_handle[best[0]] if best else None


async def _fetch_roster(ctx: SessionContext, activity_type: str) -> ScoutedActivity | None:
    """Fetch and parse the most recent (optionally mode-filtered) activity's roster.
    Pure read — does NOT mutate session state. None if no character or activity found."""
    if not ctx.characters:
        await refresh_profile(ctx)
    if not ctx.characters:
        return None

    mode, label = resolve_mode(activity_type)
    # The most recent matching activity may be on any character, so check each and
    # keep the newest by period (Bungie returns newest-first per character).
    best: dict[str, Any] | None = None
    for char in ctx.characters.values():
        history = await ctx.service.get_activity_history(
            ctx.membership_type, ctx.membership_id, char.character_id, mode=mode, count=5
        )
        for activity in history.get("activities", []) or []:
            if best is None or activity.get("period", "") > best.get("period", ""):
                best = activity
    if best is None:
        return None
    activity_id = str(best.get("activityDetails", {}).get("instanceId", "") or "")
    if not activity_id:
        return None

    pgcr = await ctx.service.get_post_game_carnage_report(activity_id)
    roster = parse_pgcr(pgcr, activity_id, label, ctx.manifest)
    roster.from_fireteam_request = is_fireteam_request(activity_type)
    return roster


async def _perform_scout(ctx: SessionContext, activity_type: str = "") -> ScoutedActivity | None:
    """Scout the user's most recent (optionally mode-filtered) activity and cache the
    roster as the one in focus. Returns the roster, or None if no character or activity
    was found. Shared by the scout_players tool, startup preloading, and on-demand
    resolution."""
    roster = await _fetch_roster(ctx, activity_type)
    if roster is None:
        return None
    ctx.last_scout = roster
    # A mode-0 scout (empty/"fireteam"/unrecognized activity_type) is the most recent
    # activity of ANY kind — i.e. the actual fireteam. Remember it separately so a
    # later mode-specific scout (e.g. "raid") doesn't drop teammates we can resolve by
    # name. resolve_mode maps exactly these cases to mode 0.
    if resolve_mode(activity_type)[0] == 0:
        ctx.fireteam = roster
    ctx.player_analyses = {}  # new roster → discard stale per-player caches
    ctx.raid_reports = {}
    ctx.dungeon_reports = {}
    ctx.trials_reports = {}
    ctx.crucible_reports = {}
    ctx.competitive_reports = {}
    ctx.iron_banner_reports = {}
    ctx.gambit_reports = {}
    ctx.nightfall_reports = {}
    ctx.player_aggregates = {}
    return roster


async def _ensure_fireteam(ctx: SessionContext) -> None:
    """Populate ctx.fireteam (the most-recent-activity roster) WITHOUT disturbing the
    roster currently in focus or its caches. No-op if already loaded. Used so a
    teammate's name still resolves after a mode-specific scout replaced last_scout."""
    if ctx.fireteam is not None:
        return
    roster = await _fetch_roster(ctx, "")
    if roster is not None:
        ctx.fireteam = roster


async def preload_fireteam(ctx: SessionContext) -> ScoutedActivity | None:
    """Best-effort: load the most recent activity's roster into session memory at
    startup, so the user can immediately ask about teammates by name. Never raises."""
    try:
        return await _perform_scout(ctx, "")
    except Exception:
        return None


async def _resolve_player(ctx: SessionContext, query: str) -> Participant | None:
    """Resolve a player to scout, in the order the user expects:
    1. fuzzy-match against the roster currently in focus (`last_scout`);
    2. fuzzy-match against the stable fireteam roster (the people they're playing
       with) — so a teammate still resolves even after a mode-specific scout
       (e.g. "raid") replaced `last_scout` with a roster that doesn't include them;
    3. only then, for a full Bungie name ("Guardian#1234"), look them up directly
       through the Bungie API.
    Both rosters are scouted on demand if we don't have them yet and the query is a
    plain name."""
    is_bungie_name = parse_bungie_name(query) is not None

    # Make sure we have something to match a plain name against.
    if query.strip() and not is_bungie_name:
        if ctx.last_scout is None:
            await _perform_scout(ctx, "")  # also populates ctx.fireteam (mode 0)
        elif ctx.fireteam is None:
            await _ensure_fireteam(ctx)  # focused roster exists, but no fireteam yet

    for roster in (ctx.last_scout, ctx.fireteam):
        if roster is not None:
            match = _resolve_participant(roster, query)
            if match is not None:
                return match

    if not is_bungie_name:
        return None
    name, code = parse_bungie_name(query)  # type: ignore[misc]
    try:
        results = await ctx.service.search_player_by_bungie_name(name, code)
    except BungieAPIError:
        return None
    member = best_membership(results or [])
    return participant_from_membership(member) if member is not None else None


def _notice(tool: str, status: NoticeStatus, summary: str) -> str:
    """A LookupNotice as JSON — the structured "no successful report" payload an
    activity-lookup tool returns (private account, no data, unresolved, ...)."""
    return LookupNotice(tool=tool, status=status, summary=summary).model_dump_json()


def _unresolved_notice(ctx: SessionContext, query: str, tool: str) -> str:
    """A LookupNotice explaining why a player couldn't be resolved, tailored to
    what was attempted (bad Bungie name, roster mismatch, or no roster yet). The
    roster it cites is the fireteam if we have one, else whatever is in focus."""
    if parse_bungie_name(query) is not None:
        return _notice(tool, "player_unresolved", (
            f"I couldn't find a Guardian named '{query.strip()}'. "
            "Double-check the name and the #1234 code."
        ))
    roster = ctx.fireteam or ctx.last_scout
    if roster is not None and roster.participants:
        names = ", ".join(p.bungie_name for p in roster.participants)
        return _notice(tool, "player_unresolved", (
            f"I couldn't match '{query}' to anyone in the roster ({names}). "
            "Give me their full Bungie name (Guardian#1234) and I'll look them up."
        ))
    return _notice(tool, "needs_scout", (
        "Scout a roster first (ask who was in your last activity), or give me a "
        "full Bungie name like Guardian#1234."
    ))


def _private_notice(participant: Participant, tool: str) -> str:
    """A LookupNotice for a resolved-but-private player (Bungie hides their stats)."""
    return _notice(tool, "private_account", (
        f"{participant.bungie_name} is on a private account — Bungie won't share their stats."
    ))


# Community shorthand → the activity's full name, checked before fuzzy matching
# (edit-distance can't recover an abbreviation like "vog" from "Vault of Glass").
# The target only needs to be close enough for the fuzzy step to land on the
# manifest's exact display name.
_ACTIVITY_ALIASES: dict[str, str] = {
    "vog": "Vault of Glass",
    "dsc": "Deep Stone Crypt",
    "kf": "King's Fall",
    "gos": "Garden of Salvation",
    "votd": "Vow of the Disciple",
    "vow": "Vow of the Disciple",
    "ron": "Root of Nightmares",
    "se": "Salvation's Edge",
    "ce": "Crota's End",
    "lw": "Last Wish",
    "scourge": "Scourge of the Past",
    "eow": "Leviathan, Eater of Worlds",
    "sos": "Leviathan, Spire of Stars",
    "gotd": "Ghosts of the Deep",
    "potd": "Pit of Heresy",
    "poh": "Pit of Heresy",
    "sotw": "Spire of the Watcher",
    "votw": "Spire of the Watcher",
    "duality": "Duality",
    "prophecy": "Prophecy",
    "shattered": "Shattered Throne",
    "warlords": "Warlord's Ruin",
    "vesper": "Vesper's Host",
    "sundered": "Sundered Doctrine",
}


def _resolve_activity_family(ctx: SessionContext, query: str) -> tuple[str, str] | None:
    """Map a raid/dungeon name to (canonical family name, kind) using the manifest's
    activity tables as the lookup. Community shorthand ("vog", "dsc") is expanded
    first, then the wording is fuzzy-matched to absorb typos. kind is "raid" or
    "dungeon"; raids win a name tie. None if it's not a known raid or dungeon."""
    raids = ctx.manifest.raid_groups()
    dungeons = ctx.manifest.dungeon_groups()
    target = _ACTIVITY_ALIASES.get(query.strip().casefold(), query)
    resolved = _fuzzy_resolve(target, list(raids) + list(dungeons))
    if resolved is None:
        return None
    return (resolved, "raid") if resolved in raids else (resolved, "dungeon")


def _fmt_duration(seconds: int) -> str:
    """Seconds → "h:mm:ss" (or "m:ss"), for fastest-clear times."""
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _full_clear_status(stat: Any) -> FullClearStatus:
    """Map a scouting.ClearStat's verification state to the schema's enum."""
    if stat.fastest_seconds:
        return "verified"
    return "checkpoint_only" if stat.full_clears_checked else "unchecked"


def _clear_entry(stat: Any) -> ClearEntry:
    """Build a schema ClearEntry from a scouting.ClearStat (raid/dungeon/GM record)."""
    return ClearEntry(
        name=stat.name,
        clears=stat.clears,
        fastest_seconds=stat.fastest_seconds,
        fastest_display=_fmt_duration(stat.fastest_seconds) if stat.fastest_seconds else None,
        full_clear=_full_clear_status(stat),
        conquest_clears=stat.conquest_clears,
    )


async def _player_aggregates(ctx: SessionContext, participant: Participant) -> list[dict[str, Any]]:
    """Every character's AggregateActivityStats for a player. Empty when their
    profile/stats are private (Bungie won't share them)."""
    try:
        profile = await ctx.service.get_profile(
            participant.membership_type, participant.membership_id, [COMPONENT_CHARACTERS]
        )
    except BungieAPIError:
        return []
    char_ids = list((profile.get("characters", {}) or {}).get("data", {}).keys())
    aggregates: list[dict[str, Any]] = []
    for char_id in char_ids:
        try:
            aggregates.append(
                await ctx.service.get_aggregate_activity_stats(
                    participant.membership_type, participant.membership_id, char_id
                )
            )
        except BungieAPIError:
            continue
    return aggregates


async def _specific_activity_clears(
    ctx: SessionContext, participant: Participant, activity: str
) -> int | None:
    """Total a player's completions of a named activity (e.g. "King's Fall") by
    summing AggregateActivityStats across their characters. Returns None when the
    activity name is unknown or the player's profile/stats are private."""
    matches = ctx.manifest.find_activities(activity)
    if not matches:
        return None
    aggregates = await _player_aggregates(ctx, participant)
    if not aggregates:
        return None
    wanted = {activity_hash for activity_hash, _ in matches}
    return count_activity_completions(aggregates, wanted)


# Fastest-full-clear verification. Bungie's aggregate "fastest" stat counts
# checkpoint completions, so a real start-to-finish time has to be read from each
# instance's PGCR. Bounded so a live chat turn can't fan out unboundedly. Shared by
# raids (mode 4) and dungeons (mode 82).
MODE_RAID = 4
MODE_DUNGEON = 82
MODE_TRIALS = 84
# Clear-report kinds → (history mode, display label). Each kind has a matching
# manifest *_groups() method and a per-session cache on the SessionContext.
_CLEAR_KINDS: dict[str, tuple[int, str]] = {
    "raid": (MODE_RAID, "Raid"),
    "dungeon": (MODE_DUNGEON, "Dungeon"),
}
_MAX_HISTORY_PAGES = 3        # 250 activities/page — covers all but the most prolific
_MAX_PGCR_CHECKS = 25         # scan shortest-first; the fastest full clear is early

# Standing caveat on every clear report: Bungie's completion counter can't tell a
# start-to-finish run from a final-encounter checkpoint join, so the count alone
# never proves someone ran the whole activity. Only the "fastest full clear" times
# are PGCR-verified fresh runs.
_CLEARS_NOTE = (
    "  Note: a clear counts being there when the FINAL encounter was completed — it "
    "doesn't mean the player ran the whole activity from the start. Only the fastest "
    "full clear times are verified start-to-finish runs."
)
_MAX_TRIALS_PAGES = 10        # ~2500 Trials matches/character — plenty for K/D + win rate
_MAX_IRON_BANNER_PAGES = 10   # history fallback when Bungie's IB aggregate bucket is empty


async def _player_character_ids(ctx: SessionContext, participant: Participant) -> list[str]:
    """A player's character ids (empty if their profile is private)."""
    try:
        profile = await ctx.service.get_profile(
            participant.membership_type, participant.membership_id, [COMPONENT_CHARACTERS]
        )
    except BungieAPIError:
        return []
    return list((profile.get("characters", {}) or {}).get("data", {}).keys())


async def _history_pages(
    ctx: SessionContext, participant: Participant, char_ids: list[str], mode: int,
    max_pages: int = _MAX_HISTORY_PAGES,
) -> list[dict[str, Any]]:
    """Paginated activity history for one mode across a player's characters."""
    pages: list[dict[str, Any]] = []
    for char_id in char_ids:
        for page in range(max_pages):
            try:
                history = await ctx.service.get_activity_history(
                    participant.membership_type, participant.membership_id,
                    char_id, mode=mode, count=250, page=page,
                )
            except BungieAPIError:
                break
            activities = history.get("activities", []) or []
            if not activities:
                break
            pages.append(history)
            if len(activities) < 250:
                break
    return pages


async def _verify_fastest_clears(
    ctx: SessionContext,
    participant: Participant,
    report: ClearReport,
    char_ids: list[str],
    groups: dict[str, set[int]],
    mode: int,
) -> None:
    """Fill each activity's fastest *full* (start-to-finish) clear by scanning the
    player's completed instances shortest-first and stopping at the first one whose
    PGCR says it started from the beginning. Mutates `report` in place. Works for
    raids (mode 4) and dungeons (mode 82)."""
    pages = await _history_pages(ctx, participant, char_ids, mode)
    by_activity: dict[str, list[Any]] = {}
    for instance in collect_cleared_instances(pages, groups):
        by_activity.setdefault(instance.activity, []).append(instance)

    for stat in report.entries:
        if stat.full_clears_checked:
            continue  # already resolved (e.g. by a prior activity_report call)
        # Shortest first (unknown/zero durations last) so the first full clear found
        # is the fastest one.
        candidates = sorted(
            by_activity.get(stat.name, []),
            key=lambda i: (i.duration_seconds <= 0, i.duration_seconds),
        )
        stat.full_clears_checked = True
        for instance in candidates[:_MAX_PGCR_CHECKS]:
            try:
                pgcr = await ctx.service.get_post_game_carnage_report(instance.instance_id)
            except BungieAPIError:
                continue
            if pgcr_is_full_clear(pgcr):
                stat.fastest_seconds = pgcr_duration_seconds(pgcr) or instance.duration_seconds
                break
    report.verified = True


def create_tools(ctx: SessionContext) -> list[Any]:
    def _groups(kind: str) -> dict[str, set[int]]:
        return ctx.manifest.raid_groups() if kind == "raid" else ctx.manifest.dungeon_groups()

    def _cache(kind: str) -> dict[str, ClearReport]:
        return ctx.raid_reports if kind == "raid" else ctx.dungeon_reports

    async def _aggregates_for(participant: Participant) -> list[dict[str, Any]]:
        """A player's AggregateActivityStats, memoized per session (every clear
        report reads from it, so fetch the characters' stats only once)."""
        if participant.membership_id not in ctx.player_aggregates:
            ctx.player_aggregates[participant.membership_id] = await _player_aggregates(
                ctx, participant
            )
        return ctx.player_aggregates[participant.membership_id]

    async def _clear_report_for(participant: Participant, kind: str) -> ClearReport:
        """Build (and cache) a player's per-activity clear report (kind = "raid" or
        "dungeon") from their aggregate stats. Empty when their profile is private."""
        cache = _cache(kind)
        cached = cache.get(participant.membership_id)
        if cached is not None:
            return cached
        report = build_clear_report(await _aggregates_for(participant), _groups(kind), participant.bungie_name)
        cache[participant.membership_id] = report
        return report

    async def _trials_report_for(participant: Participant) -> TrialsReport:
        """Build (and cache) a player's Trials of Osiris report by aggregating their
        mode-84 match history across characters (Bungie's GetHistoricalStats has no
        Trials lifetime block), plus a flawless count from the Metrics component.
        Empty when their profile/history is private."""
        cached = ctx.trials_reports.get(participant.membership_id)
        if cached is not None:
            return cached
        try:
            # One call covers character ids (for history) and metrics (for flawless).
            profile = await ctx.service.get_profile(
                participant.membership_type, participant.membership_id,
                [COMPONENT_CHARACTERS, COMPONENT_METRICS],
            )
        except BungieAPIError:
            profile = {}
        char_ids = list((profile.get("characters", {}) or {}).get("data", {}).keys())
        pages = await _history_pages(
            ctx, participant, char_ids, MODE_TRIALS, max_pages=_MAX_TRIALS_PAGES
        )
        report = build_trials_report(pages, participant.bungie_name)
        report.flawless = read_flawless(profile)
        ctx.trials_reports[participant.membership_id] = report
        return report

    async def _crucible_report_for(participant: Participant) -> CrucibleReport:
        """Build (and cache) a player's base-Crucible (all PvP) report from their
        lifetime account stats. Unlike Trials this needs no match-history pagination —
        Bungie's `allPvP.allTime` block is already an all-time, all-character merge."""
        cached = ctx.crucible_reports.get(participant.membership_id)
        if cached is not None:
            return cached
        stats = await ctx.service.get_historical_stats_for_account(
            participant.membership_type, participant.membership_id
        )
        report = parse_crucible(stats, participant.bungie_name)
        # The career "Opponents Defeated" total (kills + assists) lives in the Metrics
        # component, not the historical-stats block — one extra call to surface it.
        try:
            profile = await ctx.service.get_profile(
                participant.membership_type, participant.membership_id, [COMPONENT_METRICS]
            )
        except BungieAPIError:
            profile = {}
        report.opponents_defeated = read_opponents_defeated(profile)
        ctx.crucible_reports[participant.membership_id] = report
        return report

    async def _competitive_report_for(participant: Participant) -> CrucibleReport:
        """Build (and cache) a player's ranked-Competitive report. Bungie has no
        account-merged competitive bucket, so this uses GetHistoricalStats with
        characterId=0 — the all-characters merge, which includes deleted characters
        for a true lifetime total (summing current characters would undercount)."""
        cached = ctx.competitive_reports.get(participant.membership_id)
        if cached is not None:
            return cached
        try:
            merged = await ctx.service.get_historical_stats(
                participant.membership_type, participant.membership_id, "0", COMPETITIVE_MODE
            )
        except BungieAPIError:
            merged = {}
        report = parse_competitive(merged, participant.bungie_name)
        ctx.competitive_reports[participant.membership_id] = report
        return report

    async def _iron_banner_report_for(participant: Participant) -> CrucibleReport:
        """Build (and cache) a player's lifetime Iron Banner report. Primary source is
        GetHistoricalStats with characterId=0 (all-characters merge). Bungie's per-mode
        aggregate bucket is empty for some accounts (a known API bug — issues #252 /
        #1380), so when it returns nothing we fall back to summing the mode-19 activity
        history, the same approach community PGCR trackers use."""
        cached = ctx.iron_banner_reports.get(participant.membership_id)
        if cached is not None:
            return cached
        try:
            merged = await ctx.service.get_historical_stats(
                participant.membership_type, participant.membership_id, "0", IRON_BANNER_MODE
            )
        except BungieAPIError:
            merged = {}
        report = parse_iron_banner(merged, participant.bungie_name)
        if report.matches == 0:
            try:
                profile = await ctx.service.get_profile(
                    participant.membership_type, participant.membership_id, [COMPONENT_CHARACTERS]
                )
            except BungieAPIError:
                profile = {}
            char_ids = list((profile.get("characters", {}) or {}).get("data", {}).keys())
            pages = await _history_pages(
                ctx, participant, char_ids, IRON_BANNER_MODE, max_pages=_MAX_IRON_BANNER_PAGES
            )
            report = aggregate_pvp_history(pages, participant.bungie_name)
        ctx.iron_banner_reports[participant.membership_id] = report
        return report

    async def _gambit_report_for(participant: Participant) -> GambitReport:
        """Build (and cache) a player's lifetime Gambit report via GetHistoricalStats
        with characterId=0 — the all-characters merge (incl. deleted characters). The
        merged account `allPvECompetitive` bucket can't be used: it reports 0."""
        cached = ctx.gambit_reports.get(participant.membership_id)
        if cached is not None:
            return cached
        try:
            merged = await ctx.service.get_historical_stats(
                participant.membership_type, participant.membership_id, "0", GAMBIT_MODE
            )
        except BungieAPIError:
            merged = {}
        report = parse_gambit(merged, participant.bungie_name)
        ctx.gambit_reports[participant.membership_id] = report
        return report

    async def _nightfall_report_for(participant: Participant) -> NightfallReport:
        """Build (and cache) a player's Grandmaster endgame report: GM-and-above
        clears (legacy GM Nightfalls + GM Conquests + Ultimate Conquests) from
        AggregateActivityStats via the manifest GM groups, plus best legacy
        per-strike Nightfall scores from Metrics."""
        cached = ctx.nightfall_reports.get(participant.membership_id)
        if cached is not None:
            return cached
        aggregates = await _aggregates_for(participant)
        try:
            profile = await ctx.service.get_profile(
                participant.membership_type, participant.membership_id, [COMPONENT_METRICS]
            )
        except BungieAPIError:
            profile = {}
        report = build_nightfall_report(
            aggregates, ctx.manifest.grandmaster_groups(),
            ctx.manifest.gm_conquest_hashes(), profile, participant.bungie_name,
        )
        ctx.nightfall_reports[participant.membership_id] = report
        return report

    async def _experience_for(participant: Participant) -> PlayerExperience:
        """Fetch (and cache) a participant's experience summary. Cached on the
        session so follow-up questions don't re-hit Bungie. Raid and dungeon clears
        come from the aggregate clear reports (Bungie's merged mode stats are
        unreliable — they report 0 even for cleared players)."""
        cached = ctx.player_analyses.get(participant.membership_id)
        if cached is not None:
            return cached
        stats = await ctx.service.get_historical_stats_for_account(
            participant.membership_type, participant.membership_id
        )
        base = parse_experience(stats, participant.bungie_name, participant.membership_id)
        raid_clears = max(base.raid_clears, (await _clear_report_for(participant, "raid")).total_clears)
        dungeon_clears = max(
            base.dungeon_clears, (await _clear_report_for(participant, "dungeon")).total_clears
        )
        exp = PlayerExperience(
            bungie_name=base.bungie_name,
            membership_id=base.membership_id,
            raid_clears=raid_clears,
            dungeon_clears=dungeon_clears,
            total_activities=base.total_activities,
            pvp_kd=base.pvp_kd,
            rating=rate_experience(raid_clears, dungeon_clears, base.total_activities),
        )
        ctx.player_analyses[participant.membership_id] = exp
        return exp

    async def _clear_report_response(participant: Participant, kind: str) -> str:
        """A raid.report-style breakdown for one activity kind (raid or dungeon) as
        a ClearReportResponse JSON, verifying fastest full clears on demand. Returns
        a LookupNotice JSON when the player has no public clears."""
        mode, label = _CLEAR_KINDS[kind]
        tool = f"{kind}_report"
        report = await _clear_report_for(participant, kind)
        if not report.entries:
            return _notice(tool, "no_record", (
                f"{participant.bungie_name} has no public {label.lower()} clears "
                f"(none completed, or their profile is private)."
            ))
        if not report.verified:
            char_ids = await _player_character_ids(ctx, participant)
            await _verify_fastest_clears(ctx, participant, report, char_ids, _groups(kind), mode)

        lines = [
            f"{participant.bungie_name} — {label} Report",
            f"  Total clears (final-encounter completions): "
            f"{report.total_clears} across {len(report.entries)} {label.lower()}s",
        ]
        for e in report.entries:
            if e.fastest_seconds:
                detail = f" — fastest full clear {_fmt_duration(e.fastest_seconds)}"
            elif e.full_clears_checked:
                detail = " — no full clear verified (their fastest completions were checkpoint runs)"
            else:
                detail = ""
            lines.append(f"  - {e.name}: {e.clears} clears{detail}")
        lines.append(_CLEARS_NOTE)
        return ClearReportResponse(
            kind="raid_report" if kind == "raid" else "dungeon_report",
            activity_kind="raid" if kind == "raid" else "dungeon",
            bungie_name=participant.bungie_name,
            total_clears=report.total_clears,
            verified=report.verified,
            entries=[_clear_entry(e) for e in report.entries],
            summary="\n".join(lines),
        ).model_dump_json()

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
    async def god_roll(weapon: str) -> str:
        """Get the light.gg page for a weapon — where the community-voted god rolls
        (best PvE and PvP perk combinations) live. Matches the name against EVERY
        weapon in the game, owned or not, tolerant of typos and voice transcription —
        pass your best guess. Returns the weapon's exact name, its type, the light.gg
        link, and links for any Adept/Timelost/Harrowed variants. Use for any
        "god roll / best roll / best perks for X" question."""
        index = ctx.manifest.weapon_index()
        if not index:
            return "The weapon database isn't loaded yet — try again in a moment."
        match = _fuzzy_resolve(weapon, list(index))
        if match is None:
            return (
                f"I couldn't match '{weapon}' to any Destiny 2 weapon — "
                "double-check the name."
            )

        def canonical_hash(name: str) -> int:
            # A name can span several manifest hashes (reissues/reprints); light.gg
            # shows the god roll on each of them, but the perk pools differ, so link
            # the LATEST version: highest tier, then newest definition (highest
            # manifest row index — Bungie appends new definitions), then hash.
            def rank(item_hash: int) -> tuple[int, int, int]:
                d = ctx.manifest.item(item_hash)
                return (d.tier_type if d else 0, d.index if d else 0, item_hash)

            return max(index[name], key=rank)

        picked = canonical_hash(match)
        definition = ctx.manifest.item(picked)
        tier = TIER_NAMES.get(definition.tier_type, "") if definition else ""
        kind = definition.item_type_name if definition else ""
        descriptor = " ".join(part for part in (tier, kind) if part)

        lines = [match + (f" — {descriptor}" if descriptor else "")]
        lines.append(f"God roll: {_LIGHT_GG_ITEM_URL.format(item_hash=picked)}")
        variants = sorted(
            name for name in index
            if name != match and _weapon_family(name) == _weapon_family(match)
        )
        for variant in variants:
            lines.append(
                f"{variant}: {_LIGHT_GG_ITEM_URL.format(item_hash=canonical_hash(variant))}"
            )
        return "\n".join(lines)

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
        destination: str = "",
        names: list[str] | None = None,
        perk: str = "",
        instance_id: str = "",
        all_copies: bool = False,
    ) -> str:
        """Move items to a character or the vault — use this to bring weapons/armor
        to a Guardian. `destination` is "titan", "hunter", "warlock" (fuzzy),
        "vault", or "me"/empty for the CURRENT guardian (the one being played).
        `names` are the item name(s) to move (typo/voice tolerant) — when the user
        asks for several items in one request, pass them ALL in ONE call
        (["Fatebringer", "Gjallarhorn"]). By default each name moves its single
        best-matching copy; set `all_copies=True` to move EVERY copy of each named
        item ("move all my Fatebringers to my Titan"). Add `perk` to narrow which
        copies qualify. To move one precisely identified roll, first call
        inspect_item and pass its `instance_id` instead of names.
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
            if chosen.equipped:
                return f"{chosen.name} is equipped — equip something else first to move it."
            if chosen.location == dest_id:
                return f"{chosen.name} is already on {dest_label}."
            _moved, failed, full = await _move_many(ctx, [chosen], dest_id)
            if full:
                return f"{dest_label[0].upper() + dest_label[1:]} is full — free up space and try again."
            if failed:
                return "Failed: " + "; ".join(failed)
            return f"Moved {chosen.name} to {dest_label}."

        requested = [n for n in (names or []) if n.strip()]
        if not requested:
            return "Tell me which item(s) to move (names, or an instance_id)."

        perk_term = perk.strip().casefold()
        to_move: list[IndexedItem] = []
        seen_ids: set[str] = set()
        labels: dict[str, str] = {}  # resolved name -> display label (best-match note)
        notes: list[str] = []
        for name in requested:
            resolved = _resolve_item_name(ctx, name)
            if resolved is None:
                notes.append(f"Couldn't find anything resembling '{name}'.")
                continue
            guess = "" if resolved.casefold() == name.strip().casefold() else f" (best match for '{name}')"
            labels.setdefault(resolved, f"{resolved}{guess}")
            candidates = [e for e in ctx.item_index.values() if e.name == resolved]
            if perk_term:
                candidates = [e for e in candidates if _perk_matches(perk_term, e.perks)]
                if not candidates:
                    notes.append(f"Found {labels[resolved]}, but none with a perk matching '{perk}'.")
                    continue
            movable = [e for e in candidates if not e.equipped and e.location != dest_id]
            if not movable:
                if any(e.location == dest_id for e in candidates):
                    notes.append(f"{labels[resolved]} is already on {dest_label}.")
                elif all(e.equipped for e in candidates):
                    notes.append(f"The only {labels[resolved]} is equipped — equip something else first.")
                else:
                    notes.append(f"No movable {labels[resolved]} found.")
                continue
            # Prefer vault copies (fewer hops); deterministic by instance id.
            movable.sort(key=lambda e: (e.location != VAULT, e.instance_id))
            for entry in movable if all_copies else movable[:1]:
                if entry.instance_id not in seen_ids:
                    seen_ids.add(entry.instance_id)
                    to_move.append(entry)
            if all_copies:
                equipped_count = sum(1 for e in candidates if e.equipped)
                if equipped_count:
                    notes.append(
                        f"Skipped {equipped_count} equipped {resolved} (equip something else "
                        f"first to move {'them' if equipped_count > 1 else 'it'})."
                    )

        if not to_move:
            return " ".join(notes) or "Nothing to move."

        moved, failed, full = await _move_many(ctx, to_move, dest_id)
        parts: list[str] = []
        if moved:
            counts: dict[str, int] = {}
            for moved_name in moved:
                counts[moved_name] = counts.get(moved_name, 0) + 1
            summary = ", ".join(
                labels.get(n, n) + (f" ×{c}" if c > 1 else "") for n, c in counts.items()
            )
            parts.append(f"Moved {summary} to {dest_label}.")
        if failed:
            parts.append("Failed: " + "; ".join(failed))
        if full:
            parts.append(f"{dest_label[0].upper() + dest_label[1:]} is full — free up space and try again.")
        parts.extend(notes)
        return " ".join(parts)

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
    async def scout_players(activity_type: str = "") -> str:
        """Scout the players from the user's most recent activity and CACHE the
        roster for follow-up questions. `activity_type` picks the most recent of a
        kind — "raid", "dungeon", "trials", "pvp"/"crucible", "gambit",
        "nightfall" — or leave it empty for the most recent activity of any kind.

        Use this for "who was in my last raid?", "who are the players from my last
        dungeon?", and fireteam questions ("who's in my fireteam?", "analyze my
        fireteam"): Bungie's API does NOT expose live fireteam membership, so pass
        activity_type="fireteam" and this falls back to the most recent activity,
        saying so. Always scout before analyze_player / rank_players."""
        roster = await _perform_scout(ctx, activity_type)
        if roster is None:
            if not ctx.characters:
                return _notice("scout_players", "no_characters",
                               "I can't find any characters on this account.")
            mode, label = resolve_mode(activity_type)
            what = "activities" if mode == 0 else f"{label} activities"
            return _notice("scout_players", "no_activity",
                           f"I couldn't find any recent {what} in your history.")
        if not roster.participants:
            return _notice("scout_players", "empty_roster",
                           "I pulled the activity but couldn't read any players from it.")

        from_fireteam = roster.from_fireteam_request
        lines: list[str] = []
        if from_fireteam:
            lines.append(
                "I can't access your live fireteam — Bungie's API doesn't expose it. "
                f"Here are the players from your most recent {roster.activity_name}:"
            )
        else:
            lines.append(f"Players from your most recent {roster.activity_name}:")
        for i, p in enumerate(roster.participants, 1):
            klass = f" — {p.character_class}" if p.character_class else ""
            lines.append(f"  {i}. {p.bungie_name}{klass}")
        lines.append('Ask me to analyze any of them (e.g. "analyze the second player").')
        return ScoutResponse(
            activity_id=roster.activity_id,
            activity_name=roster.activity_name,
            mode_label=roster.mode_label,
            period=roster.period,
            from_fireteam_request=from_fireteam,
            participants=[
                ScoutParticipant(
                    position=i,
                    bungie_name=p.bungie_name,
                    character_class=p.character_class,
                    membership_id=p.membership_id,
                    membership_type=p.membership_type,
                    kills=p.kills,
                    deaths=p.deaths,
                    assists=p.assists,
                    completed=p.completed,
                )
                for i, p in enumerate(roster.participants, 1)
            ],
            summary="\n".join(lines),
        ).model_dump_json()

    @tool
    async def analyze_player(player: str = "", activity: str = "") -> str:
        """Analyze ONE player from the most recently scouted roster: raid & dungeon
        clears, total activities, PvP K/D, and an overall experience rating
        (Beginner / Intermediate / Experienced / Expert). Identify them by Bungie
        name, by position ("second", "3"), or "last". Optionally pass `activity`
        (e.g. "King's Fall", "Salvation's Edge") to also report that activity's
        clear count. Works on roster members; a full Bungie name (Guardian#1234) is
        looked up directly even if they weren't in the scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "analyze_player")
        if not p.membership_id:
            return _private_notice(p, "analyze_player")

        exp = await _experience_for(p)
        lines = [
            f"{exp.bungie_name} — {exp.rating}",
            f"  Raid clears: {exp.raid_clears}",
            f"  Dungeon clears: {exp.dungeon_clears}",
            f"  Total activities: {exp.total_activities}",
        ]
        if exp.pvp_kd is not None:
            lines.append(f"  PvP K/D: {exp.pvp_kd}")
        activity_name: str | None = None
        activity_clears: int | None = None
        if activity.strip():
            activity_name = activity
            activity_clears = await _specific_activity_clears(ctx, p, activity)
            if activity_clears is None:
                lines.append(f"  {activity}: couldn't read (unknown activity or private profile).")
            else:
                lines.append(f"  {activity} clears: {activity_clears}")
        return PlayerAnalysisResponse(
            bungie_name=exp.bungie_name,
            rating=exp.rating,
            raid_clears=exp.raid_clears,
            dungeon_clears=exp.dungeon_clears,
            total_activities=exp.total_activities,
            pvp_kd=exp.pvp_kd,
            activity=activity_name,
            activity_clears=activity_clears,
            summary="\n".join(lines),
        ).model_dump_json()

    async def _ranking_row(
        p: Participant, kind: str
    ) -> tuple[tuple[float, ...], str, str, PlayerExperience | None]:
        """(sort key, rating, detail line, experience|None) for one player on the
        given ranking dimension. Reuses the per-player report caches, so a
        follow-up single-player question costs nothing extra."""
        if kind == "trials":
            t = await _trials_report_for(p)
            if not t.matches:
                return (0.0, 0.0, 0.0), "", "no Trials record", None
            detail = f"{t.kd} K/D · {round(t.win_rate * 100)}% wins · {t.matches} matches"
            return (t.kd, t.win_rate, float(t.matches)), t.rating, detail, None
        if kind == "crucible":
            c = await _crucible_report_for(p)
            if not c.matches:
                return (0.0, 0.0, 0.0), "", "no PvP record", None
            detail = f"{c.kd} K/D · {round(c.win_rate * 100)}% wins · {c.matches} matches"
            return (c.kd, c.win_rate, float(c.matches)), "", detail, None
        if kind == "gambit":
            g = await _gambit_report_for(p)
            if not g.matches:
                return (0.0, 0.0, 0.0), "", "no Gambit record", None
            detail = (f"{round(g.win_rate * 100)}% wins · {g.invasion_kills} invasion "
                      f"kills · {g.matches} matches")
            return (g.win_rate, float(g.invasion_kills), float(g.matches)), "", detail, None
        if kind == "nightfall":
            n = await _nightfall_report_for(p)
            detail = f"{n.gm_clears} GM clears" if n.gm_clears else "no GM clears"
            return (float(n.gm_clears),), "", detail, None
        # raid / dungeon / experience — all read the overall endgame record.
        e = await _experience_for(p)
        kd = f" · PvP K/D {e.pvp_kd}" if e.pvp_kd is not None else ""
        if kind == "dungeon":
            key = (float(e.dungeon_clears), float(e.raid_clears), float(e.total_activities))
            detail = f"{e.dungeon_clears} dungeons · {e.raid_clears} raids · {e.total_activities} activities{kd}"
        else:
            key = (float(e.raid_clears), float(e.dungeon_clears), float(e.total_activities))
            detail = f"{e.raid_clears} raids · {e.dungeon_clears} dungeons · {e.total_activities} activities{kd}"
        return key, e.rating, detail, e

    @tool
    async def rank_players() -> str:
        """COMPARE everyone in the most recently scouted roster, ranked by WHAT THE
        ROSTER WAS DOING: a raid roster ranks by raiding, a dungeon roster by
        dungeons, Trials by Trials skill (K/D + win rate), Crucible/Iron Banner/
        Competitive by lifetime PvP performance, Gambit by wins + invasions,
        Nightfalls by Grandmaster clears — anything else by overall endgame
        experience. This is THE answer for any question about the GROUP as a whole
        — "how good is my fireteam?", "rate my team", "who's carrying?", "rank
        everyone from my last raid". Run scout_players first
        (activity_type="fireteam" for fireteam questions), then ALWAYS follow with
        this — never stop at the name list when the user asked how good the group
        is."""
        roster = ctx.last_scout
        if roster is None or not roster.participants:
            return _notice("rank_players", "needs_scout",
                           "Scout a roster first — ask who was in your last raid or activity.")
        public = [p for p in roster.participants if p.membership_id]
        if not public:
            return _notice("rank_players", "no_record",
                           "Nobody in that roster has public stats to rank.")

        kind = ranking_kind(roster.modes)
        ranked_by = {
            "trials": "Trials of Osiris performance",
            "gambit": "Gambit performance",
            "crucible": "Crucible performance",
            "raid": "raiding experience",
            "dungeon": "dungeon experience",
            "nightfall": "Grandmaster clears",
        }.get(kind, "endgame experience")

        # Each player's stats are independent — fetch them concurrently, so the
        # comparison costs one player's latency, not the sum (a 6-player Trials
        # roster measured 55s sequential; the fetches dominate).
        row_data = await asyncio.gather(*(_ranking_row(p, kind) for p in public))
        rows = [(p, *data) for p, data in zip(public, row_data)]
        rows.sort(key=lambda row: row[1], reverse=True)

        lines = [
            f"Fireteam comparison — most recent {roster.activity_name} "
            f"(ranked by {ranked_by}):"
        ]
        entries: list[RankingEntry] = []
        for i, (p, _key, rating, detail, exp) in enumerate(rows, 1):
            tier = f"{rating} — " if rating else ""
            lines.append(f"  {i}. {p.bungie_name} — {tier}{detail}")
            entries.append(RankingEntry(
                rank=i,
                bungie_name=p.bungie_name,
                rating=rating,
                detail=detail,
                raid_clears=exp.raid_clears if exp else 0,
                dungeon_clears=exp.dungeon_clears if exp else 0,
                total_activities=exp.total_activities if exp else 0,
                pvp_kd=exp.pvp_kd if exp else None,
            ))
        return PlayerRankingResponse(
            activity_name=roster.activity_name,
            ranked_by=ranked_by,
            entries=entries,
            summary="\n".join(lines),
        ).model_dump_json()

    @tool
    async def raid_report(player: str = "") -> str:
        """Full raid history for one player from the scouted roster (raid.report
        style). Per raid: CLEARS = final-encounter completions (checkpoint runs
        included, like raid.report's "Clears"), and FASTEST = a verified
        start-to-finish full clear (None when they've only ever done checkpoints).
        Use this for ANY question about a player's raiding ability, experience, or
        history ("how good is X at raiding?", "what raids has X done?", "how many
        clears?"). Identify them by Bungie name, position ("second"), or "last". A
        full Bungie name (Guardian#1234) is looked up directly even if they weren't
        in the scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "raid_report")
        if not p.membership_id:
            return _private_notice(p, "raid_report")
        return await _clear_report_response(p, "raid")

    @tool
    async def dungeon_report(player: str = "") -> str:
        """Full dungeon history for one player from the scouted roster (raid.report
        style, for dungeons). Per dungeon: CLEARS = final-encounter completions
        (checkpoint runs included), and FASTEST = a verified start-to-finish full
        clear (None when they've only ever done checkpoints). Use this for ANY
        question about a player's dungeon ability, experience, or history ("how good
        is X at dungeons?", "what dungeons has X done?", "how many Prophecy clears?").
        Identify them by Bungie name, position ("second"), or "last". A full Bungie
        name (Guardian#1234) is looked up directly even if they weren't in the
        scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "dungeon_report")
        if not p.membership_id:
            return _private_notice(p, "dungeon_report")
        return await _clear_report_response(p, "dungeon")

    @tool
    async def trials_report(player: str = "") -> str:
        """How good a player is at Trials of Osiris (Destiny's flagship competitive
        PvP mode): lifetime matches, win rate, K/D, and a skill rating (Below average
        / Average / Above average / Excellent). Use this for ANY question about a
        player's Trials ability ("how good is X at Trials?", "is X cracked at Trials?",
        "what's X's Trials K/D?", "is this player a sweat?"). Identify them by Bungie
        name, position ("second"), or "last". A full Bungie name (Guardian#1234) is
        looked up directly even if they weren't in the scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "trials_report")
        if not p.membership_id:
            return _private_notice(p, "trials_report")
        report = await _trials_report_for(p)
        if report.matches == 0:
            return _notice("trials_report", "no_record", (
                f"{p.bungie_name} has no Trials of Osiris matches on record "
                "(never played, or their profile is private)."
            ))
        lines = [
            f"{p.bungie_name} — Trials of Osiris",
            f"  Matches: {report.matches} (won {report.wins}, {round(report.win_rate * 100)}% win rate)",
            f"  K/D: {report.kd} ({report.kills} kills / {report.deaths} deaths)",
            f"  Assists: {report.assists}",
        ]
        if report.flawless is not None:
            lines.append(f"  Flawless runs (all-time): {report.flawless}")
        lines.append(f"  Rating: {report.rating}")
        return TrialsResponse(
            bungie_name=report.bungie_name,
            matches=report.matches,
            wins=report.wins,
            win_rate=report.win_rate,
            kills=report.kills,
            deaths=report.deaths,
            assists=report.assists,
            kd=report.kd,
            rating=report.rating,
            flawless=report.flawless,
            summary="\n".join(lines),
        ).model_dump_json()

    @tool
    async def crucible_report(player: str = "") -> str:
        """How good a player is at BASE Crucible (regular PvP — Control, Clash,
        Rumble, Iron Banner, etc.), as opposed to Trials of Osiris. Reports their
        all-time matches, win rate, K/D, KDA, and a skill rating (Below average /
        Average / Above average / Excellent). Use this for ANY question about a
        player's general PvP/Crucible ability ("how good is X at Crucible/PvP?",
        "what's X's Crucible K/D?", "is X good at PvP?"). For TRIALS specifically use
        trials_report instead. Identify the player by Bungie name, position
        ("second"), or "last"; a full Bungie name (Guardian#1234) is looked up
        directly even if they weren't in the scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "crucible_report")
        if not p.membership_id:
            return _private_notice(p, "crucible_report")
        report = await _crucible_report_for(p)
        if report.matches == 0:
            return _notice("crucible_report", "no_record", (
                f"{p.bungie_name} has no Crucible matches on record "
                "(never played PvP, or their profile is private)."
            ))
        # Headline kill count is the career "Guardians defeated" metric (kills +
        # assists, all Crucible — the number players see on stat trackers), falling
        # back to final-blow kills only when a player's metrics are private. K/D stays
        # the standard final-blows ratio (Bungie's killsDeathsRatio), independent of
        # the kill count shown.
        kills = report.opponents_defeated if report.opponents_defeated is not None else report.kills
        summary = "\n".join([
            f"{p.bungie_name} — Crucible (all PvP)",
            f"  Guardian kills: {kills}",
            f"  K/D: {report.kd}",
            f"  Matches: {report.matches} (won {report.wins}, {round(report.win_rate * 100)}% win rate)",
            f"  Assists: {report.assists}",
        ])
        return CrucibleResponse(
            bungie_name=report.bungie_name,
            matches=report.matches,
            wins=report.wins,
            win_rate=report.win_rate,
            kd=report.kd,
            kda=report.kda,
            kills=report.kills,
            deaths=report.deaths,
            assists=report.assists,
            guardian_kills=kills,
            opponents_defeated=report.opponents_defeated,
            summary=summary,
        ).model_dump_json()

    @tool
    async def competitive_report(player: str = "") -> str:
        """How good a player is at the ranked COMPETITIVE playlist specifically (the
        sweaty 3v3 ranked mode — Survival/Showdown etc.), as opposed to base Crucible
        or Trials. Reports their LIFETIME competitive matches, win/loss, win rate, K/D,
        KAD, kills, deaths, and assists. Use this only when the user names
        "competitive"/"comp"/"ranked" ("how good is X at comp?", "X's competitive
        K/D?"). For general Crucible/PvP use crucible_report; for Trials use
        trials_report. Identify the player by Bungie name, position ("second"), or
        "last"; a full Bungie name (Guardian#1234) is looked up directly even if they
        weren't in the scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "competitive_report")
        if not p.membership_id:
            return _private_notice(p, "competitive_report")
        report = await _competitive_report_for(p)
        if report.matches == 0:
            return _notice("competitive_report", "no_record", (
                f"{p.bungie_name} has no Competitive matches on record "
                "(never played ranked, or their profile is private)."
            ))
        losses = report.matches - report.wins
        summary = "\n".join([
            f"{p.bungie_name} — Competitive (ranked, lifetime)",
            f"  Matches: {report.matches} (W/L {report.wins}-{losses}, {round(report.win_rate * 100)}% win rate)",
            f"  K/D: {report.kd}   KAD: {report.kda}",
            f"  Kills: {report.kills}   Deaths: {report.deaths}   Assists: {report.assists}",
        ])
        return PvPModeResponse(
            kind="competitive_report",
            bungie_name=report.bungie_name,
            matches=report.matches,
            wins=report.wins,
            losses=losses,
            win_rate=report.win_rate,
            kd=report.kd,
            kda=report.kda,
            kills=report.kills,
            deaths=report.deaths,
            assists=report.assists,
            summary=summary,
        ).model_dump_json()

    @tool
    async def iron_banner_report(player: str = "") -> str:
        """How good a player is at IRON BANNER specifically (the recurring 6v6
        Power-enabled Crucible event). Reports their LIFETIME Iron Banner matches,
        win/loss, win rate, K/D, KAD, kills, deaths, and assists. Use this only when
        the user names "Iron Banner" or "IB" ("how good is X at Iron Banner?", "X's IB
        K/D?"). For general Crucible/PvP use crucible_report; for Trials use
        trials_report. Identify the player by Bungie name, position ("second"), or
        "last"; a full Bungie name (Guardian#1234) is looked up directly even if they
        weren't in the scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "iron_banner_report")
        if not p.membership_id:
            return _private_notice(p, "iron_banner_report")
        report = await _iron_banner_report_for(p)
        if report.matches == 0:
            return _notice("iron_banner_report", "no_record", (
                f"{p.bungie_name} has no Iron Banner matches on record "
                "(never played Iron Banner, or their profile is private)."
            ))
        losses = report.matches - report.wins
        summary = "\n".join([
            f"{p.bungie_name} — Iron Banner (lifetime)",
            f"  Matches: {report.matches} (W/L {report.wins}-{losses}, {round(report.win_rate * 100)}% win rate)",
            f"  K/D: {report.kd}   KAD: {report.kda}",
            f"  Kills: {report.kills}   Deaths: {report.deaths}   Assists: {report.assists}",
        ])
        return PvPModeResponse(
            kind="iron_banner_report",
            bungie_name=report.bungie_name,
            matches=report.matches,
            wins=report.wins,
            losses=losses,
            win_rate=report.win_rate,
            kd=report.kd,
            kda=report.kda,
            kills=report.kills,
            deaths=report.deaths,
            assists=report.assists,
            summary=summary,
        ).model_dump_json()

    @tool
    async def gambit_report(player: str = "") -> str:
        """How good a player is at GAMBIT (Destiny's PvEvP mode — bank motes, summon a
        Primeval, invade the enemy team). Reports LIFETIME matches, win/loss, invasion
        kills (Guardians killed while invading), motes deposited and denied, Primeval
        damage, and PvE mob kills. Use this for ANY question about a player's Gambit
        ability ("how good is X at Gambit?", "how many invasion kills does X have?",
        "is X a good invader?"). Note: Gambit has NO single K/D — mob (PvE) kills and
        invasion (Guardian) kills are reported separately. Identify the player by
        Bungie name, position ("second"), or "last"; a full Bungie name (Guardian#1234)
        is looked up directly even if they weren't in the scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "gambit_report")
        if not p.membership_id:
            return _private_notice(p, "gambit_report")
        report = await _gambit_report_for(p)
        if report.matches == 0:
            return _notice("gambit_report", "no_record", (
                f"{p.bungie_name} has no Gambit matches on record "
                "(never played Gambit, or their profile is private)."
            ))
        losses = report.matches - report.wins
        lines = [
            f"{p.bungie_name} — Gambit (lifetime)",
            f"  Matches: {report.matches} (W/L {report.wins}-{losses}, {round(report.win_rate * 100)}% win rate)",
            f"  Invasion kills (Guardians): {report.invasion_kills}",
            f"  Motes deposited: {report.motes_deposited}   Motes denied: {report.motes_denied}",
            f"  Primeval damage: {report.primeval_damage:,}",
            f"  Mob kills (PvE): {report.mob_kills}",
        ]
        # Invasions / blockers aren't tracked for older-era play (they read 0 even for
        # players who clearly invaded) — only show them when Bungie has the data.
        if report.invasions or report.blockers_sent:
            lines.append(f"  Invasions: {report.invasions}   Blockers sent: {report.blockers_sent}")
        return GambitResponse(
            bungie_name=report.bungie_name,
            matches=report.matches,
            wins=report.wins,
            losses=losses,
            win_rate=report.win_rate,
            invasion_kills=report.invasion_kills,
            mob_kills=report.mob_kills,
            deaths=report.deaths,
            assists=report.assists,
            motes_deposited=report.motes_deposited,
            motes_denied=report.motes_denied,
            primeval_damage=report.primeval_damage,
            invasions=report.invasions,
            blockers_sent=report.blockers_sent,
            summary="\n".join(lines),
        ).model_dump_json()

    @tool
    async def nightfall_report(player: str = "") -> str:
        """How good a player is at GRANDMASTER endgame content — Nightfalls, the GM
        Conquests that replaced them in The Edge of Fate, and Ultimate Conquests (the
        tier above GM, counted in). Reports lifetime Grandmaster-and-above clears
        (every era combined), the top GM activities, and best legacy per-strike
        Nightfall scores. Use this for ANY question about a player's Nightfall /
        Grandmaster / GM / Conquest ability ("how good is X at Nightfalls?", "how many
        GMs has X done?", "X's best Nightfall score?"). Identify the player by Bungie
        name, position ("second"), or "last"; a full Bungie name (Guardian#1234) is
        looked up directly even if they weren't in the scouted activity."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "nightfall_report")
        if not p.membership_id:
            return _private_notice(p, "nightfall_report")
        report = await _nightfall_report_for(p)
        if report.gm_clears == 0 and not report.best_scores:
            return _notice("nightfall_report", "no_record", (
                f"{p.bungie_name} has no Grandmaster clears or Nightfall scores on record "
                "(never played them, or their profile is private)."
            ))
        legacy_clears = report.gm_clears - report.conquest_clears
        lines = [
            f"{p.bungie_name} — Grandmaster Nightfalls & Conquests (lifetime)",
            f"  Grandmaster clears: {report.gm_clears} — "
            f"{legacy_clears} legacy (pre–Edge of Fate GM Nightfalls) · "
            f"{report.conquest_clears} current era (GM & Ultimate Conquests)",
        ]
        for e in report.gm_entries:
            label = e.name
            if e.name == "Grandmaster Nightfall":
                # The weekly rotating GM's activity name carries no strike, so those
                # clears can only be reported as one pooled bucket.
                label += " (weekly rotation — strike not recorded by Bungie)"
            if 0 < e.conquest_clears < e.clears:
                era = f" ({e.clears - e.conquest_clears} legacy · {e.conquest_clears} current era)"
            elif e.conquest_clears:
                era = " (current era)"
            else:
                era = ""
            lines.append(f"  - {label}: {e.clears} clears{era}")
        if report.best_scores:
            scores = " · ".join(f"{strike} {score:,}" for strike, score in report.best_scores)
            lines.append(f"  Best Nightfall scores (legacy, pre–Edge of Fate): {scores}")
        return NightfallResponse(
            bungie_name=report.bungie_name,
            gm_clears=report.gm_clears,
            legacy_clears=legacy_clears,
            conquest_clears=report.conquest_clears,
            top_entries=[_clear_entry(e) for e in report.gm_entries],
            best_scores=[
                NightfallScore(strike=strike, score=score) for strike, score in report.best_scores
            ],
            summary="\n".join(lines),
        ).model_dump_json()

    @tool
    async def activity_report(player: str = "", activity: str = "") -> str:
        """How good a player is at ONE specific raid or dungeon — it auto-detects
        which. Use this whenever the user names a single activity: "how good is X at
        Salvation's Edge?", "how many Prophecy clears does X have?", "what's X's
        fastest King's Fall?". Reports that activity's CLEARS (final-encounter
        completions) and FASTEST FULL CLEAR (verified start-to-finish, or "none" if
        they've only done checkpoints). Identify the player by Bungie name, position
        ("second"), or "last"; a full Bungie name is looked up directly. For a
        player's WHOLE raid or dungeon history, use raid_report / dungeon_report."""
        p = await _resolve_player(ctx, player)
        if p is None:
            return _unresolved_notice(ctx, player, "activity_report")
        if not p.membership_id:
            return _private_notice(p, "activity_report")
        if not activity.strip():
            return _notice("activity_report", "needs_activity_arg",
                           "Which raid or dungeon? Name one — e.g. \"Salvation's Edge\" or \"Prophecy\".")
        match = _resolve_activity_family(ctx, activity)
        if match is None:
            return _notice("activity_report", "unknown_activity",
                           f"I don't recognize a raid or dungeon called '{activity}'.")
        family, kind = match

        report = await _clear_report_for(p, kind)
        entry = next((e for e in report.entries if e.name == family), None)
        if entry is None:
            return _notice("activity_report", "no_record",
                           f"{p.bungie_name} has no {family} clears on record.")
        if not entry.full_clears_checked:
            char_ids = await _player_character_ids(ctx, p)
            mode = _CLEAR_KINDS[kind][0]
            # Verify just this one activity (shares the cached ClearStat object).
            await _verify_fastest_clears(
                ctx, p, ClearReport(p.bungie_name, entry.clears, [entry]),
                char_ids, {family: _groups(kind)[family]}, mode,
            )

        lines = [
            f"{p.bungie_name} — {family} ({kind})",
            f"  Clears (final-encounter completions): {entry.clears}",
        ]
        if entry.fastest_seconds:
            lines.append(f"  Fastest full clear: {_fmt_duration(entry.fastest_seconds)}")
        else:
            lines.append(
                "  Fastest full clear: none verified — their fastest completions "
                "were checkpoint runs"
            )
        lines.append(_CLEARS_NOTE)
        return ActivityResponse(
            bungie_name=p.bungie_name,
            activity=family,
            activity_kind="raid" if kind == "raid" else "dungeon",
            clears=entry.clears,
            fastest_seconds=entry.fastest_seconds,
            fastest_display=_fmt_duration(entry.fastest_seconds) if entry.fastest_seconds else None,
            full_clear=_full_clear_status(entry),
            summary="\n".join(lines),
        ).model_dump_json()

    @tool
    async def weekly_report() -> str:
        """What's going on in Destiny THIS WEEK (the weekly reset content): the
        FEATURED raids and dungeons (this week's rotators — their weekly challenge
        is active), every other rotator's availability, and the Nightfall tiers with their live
        modifiers — the week's "burns": Surges (bonus outgoing element damage),
        Threats (extra incoming element damage), Overcharged weapons, Champions,
        Shields, and Banes. Use for ANY "this week" question: "what's the featured
        raid/dungeon?", "what are this week's burns/surges/modifiers?", "what's the
        nightfall this week?", "what should I run this week?", and pinnacle
        questions ("what's the weekly pinnacle gear?") — weekly pinnacle rewards
        were RETIRED in The Edge of Fate, and this report explains what replaced
        them."""
        try:
            profile = await ctx.service.get_profile(
                ctx.membership_type, ctx.membership_id,
                [COMPONENT_CHARACTER_ACTIVITIES, COMPONENT_STRING_VARIABLES],
            )
        except BungieAPIError:
            profile = {}
        content = parse_weekly(
            profile,
            ctx.manifest.raid_groups(),
            ctx.manifest.dungeon_groups(),
            ctx.manifest.modifier_display,
            ctx.manifest.activity_name,
        )
        if not (content.raids or content.dungeons or content.nightfalls):
            return _notice("weekly_report", "no_record",
                           "I couldn't read this week's activities from your profile.")

        def mod_line(m: Any) -> str:
            # Short descriptions ride along ("Arc Surge (25% bonus to outgoing Arc
            # damage)"); long ones (champion lists etc.) stay name-only.
            desc = m.description.strip().rstrip(".")
            return f"{m.name} ({desc})" if desc and len(desc) <= 60 else m.name

        def activity_line(a: Any) -> str:
            top = next((t for t in a.tiers if t.label == "Master"), None)
            mods = highlight_modifiers(top.modifiers) if top else []
            tag = "FEATURED this week" if a.featured else "/".join(t.label for t in a.tiers)
            line = f"  - {a.name} [{tag}]"
            if mods:
                line += ": " + "; ".join(mod_line(m) for m in mods)
            return line

        lines = ["This week in the system:"]
        if content.raids:
            lines.append("Raids:")
            lines.extend(activity_line(a) for a in content.raids)
        if content.dungeons:
            lines.append("Dungeons:")
            lines.extend(activity_line(a) for a in content.dungeons)
        if content.nightfalls:
            lines.append("Nightfall (this week's burns):")
            for t in content.nightfalls:
                mods = "; ".join(mod_line(m) for m in highlight_modifiers(t.modifiers))
                lines.append(f"  - {t.label}: {mods}" if mods else f"  - {t.label}")
        lines.append(
            "  Note: weekly pinnacle rewards were retired in The Edge of Fate — "
            "higher Portal difficulty tiers drop higher-tier gear instead."
        )

        def tier_info(t: Any) -> WeeklyTierInfo:
            return WeeklyTierInfo(
                label=t.label,
                modifiers=[
                    WeeklyModifierInfo(name=m.name, description=m.description)
                    for m in t.modifiers
                ],
            )

        def activity_info(a: Any) -> WeeklyActivityInfo:
            return WeeklyActivityInfo(
                name=a.name,
                kind=a.kind,
                featured=a.featured,
                tiers=[tier_info(t) for t in a.tiers],
            )

        return WeeklyResponse(
            raids=[activity_info(a) for a in content.raids],
            dungeons=[activity_info(a) for a in content.dungeons],
            nightfalls=[tier_info(t) for t in content.nightfalls],
            summary="\n".join(lines),
        ).model_dump_json()

    @tool
    async def optimize_stats(
        targets: list[StatGoal],
        character_class: str = "",
        armor_sets: list[str] | None = None,
    ) -> str:
        """Re-optimize the STATS of the build the Guardian is CURRENTLY WEARING by
        searching all their armor, then EQUIP the best set on the guardian. It keeps the
        exotic they have equipped (their subclass and mods aren't armor, so they're
        untouched). This is a stat optimizer, NOT a build maker: the user only says the
        stats they want; the equipped exotic is detected automatically — never ask them
        which exotic.

        Use for any "fix my stats" ask: "optimize for 100 health and 100 grenade", "max
        super", "give me 100 health then melee". It moves the chosen pieces onto the
        guardian (including a better-rolled copy of the SAME equipped exotic, if one is
        owned), equips them, sockets the stat mods, Tier-5 tuning mods, and artifice +3
        mods needed to hit the target, AND carries your old build's functional mods,
        shaders, and ornaments onto the swapped-in pieces — exotic ornament included —
        so the guardian ends up build-ready and looking the same. (Socket writes are
        slow, so this can take a moment.)

        - `targets`: the stats to aim for, IN PRIORITY ORDER (most important first). Each
          goal has a `stat` (one of weapons/health/class/grenade/super/melee) and a
          `value` to reach. The engine gets each stat as close to its goal as it can, in
          order. To MAXIMIZE a stat, set value 200. Map the user's words like this:
            "100 health, then grenade"   -> [{stat:health,value:100}, {stat:grenade,value:200}]
            "100 health and 100 grenade" -> [{stat:health,value:100}, {stat:grenade,value:100}]
            "max super"                  -> [{stat:super,value:200}]
        - `character_class`: titan/hunter/warlock; defaults to the current guardian.
        - `armor_sets`: OPTIONAL armor set name(s) the user wants the build to wear, for
          the set-bonus perks (e.g. "use the Techeun's Regalia set", "mix Last Discipline
          and Techsec"). ONE set aims for up to 4 of its pieces (the 4-piece bonus); TWO
          sets aim for 2 of each (both 2-piece bonuses) — always in the non-exotic slots,
          ranked above the stat goals. Names are fuzzy-matched against the sets the user
          owns; owning fewer pieces than the goal degrades gracefully. Max two sets. The
          report lists each set's 2-piece/4-piece perks, what they do, and whether they
          are active — explain the active bonuses to the user in plain language.
        """
        raw = await refresh_profile(ctx)

        if character_class.strip():
            char = _resolve_class(ctx, character_class)
            if char is None:
                return f"No character matching '{character_class}'."
        else:
            char = _active_character(ctx)
        if char is None:
            return "I couldn't tell which guardian to optimize — name the class and try again."
        class_name = char.class_name

        pieces = armor_pieces_from_profile(raw, ctx.manifest, class_name)
        if not pieces:
            return (
                f"I couldn't read your {class_name} armor stats. The optimizer needs "
                "item-stat data — make sure the manifest is up to date and try again."
            )

        exotic_id = equipped_exotic_armor(raw, ctx.manifest, char.character_id)
        if exotic_id is None:
            return (
                f"You don't have an exotic armor piece equipped on your {class_name}. "
                "Equip the exotic you want to keep, then ask me to optimize your stats."
            )
        locked = next((p for p in pieces if p.instance_id == exotic_id), None)
        if locked is None:
            return "I couldn't read your equipped exotic's stats — try again in a moment."

        # Resolve requested armor-set names against the sets this class actually owns
        # pieces of (fuzzy: exact → substring → closest match, like everywhere else).
        requested_sets = [s for s in (armor_sets or []) if s and s.strip()]
        if len(requested_sets) > 2:
            return (
                "I can aim for at most two armor sets at once — one set (up to 4 pieces "
                "for its 4-piece bonus) or two sets (2 pieces each)."
            )
        set_hashes: tuple[int, ...] = ()
        owned_sets: dict[str, int] = {}
        if requested_sets:
            for p in pieces:
                if p.set_hash and not p.is_exotic:
                    owned_sets.setdefault(ctx.manifest.set_name(p.set_hash), p.set_hash)
            set_hashes, unmatched = _resolve_armor_sets(requested_sets, owned_sets)
            if unmatched:
                available = ", ".join(sorted(owned_sets)) or "none"
                return (
                    f"I couldn't match {', '.join(repr(u) for u in unmatched)} to an armor "
                    f"set you own {class_name.title()} pieces of. Sets you have: {available}."
                )

        # Reserve, per slot, the energy the old build's functional mods will need once
        # carried over, so the optimizer sizes each stat mod to actually fit alongside them.
        pieces = _reserve_carried_mod_energy(ctx, raw, char.character_id, pieces)

        try:
            request = StatOptimizationRequest(
                class_name=class_name,
                locked_exotic_instance_id=locked.instance_id,
                targets=_goal_pairs(targets),
                max_results=3,
                set_hashes=set_hashes,
            )
            results = optimize(request, pieces)
        except BuildEngineError as exc:
            return f"I couldn't run that optimization: {exc}"

        if not results:
            return (
                f"I couldn't assemble a full {class_name} armor set around {locked.name} "
                "— you may be missing a piece in one slot."
            )

        # Auto-equip the optimizer's top pick on the guardian (transfer the pieces over,
        # then equip them as a set — paced and throttle-aware to respect Bungie limits).
        best = results[0]
        entries = [
            ctx.item_index[p.instance_id]
            for p in best.pieces
            if p.instance_id in ctx.item_index
        ]
        equipped, problems = await _equip_build(ctx, char.character_id, entries)
        # Bungie leaves freshly transferred+equipped pieces stale (every socket write
        # 1679s) for a bit — let them settle before we socket anything.
        if equipped:
            await asyncio.sleep(_EQUIP_SETTLE_SECONDS)
        # Socket the stat mods and carry over the old build's mods + look, then reconcile
        # against a fresh read. (Slow writes, so this can take a moment.)
        applied, already, mod_problems = await _apply_build_mods(ctx, raw, char.character_id, best)
        return _format_equipped(
            class_name, locked.name, best, equipped, problems, applied, mod_problems,
            already=already,
            set_summary=_set_summary(
                best,
                {h: ctx.manifest.set_name(h) for h in set_hashes},
                {h: ctx.manifest.set_perks(h) for h in set_hashes},
            ),
        )

    return [
        get_characters,
        search_item,
        inspect_item,
        god_roll,
        list_inventory,
        list_vault,
        list_postmaster,
        remove_item,
        remove_all_items,
        move_item,
        pull_from_postmaster,
        scout_players,
        analyze_player,
        raid_report,
        dungeon_report,
        trials_report,
        crucible_report,
        competitive_report,
        iron_banner_report,
        gambit_report,
        nightfall_report,
        activity_report,
        rank_players,
        weekly_report,
        optimize_stats,
    ]
