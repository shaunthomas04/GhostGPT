"""Translate a live Bungie profile into the engine's `ArmorPiece`s.

The only impure-ish corner of the build engine: it reads an already-fetched profile
dict (no network of its own) plus the manifest, and emits the pure `ArmorPiece`s the
optimizer ranks. Kept apart from `optimizer`/`armor_search` so those stay free of
Bungie's data shapes.

Recovering each piece's `base` (archetype roll + masterwork, the fixed part) is the
subtle bit: the live stats from component 304 already include the currently-socketed
stat mod and tuning, which the optimizer is free to change — so they're stripped back
out. They're identified structurally by the SHAPE of a plug's stat investment, not by
hardcoded plug hashes: a general stat mod is +5/+10 to a single stat; tuning is a ±5
two-stat trade or +1 to all six. Masterwork and the archetype roll don't match either
shape, so they correctly stay in `base`. (Validate against live gear with
`scripts/probe_armor.py`.)

Gear tier comes from the instance component's `gearTier` (verified live; legacy
pre-Edge-of-Fate pieces report 0). Each piece's tuning options come from its tuning
socket's reusable plugs (`tuning_socket_options`) — also verified live: Tier 5 pieces
offer +5/-5 trades toward one fixed stat plus Balanced Tuning; lower tiers show the
socket locked (invisible), so they get no options.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterator

from ghostgpt.build_engine.armor import ArmorPiece, slot_for_bucket
from ghostgpt.build_engine.stat_calculator import (
    ARTIFICE_BONUS,
    STAT_HASH_TO_NAME,
    STAT_HASHES,
    StatBlock,
)

if TYPE_CHECKING:
    from ghostgpt.manifest import ItemDef, ManifestService

ARMOR_ITEM_TYPE = 2
TIER_TYPE_EXOTIC = 6
_CLASS_TYPE_TO_NAME = {0: "titan", 1: "hunter", 2: "warlock"}
_CLASS_NAME_TO_TYPE = {name: t for t, name in _CLASS_TYPE_TO_NAME.items()}
_ARMOR_STAT_HASHES = frozenset(STAT_HASHES.values())
_STAT_MOD_VALUES = frozenset({5, 10})


def armor_pieces_from_profile(
    raw: dict[str, Any], manifest: ManifestService, class_name: str
) -> list[ArmorPiece]:
    """Every armor piece the given class owns (characters + vault), as `ArmorPiece`s
    ready for the optimizer. Pieces whose stats weren't returned (private/missing) are
    skipped. Requires the profile to have been fetched with item stats (304), instances
    (300), and sockets (305)."""
    item_components = raw.get("itemComponents", {})
    wanted_type = _CLASS_NAME_TO_TYPE.get(class_name)
    pieces: list[ArmorPiece] = []
    for instance_id, item_hash in _instances(raw):
        definition = manifest.item(item_hash)
        if definition is None or definition.item_type != ARMOR_ITEM_TYPE:
            continue
        # (item_hash is set on the piece below so the optimizer can group exotic copies.)
        slot = slot_for_bucket(definition.bucket_hash)
        if slot is None:
            continue
        if wanted_type is not None and definition.class_type != wanted_type:
            continue
        live = _live_stats(item_components, instance_id)
        if live.total() == 0:
            continue  # stats not returned for this instance — can't optimize it
        tuning = tuning_socket_options(manifest, item_components, instance_id)
        artifice = artifice_socket_info(manifest, item_components, instance_id)
        pieces.append(
            ArmorPiece(
                instance_id=instance_id,
                name=definition.name,
                slot=slot,
                class_name=_CLASS_TYPE_TO_NAME.get(definition.class_type, class_name),
                is_exotic=definition.tier_type == TIER_TYPE_EXOTIC,
                base=_base_stats(manifest, item_components, instance_id, live),
                gear_tier=_gear_tier(item_components, instance_id),
                energy_capacity=_energy_capacity(item_components, instance_id),
                reserved_energy=_reserved_energy(manifest, item_components, instance_id),
                item_hash=item_hash,
                set_hash=manifest.item_set(item_hash) or 0,
                tuning_trades=tuning[1] if tuning else (),
                tuning_balanced=tuning[2] if tuning else False,
                is_artifice=artifice is not None,
                artifice_current=artifice[1] if artifice else None,
                artifice_locked=(
                    artifice is None
                    and has_locked_artifice_socket(manifest, item_components, instance_id)
                ),
            )
        )
    return pieces


def equipped_exotic_armor(
    raw: dict[str, Any], manifest: ManifestService, character_id: str
) -> str | None:
    """The instance id of the exotic armor piece currently equipped on the character, or
    None if none is. By game rule a character wears at most one exotic armor — that's the
    piece the stat optimizer locks (the rest of the build is what gets re-optimized)."""
    equipped = raw.get("characterEquipment", {}).get("data", {}).get(character_id, {})
    for item in equipped.get("items", []):
        instance_id = item.get("itemInstanceId")
        definition = manifest.item(item["itemHash"])
        if (
            instance_id
            and definition is not None
            and definition.item_type == ARMOR_ITEM_TYPE
            and definition.tier_type == TIER_TYPE_EXOTIC
        ):
            return instance_id
    return None


def _instances(raw: dict[str, Any]) -> Iterator[tuple[str, int]]:
    """(instance id, item hash) for every instanced item across vault, character bags,
    and equipped slots."""
    buckets = [raw.get("profileInventory", {}).get("data", {})]
    buckets += list(raw.get("characterInventories", {}).get("data", {}).values())
    buckets += list(raw.get("characterEquipment", {}).get("data", {}).values())
    for bucket in buckets:
        for item in bucket.get("items", []):
            instance_id = item.get("itemInstanceId")
            if instance_id:
                yield instance_id, item["itemHash"]


def _live_stats(item_components: dict[str, Any], instance_id: str) -> StatBlock:
    raw = (
        item_components.get("stats", {}).get("data", {})
        .get(instance_id, {}).get("stats", {})
    )
    return StatBlock.from_hash_values({int(h): s.get("value", 0) for h, s in raw.items()})


def _energy_capacity(item_components: dict[str, Any], instance_id: str) -> int:
    instance = item_components.get("instances", {}).get("data", {}).get(instance_id, {})
    return int(instance.get("energy", {}).get("energyCapacity", 0) or 0)


def _gear_tier(item_components: dict[str, Any], instance_id: str) -> int:
    """The item's gear tier from the instance component (verified live): 1–5 for
    Edge-of-Fate gear, 0 for legacy pieces that predate the tier system."""
    instance = item_components.get("instances", {}).get("data", {}).get(instance_id, {})
    return int(instance.get("gearTier", 0) or 0)


def _socketed_plug_hashes(item_components: dict[str, Any], instance_id: str) -> list[int]:
    sockets = (
        item_components.get("sockets", {}).get("data", {})
        .get(instance_id, {}).get("sockets", [])
    )
    return [int(s["plugHash"]) for s in sockets if s.get("plugHash")]


def _is_stat_mod(investment: dict[int, int]) -> bool:
    """A general stat mod: +5 or +10 to exactly one stat, nothing else."""
    nonzero = {h: v for h, v in investment.items() if v}
    return len(nonzero) == 1 and next(iter(nonzero.values())) in _STAT_MOD_VALUES


def _is_tuning(investment: dict[int, int]) -> bool:
    """A tuning plug: a ±5 two-stat trade, or +1 to all six (balanced)."""
    nonzero = {h: v for h, v in investment.items() if v}
    if len(nonzero) == 2 and sorted(nonzero.values()) == [-5, 5]:
        return True
    return len(nonzero) == 6 and set(nonzero.values()) == {1}


def _tuning_trade_pair(investment: dict[int, int]) -> tuple[str, str] | None:
    """The (plus_stat, minus_stat) of a ±5 tuning-trade plug, or None if the
    investment isn't that shape."""
    nonzero = {h: v for h, v in investment.items() if v}
    if len(nonzero) != 2 or sorted(nonzero.values()) != [-5, 5]:
        return None
    plus = next((h for h, v in nonzero.items() if v == 5), None)
    minus = next((h for h, v in nonzero.items() if v == -5), None)
    if plus not in STAT_HASH_TO_NAME or minus not in STAT_HASH_TO_NAME:
        return None
    return STAT_HASH_TO_NAME[plus], STAT_HASH_TO_NAME[minus]


