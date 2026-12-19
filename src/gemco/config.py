"""Configuration models and loader for gemco."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class CLIToolConfig(BaseModel):
    executable: str
    args: list[str] = Field(default_factory=list)
    timeout_sec: int = 300
    idle_timeout_sec: int = 180


class OrchestratorConfig(BaseModel):
    max_retries: int = 3
    require_clean_git: bool = False
    auto_checkpoint: bool = True
    auto_rollback_on_failure: bool = True
    max_diff_chars: int = 16000
    max_verify_output_chars: int = 8000
    runs_dir: str = ".runs"


class GemcoConfig(BaseModel):
    gemini: CLIToolConfig = Field(
        default_factory=lambda: CLIToolConfig(
            executable="gemini",
            args=["-p", ""],
            timeout_sec=180,
            idle_timeout_sec=0,
        )
    )
    codex: CLIToolConfig = Field(
        default_factory=lambda: CLIToolConfig(
            executable="codex",
            args=[
                "exec",
                "--json",
                "-s",
                "workspace-write",
                "-c",
                "approval_policy=never",
                "--skip-git-repo-check",
                "-",
            ],
            timeout_sec=1800,
            idle_timeout_sec=180,
        )
    )
    orchestrator: OrchestratorConfig = Field(default_factory=OrchestratorConfig)


def load_config(config_path: Path | None = None, repo_root: Path | None = None) -> GemcoConfig:
    """Load config from explicit path, repo_root/gemco.yaml, or defaults."""
    candidates: list[Path] = []
    if config_path is not None:
        candidates.append(config_path)
    elif repo_root is not None:
        candidates.append(repo_root / "gemco.yaml")
        candidates.append(repo_root / ".gemco.yaml")

    for path in candidates:
        if path.is_file():
            raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return GemcoConfig.model_validate(raw)

    return GemcoConfig()
