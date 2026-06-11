"""Scoring function for a complete build. Pure and deterministic.

Armor 3.0 has no stat tiers — every point counts — so the score is a weighted
linear sum, plus a one-time bonus when a prioritized stat reaches 100 (where
enhanced benefits unlock).
"""

from ghostgpt.build_engine.models import BuildRequest
from ghostgpt.build_engine.stat_calculator import BASELINE_THRESHOLD, STAT_NAMES, effective

_NON_PRIORITY_WEIGHT = 0.25
_BASELINE_BONUS = 25.0  # crossing 100 on a prioritized stat unlocks enhanced effects


def stat_weights(request: BuildRequest) -> dict[str, float]:
    """Higher weight for earlier entries in stat_priorities; small weight otherwise."""
    weights = {stat: _NON_PRIORITY_WEIGHT for stat in STAT_NAMES}
    priorities = [s for s in request.stat_priorities if s in STAT_NAMES]
    for i, stat in enumerate(priorities):
        weights[stat] = float(len(priorities) - i)
    return weights


def score(final_stats: dict[str, int], request: BuildRequest) -> float:
    weights = stat_weights(request)
    total = 0.0
    for stat in STAT_NAMES:
        value = effective(final_stats.get(stat, 0))
        weight = weights[stat]
        total += weight * value
        if weight >= 1.0 and value >= BASELINE_THRESHOLD:
            total += weight * _BASELINE_BONUS
    return round(total, 4)
