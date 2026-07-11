"""Audit logging for every Bungie write action (CLAUDE.md requirement).

A JSONL file logger is the permanent design (no databases — owner decision).
It sits behind the `AuditLogger` Protocol so tests can inject a stub without
touching the service layer.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol


class AuditLogger(Protocol):
    def log(self, action: str, details: dict[str, Any]) -> None: ...


class JsonlAuditLogger:
    """Append-only JSONL audit trail on disk."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, action: str, details: dict[str, Any]) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "action": action,
            "details": details,
        }
        with self._path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


class NullAuditLogger:
    """No-op logger for read-only contexts and tests."""

    def log(self, action: str, details: dict[str, Any]) -> None:
        return None
