"""Tests for the engine→Bungie mod bridge: resolving stat-mod plug hashes and finding
the stat-mod socket. Offline, over a stub manifest."""

from ghostgpt.build_engine.mods import (
    artifice_plug_hashes,
    cosmetics_in_sockets,
    functional_mods_in_sockets,
    is_functional_mod,
    stat_mod_plug_hashes,
    stat_mod_socket_index,
    tuning_plug_hashes,
)
from ghostgpt.build_engine.stat_calculator import STAT_HASHES
from ghostgpt.manifest import ItemDef

H, G = STAT_HASHES["health"], STAT_HASHES["grenade"]
W = STAT_HASHES["weapons"]


class StubManifest:
    def __init__(self, defs: dict[int, ItemDef]) -> None:
        self._items = defs

    def item(self, item_hash: int) -> ItemDef | None:
        return self._items.get(item_hash)


def _mod(name: str, stat: int, value: int) -> ItemDef:
    return ItemDef(name, 19, "Armor Mod", 4, 3, 0, {stat: value}, 1)


def _manifest() -> StubManifest:
    return StubManifest({
        1: _mod("Minor Health Mod", H, 5),
        2: _mod("Major Health Mod", H, 10),
        3: _mod("Minor Grenade Mod", G, 5),
        4: _mod("Some Seasonal Health Boost", H, 5),  # same investment, non-canonical name
        5: ItemDef("A Helmet", 2, "Helmet", 4, 0, 3448274439, {H: 30}, 0),  # not a stat mod
    })


def test_stat_mod_plug_hashes_maps_stat_and_value_to_plug() -> None:
    plugs = stat_mod_plug_hashes(_manifest())
    assert plugs[("health", 5)] == 1  # canonical "Minor Health Mod" wins over the boost
    assert plugs[("health", 10)] == 2
    assert plugs[("grenade", 5)] == 3
    # The +30 helmet roll is not a socketable stat mod.
    assert ("health", 30) not in plugs


def test_stat_mod_socket_index_finds_the_stat_socket() -> None:
    manifest = _manifest()
    sockets = [
        {"plugHash": 999},  # unknown / non-stat plug
        {"plugHash": 2},    # Major Health Mod → the stat-mod socket
        {"plugHash": 0},
    ]
    assert stat_mod_socket_index(sockets, manifest) == 1


def test_stat_mod_socket_index_falls_back_to_socket_zero() -> None:
    # No stat mod currently socketed (e.g. a fresh vault piece) → default to socket 0,
    # the general mod socket on every Armor 3.0 piece.
    assert stat_mod_socket_index([{"plugHash": 999}, {"plugHash": 0}], _manifest()) == 0
    # A truly socketless item has nothing to target.
    assert stat_mod_socket_index([], _manifest()) is None


# ── functional-mod carryover ──────────────────────────────────────────────────


def _carry_manifest() -> StubManifest:
    return StubManifest({
        1: ItemDef("Heavy Ammo Finder", 19, "Helmet Mod", 4, 3, 0, {}, 1),      # functional
        2: ItemDef("Font of Wisdom", 19, "General Armor Mod", 4, 3, 0, {}, 4),  # functional
        3: _mod("Major Health Mod", H, 10),                                     # stat mod (skip)
        4: ItemDef("Tuning", 19, "Tuning", 4, 3, 0, {W: 5, G: -5}, 0),          # tuning (skip)
        5: ItemDef("Chroma Rush Shader", 19, "Shader", 4, 3, 0, {}, 0),         # cosmetic (0 energy, skip)
        6: ItemDef("Empty Mod Socket", 19, "Armor Mod", 4, 3, 0, {}, 0),        # empty (0 energy, skip)
    })


def test_is_functional_mod_only_accepts_energy_costing_gameplay_mods() -> None:
    m = _carry_manifest()
    assert is_functional_mod(m.item(1))       # finder
    assert is_functional_mod(m.item(2))       # font
    assert not is_functional_mod(m.item(3))   # stat mod — optimizer's job
    assert not is_functional_mod(m.item(4))   # tuning
    assert not is_functional_mod(m.item(5))   # shader (0 energy)
    assert not is_functional_mod(m.item(6))   # empty socket (0 energy)


def _cosmetic_manifest() -> StubManifest:
    return StubManifest({
        1: ItemDef("Rivalry Blacksand", 19, "Shader", 4, 3, 0, {}, 0),
        2: ItemDef("Luxe Sleeves", 19, "Hunter Universal Ornament", 4, 1, 0, {}, 0),
        3: ItemDef("Pathfinder's Helmet", 2, "Helmet", 4, 1, 3448274439, {}, 0),  # set-specific ornament
        4: ItemDef("Vulcan's Heart", 19, "Titan Ornament", 6, 0, 0, {}, 0),  # exotic ornament
        5: ItemDef("Default Ornament", 19, "", 2, 3, 0, {}, 0),  # bare ornament socket
        9: ItemDef("Default Shader", 19, "Shader", 4, 3, 0, {}, 0),
    })


