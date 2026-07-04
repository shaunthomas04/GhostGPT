"""Deterministic tests for the god_roll tool and the manifest weapon index.

No network: a real ManifestService is loaded with a synthetic item table (the index
is built lazily from it, so no download happens), and the tool never touches the
Bungie service. Proves the typo-tolerant name resolution, the light.gg link, dummy
filtering, and Adept-variant handling.
"""

from pathlib import Path
from typing import Any

from ghostgpt.inventory import SessionContext
from ghostgpt.manifest import ItemDef, ManifestService
from ghostgpt.tools import create_tools

KINETIC_BUCKET = 1498876634
ENERGY_BUCKET = 2465295065
CONSUMABLE_BUCKET = 1469714392  # where dummy/display copies live

# Same name, two versions. The NEWER reissue has the LOWER hash — hashes are random,
# so recency comes from the manifest row index (real case: The Messenger (Adept)).
FATEBRINGER_NEW = 100   # index 500 — the latest version, must win
FATEBRINGER_OLD = 901   # index 20
MESSENGER = 300
MESSENGER_ADEPT = 301
GJALLARHORN_DUMMY = 400  # display-only copy, not in a weapon bucket


class StubService:
    async def get_profile(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {}


def _manifest(tmp_path: Path) -> ManifestService:
    manifest = ManifestService(api_key="test", cache_dir=tmp_path)
    manifest._items = {
        FATEBRINGER_NEW: ItemDef("Fatebringer", 3, "Hand Cannon", 4, 3, KINETIC_BUCKET, index=500),
        FATEBRINGER_OLD: ItemDef("Fatebringer", 3, "Hand Cannon", 4, 3, KINETIC_BUCKET, index=20),
        MESSENGER: ItemDef("The Messenger", 3, "Pulse Rifle", 4, 3, ENERGY_BUCKET),
        MESSENGER_ADEPT: ItemDef("The Messenger (Adept)", 3, "Pulse Rifle", 4, 3, ENERGY_BUCKET),
        GJALLARHORN_DUMMY: ItemDef("Gjallarhorn", 3, "Rocket Launcher", 6, 3, CONSUMABLE_BUCKET),
    }
    return manifest


def _tools(tmp_path: Path) -> dict[str, Any]:
    ctx = SessionContext(
        service=StubService(),  # type: ignore[arg-type]
        manifest=_manifest(tmp_path),
        membership_type=3,
        membership_id="m1",
    )
    return {t.name: t for t in create_tools(ctx)}


def test_weapon_index_groups_reissues_and_drops_dummies(tmp_path: Path) -> None:
    index = _manifest(tmp_path).weapon_index()

    assert index["Fatebringer"] == (FATEBRINGER_NEW, FATEBRINGER_OLD)
    # The dummy Gjallarhorn sits in a non-weapon bucket — it must not resolve.
    assert "Gjallarhorn" not in index


async def test_god_roll_exact_name(tmp_path: Path) -> None:
    result = await _tools(tmp_path)["god_roll"].ainvoke({"weapon": "Fatebringer"})

    assert "Fatebringer — Legendary Hand Cannon" in result
    # Among same-name reissues, the LATEST version (highest manifest index) is
    # linked — even though the older one has the higher hash.
    assert f"https://www.light.gg/db/items/{FATEBRINGER_NEW}" in result
    assert f"items/{FATEBRINGER_OLD}" not in result


async def test_god_roll_tolerates_misspelling(tmp_path: Path) -> None:
    result = await _tools(tmp_path)["god_roll"].ainvoke({"weapon": "fatebrnger"})

    # Resolves silently to the canonical name — no "closest match" call-out.
    assert "Fatebringer — Legendary Hand Cannon" in result
    assert f"https://www.light.gg/db/items/{FATEBRINGER_NEW}" in result
    assert "fatebrnger" not in result


async def test_god_roll_links_adept_variant(tmp_path: Path) -> None:
    result = await _tools(tmp_path)["god_roll"].ainvoke({"weapon": "messenger"})

    # Partial name resolves to the base weapon, and the Adept flavor rides along.
    assert f"https://www.light.gg/db/items/{MESSENGER}" in result
    assert f"The Messenger (Adept): https://www.light.gg/db/items/{MESSENGER_ADEPT}" in result


async def test_god_roll_unknown_weapon(tmp_path: Path) -> None:
    result = await _tools(tmp_path)["god_roll"].ainvoke({"weapon": "zzzzqqqqxx"})

    assert "couldn't match" in result
    assert "light.gg" not in result
