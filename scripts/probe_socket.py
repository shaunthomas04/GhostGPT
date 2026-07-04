"""Empirically test whether this app can socket armor stat mods via the Bungie API.

Run after authenticating with the CLI at least once (reuses saved tokens):

    python -m scripts.probe_socket

It targets the STAT-MOD socket on an equipped armor piece, tries to swap the stat mod
for a sibling (e.g. Minor Super Mod -> Minor Grenade Mod), then VERIFIES by re-reading
the socket (Bungie's socket-insert writes are slow and the response often times out, so
trusting the HTTP reply isn't enough), and finally restores the original.

  * If the re-read shows the new mod, socketing WORKS — regardless of timeouts.
  * If it stays unchanged and the errors mention authorization/scope, the
    AdvancedWriteActions scope isn't granted. (1663/1678 "in-game only", 1618 server
    error, and ReadTimeout are NOT scope errors.)

Uses a long HTTP timeout since these writes can take a while.
"""

import asyncio

import httpx

from ghostgpt.auth import is_token_expired, load_tokens, refresh_access_token
from ghostgpt.build_engine.armor_adapter import _is_stat_mod
from ghostgpt.bungie_service import (
    BASE_URL,
    COMPONENT_CHARACTER_EQUIPMENT,
    COMPONENT_CHARACTERS,
    COMPONENT_ITEM_SOCKETS,
    BungieAPIError,
    BungieService,
)
from ghostgpt.config import settings
from ghostgpt.manifest import ITEM_TYPE_ARMOR, ManifestService


def _sibling_stat_mod(manifest, current_hash):
    """A stat-mod plug of the same magnitude as `current_hash` but a different stat."""
    cur = manifest.item(current_hash)
    if cur is None or not _is_stat_mod(cur.investment_stats):
        return None
    cur_stat, cur_value = next(iter(cur.investment_stats.items()))
    for item_hash, definition in manifest._items.items():
        if not _is_stat_mod(definition.investment_stats):
            continue
        stat, value = next(iter(definition.investment_stats.items()))
        if value == cur_value and stat != cur_stat:
            return item_hash
    return None


async def _plug_in_socket(service, tokens, instance_id, index):
    """Re-read what plug is currently in a socket (source of truth, not the HTTP reply).
    Sockets alone come back empty — Bungie only fills itemComponents for items
    enumerated by an inventory component in the same request."""
    raw = await service.get_profile(
        tokens["membership_type"], tokens["membership_id"],
        [COMPONENT_CHARACTER_EQUIPMENT, COMPONENT_ITEM_SOCKETS],
    )
    socks = (
        raw.get("itemComponents", {}).get("sockets", {}).get("data", {})
        .get(instance_id, {}).get("sockets", [])
    )
    return socks[index].get("plugHash") if index < len(socks) else None


async def _try_insert(service, tokens, instance_id, plug_hash, index, char_id):
    """Attempt one insert, tolerating a slow/timed-out response."""
    try:
        await service.insert_socket_plug_free(
            instance_id, plug_hash, index, char_id, tokens["membership_type"]
        )
        print("    insert call returned OK.")
    except BungieAPIError as exc:
        print(f"    insert call raised — status {exc.status}: {exc}")


async def main() -> None:
    tokens = load_tokens()
    if tokens is None:
        print("No saved tokens — run `python -m ghostgpt.cli` once to authenticate.")
        return
    if is_token_expired(tokens):
        tokens = await refresh_access_token(tokens)

    print("Loading manifest...")
    manifest = ManifestService(settings.bungie_api_key, settings.ghostgpt_home / "manifest")
    await manifest.load()

    # A long timeout: socket-insert writes can take well over the default 30s.
    client = httpx.AsyncClient(
        base_url=BASE_URL,
        headers={
            "X-API-Key": settings.bungie_api_key,
            "Authorization": f"Bearer {tokens['access_token']}",
        },
        timeout=httpx.Timeout(120.0, connect=30.0),
    )
    async with BungieService(tokens["access_token"], settings.bungie_api_key, client=client) as service:
        raw = await service.get_profile(
            tokens["membership_type"],
            tokens["membership_id"],
            [COMPONENT_CHARACTERS, COMPONENT_CHARACTER_EQUIPMENT, COMPONENT_ITEM_SOCKETS],
        )
        chars = raw.get("characters", {}).get("data", {})
        equipment = raw.get("characterEquipment", {}).get("data", {})
        sockets_data = raw.get("itemComponents", {}).get("sockets", {}).get("data", {})
        if not chars:
            print("No characters found.")
            return
        char_id = max(chars, key=lambda c: chars[c].get("dateLastPlayed", ""))

        target = next(
            (
                item
                for item in equipment.get(char_id, {}).get("items", [])
                if item.get("itemInstanceId")
                and (d := manifest.item(item["itemHash"])) is not None
                and d.item_type == ITEM_TYPE_ARMOR
            ),
            None,
        )
        if target is None:
            print("No equipped armor found on the current guardian.")
            return

        instance_id = target["itemInstanceId"]
        sockets = sockets_data.get(instance_id, {}).get("sockets", [])
        stat_socket = next(
            (
                (i, s["plugHash"])
                for i, s in enumerate(sockets)
                if s.get("plugHash")
                and (d := manifest.item(s["plugHash"])) is not None
                and _is_stat_mod(d.investment_stats)
            ),
            None,
        )
        if stat_socket is None:
            print("Couldn't find a stat-mod socket on the equipped armor.")
            return
        index, original = stat_socket
        sibling = _sibling_stat_mod(manifest, original)
        if sibling is None:
            print("Couldn't find a sibling stat mod in the manifest.")
            return

        name = manifest.item_name(target["itemHash"])
        print(f"\n{name} — stat-mod socket {index} currently holds: {manifest.item_name(original)}")
        print(f"Attempting to swap in: {manifest.item_name(sibling)}\n")

        await _try_insert(service, tokens, instance_id, sibling, index, char_id)
        await asyncio.sleep(2.0)
        now = await _plug_in_socket(service, tokens, instance_id, index)

        if now == sibling:
            print(f"  ✅ VERIFIED — the socket now holds {manifest.item_name(now)}.")
            print("  Socketing WORKS for this app. Restoring your original mod...")
            await _try_insert(service, tokens, instance_id, original, index, char_id)
            await asyncio.sleep(2.0)
            back = await _plug_in_socket(service, tokens, instance_id, index)
            print(
                f"  restored {manifest.item_name(original)}."
                if back == original
                else f"  ⚠️ socket now holds {manifest.item_name(back)} — set it back in-game."
            )
            print("\n=> Tell me and I'll wire auto-socketing into the optimizer.")
        elif now == original:
            print(f"  ❌ socket unchanged (still {manifest.item_name(now)}) — the insert did not apply.")
            print("\n=> If the error above was about authorization/scope, socketing isn't available.")
        else:
            print(f"  socket now holds {manifest.item_name(now)} (unexpected — check in-game).")


if __name__ == "__main__":
    asyncio.run(main())
