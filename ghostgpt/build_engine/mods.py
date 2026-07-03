"""Bridge the optimizer's abstract stat-mod placements to real Bungie plugs/sockets.

The optimizer says "+10 health" (a stat and a magnitude); to actually socket it we need
the manifest's plug hash for the "Major Health Mod" plug and the socket index it goes
into on a given armor piece. Pure lookups over the manifest + a profile's socket data —
no network, no LLM.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ghostgpt.build_engine.armor_adapter import (
    _artifice_mod_stat,
    _is_stat_mod,
    _is_tuning,
    _tuning_trade_pair,
)
from ghostgpt.build_engine.stat_calculator import STAT_HASH_TO_NAME

if TYPE_CHECKING:
    from ghostgpt.manifest import ItemDef, ManifestService

_MOD_ITEM_TYPE = 19  # DestinyItemType.Mod


def _stat_and_value(investment: dict[int, int]) -> tuple[str, int] | None:
    """The (stat name, value) a single-stat mod grants, or None if it isn't one."""
    if not _is_stat_mod(investment):
        return None
    stat_hash, value = next(iter({h: v for h, v in investment.items() if v}.items()))
    return STAT_HASH_TO_NAME[stat_hash], value


def stat_mod_plug_hashes(manifest: ManifestService) -> dict[tuple[str, int], int]:
    """Map (stat name, value) -> the general armor stat-mod plug hash. When several plugs
    share an investment (e.g. a seasonal copy), prefer the canonically-named
    "{Minor|Major} {Stat} Mod"."""
    out: dict[tuple[str, int], int] = {}
    for item_hash, definition in manifest._items.items():
        parsed = _stat_and_value(definition.investment_stats)
        if parsed is None:
            continue
        stat, value = parsed
        name = definition.name.casefold()
        canonical = stat in name and "mod" in name and ("minor" in name or "major" in name)
        if (stat, value) not in out or canonical:
            out[(stat, value)] = item_hash
    return out


def tuning_plug_hashes(manifest: ManifestService) -> dict[tuple[str, str] | None, int]:
    """Map a chosen tuning to its plug hash: (plus_stat, minus_stat) for the +5/-5
    trades, None for Balanced Tuning. Trades are matched by their investment shape
    (unambiguous); Balanced is matched by NAME — its +1-to-all shape is shared by the
    masterwork "Upgrade Armor" track plugs, which must never be socketed here."""
    out: dict[tuple[str, str] | None, int] = {}
    for item_hash, definition in manifest._items.items():
        pair = _tuning_trade_pair(definition.investment_stats)
        if pair is not None:
            out.setdefault(pair, item_hash)
        elif definition.name.casefold() == "balanced tuning":
            out.setdefault(None, item_hash)
    return out


def artifice_plug_hashes(manifest: ManifestService) -> dict[str, int]:
    """Map a stat name to its artifice "X Forged" plug hash (+3 to that one stat).
    Matched by shape + the Artifice type name (see `_artifice_mod_stat`)."""
    out: dict[str, int] = {}
    for item_hash, definition in manifest._items.items():
        stat = _artifice_mod_stat(definition)
        if stat is not None:
            out.setdefault(stat, item_hash)
    return out


def stat_mod_socket_index(
    instance_sockets: list[dict[str, Any]], manifest: ManifestService
) -> int | None:
    """The index of the general stat-mod socket on an item. Preferably the socket that
    currently holds a stat mod; otherwise socket 0, which in Armor 3.0 is the general mod
    socket on every armor piece (so this still finds it when the socket is empty — e.g. a
    fresh vault piece). None only when the item has no sockets at all. A wrong guess just
    gets rejected harmlessly at insert time."""
    for index, socket in enumerate(instance_sockets):
        plug_hash = socket.get("plugHash")
        if not plug_hash:
            continue
        definition = manifest.item(plug_hash)
        if definition is not None and _is_stat_mod(definition.investment_stats):
            return index
    return 0 if instance_sockets else None


