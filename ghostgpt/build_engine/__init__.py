"""
Deterministic build engine.

This package has NO LLM dependency. It is fully usable from a Python REPL or
test suite: construct ArmorPiece objects, build a BuildRequest, and call
optimize(). Given the same input it always produces the same output.
"""

from ghostgpt.build_engine.models import (
    ArmorPiece,
    ArmorSlot,
    BuildRequest,
    BuildResult,
    ModAssignment,
)
from ghostgpt.build_engine.optimizer import optimize

__all__ = [
    "ArmorPiece",
    "ArmorSlot",
    "BuildRequest",
    "BuildResult",
    "ModAssignment",
    "optimize",
]
