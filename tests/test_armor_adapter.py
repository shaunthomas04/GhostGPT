"""Tests for the live profile → ArmorPiece adapter.

Offline: a synthetic profile dict (the shape Bungie returns) plus a stub manifest. The
focus is the tricky part — recovering each piece's fixed `base` by stripping the
currently-socketed stat mod/tuning, while leaving masterwork and the archetype roll in.
"""

from ghostgpt.build_engine.armor_adapter import (
    armor_pieces_from_profile,
    equipped_exotic_armor,
)
from ghostgpt.build_engine.stat_calculator import STAT_HASHES
from ghostgpt.manifest import ItemDef

H, G = STAT_HASHES["health"], STAT_HASHES["grenade"]
W = STAT_HASHES["weapons"]
HELMET_BUCKET = 3448274439

# Hashes used in the synthetic profile.
HELM, EXO_HELM, HUNTER_HELM = 1001, 1002, 1003
HEALTH_MOD, FUNC_MOD, TUNING = 2001, 2002, 2003


class StubManifest:
    def __init__(self, defs: dict[int, ItemDef]) -> None:
        self._defs = defs

    def item(self, item_hash: int) -> ItemDef | None:
        return self._defs.get(item_hash)


def _armor(name: str, *, exotic: bool = False, cls: int = 0) -> ItemDef:
    return ItemDef(name, 2, "Helmet", 6 if exotic else 4, cls, HELMET_BUCKET)


def _manifest() -> StubManifest:
    return StubManifest({
        HELM: _armor("Legendary Helm"),
        EXO_HELM: _armor("Hazardous Helm", exotic=True),
        HUNTER_HELM: _armor("Hunter Helm", cls=1),
        # A general stat mod: +10 health (cost 3).
        HEALTH_MOD: ItemDef("Health Mod", 19, "Armor Mod", 4, 3, 0, {H: 10}, 3),
        # A functional mod: no stats, costs 1 energy.
        FUNC_MOD: ItemDef("Heavy Ammo Finder", 19, "Armor Mod", 4, 3, 0, {}, 1),
        # A tuning plug: +5 weapons / -5 grenade.
        TUNING: ItemDef("Tuning", 19, "Tuning", 4, 3, 0, {W: 5, G: -5}, 0),
    })


def _profile(items: list[dict], components: dict) -> dict:
    return {
        "characterEquipment": {"data": {"char1": {"items": items}}},
        "itemComponents": components,
    }


def test_base_strips_the_socketed_stat_mod_and_tuning() -> None:
    # Live stats include a +10 health stat mod and a +5/-5 tuning trade; base must
    # subtract both, leaving the archetype roll + masterwork untouched.
    profile = _profile(
        [{"itemHash": HELM, "itemInstanceId": "i1"}],
        {
            "stats": {"data": {"i1": {"stats": {
                str(H): {"value": 68}, str(G): {"value": 35}, str(W): {"value": 25}
            }}}},
            "instances": {"data": {"i1": {"energy": {"energyCapacity": 10}}}},
            "sockets": {"data": {"i1": {"sockets": [
                {"plugHash": HEALTH_MOD}, {"plugHash": FUNC_MOD}, {"plugHash": TUNING}
            ]}}},
        },
    )
    [piece] = armor_pieces_from_profile(profile, _manifest(), "titan")
    # health 68-10=58, weapons 25-5=20, grenade 35-(-5)=40.
    assert piece.base.get("health") == 58
    assert piece.base.get("weapons") == 20
    assert piece.base.get("grenade") == 40
    assert piece.slot == "helmet" and piece.class_name == "titan" and not piece.is_exotic
    assert piece.energy_capacity == 10
    # Reserved = functional mod (1); the stat-mod socket is freed for re-optimization.
    assert piece.reserved_energy == 1
    assert piece.available_energy == 9


def test_exotic_flag_and_class_filter() -> None:
    profile = _profile(
        [
            {"itemHash": EXO_HELM, "itemInstanceId": "exo"},
            {"itemHash": HUNTER_HELM, "itemInstanceId": "hunter"},  # wrong class
        ],
        {
            "stats": {"data": {
                "exo": {"stats": {str(H): {"value": 30}}},
                "hunter": {"stats": {str(H): {"value": 99}}},
            }},
            "instances": {"data": {}},
            "sockets": {"data": {}},
        },
    )
    pieces = armor_pieces_from_profile(profile, _manifest(), "titan")
    assert [p.instance_id for p in pieces] == ["exo"]
    assert pieces[0].is_exotic


def test_equipped_exotic_armor_is_detected() -> None:
    # The optimizer locks whatever exotic armor is currently worn — not a named one.
    items = [
        {"itemHash": HELM, "itemInstanceId": "legendary"},   # equipped legendary
        {"itemHash": EXO_HELM, "itemInstanceId": "exo"},      # equipped exotic
    ]
    raw = {"characterEquipment": {"data": {"char1": {"items": items}}}}
    assert equipped_exotic_armor(raw, _manifest(), "char1") == "exo"


def test_no_equipped_exotic_returns_none() -> None:
    items = [{"itemHash": HELM, "itemInstanceId": "legendary"}]
    raw = {"characterEquipment": {"data": {"char1": {"items": items}}}}
    assert equipped_exotic_armor(raw, _manifest(), "char1") is None


def test_pieces_without_stats_are_skipped() -> None:
    profile = _profile(
        [{"itemHash": HELM, "itemInstanceId": "nostats"}],
        {"stats": {"data": {}}, "instances": {"data": {}}, "sockets": {"data": {}}},
    )
    assert armor_pieces_from_profile(profile, _manifest(), "titan") == []
