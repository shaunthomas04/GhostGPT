"""Tests for the engine→Bungie mod bridge: resolving stat-mod plug hashes and finding
the stat-mod socket. Offline, over a stub manifest."""

from ghostgpt.build_engine.mods import stat_mod_plug_hashes, stat_mod_socket_index
from ghostgpt.build_engine.stat_calculator import STAT_HASHES
from ghostgpt.manifest import ItemDef

H, G = STAT_HASHES["health"], STAT_HASHES["grenade"]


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


def test_stat_mod_socket_index_returns_none_when_absent() -> None:
    sockets = [{"plugHash": 999}, {"plugHash": 0}]
    assert stat_mod_socket_index(sockets, _manifest()) is None
