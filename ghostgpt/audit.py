"""Audit logging for all Bungie write actions (CLAUDE.md requirement).

The production design calls for PostgreSQL; the CLI ships with a JSONL file
logger behind the same interface so the storage backend can be swapped
(e.g. for a Postgres-backed logger in the FastAPI deployment) without
touching the service layer.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

DEFAULT_AUDIT_PATH = Path.home() / ".ghostgpt" / "audit.log"


class AuditLogger(Protocol):
    def log(self, action: str, details: dict[str, Any]) -> None: ...


class JsonlAuditLogger:
    def __init__(self, path: Path = DEFAULT_AUDIT_PATH) -> None:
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
    """For read-only contexts and tests."""

    def log(self, action: str, details: dict[str, Any]) -> None:
        return None
