"""Tests for the Player Scouting capability.

Two layers, both network-free:
  * pure functions in `ghostgpt.scouting` (mode resolution, PGCR parsing, rating);
  * the scout_players / analyze_player / rank_players tools driven by a stub
    BungieService and a stub manifest (CLAUDE.md: all external calls mockable).
"""

import json
from typing import Any

from ghostgpt.inventory import CharacterInfo, SessionContext
from ghostgpt.manifest import (
    _clean_activity_family_name,
    _clean_gm_name,
    _group_activities,
    _is_grandmaster_nightfall,
)
from ghostgpt.scouting import (
    RATING_BEGINNER,
    RATING_EXPERIENCED,
    RATING_EXPERT,
    RATING_INTERMEDIATE,
    best_membership,
    build_clear_report,
    build_trials_report,
    collect_cleared_instances,
    count_activity_completions,
    is_fireteam_request,
    parse_bungie_name,
    aggregate_pvp_history,
    build_nightfall_report,
    parse_competitive,
    parse_crucible,
    parse_experience,
    parse_gambit,
    parse_iron_banner,
    read_nightfall_scores,
    parse_pgcr,
    pgcr_duration_seconds,
    pgcr_is_full_clear,
    rate_experience,
    rate_trials,
    read_flawless,
    read_opponents_defeated,
    resolve_mode,
)
from ghostgpt.tools import create_tools

# ── Fixtures / stubs ─────────────────────────────────────────────────────────


class StubScoutManifest:
    def __init__(self) -> None:
        self._activities = {
            9001: "Salvation's Edge",
            9002: "Salvation's Edge: Master",
            7001: "King's Fall",
            8001: "Vault of Glass",
            8002: "Vault of Glass: Master",
        }
        self._raids = {
            "Salvation's Edge": {9001, 9002},
            "King's Fall": {7001},
            "Vault of Glass": {8001, 8002},
        }
        self._dungeons = {
            "Prophecy": {6001},
            "Ghosts of the Deep": {6002, 6003},
        }
        self._activities.update({
            6001: "Prophecy", 6002: "Ghosts of the Deep", 6003: "Ghosts of the Deep: Master",
        })

    def activity_name(self, activity_hash: int) -> str:
        return self._activities.get(activity_hash, f"[{activity_hash}]")

    def find_activities(self, term: str) -> list[tuple[int, str]]:
        needle = term.strip().casefold()
        return [(h, n) for h, n in self._activities.items() if needle in n.casefold()]

    def raid_groups(self) -> dict[str, set[int]]:
        return self._raids

    def dungeon_groups(self) -> dict[str, set[int]]:
        return self._dungeons

    def grandmaster_groups(self) -> dict[str, set[int]]:
        return {"The Corrupted": {5001}, "Defiant EDZ": {5002}}

    def gm_conquest_hashes(self) -> set[int]:
        return {5002}  # Defiant EDZ is the current-era (Conquest) hash


def _leaf(value: Any) -> dict[str, Any]:
    return {"basic": {"value": value}}


def _entry(
    name: str, code: int, membership_id: str, char_class: str = "Warlock"
) -> dict[str, Any]:
    return {
        "characterId": f"char-{membership_id}",
        "player": {
            "characterClass": char_class,
            "destinyUserInfo": {
                "membershipId": membership_id,
                "membershipType": 3,
                "bungieGlobalDisplayName": name,
                "bungieGlobalDisplayNameCode": code,
            },
        },
        "values": {
            "kills": _leaf(10),
            "deaths": _leaf(2),
            "assists": _leaf(5),
            "completed": _leaf(1.0),
        },
    }


def _pgcr(reference_id: int = 9001) -> dict[str, Any]:
    return {
        "period": "2026-06-16T20:00:00Z",
        "activityDetails": {"referenceId": reference_id, "instanceId": "act-1", "mode": 4},
        "entries": [
            _entry("Ace", 1, "p1"),
            _entry("Bex", 2, "p2", char_class="Titan"),
            _entry("Ace", 1, "p1"),  # rejoin → must dedupe to one roster slot
            _entry("Cy", 3, "p3", char_class="Hunter"),
        ],
    }


def _stats(
    raid: int = 0, dungeon: int = 0, pve: int = 0, pvp: int = 0, kd: float = 0.0,
    pvp_wins: int = 0, pvp_kills: int = 0, pvp_deaths: int = 0, pvp_assists: int = 0,
    kda: float = 0.0,
) -> dict[str, Any]:
    return {
        "mergedAllCharacters": {
            "results": {
                "raid": {"allTime": {"activitiesCleared": _leaf(raid)}},
                "dungeon": {"allTime": {"activitiesCleared": _leaf(dungeon)}},
                "allPvE": {"allTime": {"activitiesEntered": _leaf(pve)}},
                "allPvP": {"allTime": {
                    "activitiesEntered": _leaf(pvp),
                    "activitiesWon": _leaf(pvp_wins),
                    "kills": _leaf(pvp_kills),
                    "deaths": _leaf(pvp_deaths),
                    "assists": _leaf(pvp_assists),
                    "killsDeathsRatio": _leaf(kd),
                    "killsDeathsAssists": _leaf(kda),
                }},
            }
        }
    }


