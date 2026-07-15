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
    "iron banner": (19, "Iron Banner"),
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
    # The activity's DestinyActivityModeTypes from the PGCR (specific + parents,
    # e.g. Trials = {5, 84}) — what the roster was DOING, used to pick the
    # dimension rank_players compares on.
    modes: tuple[int, ...] = ()


@dataclass(slots=True)
class ClearStat:
    """One activity family's lifetime record for a player (raid.report semantics).
    Used for raids, dungeons, and GM entries. `clears` is final-encounter completions
    (checkpoint runs included); `fastest_seconds` is a verified start-to-finish full
    clear — only set once the instances have been checked against their PGCRs.
    `conquest_clears` is the current-era (GM/Ultimate Conquest) portion of `clears` —
    only meaningful for Nightfall/GM entries, 0 elsewhere."""

    name: str
    clears: int
    fastest_seconds: int | None = None  # fastest verified full clear
    full_clears_checked: bool = False   # were the instances PGCR-verified?
    conquest_clears: int = 0            # current-era portion (GM entries only)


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
class NightfallReport:
    """A player's Grandmaster endgame record: total GM-and-above clears (legacy GM
    Nightfalls + current GM Conquests + Ultimate Conquests, the Portal tier above GM,
    all combined), a per-activity breakdown, and their best legacy per-strike
    Nightfall scores (a system Edge of Fate retired, so those are frozen historical
    highs). `conquest_clears` is the current-era (Conquest) portion of `gm_clears`,
    so legacy = gm_clears - conquest_clears."""

    bungie_name: str
    gm_clears: int
    gm_entries: list["ClearStat"] = field(default_factory=list)
    best_scores: list[tuple[str, int]] = field(default_factory=list)  # (strike, high score)
    conquest_clears: int = 0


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


# Trials of Osiris skill tiers (competitive, so win rate + K/D rather than clears).
TRIALS_UNRATED = "Not enough Trials games to rate"
TRIALS_BELOW_AVERAGE = "Below average"
TRIALS_AVERAGE = "Average"
TRIALS_ABOVE_AVERAGE = "Above average"
TRIALS_EXCELLENT = "Excellent"


# Bungie has no single all-time "Trials flawless" metric. Instead the count is split
# across eras, each a CUMULATIVE counter for a distinct, non-overlapping date range.
# Summing them gives a true all-time flawless total. The weekly/episodic-scoped
# variants ("...this week", "...this Episode") are deliberately excluded so we never
# double-count. Verified against live profiles via scripts/diagnose_trials.py.
TRIALS_FLAWLESS_METRICS: tuple[int, ...] = (
    2590760275,  # "Flawless Tickets" — Trials of the Nine (Season 1+)
    1765255052,  # "Flawless Tickets" — Trials of Osiris (Season 10 → Episode 2)
    3273582723,  # "Flawless Lighthouse Passages" — Trials of Osiris (Episode 3+)
)


@dataclass(slots=True)
class TrialsReport:
    """A player's lifetime Trials of Osiris performance (all characters merged)."""

    bungie_name: str
    matches: int
    wins: int
    win_rate: float       # 0..1
    kills: int
    deaths: int
    assists: int
    kd: float
    rating: str           # one of the TRIALS_* tiers
    flawless: int | None = None  # flawless runs; None when metrics are private


# Bungie Metric: career "Opponents Defeated" in Crucible — every Guardian the player
# helped defeat (final blows AND assists), across ALL Crucible (Quickplay, Competitive,
# Iron Banner, Trials, ...), tracked from Season 1. This is the big "guardian kills"
# number players recognise from in-game/emblem trackers; it's deliberately larger than
# the historical-stats `kills` field, which counts final blows only.
CRUCIBLE_OPPONENTS_DEFEATED_METRIC = 811894228


# DestinyActivityModeTypes for the single-playlist PvP reports, plus the key Bungie
# returns each under from GetHistoricalStats. The account-merge endpoint has no
# per-playlist bucket, so these are read with characterId=0 (all characters merged,
# including deleted ones) for a true lifetime total.
COMPETITIVE_MODE = 69
_COMPETITIVE_KEY = "pvpCompetitive"
IRON_BANNER_MODE = 19
_IRON_BANNER_KEY = "ironBanner"


