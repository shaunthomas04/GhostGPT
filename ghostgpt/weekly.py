"""Weekly content — deterministic parsing of "what's going on this week".

Translates a profile payload (components 202 milestones / 204 available activities /
1200 string variables) plus manifest lookups into the week's featured raids,
dungeons, and Nightfall tiers with their live modifiers (Surges, Threats,
Overcharged weapons, Champions, Shields, Banes). No LLM, no network — pure
translation of already-fetched Bungie payloads, mirroring `scouting.py`.

Findings this module is built on (probed live 2026-07-07):
- A raid/dungeon is "featured" for the week when its activity entries carry a
  weekly CHALLENGE objective (the `challenges` array on an availableActivity).
  Master availability is NOT the signal — several rotators keep Master up in
  weeks they aren't featured (live-verified against community trackers: the
  challenge-bearing families matched the sites' featured raids/dungeons exactly,
  while Master-up-only families did not).
- Modifier descriptions embed "{var:N}" placeholders whose live values (e.g. the
  25 in "25% bonus") come from ProfileStringVariables (component 1200).
- The Edge of Fate retired weekly pinnacle rewards — the character milestones
  carry no pinnacle reward categories anymore; gear tiers come from Portal
  difficulty instead. The report says so rather than inventing a pinnacle list.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Callable

# Difficulty labels that may trail an activity name ("Vow of the Disciple: Master").
# Anything else after a colon is part of the activity's own name.
_TIER_LABELS: frozenset[str] = frozenset({
    "standard", "normal", "master", "legend", "expert", "advanced", "grandmaster",
    "ultimate", "hero", "adept", "matchmade", "customize",
})

# Tiers whose modifiers matter to a player deciding what to run. "Customize" mirrors
# the fixed tiers' pool and "Matchmade" duplicates Standard, so both are noise.
_SKIP_TIERS: frozenset[str] = frozenset({"customize", "matchmade"})

# Modifier names that answer "what are this week's burns?" — element economy,
# champions, shields, and the survival rules. Raid challenge-mode entries and
# flavor modifiers stay in the data but out of the highlight line.
_HIGHLIGHT_TERMS: tuple[str, ...] = (
    "surge", "threat", "overcharged", "champion", "shielded", "bane",
    "extinguish", "limited revives", "equipment locked",
)

_VAR_RE = re.compile(r"\{var:(\d+)\}")


@dataclass(slots=True)
class WeeklyModifier:
    """One live modifier on a weekly activity, description var-resolved."""

    name: str
    description: str


@dataclass(slots=True)
class WeeklyTier:
    """One difficulty of a weekly activity and its modifiers."""

    label: str  # "Standard", "Master", "Expert", "Grandmaster", ...
    modifiers: list[WeeklyModifier] = field(default_factory=list)


@dataclass(slots=True)
class WeeklyActivity:
    """One raid/dungeon/Nightfall as it stands this week."""

    name: str            # family name ("Vow of the Disciple") or "Nightfall"
    kind: str            # "raid" | "dungeon" | "nightfall"
    featured: bool       # this week's rotator (weekly challenge objective active)
    tiers: list[WeeklyTier] = field(default_factory=list)


@dataclass(slots=True)
class AvailableActivity:
    """One availableActivities entry (component 204), reduced to what the weekly
    report needs: the live modifiers and whether a weekly challenge is up."""

    modifier_hashes: list[int] = field(default_factory=list)
    has_challenge: bool = False


@dataclass(slots=True)
class WeeklyContent:
    """Everything the weekly report shows."""

    raids: list[WeeklyActivity] = field(default_factory=list)
    dungeons: list[WeeklyActivity] = field(default_factory=list)
    nightfalls: list[WeeklyTier] = field(default_factory=list)


def resolve_string_vars(text: str, string_vars: dict[str, Any]) -> str:
    """Fill Bungie's "{var:N}" placeholders from ProfileStringVariables, so
    "{var:2189146210}% bonus" reads "25% bonus". Unknown vars become "?"."""
    def sub(match: re.Match[str]) -> str:
        value = string_vars.get(match.group(1))
        return str(value) if value is not None else "?"

    return _VAR_RE.sub(sub, text)


def string_vars(profile: dict) -> dict[str, Any]:
    """The profile-wide string variables (component 1200), or {} when absent."""
    return (
        (profile.get("profileStringVariables", {}) or {})
        .get("data", {})
        .get("integerValuesByHash", {})
        or {}
    )


def available_activities(profile: dict) -> dict[int, AvailableActivity]:
    """activity hash -> AvailableActivity, unioned across every character's
    availableActivities (component 204). Characters see the same weekly state,
    but the union guards against a character that hasn't unlocked something."""
    merged: dict[int, AvailableActivity] = {}
    for char in ((profile.get("characterActivities", {}) or {}).get("data", {}) or {}).values():
        for activity in char.get("availableActivities", []) or []:
            activity_hash = int(activity.get("activityHash", 0) or 0)
            if not activity_hash:
                continue
            mods = [int(h) for h in activity.get("modifierHashes", []) or []]
            has_challenge = bool(activity.get("challenges"))
            entry = merged.get(activity_hash)
            if entry is None:
                merged[activity_hash] = AvailableActivity(mods, has_challenge)
                continue
            if len(mods) > len(entry.modifier_hashes):
                entry.modifier_hashes = mods
            entry.has_challenge = entry.has_challenge or has_challenge
    return merged