class StubScoutService:
    def __init__(
        self,
        activities: list[dict[str, Any]] | None = None,
        pgcr: dict[str, Any] | None = None,
        stats_by_member: dict[str, dict[str, Any]] | None = None,
        profile_by_member: dict[str, dict[str, Any]] | None = None,
        aggregates: dict[tuple[str, str], dict[str, Any]] | None = None,
        search_results: dict[str, list[dict[str, Any]]] | None = None,
        history_by_member: dict[str, list[dict[str, Any]]] | None = None,
        pgcr_by_id: dict[str, dict[str, Any]] | None = None,
        historical_by_char: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._activities = activities if activities is not None else [
            {"period": "2026-06-16T20:00:00Z", "activityDetails": {"instanceId": "act-1"}}
        ]
        self._pgcr = pgcr if pgcr is not None else _pgcr()
        self._stats = stats_by_member or {}
        self._profile = profile_by_member or {}
        self._aggregates = aggregates or {}
        self._search = search_results or {}
        self._history_by_member = history_by_member or {}
        self._pgcr_by_id = pgcr_by_id or {}
        self._historical_by_char = historical_by_char or {}
        self.history_calls: list[tuple[str, int]] = []
        self.stats_calls: list[str] = []
        self.historical_calls: list[tuple[str, int]] = []

    async def get_activity_history(
        self, mt: int, mid: str, character_id: str, mode: int = 0, count: int = 10, page: int = 0
    ) -> dict[str, Any]:
        self.history_calls.append((character_id, mode))
        if page > 0:
            return {"activities": []}
        return {"activities": self._history_by_member.get(mid, self._activities)}

    async def get_post_game_carnage_report(self, activity_id: str) -> dict[str, Any]:
        return self._pgcr_by_id.get(activity_id, self._pgcr)

    async def get_historical_stats_for_account(self, mt: int, mid: str) -> dict[str, Any]:
        self.stats_calls.append(mid)
        return self._stats.get(mid, _stats())

    async def get_profile(self, mt: int, mid: str, components: list[int]) -> dict[str, Any]:
        return self._profile.get(mid, {})

    async def get_aggregate_activity_stats(self, mt: int, mid: str, character_id: str) -> dict[str, Any]:
        return self._aggregates.get((mid, character_id), {"activities": []})

    async def get_historical_stats(self, mt: int, mid: str, character_id: str, modes: int) -> dict[str, Any]:
        self.historical_calls.append((character_id, modes))
        return self._historical_by_char.get(character_id, {})

    async def search_player_by_bungie_name(self, name: str, code: int) -> list[dict[str, Any]]:
        return self._search.get(f"{name}#{code}", [])


def _ctx(service: StubScoutService) -> SessionContext:
    ctx = SessionContext(
        service=service,  # type: ignore[arg-type]
        manifest=StubScoutManifest(),  # type: ignore[arg-type]
        membership_type=3,
        membership_id="self",
    )
    ctx.characters = {"c1": CharacterInfo("c1", "warlock", 2000, "2026-06-16T19:00:00Z")}
    ctx.active_character_id = "c1"
    return ctx


def _tools(service: StubScoutService) -> dict[str, Any]:
    return {t.name: t for t in create_tools(_ctx_holder(service))}


# create_tools closes over ctx, so keep a reference the tests can inspect.
_LAST_CTX: dict[str, SessionContext] = {}


def _ctx_holder(service: StubScoutService) -> SessionContext:
    ctx = _ctx(service)
    _LAST_CTX["ctx"] = ctx
    return ctx


# ── Pure functions ───────────────────────────────────────────────────────────


def test_resolve_mode_keywords_and_fallback() -> None:
    assert resolve_mode("raid") == (4, "Raid")
    assert resolve_mode("Trials") == (84, "Trials of Osiris")
    assert resolve_mode("crucible") == (5, "Crucible")
    assert resolve_mode("dungeon") == (82, "Dungeon")
    assert resolve_mode("") == (0, "activity")
    assert resolve_mode("fireteam") == (0, "activity")
    assert resolve_mode("something weird") == (0, "activity")


def test_is_fireteam_request() -> None:
    assert is_fireteam_request("fireteam")
    assert is_fireteam_request("Squad")  # casefold, exact term match
    assert not is_fireteam_request("raid")
    assert not is_fireteam_request("")


def test_rate_experience_tiers() -> None:
    assert rate_experience(0, 0, 0) == RATING_BEGINNER
    assert rate_experience(5, 0, 0) == RATING_INTERMEDIATE
    assert rate_experience(25, 0, 0) == RATING_EXPERIENCED
    assert rate_experience(80, 5, 1000) == RATING_EXPERT


def test_parse_pgcr_dedupes_and_builds_names() -> None:
    roster = parse_pgcr(_pgcr(), "act-1", "Raid", StubScoutManifest())  # type: ignore[arg-type]
    assert roster.activity_name == "Salvation's Edge"
    assert [p.bungie_name for p in roster.participants] == ["Ace#0001", "Bex#0002", "Cy#0003"]
    assert roster.participants[0].character_class == "Warlock"
    assert roster.participants[0].completed is True


def test_parse_experience_reads_merged_results() -> None:
    exp = parse_experience(_stats(raid=30, dungeon=10, pve=500, pvp=200, kd=1.37), "Ace#0001", "p1")
    assert exp.raid_clears == 30
    assert exp.dungeon_clears == 10
    assert exp.total_activities == 700
    assert exp.pvp_kd == 1.37
    assert exp.rating == RATING_EXPERIENCED


def test_parse_experience_no_pvp_record() -> None:
    exp = parse_experience(_stats(raid=1), "Ace#0001", "p1")
    assert exp.pvp_kd is None


def _trials_match(kills: int, deaths: int, assists: int, won: bool) -> dict[str, Any]:
    return {"values": {
        "kills": _leaf(kills),
        "deaths": _leaf(deaths),
        "assists": _leaf(assists),
        "standing": _leaf(0 if won else 1),  # 0 = Victory
    }}


def _trials_history(wins: int, losses: int, kills: int, deaths: int) -> list[dict[str, Any]]:
    """One history page: `wins` won matches + `losses` lost ones, each contributing
    `kills`/`deaths` so totals are easy to assert."""
    matches = (
        [_trials_match(kills, deaths, 2, won=True)] * wins
        + [_trials_match(kills, deaths, 2, won=False)] * losses
    )
    return [{"activities": matches}]


def test_build_trials_report_aggregates_match_history() -> None:
    # 12 wins + 8 losses, each 6/4 → 120 kills / 80 deaths, K/D 1.5, win rate 0.6.
    pages = _trials_history(wins=12, losses=8, kills=6, deaths=4)
    report = build_trials_report(pages, "X#0001")

    assert report.matches == 20 and report.wins == 12
    assert report.kills == 120 and report.deaths == 80
    assert report.kd == 1.5
    assert report.win_rate == 0.6


def test_read_flawless() -> None:
    def metrics(**by_hash: int) -> dict:
        data = {h: {"objectiveProgress": {"progress": v}} for h, v in by_hash.items()}
        return {"metrics": {"data": {"metrics": data}}}

    # Single current-era metric still works.
    assert read_flawless(metrics(**{"3273582723": 7})) == 7
    assert read_flawless(metrics(**{"3273582723": 0})) == 0
    # All-time = sum across non-overlapping era metrics (verified live: all 20
    # flawless were earned in the S10→Episode 2 era, which the current era reports 0).
    assert read_flawless(metrics(**{"1765255052": 20, "3273582723": 0})) == 20
    assert read_flawless(metrics(**{"2590760275": 3, "1765255052": 20, "3273582723": 5})) == 28
    # Metrics private/absent, or none of the flawless metrics present → None (omit line).
    assert read_flawless({}) is None
    assert read_flawless({"metrics": {"data": {"metrics": {}}}}) is None
    assert read_flawless({"metrics": {"data": {"metrics": {"999": {}}}}}) is None


def test_parse_crucible_reads_all_pvp_lifetime_block() -> None:
    report = parse_crucible(
        _stats(pvp=500, pvp_wins=275, pvp_kills=6000, pvp_deaths=4000,
               pvp_assists=1500, kd=1.5, kda=1.69),
        "X#0001",
    )
    assert report.matches == 500 and report.wins == 275
    assert report.win_rate == 0.55
    assert report.kills == 6000 and report.deaths == 4000 and report.assists == 1500
    assert report.kd == 1.5 and report.kda == 1.69


def test_parse_crucible_no_pvp_record() -> None:
    report = parse_crucible(_stats(), "X#0001")
    assert report.matches == 0 and report.win_rate == 0.0


def _competitive(
    entered: int, won: int, kills: int, deaths: int, assists: int,
    kd: float = 0.0, kda: float = 0.0,
) -> dict[str, Any]:
    """A GetHistoricalStats(modes=69, characterId=0) response — Bungie's merged
    all-characters competitive block, ratios included."""
    return {"pvpCompetitive": {"allTime": {
        "activitiesEntered": _leaf(entered),
        "activitiesWon": _leaf(won),
        "kills": _leaf(kills),
        "deaths": _leaf(deaths),
        "assists": _leaf(assists),
        "killsDeathsRatio": _leaf(kd),
        "killsDeathsAssists": _leaf(kda),
    }}}


def test_parse_competitive_reads_merged_block() -> None:
    # characterId=0 merge: 386 matches, ratios straight from Bungie's fields.
    merged = _competitive(386, 196, 3615, 3338, 1150, kd=1.08, kda=1.26)
    report = parse_competitive(merged, "X#0001")

    assert report.matches == 386 and report.wins == 196
    assert report.kills == 3615 and report.deaths == 3338 and report.assists == 1150
    assert report.win_rate == round(196 / 386, 3)
    assert report.kd == 1.08 and report.kda == 1.26


def test_parse_competitive_no_record() -> None:
    assert parse_competitive({}, "X#0001").matches == 0


def _iron_banner(entered: int, won: int, kills: int, deaths: int, assists: int,
                 kd: float = 0.0, kda: float = 0.0) -> dict[str, Any]:
    """A GetHistoricalStats(modes=19, characterId=0) Iron Banner response."""
    return {"ironBanner": {"allTime": {
        "activitiesEntered": _leaf(entered),
        "activitiesWon": _leaf(won),
        "kills": _leaf(kills),
        "deaths": _leaf(deaths),
        "assists": _leaf(assists),
        "killsDeathsRatio": _leaf(kd),
        "killsDeathsAssists": _leaf(kda),
    }}}


def test_parse_iron_banner_reads_merged_block() -> None:
    merged = _iron_banner(927, 481, 9759, 7817, 3562, kd=1.25, kda=1.48)
    report = parse_iron_banner(merged, "Y#0001")

    assert report.matches == 927 and report.wins == 481
    assert report.win_rate == round(481 / 927, 3)
    assert report.kills == 9759 and report.deaths == 7817 and report.assists == 3562
    assert report.kd == 1.25 and report.kda == 1.48
    # Empty block (player with no IB record) → matches 0.
    assert parse_iron_banner({}, "Z#0001").matches == 0


def test_aggregate_pvp_history_sums_matches() -> None:
    # 12 wins + 8 losses, each 6/4 → 20 matches, 120 kills / 80 deaths, K/D 1.5.
    pages = _trials_history(wins=12, losses=8, kills=6, deaths=4)
    report = aggregate_pvp_history(pages, "X#0001")

    assert report.matches == 20 and report.wins == 12
    assert report.kills == 120 and report.deaths == 80
    assert report.kd == 1.5 and report.win_rate == 0.6
    assert aggregate_pvp_history([], "X#0001").matches == 0


def _gambit(
    entered: int, won: int, mob_kills: int, invasion_kills: int, deaths: int,
    assists: int, deposited: int, denied: int, primeval: int,
    invasions: int = 0, blockers: int = 0,
) -> dict[str, Any]:
    """A GetHistoricalStats(modes=63, characterId=0) Gambit response."""
    return {"pvecomp_gambit": {"allTime": {
        "activitiesEntered": _leaf(entered),
        "activitiesWon": _leaf(won),
        "mobKills": _leaf(mob_kills),
        "invasionKills": _leaf(invasion_kills),
        "deaths": _leaf(deaths),
        "assists": _leaf(assists),
        "motesDeposited": _leaf(deposited),
        "motesDenied": _leaf(denied),
        "primevalDamage": _leaf(primeval),
        "invasions": _leaf(invasions),
        # Blockers are summed across sizes; put it all in "small" for the test.
        "smallBlockersSent": _leaf(blockers),
    }}}


def test_parse_gambit_reads_merged_block() -> None:
    merged = _gambit(214, 105, 6028, 344, 417, 2356, 5395, 500, 2997215)
    report = parse_gambit(merged, "X#0001")

    assert report.matches == 214 and report.wins == 105
    assert report.win_rate == round(105 / 214, 3)
    assert report.mob_kills == 6028 and report.invasion_kills == 344
    assert report.motes_deposited == 5395 and report.motes_denied == 500
    assert report.primeval_damage == 2997215
    assert report.invasions == 0 and report.blockers_sent == 0  # older-era account


def test_parse_gambit_sums_blockers_and_no_record() -> None:
    merged = _gambit(745, 360, 26690, 758, 1600, 10549, 21905, 868, 76266664,
                     invasions=193, blockers=594)
    report = parse_gambit(merged, "Y#0001")
    assert report.invasions == 193 and report.blockers_sent == 594
    assert parse_gambit({}, "Z#0001").matches == 0


def _nf_metrics(**by_hash: int) -> dict[str, Any]:
    data = {h: {"objectiveProgress": {"progress": v}} for h, v in by_hash.items()}
    return {"metrics": {"data": {"metrics": data}}}


def test_read_nightfall_scores_dedupes_and_sorts() -> None:
    # The Corrupted (2920064672) and Lake of Shadows (3139878529); Exodus Crash has two
    # hashes (1118387860 / 3207420772) → keep the higher.
    profile = _nf_metrics(**{
        "2920064672": 340000, "3139878529": 251990,
        "1118387860": 90000, "3207420772": 120000,
    })
    scores = read_nightfall_scores(profile)
    assert scores[0] == ("The Corrupted", 340000)
    assert scores[1] == ("Lake of Shadows", 251990)
    assert ("Exodus Crash", 120000) in scores  # deduped to the higher of the two hashes
    assert all(v > 0 for _, v in scores)
    # Private/empty metrics → no scores.
    assert read_nightfall_scores({}) == []


def test_build_nightfall_report_combines_clears_and_scores() -> None:
    aggregates = [{"activities": [
        {"activityHash": 5001, "values": {"activityCompletions": _leaf(6)}},  # The Corrupted
        {"activityHash": 5002, "values": {"activityCompletions": _leaf(3)}},  # Defiant EDZ (Conquest)
    ]}]
    gm_groups = {"The Corrupted": {5001}, "Defiant EDZ": {5002}}
    profile = _nf_metrics(**{"2920064672": 340000})
    report = build_nightfall_report(aggregates, gm_groups, {5002}, profile, "X#0001")

    assert report.gm_clears == 9  # 6 legacy GM Nightfall + 3 GM Conquest, combined
    assert report.conquest_clears == 3  # so legacy = 9 - 3 = 6
    assert report.gm_entries[0].name == "The Corrupted" and report.gm_entries[0].clears == 6
    assert report.gm_entries[0].conquest_clears == 0  # legacy-only family
    assert report.gm_entries[1].conquest_clears == 3  # conquest-only family
    assert report.best_scores == [("The Corrupted", 340000)]


def test_read_opponents_defeated() -> None:
    def profile(value: int) -> dict:
        return {"metrics": {"data": {"metrics": {"811894228": {"objectiveProgress": {"progress": value}}}}}}

    assert read_opponents_defeated(profile(72428)) == 72428
    assert read_opponents_defeated(profile(0)) == 0
    # Metrics private/absent, or the counter missing → None (omit the line).
    assert read_opponents_defeated({}) is None
    assert read_opponents_defeated({"metrics": {"data": {"metrics": {}}}}) is None
    assert read_opponents_defeated({"metrics": {"data": {"metrics": {"999": {}}}}}) is None


def test_rate_trials_tiers() -> None:
    assert rate_trials(1.6, 0.55, 200) == "Excellent"
    assert rate_trials(1.6, 0.40, 200) == "Above average"  # high K/D, low wins → not Excellent
    assert rate_trials(1.2, 0.40, 200) == "Above average"
    assert rate_trials(0.95, 0.40, 200) == "Average"
    assert rate_trials(0.7, 0.40, 200) == "Below average"
    assert rate_trials(2.0, 0.7, 5) == "Not enough Trials games to rate"


def test_count_activity_completions_sums_matching_hashes() -> None:
    aggregates = [
        {"activities": [{"activityHash": 7001, "values": {"activityCompletions": _leaf(3)}}]},
        {"activities": [{"activityHash": 7001, "values": {"activityCompletions": _leaf(4)}}]},
    ]
    assert count_activity_completions(aggregates, {7001}) == 7
    assert count_activity_completions(aggregates, {9999}) == 0


def test_parse_bungie_name() -> None:
    assert parse_bungie_name("Slizzy#1876") == ("Slizzy", 1876)
    assert parse_bungie_name("  Cool Guardian#42 ") == ("Cool Guardian", 42)
    assert parse_bungie_name("Slizzy") is None
    assert parse_bungie_name("no code#") is None


def test_best_membership_prefers_cross_save_primary() -> None:
    results = [
        {"membershipId": "111", "membershipType": 1, "crossSaveOverride": 3},
        {"membershipId": "222", "membershipType": 3, "crossSaveOverride": 3},
    ]
    assert best_membership(results)["membershipId"] == "222"
    assert best_membership([]) is None
    assert best_membership([{"membershipId": ""}]) is None


def test_build_clear_report_groups_versions_and_counts_completions() -> None:
    groups = {"Vault of Glass": {8001, 8002}, "King's Fall": {7001}}
    aggregates = [
        {"activities": [
            {"activityHash": 8001, "values": {"activityCompletions": _leaf(2)}},
            {"activityHash": 7001, "values": {"activityCompletions": _leaf(5)}},
        ]},
        {"activities": [
            {"activityHash": 8002, "values": {"activityCompletions": _leaf(3)}},
        ]},
    ]
    report = build_clear_report(aggregates, groups, "Slizzy#1876")

    assert report.total_clears == 10
    assert report.verified is False
    vog = report.entries[0]  # 5 clears, ahead of King's Fall's 5 by insertion order
    assert vog.name == "Vault of Glass"
    assert vog.clears == 5  # 2 (normal) + 3 (master)
    # Fastest is NOT taken from the aggregate stat — it's resolved later via PGCRs.
    assert vog.fastest_seconds is None
    assert vog.full_clears_checked is False


def test_clean_activity_family_name_strips_difficulty_labels() -> None:
    assert _clean_activity_family_name("Vault of Glass: Master") == "Vault of Glass"
    assert _clean_activity_family_name("King's Fall: Legend") == "King's Fall"
    assert _clean_activity_family_name("Ghosts of the Deep (Master)") == "Ghosts of the Deep"
    # Names without a difficulty suffix are left intact (commas, apostrophes).
    assert _clean_activity_family_name("Salvation's Edge") == "Salvation's Edge"
    assert _clean_activity_family_name("Leviathan, Eater of Worlds") == "Leviathan, Eater of Worlds"


def test_grandmaster_detection_spans_all_eras() -> None:
    # The Ordeal GMs, named GM Nightfalls, and the current GM Conquests all count;
    # unrelated GM activities don't. (Names verified against the live manifest.)
    assert _is_grandmaster_nightfall("The Ordeal: Grandmaster: Broodhold")
    assert _is_grandmaster_nightfall("Nightfall: The Ordeal: Grandmaster")
    assert _is_grandmaster_nightfall("Nightfall Grandmaster: The Devils' Lair")
    assert _is_grandmaster_nightfall("Grandmaster Conquest: Defiant EDZ: Customize")
    assert _is_grandmaster_nightfall("Nightfall: Grandmaster")
    # Ultimate Conquests (the Portal tier above GM) fold into the GM record.
    assert _is_grandmaster_nightfall("Ultimate Conquest: Lightblade: Customize")
    assert not _is_grandmaster_nightfall("Excision: Grandmaster")  # not a strike/conquest
    assert not _is_grandmaster_nightfall("Expert Conquest: Moon: Customize")  # below GM
    assert not _is_grandmaster_nightfall("Master Conquest: Derealize: Customize")  # below GM
    assert not _is_grandmaster_nightfall("Vanguard Ops")


def test_clean_gm_name_groups_same_strike_across_eras() -> None:
    # Same strike in any era collapses to one family name (live manifest names).
    assert _clean_gm_name("The Ordeal: Grandmaster: Broodhold") == "Broodhold"
    assert _clean_gm_name("Nightfall Grandmaster: Broodhold") == "Broodhold"
    assert _clean_gm_name("Nightfall Grandmaster: The Corrupted") == "The Corrupted"
    assert _clean_gm_name("Grandmaster Conquest: Defiant EDZ: Customize") == "Defiant EDZ"
    assert _clean_gm_name("Ultimate Conquest: Lightblade: Customize") == "Lightblade"
    # An activity whose own name contains a colon survives prefix stripping.
    assert (
        _clean_gm_name("Ultimate Conquest: Operation: Seraph's Shield: Customize")
        == "Operation: Seraph's Shield"
    )
    # A strike whose own name contains a colon keeps it.
    assert _clean_gm_name("Nightfall Grandmaster: Battleground: Behemoth") == "Battleground: Behemoth"
    # Rotating GMs with no strike in the name pool into one readable family.
    assert _clean_gm_name("Nightfall: Grandmaster") == "Grandmaster Nightfall"
    assert _clean_gm_name("Nightfall: The Ordeal: Grandmaster") == "Grandmaster Nightfall"
    assert _clean_gm_name("Nightfall Grandmaster") == "Grandmaster Nightfall"


def test_group_activities_merges_gm_renames_across_eras() -> None:
    # GM Conquests shorten strike names two ways — dropping a leading "The " ("Arms
    # Dealer" vs "The Arms Dealer") and a "Battleground" infix ("Heist Mars" vs
    # "Heist Battleground: Mars") — grouping must merge each pair under the legacy
    # name. Unrenamed strikes stay as-is.
    raw = {
        "1": ["Nightfall Grandmaster: The Arms Dealer", 0, 0],
        "2": ["Grandmaster Conquest: Arms Dealer: Customize", 0, 0],
        "3": ["Grandmaster Conquest: Heliostat: Customize", 0, 0],
        "4": ["Nightfall Grandmaster: Heist Battleground: Mars", 0, 0],
        "5": ["Grandmaster Conquest: Heist Mars: Customize", 0, 0],
        "6": ["Nightfall Grandmaster: Heist Battleground: Europa", 0, 0],
        # Ultimate Conquests fold into the GM record and merge with the legacy
        # "The X" family like any other conquest rename.
        "7": ["Ultimate Conquest: Lightblade: Customize", 0, 0],
        "8": ["Nightfall Grandmaster: The Lightblade", 0, 0],
    }
    _names, _raids, _dungeons, gms = _group_activities(raw)

    assert gms == {
        "The Arms Dealer": {1, 2},
        "Heliostat": {3},
        "Heist Battleground: Mars": {4, 5},
        "Heist Battleground: Europa": {6},
        "The Lightblade": {7, 8},
    }


def test_collect_cleared_instances_keeps_completed_only() -> None:
    groups = {"Vault of Glass": {8001}, "King's Fall": {7001}}
    pages = [{"activities": [
        {"activityDetails": {"referenceId": 8001, "instanceId": "i1"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(1320)}},
        {"activityDetails": {"referenceId": 8001, "instanceId": "i2"},
         "values": {"completed": _leaf(0.0), "activityDurationSeconds": _leaf(200)}},  # not completed
        {"activityDetails": {"referenceId": 999, "instanceId": "i3"},
         "values": {"completed": _leaf(1.0)}},  # not in the groups
    ]}]
    instances = collect_cleared_instances(pages, groups)

    assert len(instances) == 1
    assert instances[0].instance_id == "i1"
    assert instances[0].activity == "Vault of Glass"
    assert instances[0].duration_seconds == 1320


def test_pgcr_full_clear_and_duration() -> None:
    full = {"activityWasStartedFromBeginning": True,
            "entries": [{"values": {"activityDurationSeconds": _leaf(1320)}}]}
    checkpoint = {"activityWasStartedFromBeginning": False, "entries": []}
    assert pgcr_is_full_clear(full) is True
    assert pgcr_is_full_clear(checkpoint) is False
    assert pgcr_duration_seconds(full) == 1320
    assert pgcr_duration_seconds(checkpoint) == 0


# ── Tools ────────────────────────────────────────────────────────────────────


async def test_scout_players_lists_roster() -> None:
    service = StubScoutService()
    tools = _tools(service)

    result = await tools["scout_players"].ainvoke({"activity_type": ""})

    assert "Salvation's Edge" in result
    assert "Ace#0001" in result and "Bex#0002" in result and "Cy#0003" in result
    ctx = _LAST_CTX["ctx"]
    assert ctx.last_scout is not None
    assert len(ctx.last_scout.participants) == 3


async def test_scout_players_fireteam_fallback_message() -> None:
    service = StubScoutService()
    tools = _tools(service)

    result = await tools["scout_players"].ainvoke({"activity_type": "fireteam"})

    assert "can't access your live fireteam" in result.lower()
    assert "Salvation's Edge" in result


async def test_scout_players_requests_the_right_mode() -> None:
    service = StubScoutService()
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})

    assert ("c1", 4) in service.history_calls


