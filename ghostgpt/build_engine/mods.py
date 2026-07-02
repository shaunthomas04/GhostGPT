"""Bridge the optimizer's abstract stat-mod placements to real Bungie plugs/sockets.

The optimizer says "+10 health" (a stat and a magnitude); to actually socket it we need
the manifest's plug hash for the "Major Health Mod" plug and the socket index it goes
into on a given armor piece. Pure lookups over the manifest + a profile's socket data —
no network, no LLM.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ghostgpt.build_engine.armor_adapter import _is_stat_mod, _is_tuning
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


def cosmetics_in_sockets(
    instance_sockets: list[dict[str, Any]], manifest: ManifestService
) -> list[tuple[int, int]]:
    """(socket index, plug hash) for the shader and any UNIVERSAL ornament currently on
    the piece — to replay onto the piece replacing it at the SAME socket index (armor of
    the same slot shares its socket layout, so index-matching is reliable). Set-specific
    ornaments are excluded: they're tied to their own armor and can't apply elsewhere."""
    out: list[tuple[int, int]] = []
    for index, socket in enumerate(instance_sockets):
        plug_hash = socket.get("plugHash")
        if not plug_hash:
            continue
        definition = manifest.item(plug_hash)
        if _is_shader(definition) or _is_universal_ornament(definition):
            out.append((index, plug_hash))
    return out