@dataclass(slots=True)
class CrucibleReport:
    """A player's lifetime PvP performance — used for both base Crucible (all PvP)
    and the Competitive playlist; the producing parser decides which. Both read a
    Bungie-merged all-characters aggregate, so every match counts (no pagination,
    no cap, deleted characters included)."""

    bungie_name: str
    matches: int
    wins: int
    win_rate: float       # 0..1
    kills: int
    deaths: int
    assists: int
    kd: float
    kda: float            # (kills + assists/2) / deaths, Bungie's killsDeathsAssists ("KAD")
    # Career "Opponents Defeated" (kills + assists, all Crucible, Season 1+) from the
    # Metrics component — the big "guardian kills" number. None when metrics are
    # private, or for Competitive (the metric is Crucible-wide, not per-playlist).
    opponents_defeated: int | None = None


# DestinyActivityModeType for Gambit + the key Bungie returns it under. Like
# Competitive, it's read with characterId=0 (all-characters merge, deleted included);
# the merged account `allPvECompetitive` bucket is unreliable (reports 0).
GAMBIT_MODE = 63
_GAMBIT_KEY = "pvecomp_gambit"


@dataclass(slots=True)
class GambitReport:
    """A player's lifetime Gambit performance (all characters merged). Gambit mixes
    PvE and PvP, so there's deliberately no single K/D: mob kills (PvE adds) and
    invasion kills (Guardians) are kept separate, alongside the mode-defining mote and
    primeval stats. `invasions`/`blockers_sent` are 0 for players whose Gambit play
    predates Bungie tracking them, so the report omits those lines when they're 0."""

    bungie_name: str
    matches: int
    wins: int
    win_rate: float       # 0..1
    mob_kills: int        # PvE combatants killed
    invasion_kills: int   # Guardians killed while invading
    deaths: int
    assists: int
    motes_deposited: int
    motes_denied: int     # motes denied by killing mote-carrying invaders/enemies
    primeval_damage: int
    invasions: int        # era-dependent (0 on older accounts)
    blockers_sent: int    # small+medium+large; era-dependent (0 on older accounts)


# How rank_players compares a roster, decided by what the roster was DOING
# (the PGCR's DestinyActivityModeTypes). Order matters: Trials and Gambit PGCRs
# also carry the AllPvP/parent modes, so the specific kinds come first.
RANKING_KINDS: tuple[tuple[str, frozenset[int]], ...] = (
    ("trials", frozenset({84})),        # TrialsOfOsiris
    ("gambit", frozenset({63})),        # AllPvECompetitive
    ("crucible", frozenset({5})),       # AllPvP that isn't Trials (quickplay, IB, comp)
    ("raid", frozenset({4})),
    ("dungeon", frozenset({82})),
    ("nightfall", frozenset({16, 46})),  # Nightfall / ScoredNightfall
)


def ranking_kind(modes: tuple[int, ...] | list[int]) -> str:
    """Which dimension to rank a roster on, from its activity's mode types:
    "trials" | "gambit" | "crucible" | "raid" | "dungeon" | "nightfall", or
    "experience" (overall endgame record) when nothing specific matches."""
    present = set(modes)
    for kind, wanted in RANKING_KINDS:
        if present & wanted:
            return kind
    return "experience"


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
    modes = {int(m) for m in details.get("modes") or []}
    if details.get("mode") is not None:
        modes.add(int(details["mode"]))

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
        modes=tuple(sorted(modes)),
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


def rate_trials(kd: float, win_rate: float, matches: int) -> str:
    """Deterministic Trials skill tier. K/D drives it (individual skill); a high win
    rate is required for the top tier so a stat-padder with few wins isn't "Excellent".
    Fixed thresholds so the same record always rates the same."""
    if matches < 10:
        return TRIALS_UNRATED
    if kd >= 1.5 and win_rate >= 0.5:
        return TRIALS_EXCELLENT
    if kd >= 1.15:
        return TRIALS_ABOVE_AVERAGE
    if kd >= 0.9:
        return TRIALS_AVERAGE
    return TRIALS_BELOW_AVERAGE


