"""Run artifact persistence under .runs/<run-id>/."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel


class RunStore:
    """Persists plans, task specs, execution reports, reviews, and raw logs."""

    def __init__(self, base_dir: Path, run_id: str | None = None) -> None:
        self.run_id = run_id or datetime.now().strftime("%Y%m%d-%H%M%S")
        self.run_dir = (base_dir / self.run_id).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def save_json(self, filename: str, payload: BaseModel | dict[str, Any]) -> Path:
        target = self.run_dir / filename
        if isinstance(payload, BaseModel):
            content = payload.model_dump_json(indent=2)
        else:
            content = json.dumps(payload, indent=2, ensure_ascii=False)
        target.write_text(content, encoding="utf-8")
        return target

    def save_text(self, filename: str, text: str) -> Path:
        target = self.run_dir / filename
        target.write_text(text, encoding="utf-8")
        return target