def is_functional_mod(definition: "ItemDef") -> bool:
    """True for a gameplay armor mod worth carrying over to a swapped-in piece — a Mod
    that costs energy and is neither a stat mod (the optimizer sets those) nor tuning.
    Cosmetics (shaders/ornaments) and the masterwork socket cost 0 energy or aren't mods,
    so they're excluded; anything mis-included is rejected harmlessly at insert time."""
    return (
        definition.item_type == _MOD_ITEM_TYPE
        and definition.energy_cost > 0
        and not _is_stat_mod(definition.investment_stats)
        and not _is_tuning(definition.investment_stats)
    )


def functional_mods_in_sockets(
    instance_sockets: list[dict[str, Any]], manifest: ManifestService
) -> list[tuple[int, int]]:
    """(socket index, plug hash) for every functional armor mod currently socketed on an
    item — the set to replay onto the piece replacing it."""
    out: list[tuple[int, int]] = []
    for index, socket in enumerate(instance_sockets):
        plug_hash = socket.get("plugHash")
        if not plug_hash:
            continue
        definition = manifest.item(plug_hash)
        if definition is not None and is_functional_mod(definition):
            out.append((index, plug_hash))
    return out


def _is_shader(definition: "ItemDef | None") -> bool:
    return definition is not None and definition.item_type_name.casefold() == "shader"


def _is_universal_ornament(definition: "ItemDef | None") -> bool:
    return definition is not None and "universal ornament" in definition.item_type_name.casefold()


_ARMOR_ITEM_TYPE = 2  # a plug of this type in the ornament socket is a set appearance
_EXOTIC_TIER = 6


def _is_default_ornament(definition: "ItemDef | None") -> bool:
    """The "Default Ornament" plug — an ornament socket holding it means the piece wears
    its own appearance (no transmog). Carried like a real ornament so a swapped-in piece
    that HAS an ornament gets stripped back to match the old build's bare look."""
    return (
        definition is not None
        and definition.item_type == _MOD_ITEM_TYPE
        and definition.name.casefold() == "default ornament"
    )


def _is_exotic_ornament(definition: "ItemDef | None") -> bool:
    """An exotic armor ornament — an exotic-tier Mod plug whose type name is a non-weapon
    ornament (e.g. "Titan Ornament"). Tied to one specific exotic, so it's only safe to
    carry between copies of that same exotic."""
    if definition is None:
        return False
    type_name = definition.item_type_name.casefold()
    return (
        definition.item_type == _MOD_ITEM_TYPE
        and definition.tier_type == _EXOTIC_TIER
        and "ornament" in type_name
        and "weapon" not in type_name
    )


def cosmetics_in_sockets(
    instance_sockets: list[dict[str, Any]],
    manifest: ManifestService,
    include_set_ornament: bool = False,
    include_exotic_ornament: bool = False,
) -> list[tuple[int, int]]:
    """(socket index, plug hash) for the shader and ornament currently on the piece — to
    replay onto the piece replacing it at the SAME socket index (armor of the same slot
    shares its socket layout, so index-matching is reliable).

    Universal ornaments are always included, and so is the "Default Ornament" plug (a
    bare ornament socket) — carrying it strips any ornament the replacement piece was
    wearing, so a build with no transmog stays that way. Set-specific ornaments (the
    item's own set appearance, an armor-type plug) are normally excluded — they're tied
    to their armor — but with `include_set_ornament` we also carry those (used for class
    items, where the user wants the set look preserved); Bungie rejects it if the new
    piece can't wear it, which the reconciliation step reports. Exotic ornaments are
    likewise excluded unless `include_exotic_ornament` — used when the replacement is
    another copy of the SAME exotic (the optimizer only ever swaps exotic for exotic by
    item hash), where the ornament is guaranteed to fit."""
    out: list[tuple[int, int]] = []
    for index, socket in enumerate(instance_sockets):
        plug_hash = socket.get("plugHash")
        if not plug_hash:
            continue
        definition = manifest.item(plug_hash)
        if _is_shader(definition) or _is_universal_ornament(definition) or _is_default_ornament(definition):
            out.append((index, plug_hash))
        elif include_exotic_ornament and _is_exotic_ornament(definition):
            out.append((index, plug_hash))
        elif include_set_ornament and definition is not None and definition.item_type == _ARMOR_ITEM_TYPE:
            out.append((index, plug_hash))
    return out