def _pvp_report(
    name: str, matches: int, wins: int, kills: int, deaths: int, assists: int,
    kd: float, kda: float,
) -> CrucibleReport:
    """Assemble a CrucibleReport from PvP counters, deriving win rate. Shared by base
    Crucible and Competitive."""
    win_rate = round(wins / matches, 3) if matches else 0.0
    return CrucibleReport(
        bungie_name=name,
        matches=matches,
        wins=wins,
        win_rate=win_rate,
        kills=kills,
        deaths=deaths,
        assists=assists,
        kd=kd,
        kda=kda,
    )


def parse_crucible(stats: dict, name: str) -> CrucibleReport:
    """Build a CrucibleReport from a GetHistoricalStatsForAccount payload's
    `allPvP.allTime` block (already merged across characters). This is Bungie's
    lifetime PvP aggregate, so — unlike Trials — every match the player has ever
    played counts, with no pagination or cap."""
    results = (stats.get("mergedAllCharacters", {}) or {}).get("results", {}) or {}
    return _pvp_report(
        name,
        matches=int(_all_time(results, "allPvP", "activitiesEntered")),
        wins=int(_all_time(results, "allPvP", "activitiesWon")),
        kills=int(_all_time(results, "allPvP", "kills")),
        deaths=int(_all_time(results, "allPvP", "deaths")),
        assists=int(_all_time(results, "allPvP", "assists")),
        kd=round(float(_all_time(results, "allPvP", "killsDeathsRatio")), 2),
        kda=round(float(_all_time(results, "allPvP", "killsDeathsAssists")), 2),
    )


def _parse_pvp_mode(merged: dict, key: str, name: str) -> CrucibleReport:
    """Build a CrucibleReport from one playlist's block of a GetHistoricalStats
    response fetched with characterId=0 — Bungie's all-characters merged aggregate,
    which (unlike summing the player's *current* characters) includes deleted
    characters, so it's a true lifetime total. Ratios come straight from Bungie's own
    merged `killsDeathsRatio` / `killsDeathsAssists`. Shared by every single-playlist
    PvP report (Competitive, Iron Banner)."""
    block = (merged.get(key, {}) or {}).get("allTime", {}) or {}
    return _pvp_report(
        name,
        matches=int(_stat(block, "activitiesEntered")),
        wins=int(_stat(block, "activitiesWon")),
        kills=int(_stat(block, "kills")),
        deaths=int(_stat(block, "deaths")),
        assists=int(_stat(block, "assists")),
        kd=round(float(_stat(block, "killsDeathsRatio")), 2),
        kda=round(float(_stat(block, "killsDeathsAssists")), 2),
    )


def parse_competitive(merged: dict, name: str) -> CrucibleReport:
    """Ranked Competitive playlist (mode 69) lifetime report."""
    return _parse_pvp_mode(merged, _COMPETITIVE_KEY, name)


def parse_iron_banner(merged: dict, name: str) -> CrucibleReport:
    """Iron Banner (mode 19) lifetime report — same PvP shape as Competitive."""
    return _parse_pvp_mode(merged, _IRON_BANNER_KEY, name)


def aggregate_pvp_history(history_pages: list[dict], name: str) -> CrucibleReport:
    """Build a CrucibleReport by summing a player's per-match activity history (one
    activity = one match; a win is `standing` == 0). This is the fallback for when
    Bungie's per-mode aggregate bucket is empty — a known API bug where per-playlist
    stats come back blank for some accounts even though the matches exist
    (Bungie-net/api issues #252, #1380). It's the same approach community PGCR
    trackers use, bounded by however far back Bungie's activity history reaches (so it
    can undercount very old play that the history endpoint no longer returns)."""
    kills = deaths = assists = matches = wins = 0
    for page in history_pages:
        for activity in page.get("activities", []) or []:
            values = activity.get("values", {})
            matches += 1
            kills += int(_stat(values, "kills"))
            deaths += int(_stat(values, "deaths"))
            assists += int(_stat(values, "assists"))
            if "standing" in values and _stat(values, "standing") == 0:
                wins += 1
    kd = round(kills / deaths, 2) if deaths else float(kills)
    kda = round((kills + assists / 2) / deaths, 2) if deaths else float(kills + assists / 2)
    return _pvp_report(name, matches, wins, kills, deaths, assists, kd, kda)