def _tier_label(activity_name: str, family: str) -> str:
    """The difficulty a full activity name represents within its family:
    "Vow of the Disciple: Master" -> "Master"; a bare family name -> "Standard"."""
    tail = activity_name[len(family):].lstrip(" :").strip()
    if tail and tail.casefold() in _TIER_LABELS:
        return "Normal" if tail.casefold() == "normal" else tail.title()
    return "Standard"


def _clean_modifiers(
    modifier_hashes: list[int],
    display: Callable[[int], tuple[str, str]],
    svars: dict[str, Any],
) -> list[WeeklyModifier]:
    """Resolve modifier hashes to (name, description), var-substituted, dropping
    unnamed entries and raid challenge-mode rotation entries, deduplicating by
    name (keeping the longest description)."""
    best: dict[str, str] = {}
    order: list[str] = []
    for h in modifier_hashes:
        name, description = display(h)
        name = name.strip()
        if not name or name.endswith(" Challenge"):
            continue
        description = resolve_string_vars(description.strip().split("\n")[0], svars)
        if name not in best:
            order.append(name)
            best[name] = description
        elif len(description) > len(best[name]):
            best[name] = description
    return [WeeklyModifier(name=n, description=best[n]) for n in order]


def highlight_modifiers(modifiers: list[WeeklyModifier]) -> list[WeeklyModifier]:
    """The modifiers worth saying out loud — surges/threats/overcharge/champions/
    shields/banes and the punishing GM rules."""
    return [
        m for m in modifiers
        if any(term in m.name.casefold() for term in _HIGHLIGHT_TERMS)
    ]


def _family_activities(
    available: dict[int, AvailableActivity],
    groups: dict[str, set[int]],
    kind: str,
    display: Callable[[int], tuple[str, str]],
    activity_name: Callable[[int], str],
    svars: dict[str, Any],
) -> list[WeeklyActivity]:
    """Fold the available activities into per-family weekly entries for one kind
    (raid or dungeon). Featured = some version of the family carries this week's
    challenge objective (Master being up is NOT the signal — see module doc)."""
    hash_to_family = {h: fam for fam, hashes in groups.items() for h in hashes}
    by_family: dict[str, dict[str, list[int]]] = {}
    challenged: set[str] = set()
    for activity_hash, entry in available.items():
        family = hash_to_family.get(activity_hash)
        if family is None:
            continue
        if entry.has_challenge:
            challenged.add(family)
        label = _tier_label(activity_name(activity_hash), family)
        if label.casefold() in _SKIP_TIERS:
            continue
        tiers = by_family.setdefault(family, {})
        if label not in tiers or len(entry.modifier_hashes) > len(tiers[label]):
            tiers[label] = entry.modifier_hashes

    out: list[WeeklyActivity] = []
    for family, tiers in sorted(by_family.items()):
        tier_list = [
            WeeklyTier(label=label, modifiers=_clean_modifiers(mods, display, svars))
            for label, mods in sorted(tiers.items(), key=lambda kv: kv[0] != "Standard")
        ]
        out.append(WeeklyActivity(
            name=family,
            kind=kind,
            featured=family in challenged,
            tiers=tier_list,
        ))
    out.sort(key=lambda a: (not a.featured, a.name))
    return out


def _nightfall_tiers(
    available: dict[int, AvailableActivity],
    display: Callable[[int], tuple[str, str]],
    activity_name: Callable[[int], str],
    svars: dict[str, Any],
) -> list[WeeklyTier]:
    """This week's Nightfall difficulties ("Nightfall: Expert", ...) with their
    modifiers — the modern home of the week's burns (Surges/Threats/Champions)."""
    tiers: dict[str, list[int]] = {}
    for activity_hash, entry in available.items():
        name = activity_name(activity_hash)
        if not name.casefold().startswith("nightfall"):
            continue
        label = _tier_label(name, "Nightfall")
        if label.casefold() in _SKIP_TIERS or label == "Standard":
            continue
        if label not in tiers or len(entry.modifier_hashes) > len(tiers[label]):
            tiers[label] = entry.modifier_hashes
    order = ["Advanced", "Expert", "Master", "Grandmaster", "Ultimate"]
    return [
        WeeklyTier(label=label, modifiers=_clean_modifiers(tiers[label], display, svars))
        for label in sorted(tiers, key=lambda t: (order.index(t) if t in order else 99, t))
    ]


def parse_weekly(
    profile: dict,
    raid_groups: dict[str, set[int]],
    dungeon_groups: dict[str, set[int]],
    modifier_display: Callable[[int], tuple[str, str]],
    activity_name: Callable[[int], str],
) -> WeeklyContent:
    """The week's content from one profile payload (components 204 + 1200) and
    the manifest's activity/modifier tables."""
    available = available_activities(profile)
    svars = string_vars(profile)
    return WeeklyContent(
        raids=_family_activities(
            available, raid_groups, "raid", modifier_display, activity_name, svars
        ),
        dungeons=_family_activities(
            available, dungeon_groups, "dungeon", modifier_display, activity_name, svars
        ),
        nightfalls=_nightfall_tiers(available, modifier_display, activity_name, svars),
    )
