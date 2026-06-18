"""Player Scouting — deterministic analysis of activity participants.

The LLM orchestrates ("who was in my last raid?", "how good is the second
player?", "rank everyone by experience"); this module does the deterministic
work and nothing else: parse a Post Game Carnage Report (PGCR) into a participant
roster, read a player's historical stats, and derive an experience rating. No LLM,
no network — pure translation of already-fetched Bungie payloads, mirroring
`inventory.py`.

Bungie does not expose live fireteam membership through the public API, so
"scout my fireteam" is always served from the most recent relevant activity.
"""

import re
from dataclasses import dataclass, field

from ghostgpt.manifest import ManifestService

# A full global Bungie name: "Guardian#1234" (display name + 1–4 digit code).
_BUNGIE_NAME_RE = re.compile(r"^(.+)#(\d{1,4})$")

# DestinyActivityModeType values users can scout by. Lookup is by keyword;
# unrecognized / empty / "fireteam" phrasing falls back to mode 0 (any activity).
ACTIVITY_MODES: dict[str, tuple[int, str]] = {
    "raid": (4, "Raid"),
    "dungeon": (82, "Dungeon"),
    "trials": (84, "Trials of Osiris"),
    "trials of osiris": (84, "Trials of Osiris"),
    "crucible": (5, "Crucible"),
    "pvp": (5, "Crucible"),
    "gambit": (63, "Gambit"),
    "nightfall": (16, "Nightfall"),
    "strike": (18, "Strike"),
    "story": (2, "Story"),
}

# Phrases that mean "my current fireteam". There is no live API for this, so they
# resolve to the most recent activity of any kind, with an explanatory note.
FIRETEAM_TERMS = {"fireteam", "team", "squad", "group", "party", "lobby"}

# Position words → zero-based roster index, for "analyze the second player".
ORDINALS: dict[str, int] = {
    "first": 0, "1st": 0,
    "second": 1, "2nd": 1,
    "third": 2, "3rd": 2,
    "fourth": 3, "4th": 3,
    "fifth": 4, "5th": 4,
    "sixth": 5, "6th": 5,
}

# Experience tiers, evaluated high → low against a deterministic point score.
RATING_BEGINNER = "Beginner"
RATING_INTERMEDIATE = "Intermediate"
RATING_EXPERIENCED = "Experienced"
RATING_EXPERT = "Expert"


@dataclass(slots=True)
class Participant:
    """One player in a scouted activity, as read from the PGCR."""

    bungie_name: str          # "Guardian#1234" (global name) or a legacy display name
    membership_id: str        # "" for a private/anonymized account
    membership_type: int
    character_id: str
    character_class: str      # "Warlock" / "Titan" / "Hunter" (PGCR's label), or ""
    kills: int
    deaths: int
    assists: int
    completed: bool


@dataclass(slots=True)
class ScoutedActivity:
    """The cached roster from the user's most recent (relevant) activity."""

    activity_id: str          # PGCR instance id
    mode_label: str           # "Raid", "Crucible", ... or "activity" for mode 0
    activity_name: str        # manifest name, e.g. "Salvation's Edge"
    period: str               # ISO 8601 UTC
    participants: list[Participant] = field(default_factory=list)
    from_fireteam_request: bool = False  # user framed it as "my fireteam"


@dataclass(slots=True)
class ClearStat:
    """One activity family's lifetime record for a player (raid.report semantics).
    Used for both raids and dungeons. `clears` is final-encounter completions
    (checkpoint runs included); `fastest_seconds` is a verified start-to-finish full
    clear — only set once the instances have been checked against their PGCRs."""

    name: str
    clears: int
    fastest_seconds: int | None = None  # fastest verified full clear
    full_clears_checked: bool = False   # were the instances PGCR-verified?


@dataclass(slots=True)
class ClearReport:
    """raid.report-style breakdown for one activity kind (raid or dungeon): total
    clears plus per-activity detail, cleared activities only, ordered by clears
    descending. `verified` is True once fastest full-clear times are resolved."""

    bungie_name: str
    total_clears: int
    entries: list["ClearStat"] = field(default_factory=list)
    verified: bool = False


@dataclass(slots=True)
class ClearedInstance:
    """One completed activity instance from a player's history — enough to look up
    its PGCR and decide whether it was a full clear."""

    activity: str          # the cleaned family name (raid or dungeon)
    instance_id: str
    duration_seconds: int


@dataclass(slots=True)
class PlayerExperience:
    """Deterministic experience summary for a single scouted player."""

    bungie_name: str
    membership_id: str
    raid_clears: int
    dungeon_clears: int
    total_activities: int
    pvp_kd: float | None      # None when the player has no PvP record
    rating: str               # one of the RATING_* tiers


def resolve_mode(activity_type: str) -> tuple[int, str]:
    """(Bungie mode id, label) for a scouting request. Empty, fireteam phrasing,
    or anything unrecognized → (0, "activity"), meaning "most recent of any kind"."""
    term = activity_type.strip().casefold()
    if not term or term in FIRETEAM_TERMS:
        return 0, "activity"
    if term in ACTIVITY_MODES:
        return ACTIVITY_MODES[term]
    for key, value in ACTIVITY_MODES.items():
        if key in term or term in key:
            return value
    return 0, "activity"