# Plug names that mark the tuning socket even when it holds no trade-shaped plug.
# (Needed because the masterwork "Upgrade Armor" plug shares Balanced Tuning's
# +1-to-all investment shape, so shape alone can't identify the socket.)
_TUNING_SOCKET_NAMES = frozenset({"balanced tuning", "empty tuning mod socket"})

# The artifice intrinsic perk's display name (its plug marks a piece as artifice
# even when the artifice mod socket itself is empty).
_ARTIFICE_INTRINSIC = "artifice armor"

# Plug names on a legacy piece whose artifice socket exists but is still locked
# (verified live on old exotics): the socket shows "Locked Artifice Socket" with
# "Upgrade to Artifice Armor" as its only option. Upgrading costs in-game materials,
# so the engine only FLAGS it — it never counts the +3 or attempts the upgrade.
_ARTIFICE_LOCKED_NAMES = frozenset({"locked artifice socket", "upgrade to artifice armor"})


def has_locked_artifice_socket(
    manifest: ManifestService, item_components: dict[str, Any], instance_id: str
) -> bool:
    """True when the piece has an artifice socket that still needs its in-game
    upgrade (a "Locked Artifice Socket" / "Upgrade to Artifice Armor" plug)."""
    for plug_hash in _socketed_plug_hashes(item_components, instance_id):
        definition = manifest.item(plug_hash)
        if definition is not None and definition.name.casefold() in _ARTIFICE_LOCKED_NAMES:
            return True
    return False