def parse_gambit(merged: dict, name: str) -> GambitReport:
    """Build a GambitReport from a GetHistoricalStats response fetched with
    characterId=0 (all-characters merge, deleted characters included — the merged
    account `allPvECompetitive` bucket reports 0, so it can't be used)."""
    block = (merged.get(_GAMBIT_KEY, {}) or {}).get("allTime", {}) or {}
    matches = int(_stat(block, "activitiesEntered"))
    blockers = sum(
        int(_stat(block, k))
        for k in ("smallBlockersSent", "mediumBlockersSent", "largeBlockersSent")
    )
    return GambitReport(
        bungie_name=name,
        matches=matches,
        wins=int(_stat(block, "activitiesWon")),
        win_rate=round(int(_stat(block, "activitiesWon")) / matches, 3) if matches else 0.0,
        mob_kills=int(_stat(block, "mobKills")),
        invasion_kills=int(_stat(block, "invasionKills")),
        deaths=int(_stat(block, "deaths")),
        assists=int(_stat(block, "assists")),
        motes_deposited=int(_stat(block, "motesDeposited")),
        motes_denied=int(_stat(block, "motesDenied")),
        primeval_damage=int(_stat(block, "primevalDamage")),
        invasions=int(_stat(block, "invasions")),
        blockers_sent=blockers,
    )


def _metrics(profile: dict) -> dict:
    """The Metrics component (1100) map from a profile payload, or {} when private."""
    return (profile.get("metrics", {}) or {}).get("data", {}).get("metrics", {}) or {}


def _metric_value(node: dict) -> int:
    """The progress value of one metric node."""
    return int(node.get("objectiveProgress", {}).get("progress", 0) or 0)


def read_flawless(profile: dict) -> int | None:
    """All-time Trials flawless-run count from a profile's Metrics component
    (component 1100), summed across every era metric (see TRIALS_FLAWLESS_METRICS) so
    a player's whole Trials history counts — not just the current era. None when the
    metrics are private or expose none of the flawless counters (so the report can
    omit the line rather than show a misleading 0)."""
    metrics = _metrics(profile)
    if not metrics:
        return None
    nodes = [metrics[str(h)] for h in TRIALS_FLAWLESS_METRICS if str(h) in metrics]
    if not nodes:
        return None
    return sum(_metric_value(n) for n in nodes)


def read_opponents_defeated(profile: dict) -> int | None:
    """Career Crucible "Opponents Defeated" (kills + assists across all Crucible,
    Season 1+) from the Metrics component — the big "guardian kills" number players
    recognise, distinct from the historical-stats `kills` (final blows only). None
    when metrics are private or the counter is absent (so the line can be omitted)."""
    node = _metrics(profile).get(str(CRUCIBLE_OPPONENTS_DEFEATED_METRIC))
    return _metric_value(node) if node is not None else None


# Lifetime per-Nightfall high-score metrics (Metrics component). The Edge of Fate
# retired Nightfall scoring (replaced by the Portal's A/B rank), so this set is FROZEN
# — no new strikes will be added — which is why hardcoding the hashes is correct here
# rather than reloading a manifest table on every startup forever. A few strikes have
# two metric hashes; read_nightfall_scores keeps the higher value per strike.
NIGHTFALL_SCORE_METRICS: dict[int, str] = {
    3543375894: "A Garden World",
    1065851514: "Birthplace of the Vile",
    356508148: "Broodhold",
    1118387860: "Exodus Crash",
    3207420772: "Exodus Crash",
    2894593528: "Fallen S.A.B.E.R.",
    3146366866: "The Insight Terminus",  # metric says "Insight Terminus"; matches the GM family name
    3139878529: "Lake of Shadows",
    3209483141: "Proving Grounds",
    2894079898: "Savathûn's Song",
    40546883: "Strange Terrain",
    3036740778: "The Arms Dealer",
    2920064672: "The Corrupted",
    103014972: "The Devils' Lair",
    136014172: "The Disgraced",
    326550718: "The Festering Core",
    2883115929: "The Glassway",
    449969041: "The Hollowed Lair",
    3466351705: "The Inverted Spire",
    3181525833: "The Lightblade",
    2457392818: "The Pyramidion",
    1666283222: "The Scarlet Keep",
    2778406657: "Tree of Probabilities",
    4140273235: "Warden of Nothing",
}


