"""Tests for manifest activity grouping — the raid/dungeon family maps that drive
clear reporting. Pure and offline: they drive `_group_activities` over a synthetic
`hash -> [name, is_raid, is_dungeon]` table, the same shape the manifest cache holds.
"""

from ghostgpt.manifest import _group_activities


def test_versions_of_an_activity_group_under_one_family() -> None:
    raw = {
        "1": ["King's Fall: Standard", 1, 0],
        "2": ["King's Fall: Master", 1, 0],
        "3": ["King's Fall: Legacy", 1, 0],
    }
    _, raids, dungeons, _ = _group_activities(raw)
    assert raids == {"King's Fall": {1, 2, 3}}
    assert dungeons == {}


def test_crota_mistagged_versions_still_count_as_one_raid() -> None:
    # The real Bungie data bug: Crota's End "Normal"/"Legend" carry the dungeon mode
    # instead of raid. All five hashes must land in the raid family — and NONE in
    # dungeons — so clears earned on the mis-tagged versions aren't dropped.
    raw = {
        "1566480315": ["Crota's End: Standard", 1, 0],
        "107319834": ["Crota's End: Standard", 1, 0],
        "1507509200": ["Crota's End: Master", 1, 0],
        "4179289725": ["Crota's End: Normal", 0, 1],  # mis-tagged as dungeon
        "156253568": ["Crota's End: Legend", 0, 1],   # mis-tagged as dungeon
    }
    _, raids, dungeons, _ = _group_activities(raw)
    assert raids == {
        "Crota's End": {1566480315, 107319834, 1507509200, 4179289725, 156253568}
    }
    assert "Crota's End" not in dungeons


def test_genuine_dungeon_stays_a_dungeon() -> None:
    raw = {
        "10": ["Prophecy", 0, 1],
        "11": ["Warlord's Ruin: Master", 0, 1],
    }
    _, raids, dungeons, _ = _group_activities(raw)
    assert raids == {}
    assert dungeons == {"Prophecy": {10}, "Warlord's Ruin": {11}}


def test_untagged_known_dungeon_is_detected() -> None:
    # The real bug: Bungie sets no raid/dungeon mode on newer dungeons (Vesper's Host,
    # Sundered Doctrine), so mode detection misses them. The curated supplement classes
    # them as dungeons by family name, grouping every version together.
    raw = {
        "3492566689": ["Vesper's Host", 0, 0],
        "300092127": ["Vesper's Host: Normal", 0, 0],
        "4293676253": ["Vesper's Host: Master", 0, 0],
        "247869137": ["Sundered Doctrine", 0, 0],
        "3834447244": ["Sundered Doctrine: Normal", 0, 0],
    }
    _, raids, dungeons, _ = _group_activities(raw)
    assert raids == {}
    assert dungeons == {
        "Vesper's Host": {3492566689, 300092127, 4293676253},
        "Sundered Doctrine": {247869137, 3834447244},
    }


def test_untagged_known_raid_is_detected() -> None:
    # Same manifest gap for raids: The Desert Perpetual (Edge of Fate) ships with no
    # raid mode tag on ANY version. The curated supplement classes it as a raid, and
    # the trailing "(Epic)" parenthetical folds into the same family.
    raw = {
        "9100": ["The Desert Perpetual: Standard", 0, 0],
        "9101": ["The Desert Perpetual: Contest", 0, 0],
        "9102": ["The Desert Perpetual (Epic): Standard", 0, 0],
    }
    _, raids, dungeons, _ = _group_activities(raw)
    assert dungeons == {}
    assert raids == {"The Desert Perpetual": {9100, 9101, 9102}}


def test_non_raid_non_dungeon_activities_are_ignored() -> None:
    raw = {
        "20": ["The Inverted Spire", 0, 0],   # a strike
        "21": ["Rumble", 0, 0],               # a crucible mode
    }
    names, raids, dungeons, _ = _group_activities(raw)
    assert raids == {} and dungeons == {}
    # ...but every hash is still resolvable by name.
    assert names == {20: "The Inverted Spire", 21: "Rumble"}


def test_grandmaster_families_group_by_strike_across_eras() -> None:
    raw = {
        "30": ["Nightfall Grandmaster: The Corrupted", 0, 0],
        "31": ["Grandmaster Conquest: The Corrupted", 0, 0],
    }
    _, _, _, grandmasters = _group_activities(raw)
    assert grandmasters == {"The Corrupted": {30, 31}}