def _artifice_mod_stat(definition: "ItemDef | None") -> str | None:
    """The stat an artifice "X Forged" mod boosts (+3 to exactly one stat, and the
    plug's type name says Artifice — the name guard keeps any other +3-shaped plug
    from ever matching), or None if the plug isn't one."""
    if definition is None or "artifice" not in definition.item_type_name.casefold():
        return None
    nonzero = {h: v for h, v in definition.investment_stats.items() if v}
    if len(nonzero) != 1:
        return None
    ((stat_hash, value),) = nonzero.items()
    if value != ARTIFICE_BONUS or stat_hash not in STAT_HASH_TO_NAME:
        return None
    return STAT_HASH_TO_NAME[stat_hash]


def artifice_socket_info(
    manifest: ManifestService, item_components: dict[str, Any], instance_id: str
) -> tuple[int, str | None] | None:
    """Find an item's artifice (+3 Forged) socket: (socket index, stat of the Forged
    mod currently socketed or None if the socket is empty). None when the piece isn't
    artifice.

    Verified live: a socketed Forged mod identifies the socket directly. A piece with
    an EMPTY artifice socket is recognized by its "Artifice Armor" intrinsic plug, and
    the mod socket sits immediately before the intrinsic (reusablePlugs is empty for
    it, so there's nothing better to key on) — a wrong index is rejected harmlessly at
    insert time."""
    sockets = (
        item_components.get("sockets", {}).get("data", {})
        .get(instance_id, {}).get("sockets", [])
    )
    intrinsic_index: int | None = None
    for index, socket in enumerate(sockets):
        plug_hash = socket.get("plugHash")
        definition = manifest.item(plug_hash) if plug_hash else None
        stat = _artifice_mod_stat(definition)
        if stat is not None:
            return index, stat
        if definition is not None and definition.name.casefold() == _ARTIFICE_INTRINSIC:
            intrinsic_index = index
    if intrinsic_index is not None and intrinsic_index > 0:
        return intrinsic_index - 1, None
    return None


def tuning_socket_options(
    manifest: ManifestService, item_components: dict[str, Any], instance_id: str
) -> tuple[int, tuple[tuple[str, str], ...], bool] | None:
    """Find an item's tuning socket and what it can hold, from live socket +
    reusable-plug data: (socket index, available (plus, minus) trades, balanced
    available). None when the piece has no usable tuning socket (legacy gear, or
    the socket is still locked/invisible on lower tiers).

    Verified live: the socket is identified by trade-shaped reusable plugs or by
    the "Empty Tuning Mod Socket" / "Balanced Tuning" plugs; a Tier 5 piece offers
    trades toward ONE fixed stat (all five others as the minus), plus Balanced."""
    sockets = (
        item_components.get("sockets", {}).get("data", {})
        .get(instance_id, {}).get("sockets", [])
    )
    reusable = (
        item_components.get("reusablePlugs", {}).get("data", {})
        .get(instance_id, {}).get("plugs", {})
    )
    for index, socket in enumerate(sockets):
        if not (socket.get("isVisible", True) and socket.get("isEnabled", True)):
            continue
        candidates = [socket.get("plugHash")]
        candidates += [p.get("plugItemHash") for p in reusable.get(str(index), [])]
        trades: set[tuple[str, str]] = set()
        balanced = False
        named_tuning = False
        for plug_hash in candidates:
            definition = manifest.item(plug_hash) if plug_hash else None
            if definition is None:
                continue
            pair = _tuning_trade_pair(definition.investment_stats)
            name = definition.name.casefold()
            if pair is not None:
                trades.add(pair)
            elif name in _TUNING_SOCKET_NAMES:
                named_tuning = True
                balanced = balanced or name == "balanced tuning"
        if trades or named_tuning:
            return index, tuple(sorted(trades)), balanced
    return None


def _base_stats(
    manifest: ManifestService, item_components: dict[str, Any], instance_id: str, live: StatBlock
) -> StatBlock:
    """Strip the swappable stat plugs (the current stat mod, tuning, and artifice
    Forged mod) off the live stats, leaving the fixed base. Masterwork and the
    archetype roll don't match any of those shapes, so they're preserved."""
    base = live
    for plug_hash in _socketed_plug_hashes(item_components, instance_id):
        definition = manifest.item(plug_hash)
        if definition is None or not definition.investment_stats:
            continue
        if (
            _is_stat_mod(definition.investment_stats)
            or _is_tuning(definition.investment_stats)
            or _artifice_mod_stat(definition) is not None
        ):
            base = base - StatBlock.from_hash_values(definition.investment_stats)
    return base


def _reserved_energy(
    manifest: ManifestService, item_components: dict[str, Any], instance_id: str
) -> int:
    """Energy the kept mods consume — everything socketed except the general stat mod,
    whose socket the optimizer re-picks (tuning costs 0). What's left is free for a new
    stat mod."""
    reserved = 0
    for plug_hash in _socketed_plug_hashes(item_components, instance_id):
        definition = manifest.item(plug_hash)
        if definition is None or _is_stat_mod(definition.investment_stats):
            continue
        reserved += definition.energy_cost
    return reserved
