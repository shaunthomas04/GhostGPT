"""List every Trials flawless / Lighthouse metric with its name, description (date
range), and value — so we can pick the per-era metrics that sum to all-time flawless
without double-counting. Run on an account that HAS gone flawless across seasons.

Usage:  python -m scripts.diagnose_trials "SomeFlawlessPlayer#1234"
"""

import asyncio
import sys

import httpx

from ghostgpt.auth import load_tokens
from ghostgpt.bungie_service import BungieService
from ghostgpt.config import settings
from ghostgpt.manifest import CONTENT_URL, PLATFORM_URL
from ghostgpt.scouting import best_membership, parse_bungie_name


async def def_table(api_key: str, table: str) -> dict:
    async with httpx.AsyncClient(headers={"X-API-Key": api_key}, timeout=180) as c:
        meta = (await c.get(f"{PLATFORM_URL}/Destiny2/Manifest/")).json()["Response"]
        path = meta["jsonWorldComponentContentPaths"]["en"][table]
        return (await c.get(CONTENT_URL + path)).json()


async def main(bungie_name: str) -> None:
    tokens = load_tokens()
    async with BungieService(tokens["access_token"], settings.bungie_api_key) as svc:
        member = best_membership(await svc.search_player_by_bungie_name(*parse_bungie_name(bungie_name)) or [])
        mt, mid = int(member["membershipType"]), str(member["membershipId"])
        profile = await svc.get_profile(mt, mid, [1100])
        metrics = (profile.get("metrics", {}).get("data", {}) or {}).get("metrics", {}) or {}
        mdefs = await def_table(settings.bungie_api_key, "DestinyMetricDefinition")

        rows = []
        for h, data in metrics.items():
            dp = mdefs.get(h, {}).get("displayProperties", {})
            name, desc = dp.get("name", ""), dp.get("description", "")
            text = f"{name} {desc}".casefold()
            # Trials flawless metrics: mention flawless/lighthouse AND a Trials concept.
            if ("flawless" in text or "lighthouse" in text) and "strike" not in text \
                    and not any(d in name.casefold() for d in (
                        "dungeon", "throne", "pit of", "prophecy", "grasp", "duality",
                        "spire", "ghosts", "warlord", "vesper", "sundered", "equilibrium",
                        "solo")):
                prog = data.get("objectiveProgress", {}).get("progress", 0)
                rows.append((prog, h, name, desc))

        for prog, h, name, desc in sorted(rows, reverse=True):
            print(f"{prog:>6}  {h}  {name!r}\n         {desc!r}\n")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "Slizzy#1876"))
