"""Dump the equipped build's socket + energy layout, to fix mod application correctly.

    python -m scripts.probe_build            # current guardian
    python -m scripts.probe_build hunter

For each equipped armor piece it prints energy capacity/used and, per socket, the
current plug with our classification (STAT MOD / FUNCTIONAL / tuning / masterwork /
cosmetic / empty) and its energy cost — plus which socket our detector thinks is the
stat-mod socket, and the total energy the functional mods consume. Read-only.

This is what tells us: (a) where the stat-mod socket is on a class item whose socket is
empty, (b) whether "requirements not met" is really an energy overflow, and (c) how much
energy the carried functional mods need on the new piece.
"""

import asyncio
import sys

from ghostgpt.auth import is_token_expired, load_tokens, refresh_access_token
from ghostgpt.build_engine.armor_adapter import _is_stat_mod, _is_tuning
from ghostgpt.build_engine.mods import (
    functional_mods_in_sockets,
    is_functional_mod,
    stat_mod_socket_index,
)
from ghostgpt.bungie_service import (
    COMPONENT_CHARACTER_EQUIPMENT,
    COMPONENT_CHARACTERS,
    COMPONENT_ITEM_INSTANCES,
    COMPONENT_ITEM_SOCKETS,
    BungieService,
)
from ghostgpt.config import settings
from ghostgpt.manifest import ITEM_TYPE_ARMOR, CLASS_TYPE_NAMES, ManifestService


def _classify(definition) -> str:
    if definition is None:
        return "unknown"
    if _is_stat_mod(definition.investment_stats):
        return "STAT MOD"
    if _is_tuning(definition.investment_stats):
        return "tuning"
    if is_functional_mod(definition):
        return "FUNCTIONAL"
    if definition.item_type == 19:
        return "cosmetic/empty"
    return f"other(type {definition.item_type})"


async def main() -> None:
    wanted = sys.argv[1].casefold() if len(sys.argv) > 1 else ""

    tokens = load_tokens()
    if tokens is None:
        print("No saved tokens — run `python -m ghostgpt.cli` once to authenticate.")
        return
    if is_token_expired(tokens):
        tokens = await refresh_access_token(tokens)

    print("Loading manifest...")
    manifest = ManifestService(settings.bungie_api_key, settings.ghostgpt_home / "manifest")
    await manifest.load()

    async with BungieService(tokens["access_token"], settings.bungie_api_key) as service:
        raw = await service.get_profile(
            tokens["membership_type"],
            tokens["membership_id"],
            [COMPONENT_CHARACTERS, COMPONENT_CHARACTER_EQUIPMENT,
             COMPONENT_ITEM_INSTANCES, COMPONENT_ITEM_SOCKETS],
        )

    chars = raw.get("characters", {}).get("data", {})
    equipment = raw.get("characterEquipment", {}).get("data", {})
    components = raw.get("itemComponents", {})
    sockets_data = components.get("sockets", {}).get("data", {})
    instances = components.get("instances", {}).get("data", {})

    for char_id, char in chars.items():
        class_name = CLASS_TYPE_NAMES.get(char.get("classType", -1), "?")
        if wanted and class_name != wanted:
            continue
        for item in equipment.get(char_id, {}).get("items", []):
            instance_id = item.get("itemInstanceId")
            definition = manifest.item(item["itemHash"])
            if not instance_id or definition is None or definition.item_type != ITEM_TYPE_ARMOR:
                continue
            sockets = sockets_data.get(instance_id, {}).get("sockets", [])
            capacity = instances.get(instance_id, {}).get("energy", {}).get("energyCapacity", 0)
            used = sum(
                (manifest.item(s["plugHash"]).energy_cost if s.get("plugHash") and manifest.item(s["plugHash"]) else 0)
                for s in sockets
            )
            print(f"\n=== {definition.name} — energy {used}/{capacity} ===")
            for index, socket in enumerate(sockets):
                plug_hash = socket.get("plugHash")
                if not plug_hash:
                    continue
                plug = manifest.item(plug_hash)
                cost = plug.energy_cost if plug else 0
                print(f"  socket {index:>2}: {manifest.item_name(plug_hash):32} "
                      f"[{_classify(plug):14}] energy {cost}")
            stat_idx = stat_mod_socket_index(sockets, manifest)
            funcs = functional_mods_in_sockets(sockets, manifest)
            func_energy = sum(manifest.item(h).energy_cost for _, h in funcs if manifest.item(h))
            print(f"  -> stat-mod socket detected at: {stat_idx}")
            print(f"  -> functional mods: {[(i, manifest.item_name(h)) for i, h in funcs]}")
            print(f"  -> functional mods use {func_energy} energy of {capacity}")


if __name__ == "__main__":
    asyncio.run(main())
