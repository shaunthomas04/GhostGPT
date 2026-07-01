"""Run the optimize_stats agent tool directly (no LLM), to test it end to end.

    python -m scripts.optimize                       # hunter, 100 health + 100 melee
    python -m scripts.optimize hunter health:100 melee:100
    python -m scripts.optimize titan super:200        # maximize super

Args: the class, then any number of "stat:value" goals IN PRIORITY ORDER. The six stats
are weapons, health, class, grenade, super, melee. To maximize a stat, aim high (200).

⚠️ This is the real tool: it TRANSFERS + EQUIPS armor and SOCKETS stat mods on your
account (socket writes are slow, so give it a minute). Read-only inspection lives in the
REPL snippet from the walkthrough instead.
"""

import asyncio
import json
import sys

from ghostgpt.audit import JsonlAuditLogger
from ghostgpt.auth import is_token_expired, load_tokens, refresh_access_token
from ghostgpt.bungie_service import BungieService
from ghostgpt.config import settings
from ghostgpt.inventory import SessionContext
from ghostgpt.manifest import ManifestService
from ghostgpt.tools import create_tools


async def main() -> None:
    character_class = sys.argv[1] if len(sys.argv) > 1 else "hunter"
    pairs = sys.argv[2:] or ["health:100", "melee:100"]
    try:
        targets = json.dumps(
            [{"stat": p.split(":")[0], "value": int(p.split(":")[1])} for p in pairs]
        )
    except (ValueError, IndexError):
        print('Goals must look like "stat:value", e.g. health:100 melee:100')
        return

    tokens = load_tokens()
    if tokens is None:
        print("No saved tokens — run `python -m ghostgpt.cli` once to authenticate.")
        return
    if is_token_expired(tokens):
        tokens = await refresh_access_token(tokens)

    print("Loading manifest...")
    manifest = ManifestService(settings.bungie_api_key, settings.ghostgpt_home / "manifest")
    await manifest.load()

    audit = JsonlAuditLogger(settings.ghostgpt_home / "audit.log")
    async with BungieService(tokens["access_token"], settings.bungie_api_key, audit=audit) as service:
        ctx = SessionContext(
            service=service,
            manifest=manifest,
            membership_type=tokens["membership_type"],
            membership_id=tokens["membership_id"],
        )
        optimize_stats = next(t for t in create_tools(ctx) if t.name == "optimize_stats")
        print(f"Optimizing {character_class} for {targets} ...\n")
        result = await optimize_stats.ainvoke(
            {"targets": targets, "character_class": character_class}
        )
        print(result)


if __name__ == "__main__":
    asyncio.run(main())