def read_nightfall_scores(profile: dict, limit: int = 5) -> list[tuple[str, int]]:
    """A player's best legacy Nightfall scores from the Metrics component — one high
    score per strike, highest first, top `limit`. Strikes with two metric hashes are
    deduped to the higher value. Empty when metrics are private or unscored (so a
    purely post–Edge of Fate player simply shows none)."""
    metrics = _metrics(profile)
    best: dict[str, int] = {}
    for metric_hash, strike in NIGHTFALL_SCORE_METRICS.items():
        node = metrics.get(str(metric_hash))
        if node is None:
            continue
        value = _metric_value(node)
        if value > 0:
            best[strike] = max(best.get(strike, 0), value)
    return sorted(best.items(), key=lambda kv: kv[1], reverse=True)[:limit]


def build_trials_report(history_pages: list[dict], name: str) -> TrialsReport:
    """Aggregate a player's Trials of Osiris record from their mode-84 activity
    history (the source community stat sites use — Bungie's GetHistoricalStats has no
    Trials lifetime block). Each activity is one match; a win is `standing` == 0
    ("Victory"). K/D and win rate come from the summed totals."""
    kills = deaths = assists = matches = wins = 0
    for page in history_pages:
        for activity in page.get("activities", []) or []:
            values = activity.get("values", {})
            matches += 1
            kills += int(_stat(values, "kills"))
            deaths += int(_stat(values, "deaths"))
            assists += int(_stat(values, "assists"))
            if "standing" in values and _stat(values, "standing") == 0:
                wins += 1
    kd = round(kills / deaths, 2) if deaths else float(kills)
    win_rate = round(wins / matches, 3) if matches else 0.0
    return TrialsReport(
        bungie_name=name,
        matches=matches,
        wins=wins,
        win_rate=win_rate,
        kills=kills,
        deaths=deaths,
        assists=assists,
        kd=kd,
        rating=rate_trials(kd, win_rate, matches),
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


def build_nightfall_report(
    aggregates: list[dict],
    gm_groups: dict[str, set[int]],
    conquest_hashes: set[int],
    profile: dict,
    name: str,
) -> NightfallReport:
    """A player's Grandmaster endgame report: GM-and-above clears (legacy GM
    Nightfalls + GM Conquests + Ultimate Conquests) totalled from
    AggregateActivityStats via the manifest GM groups, split legacy vs current era
    per entry via `conquest_hashes` (the Conquest subset of the GM hashes), plus
    their best legacy per-strike Nightfall scores from the Metrics component."""
    completions: dict[int, int] = {}
    for aggregate in aggregates:
        for entry in aggregate.get("activities", []) or []:
            activity_hash = int(entry.get("activityHash", 0) or 0)
            completions[activity_hash] = completions.get(activity_hash, 0) + int(
                _stat(entry.get("values", {}), "activityCompletions")
            )

    entries: list[ClearStat] = []
    total = conquest_total = 0
    for family, hashes in gm_groups.items():
        clears = sum(completions.get(h, 0) for h in hashes)
        if clears <= 0:
            continue
        conquest = sum(completions.get(h, 0) for h in hashes if h in conquest_hashes)
        total += clears
        conquest_total += conquest
        entries.append(ClearStat(name=family, clears=clears, conquest_clears=conquest))
    entries.sort(key=lambda e: e.clears, reverse=True)
    return NightfallReport(
        bungie_name=name,
        gm_clears=total,
        gm_entries=entries,
        best_scores=read_nightfall_scores(profile),
        conquest_clears=conquest_total,
    )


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