async def test_analyze_player_by_position_and_caches() -> None:
    service = StubScoutService(stats_by_member={"p2": _stats(raid=10, pve=300)})
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["analyze_player"].ainvoke({"player": "second"})

    assert "Bex#0002" in result
    assert "Raid clears: 10" in result
    assert RATING_INTERMEDIATE in result

    # A repeat analysis of the same player must reuse the cache (no second fetch).
    await tools["analyze_player"].ainvoke({"player": "2"})
    assert service.stats_calls.count("p2") == 1


async def test_rank_players_orders_by_raid_clears() -> None:
    service = StubScoutService(
        stats_by_member={
            "p1": _stats(raid=80, pve=2000),
            "p2": _stats(raid=10, pve=300),
            "p3": _stats(raid=40, pve=900),
        }
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["rank_players"].ainvoke({})

    data = json.loads(result)
    assert data["kind"] == "player_ranking"
    entries = data["entries"]
    assert [e["bungie_name"] for e in entries] == ["Ace#0001", "Cy#0003", "Bex#0002"]
    assert [e["rank"] for e in entries] == [1, 2, 3]
    assert entries[0]["rating"] == RATING_EXPERT
    # The roster's PGCR is a raid (mode 4), so the comparison ranks by RAIDING and
    # says so — per-player clears/activity volume ride along in `detail`.
    assert data["ranked_by"] == "raiding experience"
    assert "Fireteam comparison" in data["summary"]
    assert "ranked by raiding experience" in data["summary"]
    assert entries[0]["detail"] == "80 raids · 0 dungeons · 2000 activities"
    assert entries[0]["pvp_kd"] is None  # _stats() gives these players no PvP record


async def test_rank_players_ranks_trials_roster_by_trials_skill() -> None:
    # The scouted activity is a Trials match (PGCR modes carry AllPvP + Trials),
    # so the comparison must rank by Trials K/D — not raid clears.
    def trials_match(kills: int, deaths: int, won: bool) -> dict[str, Any]:
        return {"values": {
            "kills": _leaf(kills), "deaths": _leaf(deaths), "assists": _leaf(0),
            "standing": _leaf(0 if won else 1), "completed": _leaf(1.0),
        }}

    pgcr = _pgcr()
    pgcr["activityDetails"]["mode"] = 84
    pgcr["activityDetails"]["modes"] = [5, 84]
    service = StubScoutService(
        pgcr=pgcr,
        profile_by_member={
            "p1": {"characters": {"data": {"char-p1": {}}}},
            "p2": {"characters": {"data": {"char-p2": {}}}},
            "p3": {"characters": {"data": {"char-p3": {}}}},
        },
        history_by_member={
            "p1": [trials_match(10, 10, False)],            # 1.0 K/D
            "p2": [trials_match(30, 10, True)],             # 3.0 K/D — best
            "p3": [],                                       # never played Trials
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "trials"})
    data = json.loads(await tools["rank_players"].ainvoke({}))

    assert data["ranked_by"] == "Trials of Osiris performance"
    entries = data["entries"]
    assert [e["bungie_name"] for e in entries] == ["Bex#0002", "Ace#0001", "Cy#0003"]
    assert "3.0 K/D" in entries[0]["detail"] and "100% wins" in entries[0]["detail"]
    assert entries[2]["detail"] == "no Trials record" and entries[2]["rating"] == ""


def test_ranking_kind_prefers_specific_modes() -> None:
    from ghostgpt.scouting import ranking_kind

    assert ranking_kind((5, 84)) == "trials"      # Trials beats its AllPvP parent
    assert ranking_kind((5, 19)) == "crucible"    # Iron Banner ranks as PvP
    assert ranking_kind((63,)) == "gambit"
    assert ranking_kind((4,)) == "raid"
    assert ranking_kind((82,)) == "dungeon"
    assert ranking_kind((18, 46)) == "nightfall"
    assert ranking_kind((2,)) == "experience"     # story mission → overall record
    assert ranking_kind(()) == "experience"


async def test_analyze_player_specific_activity_clears() -> None:
    service = StubScoutService(
        profile_by_member={"p1": {"characters": {"data": {"char-p1": {}}}}},
        aggregates={
            ("p1", "char-p1"): {
                "activities": [{"activityHash": 7001, "values": {"activityCompletions": _leaf(12)}}]
            }
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["analyze_player"].ainvoke({"player": "first", "activity": "King's Fall"})

    assert "King's Fall clears: 12" in result


async def test_raid_report_tool_counts_completions_as_clears() -> None:
    # No history provided → completions count as clears, but no full clear can be
    # verified, so each raid is annotated as checkpoint-only.
    service = StubScoutService(
        profile_by_member={"p1": {"characters": {"data": {"char-p1": {}}}}},
        aggregates={
            ("p1", "char-p1"): {"activities": [
                {"activityHash": 8001, "values": {"activityCompletions": _leaf(4)}},
                {"activityHash": 7001, "values": {"activityCompletions": _leaf(1)}},
            ]}
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["raid_report"].ainvoke({"player": "first"})

    assert "Total clears (final-encounter completions): 5" in result
    assert "Vault of Glass: 4 clears" in result
    assert "King's Fall: 1 clears" in result
    assert "no full clear" in result
    # The standing caveat: a completion isn't proof of a start-to-finish run.
    assert "doesn't mean the player ran the whole activity" in result


async def test_raid_report_verifies_fastest_full_clear_via_pgcr() -> None:
    # Slizzy completed Vault of Glass twice — a 7-min checkpoint and a 22-min full
    # clear — and King's Fall once (checkpoint only). Fastest must be the FULL clear.
    history = {"px": [
        {"activityDetails": {"referenceId": 8001, "instanceId": "vog-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(420)}},
        {"activityDetails": {"referenceId": 8002, "instanceId": "vog-full"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(1320)}},
        {"activityDetails": {"referenceId": 7001, "instanceId": "kf-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(300)}},
    ]}
    pgcrs = {
        "vog-cp": {"activityWasStartedFromBeginning": False,
                   "entries": [{"values": {"activityDurationSeconds": _leaf(420)}}]},
        "vog-full": {"activityWasStartedFromBeginning": True,
                     "entries": [{"values": {"activityDurationSeconds": _leaf(1320)}}]},
        "kf-cp": {"activityWasStartedFromBeginning": False,
                  "entries": [{"values": {"activityDurationSeconds": _leaf(300)}}]},
    }
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={("px", "char-px"): {"activities": [
            {"activityHash": 8001, "values": {"activityCompletions": _leaf(1)}},
            {"activityHash": 8002, "values": {"activityCompletions": _leaf(1)}},
            {"activityHash": 7001, "values": {"activityCompletions": _leaf(1)}},
        ]}},
        history_by_member=history,
        pgcr_by_id=pgcrs,
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["raid_report"].ainvoke({"player": "Slizzy#1876"})

    # Fastest is the 22:00 full clear, NOT the 7:00 checkpoint.
    assert "Vault of Glass: 2 clears — fastest full clear 22:00" in result
    assert "King's Fall: 1 clears — no full clear verified (their fastest completions were checkpoint runs)" in result


async def test_dungeon_report_mirrors_raid_report() -> None:
    # Same workflow for dungeons (mode 82): completions count as clears, fastest is
    # a verified full clear. Ghosts of the Deep: a checkpoint + a 19:30 full clear.
    history = {"px": [
        {"activityDetails": {"referenceId": 6002, "instanceId": "gotd-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(360)}},
        {"activityDetails": {"referenceId": 6003, "instanceId": "gotd-full"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(1170)}},
        {"activityDetails": {"referenceId": 6001, "instanceId": "proph-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(200)}},
    ]}
    pgcrs = {
        "gotd-cp": {"activityWasStartedFromBeginning": False,
                    "entries": [{"values": {"activityDurationSeconds": _leaf(360)}}]},
        "gotd-full": {"activityWasStartedFromBeginning": True,
                      "entries": [{"values": {"activityDurationSeconds": _leaf(1170)}}]},
        "proph-cp": {"activityWasStartedFromBeginning": False,
                     "entries": [{"values": {"activityDurationSeconds": _leaf(200)}}]},
    }
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={("px", "char-px"): {"activities": [
            {"activityHash": 6002, "values": {"activityCompletions": _leaf(1)}},
            {"activityHash": 6003, "values": {"activityCompletions": _leaf(1)}},
            {"activityHash": 6001, "values": {"activityCompletions": _leaf(1)}},
        ]}},
        history_by_member=history,
        pgcr_by_id=pgcrs,
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["dungeon_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Dungeon Report" in result
    assert "Ghosts of the Deep: 2 clears — fastest full clear 19:30" in result
    assert "Prophecy: 1 clears — no full clear verified (their fastest completions were checkpoint runs)" in result


async def test_trials_report_tool() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {
            "characters": {"data": {"char-px": {}}},
            "metrics": {"data": {"metrics": {"3273582723": {"objectiveProgress": {"progress": 3}}}}},
        }},
        # 12 wins + 8 losses, each 6/4 → 120 kills / 80 deaths.
        history_by_member={"px": _trials_history(wins=12, losses=8, kills=6, deaths=4)[0]["activities"]},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["trials_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Trials of Osiris" in result
    assert "Matches: 20 (won 12, 60% win rate)" in result
    assert "K/D: 1.5 (120 kills / 80 deaths)" in result
    assert "Flawless runs (all-time): 3" in result
    assert "Rating: Excellent" in result  # K/D 1.5, win rate 0.6


async def test_trials_report_no_history() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        history_by_member={"px": []},  # no Trials matches
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["trials_report"].ainvoke({"player": "Slizzy#1876"})

    assert "no Trials of Osiris matches" in result


async def test_crucible_report_tool() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        stats_by_member={"px": _stats(
            pvp=500, pvp_wins=275, pvp_kills=6000, pvp_deaths=4000,
            pvp_assists=1500, kd=1.5, kda=1.69,
        )},
        profile_by_member={"px": {
            "metrics": {"data": {"metrics": {"811894228": {"objectiveProgress": {"progress": 7500}}}}},
        }},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["crucible_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Crucible (all PvP)" in result
    assert "Matches: 500 (won 275, 55% win rate)" in result
    # Kill count is the career Guardians-defeated metric (kills + assists), but K/D
    # stays the standard final-blows ratio (1.5).
    assert "Guardian kills: 7500" in result
    assert "K/D: 1.5" in result
    assert "Rating" not in result  # crucible report no longer gives a skill rating

    # Second lookup reuses the cache (no second account-stats fetch).
    await tools["crucible_report"].ainvoke({"player": "Slizzy#1876"})
    assert service.stats_calls.count("px") == 1


async def test_crucible_report_no_pvp() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        stats_by_member={"px": _stats()},  # no PvP matches
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["crucible_report"].ainvoke({"player": "Slizzy#1876"})

    assert "no Crucible matches" in result


async def test_competitive_report_tool_uses_merged_all_characters() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        # characterId=0 → Bungie's all-characters merge (incl. deleted characters).
        historical_by_char={"0": _competitive(386, 196, 3615, 3338, 1150, kd=1.08, kda=1.26)},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["competitive_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Competitive (ranked, lifetime)" in result
    assert "Matches: 386 (W/L 196-190, 51% win rate)" in result
    assert "K/D: 1.08   KAD: 1.26" in result
    assert "Kills: 3615   Deaths: 3338   Assists: 1150" in result
    assert "Rating" not in result  # competitive no longer gives a skill rating
    # Fetched the merged aggregate (characterId 0) with the competitive mode (69).
    assert ("0", 69) in service.historical_calls

    # Second lookup reuses the cache (no re-fetch).
    before = len(service.historical_calls)
    await tools["competitive_report"].ainvoke({"player": "Slizzy#1876"})
    assert len(service.historical_calls) == before


async def test_competitive_report_no_record() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        historical_by_char={"0": {}},  # no competitive block
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["competitive_report"].ainvoke({"player": "Slizzy#1876"})

    assert "no Competitive matches" in result


async def test_iron_banner_report_tool() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        historical_by_char={"0": _iron_banner(927, 481, 9759, 7817, 3562, kd=1.25, kda=1.48)},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["iron_banner_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Iron Banner (lifetime)" in result
    assert "Matches: 927 (W/L 481-446, 52% win rate)" in result
    assert "K/D: 1.25   KAD: 1.48" in result
    assert "Kills: 9759   Deaths: 7817   Assists: 3562" in result
    assert ("0", 19) in service.historical_calls


async def test_iron_banner_report_no_record() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        historical_by_char={"0": {}},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["iron_banner_report"].ainvoke({"player": "Slizzy#1876"})

    assert "no Iron Banner matches" in result


async def test_iron_banner_report_history_fallback_when_bucket_empty() -> None:
    # Reproduces the Bungie bug: the IB aggregate bucket is empty even though the
    # player has IB matches. The report must fall back to mode-19 activity history.
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        historical_by_char={"0": {}},  # empty aggregate bucket (the bug)
        profile_by_member={"px": {"characters": {"data": {"char-a": {}}}}},
        # 12 wins + 8 losses, each 6/4 → 20 matches in history.
        history_by_member={"px": _trials_history(wins=12, losses=8, kills=6, deaths=4)[0]["activities"]},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["iron_banner_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Iron Banner (lifetime)" in result
    assert "Matches: 20 (W/L 12-8, 60% win rate)" in result
    assert "K/D: 1.5" in result
    # Fetched mode-19 history (the fallback), not just the empty aggregate.
    assert ("char-a", 19) in service.history_calls


async def test_gambit_report_tool() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        historical_by_char={"0": _gambit(
            214, 105, 6028, 344, 417, 2356, 5395, 500, 2997215,
            invasions=193, blockers=594,
        )},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["gambit_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Gambit (lifetime)" in result
    assert "Matches: 214 (W/L 105-109, 49% win rate)" in result
    assert "Invasion kills (Guardians): 344" in result
    assert "Motes deposited: 5395   Motes denied: 500" in result
    assert "Primeval damage: 2,997,215" in result
    assert "Mob kills (PvE): 6028" in result
    assert "Invasions: 193   Blockers sent: 594" in result
    assert ("0", 63) in service.historical_calls


async def test_gambit_report_omits_invasions_when_zero() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        historical_by_char={"0": _gambit(214, 105, 6028, 344, 417, 2356, 5395, 500, 2997215)},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["gambit_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Invasion kills (Guardians): 344" in result
    assert "Invasions:" not in result  # era-zero invasions/blockers line omitted


async def test_gambit_report_no_record() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        historical_by_char={"0": {}},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["gambit_report"].ainvoke({"player": "Slizzy#1876"})

    assert "no Gambit matches" in result


async def test_nightfall_report_tool_combines_gm_clears_and_scores() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        # Profile carries BOTH the character list (for aggregates) and the score metric.
        profile_by_member={"px": {
            "characters": {"data": {"char-a": {}}},
            "metrics": {"data": {"metrics": {"2920064672": {"objectiveProgress": {"progress": 340000}}}}},
        }},
        aggregates={("px", "char-a"): {"activities": [
            {"activityHash": 5001, "values": {"activityCompletions": _leaf(6)}},  # The Corrupted (GM NF)
            {"activityHash": 5002, "values": {"activityCompletions": _leaf(3)}},  # Defiant EDZ (GM Conquest)
        ]}},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["nightfall_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Grandmaster Nightfalls & Conquests (lifetime)" in result
    # Combined total, with the legacy/current-era split spelled out.
    assert "Grandmaster clears: 9" in result
    assert "6 legacy" in result and "3 current era" in result
    # The summary lists EVERY per-strike entry (not a truncated "top" line), and
    # current-era-only entries are tagged.
    assert "The Corrupted: 6 clears" in result
    assert "Defiant EDZ: 3 clears (current era)" in result
    assert "Best Nightfall scores (legacy" in result
    assert "The Corrupted 340,000" in result


async def test_nightfall_report_no_record() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-a": {}}}}},
        aggregates={("px", "char-a"): {"activities": []}},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["nightfall_report"].ainvoke({"player": "Slizzy#1876"})

    assert "no Grandmaster clears or Nightfall scores" in result


async def test_analyze_player_uses_aggregate_when_merged_raid_is_zero() -> None:
    # Reproduces the live bug: Bungie's merged "raid" stat reports 0, but the
    # aggregate activity stats show real clears. analyze_player must use the latter.
    service = StubScoutService(
        stats_by_member={"p1": _stats(raid=0, pve=600)},
        profile_by_member={"p1": {"characters": {"data": {"char-p1": {}}}}},
        aggregates={
            ("p1", "char-p1"): {"activities": [
                {"activityHash": 8001, "values": {"activityCompletions": _leaf(7)}},
            ]}
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["analyze_player"].ainvoke({"player": "first"})

    assert "Raid clears: 7" in result


async def test_activity_report_auto_detects_raid() -> None:
    history = {"px": [
        {"activityDetails": {"referenceId": 9001, "instanceId": "se-full"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(1500)}},
    ]}
    pgcrs = {"se-full": {"activityWasStartedFromBeginning": True,
                         "entries": [{"values": {"activityDurationSeconds": _leaf(1500)}}]}}
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={("px", "char-px"): {"activities": [
            {"activityHash": 9001, "values": {"activityCompletions": _leaf(3)}},
        ]}},
        history_by_member=history,
        pgcr_by_id=pgcrs,
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    # "salvations edge" (no apostrophe) should still resolve, and classify as a raid.
    result = await tools["activity_report"].ainvoke(
        {"player": "Slizzy#1876", "activity": "salvations edge"}
    )

    assert "Salvation's Edge (raid)" in result
    assert "Clears (final-encounter completions): 3" in result
    assert "Fastest full clear: 25:00" in result


async def test_activity_report_auto_detects_dungeon_and_flags_checkpoints() -> None:
    history = {"px": [
        {"activityDetails": {"referenceId": 6001, "instanceId": "proph-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(180)}},
    ]}
    pgcrs = {"proph-cp": {"activityWasStartedFromBeginning": False, "entries": []}}
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={("px", "char-px"): {"activities": [
            {"activityHash": 6001, "values": {"activityCompletions": _leaf(2)}},
        ]}},
        history_by_member=history,
        pgcr_by_id=pgcrs,
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["activity_report"].ainvoke(
        {"player": "Slizzy#1876", "activity": "Prophecy"}
    )

    assert "Prophecy (dungeon)" in result
    assert "Clears (final-encounter completions): 2" in result
    assert "Fastest full clear: none" in result
    # The standing caveat: a completion isn't proof of a start-to-finish run.
    assert "doesn't mean the player ran the whole activity" in result


async def test_report_auto_scouts_and_fuzzy_matches_teammate_name() -> None:
    # The user's case: a misspelled first name, no explicit scout. The pipeline must
    # scout the recent fireteam and fuzzy-match the name — no full Bungie name given.
    pgcr = {
        "period": "2026-06-17T20:00:00Z",
        "activityDetails": {"referenceId": 8001, "instanceId": "act-9", "mode": 4},
        "entries": [
            _entry("Nyxblade", 451, "oni"),
            _entry("Duskfall", 7424, "dec", char_class="Hunter"),
        ],
    }
    service = StubScoutService(
        activities=[{"period": "2026-06-17T20:00:00Z",
                     "activityDetails": {"instanceId": "act-9"}}],
        pgcr=pgcr,
        profile_by_member={"oni": {"characters": {"data": {"char-oni": {}}}}},
        aggregates={("oni", "char-oni"): {"activities": [
            {"activityHash": 8001, "values": {"activityCompletions": _leaf(4)}},
        ]}},
    )
    tools = _tools(service)

    # No scout_players call first; "nixblade" must still resolve via auto-scout.
    result = await tools["activity_report"].ainvoke(
        {"player": "nixblade", "activity": "vault of glass"}
    )

    assert "Nyxblade#0451" in result
    assert "Vault of Glass (raid)" in result
    assert "Clears (final-encounter completions): 4" in result


def test_resolve_participant_normalizes_handle_separators() -> None:
    # Users type spaces where a handle has underscores/hyphens: "vault goblin" must
    # find "vault_goblin_the_loot_hoarder#1337"; short queries stay strict.
    from ghostgpt.scouting import Participant, ScoutedActivity
    from ghostgpt.tools import _resolve_participant

    def player(name: str, membership_id: str) -> Participant:
        return Participant(
            bungie_name=name, membership_id=membership_id, membership_type=3,
            character_id="c", character_class="", kills=0, deaths=0, assists=0,
            completed=True,
        )

    roster = ScoutedActivity(
        activity_id="a1", mode_label="Raid", activity_name="VoG", period="",
        participants=[
            player("vault_goblin_the_loot_hoarder#1337", "p1"),
            player("Nyxblade-_-#0451", "p2"),
        ],
    )

    match = _resolve_participant(roster, "vault goblin")
    assert match is not None and match.membership_id == "p1"
    match = _resolve_participant(roster, "blade")
    assert match is not None and match.membership_id == "p2"
    assert _resolve_participant(roster, "xq") is None  # too short for substring tier


async def test_activity_report_resolves_alias_vog() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={("px", "char-px"): {"activities": [
            {"activityHash": 8001, "values": {"activityCompletions": _leaf(9)}},
        ]}},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["activity_report"].ainvoke({"player": "Slizzy#1876", "activity": "vog"})

    assert "Vault of Glass (raid)" in result
    assert "Clears (final-encounter completions): 9" in result


async def test_activity_report_rejects_unknown_activity() -> None:
    service = StubScoutService()
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["activity_report"].ainvoke(
        {"player": "first", "activity": "Some Made-Up Strike"}
    )

    assert "don't recognize" in result.lower()


async def test_analyze_player_auto_scouts_when_no_roster_yet() -> None:
    # No explicit scout first — resolution should pull the recent fireteam itself,
    # so "first" still resolves (to Ace from the default activity).
    service = StubScoutService()
    tools = _tools(service)

    result = await tools["analyze_player"].ainvoke({"player": "first"})

    assert "Ace#0001" in result


async def test_analyze_player_asks_to_scout_when_no_activity_exists() -> None:
    # Nothing to scout (no activity history) → fall back to the scout-first prompt.
    service = StubScoutService(activities=[])
    tools = _tools(service)

    result = await tools["analyze_player"].ainvoke({"player": "first"})

    assert "scout" in result.lower()


async def test_raid_report_direct_bungie_name_lookup_when_not_in_roster() -> None:
    # Slizzy#1876 isn't in the scouted roster, but a full Bungie name → API lookup.
    service = StubScoutService(
        search_results={"Slizzy#1876": [
            {
                "membershipId": "px",
                "membershipType": 3,
                "bungieGlobalDisplayName": "Slizzy",
                "bungieGlobalDisplayNameCode": 1876,
            }
        ]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={
            ("px", "char-px"): {"activities": [
                {"activityHash": 8001, "values": {"activityCompletions": _leaf(3)}},
            ]}
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["raid_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Slizzy#1876" in result
    assert "Vault of Glass: 3" in result


async def test_raid_report_unknown_bungie_name_reports_not_found() -> None:
    service = StubScoutService(search_results={})  # search returns nothing
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["raid_report"].ainvoke({"player": "Ghost#0000"})

    assert "couldn't find" in result.lower()


async def test_analyze_unknown_name_without_code_lists_roster() -> None:
    service = StubScoutService()
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["analyze_player"].ainvoke({"player": "randomguy"})

    assert "couldn't match" in result.lower()
    assert "Ace#0001" in result  # roster listed so the user can pick


# ── Fireteam-aware player resolution ──────────────────────────────────────────


async def test_resolve_player_falls_back_to_fireteam_after_mode_scout() -> None:
    # The reported bug: a mode-specific scout (e.g. "raid") replaced last_scout with a
    # roster that doesn't include a teammate, but they ARE in the preloaded fireteam.
    # Asking about them by plain name must still resolve them via the fireteam fallback,
    # not error out.
    from ghostgpt.tools import _resolve_player

    manifest = StubScoutManifest()
    raid_pgcr = {
        "period": "2026-06-17T20:00:00Z",
        "activityDetails": {"referenceId": 8001, "instanceId": "raid-1", "mode": 4},
        "entries": [_entry("Duskfall", 7424, "dec", char_class="Hunter")],
    }
    fireteam_pgcr = {
        "period": "2026-06-17T22:00:00Z",
        "activityDetails": {"referenceId": 9001, "instanceId": "ft-1", "mode": 0},
        "entries": [
            _entry("Duskfall", 7424, "dec", char_class="Hunter"),
            _entry("Roach, Steed of Geralt", 7159, "roa", char_class="Hunter"),
        ],
    }
    ctx = _ctx(StubScoutService())
    ctx.last_scout = parse_pgcr(raid_pgcr, "raid-1", "Raid", manifest)        # no Roach
    ctx.fireteam = parse_pgcr(fireteam_pgcr, "ft-1", "activity", manifest)    # has Roach

    p = await _resolve_player(ctx, "roach")  # plain name, no #code

    assert p is not None
    assert p.bungie_name == "Roach, Steed of Geralt#7159"
    assert p.membership_id == "roa"


async def test_mode_scout_preserves_the_fireteam_roster() -> None:
    # An empty scout records the fireteam; a later mode-specific scout updates the
    # focused roster but must NOT overwrite the stable fireteam.
    service = StubScoutService()
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": ""})  # mode 0 → fireteam
    ctx = _LAST_CTX["ctx"]
    fireteam = ctx.fireteam
    assert fireteam is not None and ctx.last_scout is fireteam

    await tools["scout_players"].ainvoke({"activity_type": "raid"})  # mode 4
    assert ctx.fireteam is fireteam            # fireteam preserved
    assert ctx.last_scout is not fireteam      # focus moved to the raid roster


# ── Structured JSON contract (activity lookups → UI components) ────────────────


async def test_scout_players_returns_structured_payload() -> None:
    service = StubScoutService()
    tools = _tools(service)

    data = json.loads(await tools["scout_players"].ainvoke({"activity_type": ""}))

    assert data["kind"] == "scout" and data["ok"] is True
    assert data["activity_name"] == "Salvation's Edge"
    assert data["activity_id"] == "act-1"
    assert [p["position"] for p in data["participants"]] == [1, 2, 3]
    assert data["participants"][1]["bungie_name"] == "Bex#0002"
    assert data["participants"][1]["character_class"] == "Titan"
    # The summary still carries the Ghost-voice prose for direct rendering.
    assert "Salvation's Edge" in data["summary"]


async def test_crucible_report_structured_fields() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        stats_by_member={"px": _stats(
            pvp=500, pvp_wins=275, pvp_kills=6000, pvp_deaths=4000,
            pvp_assists=1500, kd=1.5, kda=1.69,
        )},
        profile_by_member={"px": {
            "metrics": {"data": {"metrics": {"811894228": {"objectiveProgress": {"progress": 7500}}}}},
        }},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    data = json.loads(await tools["crucible_report"].ainvoke({"player": "Slizzy#1876"}))

    assert data["kind"] == "crucible_report"
    assert data["matches"] == 500 and data["wins"] == 275 and data["win_rate"] == 0.55
    assert data["kd"] == 1.5 and data["kda"] == 1.69
    # guardian_kills is the career metric; raw final-blow kills stay separate.
    assert data["guardian_kills"] == 7500 and data["opponents_defeated"] == 7500
    assert data["kills"] == 6000


async def test_raid_report_structured_clear_entries() -> None:
    service = StubScoutService(
        profile_by_member={"p1": {"characters": {"data": {"char-p1": {}}}}},
        aggregates={
            ("p1", "char-p1"): {"activities": [
                {"activityHash": 8001, "values": {"activityCompletions": _leaf(4)}},
                {"activityHash": 7001, "values": {"activityCompletions": _leaf(1)}},
            ]}
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    data = json.loads(await tools["raid_report"].ainvoke({"player": "first"}))

    assert data["kind"] == "raid_report" and data["activity_kind"] == "raid"
    assert data["total_clears"] == 5
    by_name = {e["name"]: e for e in data["entries"]}
    assert by_name["Vault of Glass"]["clears"] == 4
    # No history → fastest full clear can't be verified → checkpoint_only, no time.
    assert by_name["Vault of Glass"]["full_clear"] == "checkpoint_only"
    assert by_name["Vault of Glass"]["fastest_seconds"] is None


async def test_nightfall_report_structured_fields() -> None:
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {
            "characters": {"data": {"char-a": {}}},
            "metrics": {"data": {"metrics": {"2920064672": {"objectiveProgress": {"progress": 340000}}}}},
        }},
        aggregates={("px", "char-a"): {"activities": [
            {"activityHash": 5001, "values": {"activityCompletions": _leaf(6)}},
            {"activityHash": 5002, "values": {"activityCompletions": _leaf(3)}},
        ]}},
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    data = json.loads(await tools["nightfall_report"].ainvoke({"player": "Slizzy#1876"}))

    assert data["kind"] == "nightfall_report"
    assert data["gm_clears"] == 9
    assert data["legacy_clears"] == 6 and data["conquest_clears"] == 3
    assert data["top_entries"][0]["name"] == "The Corrupted"
    assert data["top_entries"][0]["conquest_clears"] == 0
    assert data["top_entries"][1] == {
        "name": "Defiant EDZ", "clears": 3, "conquest_clears": 3,
        "fastest_seconds": None, "fastest_display": None, "full_clear": "unchecked",
    }
    assert data["best_scores"][0] == {"strike": "The Corrupted", "score": 340000}


async def test_activity_report_structured_fields_verified() -> None:
    history = {"px": [
        {"activityDetails": {"referenceId": 9001, "instanceId": "se-full"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(1500)}},
    ]}
    pgcrs = {"se-full": {"activityWasStartedFromBeginning": True,
                         "entries": [{"values": {"activityDurationSeconds": _leaf(1500)}}]}}
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={("px", "char-px"): {"activities": [
            {"activityHash": 9001, "values": {"activityCompletions": _leaf(3)}},
        ]}},
        history_by_member=history,
        pgcr_by_id=pgcrs,
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    data = json.loads(await tools["activity_report"].ainvoke(
        {"player": "Slizzy#1876", "activity": "salvations edge"}
    ))

    assert data["kind"] == "activity_report"
    assert data["activity"] == "Salvation's Edge" and data["activity_kind"] == "raid"
    assert data["clears"] == 3
    assert data["full_clear"] == "verified"
    assert data["fastest_seconds"] == 1500 and data["fastest_display"] == "25:00"


async def test_lookup_notice_shape_for_unresolved_and_unknown_cases() -> None:
    service = StubScoutService(search_results={})  # name lookup returns nothing
    tools = _tools(service)
    await tools["scout_players"].ainvoke({"activity_type": "raid"})

    # Unresolvable full Bungie name → a player_unresolved notice.
    notice = json.loads(await tools["raid_report"].ainvoke({"player": "Ghost#0000"}))
    assert notice["kind"] == "notice" and notice["ok"] is False
    assert notice["tool"] == "raid_report" and notice["status"] == "player_unresolved"
    assert "couldn't find" in notice["summary"].lower()

    # Unknown activity name → an unknown_activity notice from activity_report.
    unknown = json.loads(await tools["activity_report"].ainvoke(
        {"player": "first", "activity": "Some Made-Up Strike"}
    ))
    assert unknown["kind"] == "notice" and unknown["status"] == "unknown_activity"
