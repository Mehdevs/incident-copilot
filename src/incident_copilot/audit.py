from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class AuditLog:
    """Append-only JSONL record of every agent step. Keeps events in memory as well for tests and reports."""

    def __init__(self, path: str | Path | None = None, run_id: str = "run", clock: bool = True):
        self.path = Path(path) if path else None
        self.run_id = run_id
        self.clock = clock
        self.events: list[dict[str, Any]] = []
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")

    def write(self, event: str, **fields: Any) -> dict[str, Any]:
        record: dict[str, Any] = {"seq": len(self.events), "run_id": self.run_id, "event": event}
        if self.clock:
            record["ts"] = round(time.time(), 3)
        record.update(fields)
        self.events.append(record)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
        return record


def read_audit(path: str | Path) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
