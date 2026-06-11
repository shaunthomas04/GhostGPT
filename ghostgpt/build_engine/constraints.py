"""Mod and armor constraint enforcement."""

from ghostgpt.build_engine.models import ArmorPiece, BuildRequest
from ghostgpt.build_engine.stat_calculator import STAT_NAMES


def valid_combination(pieces: list[ArmorPiece], request: BuildRequest) -> bool:
    """Pre-allocation checks: at most one exotic; preferred exotic present if requested."""
    exotics = [p for p in pieces if p.is_exotic]
    if len(exotics) > 1:
        return False
    if request.preferred_exotic:
        wanted = request.preferred_exotic.casefold()
        if not any(wanted in p.name.casefold() for p in exotics):
            return False
    return True


def meets_stat_constraints(final_stats: dict[str, int], request: BuildRequest) -> bool:
    """Post-allocation checks: min_<stat> / max_<stat> entries in request.constraints."""
    for key, value in request.constraints.items():
        prefix, _, stat = key.partition("_")
        if stat not in STAT_NAMES:
            continue
        if prefix == "min" and final_stats.get(stat, 0) < int(value):
            return False
        if prefix == "max" and final_stats.get(stat, 0) > int(value):
            return False
    return True