def is_fireteam_request(activity_type: str) -> bool:
    """True only when the user explicitly asked about their fireteam/team — the
    case that needs the "live fireteam isn't available" explanation."""
    return activity_type.strip().casefold() in FIRETEAM_TERMS


def experience_points(raid_clears: int, dungeon_clears: int, total_activities: int) -> float:
    """Weighted endgame-experience score. Raid clears dominate (the hardest
    coordinated content), dungeons contribute, and raw activity volume is a small
    tiebreaker so a prolific player isn't rated "Beginner" on zero raids alone."""
    return raid_clears * 3.0 + dungeon_clears * 1.0 + min(total_activities, 10_000) / 250.0


def rate_experience(raid_clears: int, dungeon_clears: int, total_activities: int) -> str:
    """Map the point score to a tier. Thresholds are fixed so the same player
    always rates the same (CLAUDE.md: deterministic, not LLM-judged)."""
    points = experience_points(raid_clears, dungeon_clears, total_activities)
    if points >= 200:      # ~65+ raid clears
        return RATING_EXPERT
    if points >= 60:       # ~20 raid clears
        return RATING_EXPERIENCED
    if points >= 12:       # ~4 raid clears
        return RATING_INTERMEDIATE
    return RATING_BEGINNER


def bungie_name(user_info: dict) -> str:
    """Bungie's global name ("Guardian#1234") for a destinyUserInfo block, falling
    back to the legacy platform display name, then a placeholder."""
    name = (user_info.get("bungieGlobalDisplayName") or "").strip()
    code = user_info.get("bungieGlobalDisplayNameCode")
    if name and code is not None:
        return f"{name}#{int(code):04d}"
    return (user_info.get("displayName") or "").strip() or "Unknown Guardian"


def parse_bungie_name(query: str) -> tuple[str, int] | None:
    """Split "Guardian#1234" into (name, code), or None if it isn't a full Bungie
    name. Used to decide whether to look a player up directly via the Bungie API
    when they aren't in the scouted roster."""
    match = _BUNGIE_NAME_RE.match(query.strip())
    if match is None:
        return None
    return match.group(1).strip(), int(match.group(2))


def best_membership(results: list[dict]) -> dict | None:
    """Pick the canonical account from a SearchDestinyPlayerByBungieName result,
    preferring the cross-save primary, then the first with a real membership id."""
    valid = [m for m in results if str(m.get("membershipId", "") or "")]
    if not valid:
        return None
    for member in valid:
        if member.get("crossSaveOverride") and member["crossSaveOverride"] == member.get("membershipType"):
            return member
    return valid[0]


def participant_from_membership(member: dict) -> Participant:
    """A roster-less Participant for a player found by direct Bungie-name lookup
    (no activity context, so the per-activity stats are zero)."""
    return Participant(
        bungie_name=bungie_name(member),
        membership_id=str(member.get("membershipId", "") or ""),
        membership_type=int(member.get("membershipType", 0) or 0),
        character_id="",
        character_class="",
        kills=0,
        deaths=0,
        assists=0,
        completed=False,
    )


def _stat(values: dict, key: str) -> float:
    """Read a Bungie '{stat: {basic: {value: N}}}' leaf, defaulting to 0."""
    return values.get(key, {}).get("basic", {}).get("value", 0) or 0


def parse_pgcr(
    pgcr: dict, activity_id: str, mode_label: str, manifest: ManifestService
) -> ScoutedActivity:
    """Translate a Post Game Carnage Report into a deduplicated roster. A player
    who left and rejoined gets one roster slot (first entry wins)."""
    details = pgcr.get("activityDetails", {})
    reference_hash = int(details.get("referenceId", 0) or 0)
    activity_name = manifest.activity_name(reference_hash) if reference_hash else mode_label
    if activity_name.startswith("["):  # unresolved hash → fall back to the mode label
        activity_name = mode_label

    seen: set[str] = set()
    participants: list[Participant] = []
    for entry in pgcr.get("entries", []) or []:
        player = entry.get("player", {})
        info = player.get("destinyUserInfo", {})
        membership_id = str(info.get("membershipId", "") or "")
        if membership_id and membership_id in seen:
            continue
        if membership_id:
            seen.add(membership_id)
        values = entry.get("values", {})
        participants.append(
            Participant(
                bungie_name=bungie_name(info),
                membership_id=membership_id,
                membership_type=int(info.get("membershipType", 0) or 0),
                character_id=str(entry.get("characterId", "") or ""),
                character_class=(player.get("characterClass") or "").strip(),
                kills=int(_stat(values, "kills")),
                deaths=int(_stat(values, "deaths")),
                assists=int(_stat(values, "assists")),
                completed=_stat(values, "completed") > 0,
            )
        )
    return ScoutedActivity(
        activity_id=activity_id,
        mode_label=mode_label,
        activity_name=activity_name,
        period=pgcr.get("period", ""),
        participants=participants,
    )


