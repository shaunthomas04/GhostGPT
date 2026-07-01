"""Bridge the optimizer's abstract stat-mod placements to real Bungie plugs/sockets.

The optimizer says "+10 health" (a stat and a magnitude); to actually socket it we need
the manifest's plug hash for the "Major Health Mod" plug and the socket index it goes
into on a given armor piece. Pure lookups over the manifest + a profile's socket data —
no network, no LLM.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ghostgpt.build_engine.armor_adapter import _is_stat_mod
from ghostgpt.build_engine.stat_calculator import STAT_HASH_TO_NAME

if TYPE_CHECKING:
    from ghostgpt.manifest import ManifestService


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
    """The index of the general stat-mod socket on an item — the socket whose currently
    socketed plug is a stat mod — or None if it can't be identified from current plugs."""
    for index, socket in enumerate(instance_sockets):
        plug_hash = socket.get("plugHash")
        if not plug_hash:
            continue
        definition = manifest.item(plug_hash)
        if definition is not None and _is_stat_mod(definition.investment_stats):
            return index
    return None
