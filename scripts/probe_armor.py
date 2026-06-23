"""Probe one real armor piece to validate the build-engine adapter against live data.

Run it after authenticating with the CLI at least once (it reuses the saved tokens):

    python -m scripts.probe_armor          # the current guardian's equipped armor
    python -m scripts.probe_armor warlock  # a specific class

For each equipped armor piece it prints the live stats (component 304), energy, and
every socketed plug's name + stat investment — so we can confirm:
  * which plugs the adapter strips (stat mod = single +5/+10; tuning = ±5 trade), and
  * that the derived `base` and `reserved_energy` match reality.

Read-only. No writes, no LLM. If a number looks off, paste the output back and the
adapter's plug-detection rules get corrected from it.
"""

import asyncio
import sys

from ghostgpt.auth import is_token_expired, load_tokens, refresh_access_token
from ghostgpt.build_engine.armor_adapter import (
    _base_stats,
    _live_stats,
    _reserved_energy,
    _socketed_plug_hashes,
)
from ghostgpt.build_engine.stat_calculator import STAT_NAMES
from ghostgpt.bungie_service import CLASS_NAMES, PROFILE_COMPONENTS, BungieService
from ghostgpt.config import settings
from ghostgpt.manifest import ManifestService


async def main() -> None:
    wanted_class = sys.argv[1].casefold() if len(sys.argv) > 1 else ""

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
            tokens["membership_type"], tokens["membership_id"], PROFILE_COMPONENTS
        )

    item_components = raw.get("itemComponents", {})
    chars = raw.get("characters", {}).get("data", {})
    equipment = raw.get("characterEquipment", {}).get("data", {})

    for char_id, inv in equipment.items():
        class_name = CLASS_NAMES.get(chars.get(char_id, {}).get("classType", -1), "?")
        if wanted_class and class_name != wanted_class:
            continue
        print(f"\n=== {class_name.title()} ({char_id}) — equipped armor ===")
        for item in inv.get("items", []):
            instance_id = item.get("itemInstanceId")
            definition = manifest.item(item["itemHash"])
            if not instance_id or definition is None or definition.item_type != 2:
                continue
            live = _live_stats(item_components, instance_id)
            if live.total() == 0:
                continue
            base = _base_stats(manifest, item_components, instance_id, live)
            instance = item_components.get("instances", {}).get("data", {}).get(instance_id, {})
            cap = instance.get("energy", {}).get("energyCapacity", 0)
            print(f"\n• {definition.name}  (tier {definition.tier_type}, energy {cap})")
            print(f"    live:  {live.as_dict()}")
            print(f"    base:  {base.as_dict()}   reserved_energy={_reserved_energy(manifest, item_components, instance_id)}")
            print(f"    {'stats order: ' + ', '.join(STAT_NAMES)}")
            for plug_hash in _socketed_plug_hashes(item_components, instance_id):
                plug = manifest.item(plug_hash)
                if plug is None:
                    continue
                inv_stats = {k: v for k, v in plug.investment_stats.items() if v}
                if inv_stats or plug.energy_cost:
                    print(f"      plug: {plug.name!r:32} invest={inv_stats} energy={plug.energy_cost}")


if __name__ == "__main__":
    asyncio.run(main())