def _all_time(results: dict, mode_key: str, stat_key: str) -> float:
    """Read results[mode][allTime][stat].basic.value from an account stats payload."""
    node = results.get(mode_key, {})
    all_time = node.get("allTime", {}) if isinstance(node, dict) else {}
    return all_time.get(stat_key, {}).get("basic", {}).get("value", 0) or 0


def parse_experience(
    stats: dict, name: str, membership_id: str
) -> PlayerExperience:
    """Derive a PlayerExperience from a GetHistoricalStatsForAccount payload
    (its `mergedAllCharacters.results`, already aggregated across characters)."""
    results = (stats.get("mergedAllCharacters", {}) or {}).get("results", {}) or {}
    raid_clears = int(_all_time(results, "raid", "activitiesCleared"))
    dungeon_clears = int(_all_time(results, "dungeon", "activitiesCleared"))
    pve_entered = int(_all_time(results, "allPvE", "activitiesEntered"))
    pvp_entered = int(_all_time(results, "allPvP", "activitiesEntered"))
    total_activities = pve_entered + pvp_entered
    pvp_kd = round(float(_all_time(results, "allPvP", "killsDeathsRatio")), 2) if pvp_entered else None
    return PlayerExperience(
        bungie_name=name,
        membership_id=membership_id,
        raid_clears=raid_clears,
        dungeon_clears=dungeon_clears,
        total_activities=total_activities,
        pvp_kd=pvp_kd,
        rating=rate_experience(raid_clears, dungeon_clears, total_activities),
    )


def build_clear_report(
    aggregates: list[dict], groups: dict[str, set[int]], name: str
) -> ClearReport:
    """Total a player's clears per activity family (raid OR dungeon) from their
    AggregateActivityStats (one payload per character), summing every version's
    completions into the family. `clears` counts final-encounter completions —
    checkpoint runs included, matching raid.report's "Clears". Fastest full-clear
    times are NOT taken from the aggregate stat (it's polluted by checkpoint
    completions); they're filled in separately by verifying instances against their
    PGCRs. Only families with a clear appear."""
    completions: dict[int, int] = {}
    for aggregate in aggregates:
        for entry in aggregate.get("activities", []) or []:
            activity_hash = int(entry.get("activityHash", 0) or 0)
            completions[activity_hash] = completions.get(activity_hash, 0) + int(
                _stat(entry.get("values", {}), "activityCompletions")
            )

    entries: list[ClearStat] = []
    total = 0
    for family_name, hashes in groups.items():
        clears = sum(completions.get(h, 0) for h in hashes)
        if clears <= 0:
            continue
        total += clears
        entries.append(ClearStat(name=family_name, clears=clears))
    entries.sort(key=lambda e: e.clears, reverse=True)
    return ClearReport(bungie_name=name, total_clears=total, entries=entries)


def collect_cleared_instances(
    history_pages: list[dict], groups: dict[str, set[int]]
) -> list[ClearedInstance]:
    """Pull completed instances out of activity-history pages, tagging each with its
    activity family (raid or dungeon) and wall-clock duration. Used to find the
    fastest full clear."""
    hash_to_family = {h: name for name, hashes in groups.items() for h in hashes}
    instances: list[ClearedInstance] = []
    for page in history_pages:
        for activity in page.get("activities", []) or []:
            details = activity.get("activityDetails", {})
            family = hash_to_family.get(int(details.get("referenceId", 0) or 0))
            if family is None:
                continue
            values = activity.get("values", {})
            if _stat(values, "completed") <= 0:
                continue
            instance_id = str(details.get("instanceId", "") or "")
            if not instance_id:
                continue
            instances.append(
                ClearedInstance(
                    activity=family,
                    instance_id=instance_id,
                    duration_seconds=int(_stat(values, "activityDurationSeconds")),
                )
            )
    return instances


def pgcr_is_full_clear(pgcr: dict) -> bool:
    """True if the activity was run start-to-finish (not a checkpoint join)."""
    return bool(pgcr.get("activityWasStartedFromBeginning", False))


def pgcr_duration_seconds(pgcr: dict) -> int:
    """The activity's wall-clock duration from its PGCR (shared across entries)."""
    for entry in pgcr.get("entries", []) or []:
        duration = _stat(entry.get("values", {}), "activityDurationSeconds")
        if duration:
            return int(duration)
    return 0


def count_activity_completions(
    aggregates: list[dict], wanted_hashes: set[int]
) -> int:
    """Sum `activityCompletions` across one or more AggregateActivityStats payloads
    (one per character) for the given activity hashes — e.g. every King's Fall
    version a player has cleared."""
    total = 0
    for aggregate in aggregates:
        for entry in aggregate.get("activities", []) or []:
            if int(entry.get("activityHash", 0) or 0) in wanted_hashes:
                total += int(_stat(entry.get("values", {}), "activityCompletions"))
    return total
