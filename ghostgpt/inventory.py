"""Live inventory index and per-session context.

`refresh_profile` fetches the full profile through BungieService and flattens it
into a flat instance-id → IndexedItem map (characters + vault), plus a character
map. Pure translation of an already-fetched profile — the only I/O is the single
`get_profile` call. Each item records its socketed perk/mod names so tools can
match rolls like "Fatebringer with explosive payload".
"""

from dataclasses import dataclass, field
from typing import Any

from ghostgpt.bungie_service import CLASS_NAMES, PROFILE_COMPONENTS, BungieService
from ghostgpt.manifest import TIER_NAMES, ManifestService
from ghostgpt.scouting import (
    ClearReport,
    CrucibleReport,
    GambitReport,
    NightfallReport,
    PlayerExperience,
    ScoutedActivity,
    TrialsReport,
)

VAULT = "vault"
POSTMASTER_BUCKET_HASH = 215593132  # the "Lost Items" / Postmaster bucket


@dataclass(slots=True)
class CharacterInfo:
    character_id: str
    class_name: str  # "titan" | "hunter" | "warlock"
    light: int
    date_last_played: str = ""  # ISO 8601 (UTC); newest = current guardian


@dataclass(slots=True)
class IndexedItem:
    instance_id: str
    item_hash: int
    name: str
    location: str  # VAULT or a character_id
    equipped: bool
    item_type: int
    item_type_name: str
    tier_name: str
    perks: list[str]  # all selectable perk/plug names (both columns), lowercased


@dataclass(slots=True)
class PostmasterItem:
    item_hash: int
    instance_id: str  # "" for uninstanced stacks (materials, etc.)
    name: str
    quantity: int
    character_id: str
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
    postmaster: list[PostmasterItem] = field(default_factory=list)
    active_character_id: str = ""  # the guardian the user is currently playing
    # Player Scouting state (cached for follow-up questions about the roster).
    # `last_scout` is whatever roster is currently in focus (it changes whenever the
    # user scouts a specific mode). `fireteam` is the stable most-recent-activity
    # roster — the people the user is actually playing with — preserved across
    # mode-specific scouts so a teammate can always be resolved by name.
    last_scout: ScoutedActivity | None = None
    fireteam: ScoutedActivity | None = None
    player_analyses: dict[str, PlayerExperience] = field(default_factory=dict)
    raid_reports: dict[str, ClearReport] = field(default_factory=dict)
    dungeon_reports: dict[str, ClearReport] = field(default_factory=dict)
    trials_reports: dict[str, TrialsReport] = field(default_factory=dict)
    crucible_reports: dict[str, CrucibleReport] = field(default_factory=dict)
    competitive_reports: dict[str, CrucibleReport] = field(default_factory=dict)
    iron_banner_reports: dict[str, CrucibleReport] = field(default_factory=dict)
    gambit_reports: dict[str, GambitReport] = field(default_factory=dict)
    nightfall_reports: dict[str, NightfallReport] = field(default_factory=dict)
    player_aggregates: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def character_by_class(ctx: SessionContext, class_name: str) -> CharacterInfo | None:
    wanted = class_name.strip().casefold()
    for char in ctx.characters.values():
        if char.class_name == wanted:
            return char
    return None


async def refresh_profile(ctx: SessionContext) -> dict[str, Any]:
    """Fetch the full profile and rebuild the character + item caches in place."""
    raw: dict[str, Any] = await ctx.service.get_profile(
        ctx.membership_type, ctx.membership_id, PROFILE_COMPONENTS
    )

    ctx.characters = {}
    for char_id, char in raw.get("characters", {}).get("data", {}).items():
        ctx.characters[char_id] = CharacterInfo(
            character_id=char_id,
            class_name=CLASS_NAMES.get(char.get("classType", -1), "unknown"),
            light=char.get("light", 0),
            date_last_played=char.get("dateLastPlayed", ""),
        )
    # The most recently played character is the one the user is on right now.
    # Bungie dates are uniform ISO-8601 UTC, so lexical max == newest.
    ctx.active_character_id = (
        max(ctx.characters.values(), key=lambda c: c.date_last_played).character_id
        if ctx.characters
        else ""
    )

    item_components = raw.get("itemComponents", {})
    sockets_data = item_components.get("sockets", {}).get("data", {})
    reusable_data = item_components.get("reusablePlugs", {}).get("data", {})

    def perks_for(instance_id: str) -> list[str]:
        """Every perk/plug this specific item can show — the currently-socketed
        plug in each socket PLUS all selectable options in both columns. Lets the
        user identify an exact roll by listing several perks."""
        names: set[str] = set()
        for socket in sockets_data.get(instance_id, {}).get("sockets", []):
            plug_hash = socket.get("plugHash")
            if plug_hash and socket.get("isVisible", True):
                names.add(ctx.manifest.item_name(plug_hash).casefold())
        for plugs in reusable_data.get(instance_id, {}).get("plugs", {}).values():
            for plug in plugs:
                plug_hash = plug.get("plugItemHash")
                if plug_hash:
                    names.add(ctx.manifest.item_name(plug_hash).casefold())
        return sorted(names)

    ctx.item_index = {}
    ctx.postmaster = []

    def add_postmaster(item: dict[str, Any], char_id: str) -> None:
        definition = ctx.manifest.item(item["itemHash"])
        ctx.postmaster.append(
            PostmasterItem(
                item_hash=item["itemHash"],
                instance_id=item.get("itemInstanceId", "") or "",
                name=definition.name if definition else f"[{item['itemHash']}]",
                quantity=item.get("quantity", 1),
                character_id=char_id,
                item_type=definition.item_type if definition else 0,
                item_type_name=definition.item_type_name if definition else "",
                tier_name=TIER_NAMES.get(definition.tier_type, "") if definition else "",
            )
        )

    def index_items(items: list[dict[str, Any]], location: str, equipped: bool) -> None:
        for item in items:
            if item.get("bucketHash") == POSTMASTER_BUCKET_HASH:
                # Postmaster items can't be transferred directly — pull them first.
                add_postmaster(item, location)
                continue
            instance_id = item.get("itemInstanceId")
            if not instance_id:
                continue  # uninstanced (stackable) items aren't individually managed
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
                perks=perks_for(instance_id),
            )

    index_items(raw.get("profileInventory", {}).get("data", {}).get("items", []), VAULT, False)
    for char_id, inv in raw.get("characterInventories", {}).get("data", {}).items():
        index_items(inv.get("items", []), char_id, False)
    for char_id, inv in raw.get("characterEquipment", {}).get("data", {}).items():
        index_items(inv.get("items", []), char_id, True)

    return raw