def test_cosmetics_in_sockets_returns_shader_and_universal_ornament_indices() -> None:
    manifest = _cosmetic_manifest()
    # Shader at socket 4, universal ornament at socket 10 — carried at those same indices.
    sockets = [{"plugHash": 0}] * 4 + [{"plugHash": 1}] + [{"plugHash": 0}] * 5 + [{"plugHash": 2}]
    assert cosmetics_in_sockets(sockets, manifest) == [(4, 1), (10, 2)]


def test_cosmetics_in_sockets_skips_set_ornaments_by_default() -> None:
    manifest = _cosmetic_manifest()
    # A set-specific ornament (item type 2) is excluded by default...
    sockets = [{"plugHash": 0}] * 10 + [{"plugHash": 3}]
    assert cosmetics_in_sockets(sockets, manifest) == []


def test_cosmetics_in_sockets_includes_set_ornament_when_asked() -> None:
    manifest = _cosmetic_manifest()
    # ...but carried for class items when include_set_ornament is set.
    sockets = [{"plugHash": 0}] * 10 + [{"plugHash": 3}]
    assert cosmetics_in_sockets(sockets, manifest, include_set_ornament=True) == [(10, 3)]


def test_cosmetics_in_sockets_skips_exotic_ornaments_by_default() -> None:
    manifest = _cosmetic_manifest()
    # An exotic ornament (exotic-tier Mod plug) is tied to its exotic — excluded unless
    # the replacement is another copy of the same exotic.
    sockets = [{"plugHash": 0}] * 10 + [{"plugHash": 4}]
    assert cosmetics_in_sockets(sockets, manifest) == []


def test_cosmetics_in_sockets_carries_default_ornament_to_strip_transmog() -> None:
    manifest = _cosmetic_manifest()
    # A bare ornament socket (the "Default Ornament" plug) is carried like a real
    # ornament: replaying it strips whatever ornament the swapped-in piece was wearing,
    # so a build with no transmog stays bare.
    sockets = [{"plugHash": 0}] * 10 + [{"plugHash": 5}]
    assert cosmetics_in_sockets(sockets, manifest) == [(10, 5)]


def test_cosmetics_in_sockets_includes_exotic_ornament_when_asked() -> None:
    manifest = _cosmetic_manifest()
    # Shader at socket 4, exotic ornament at socket 10 — both carried onto the swapped-in
    # copy of the same exotic when include_exotic_ornament is set.
    sockets = [{"plugHash": 0}] * 4 + [{"plugHash": 1}] + [{"plugHash": 0}] * 5 + [{"plugHash": 4}]
    assert cosmetics_in_sockets(sockets, manifest, include_exotic_ornament=True) == [(4, 1), (10, 4)]


def test_artifice_plug_hashes_matches_forged_mods_only() -> None:
    manifest = StubManifest({
        1: ItemDef("Grenade Forged", 19, "Artifice Armor Mod", 2, 3, 0, {G: 3}, 0),
        2: ItemDef("Health Forged", 19, "Artifice Armor Mod", 2, 3, 0, {H: 3}, 0),
        # Same +3 shape but not an artifice plug — the type-name guard excludes it.
        3: ItemDef("Some Seasonal Boost", 19, "General Armor Mod", 4, 3, 0, {H: 3}, 0),
    })
    plugs = artifice_plug_hashes(manifest)
    assert plugs == {"grenade": 1, "health": 2}


def test_tuning_plug_hashes_maps_trades_by_shape_and_balanced_by_name() -> None:
    all_plus_one = {h: 1 for h in STAT_HASHES.values()}
    manifest = StubManifest({
        1: ItemDef("+Health / -Weapons", 19, "General Armor Mod", 4, 3, 0, {H: 5, W: -5}, 0),
        2: ItemDef("+Grenade / -Health", 19, "General Armor Mod", 4, 3, 0, {G: 5, H: -5}, 0),
        # Masterwork-track plug: same +1-all shape as Balanced but the wrong name —
        # must never be offered as the balanced tuning plug.
        3: ItemDef("Upgrade Armor", 19, "", 2, 3, 0, all_plus_one, 0),
        4: ItemDef("Balanced Tuning", 19, "General Armor Mod", 4, 3, 0, all_plus_one, 0),
    })
    plugs = tuning_plug_hashes(manifest)
    assert plugs[("health", "weapons")] == 1
    assert plugs[("grenade", "health")] == 2
    assert plugs[None] == 4  # Balanced by name, not the Upgrade Armor decoy


def test_functional_mods_in_sockets_returns_index_and_plug() -> None:
    sockets = [
        {"plugHash": 3},   # stat mod — skipped
        {"plugHash": 1},   # finder → carry
        {"plugHash": 5},   # shader — skipped
        {"plugHash": 2},   # font → carry
        {"plugHash": 0},   # empty
    ]
    assert functional_mods_in_sockets(sockets, _carry_manifest()) == [(1, 1), (3, 2)]
