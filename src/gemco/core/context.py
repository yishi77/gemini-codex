"""Repository context collector for Gemini Planner."""

from __future__ import annotations

import subprocess
from pathlib import Path

IGNORED_DIRS = {
    ".git",
    ".runs",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".idea",
    ".vscode",
}


def collect_repo_context(repo_root: Path, max_files: int = 200) -> str:
    """Build a compact repository overview (file tree + git status)."""
    root = repo_root.resolve()
    files: list[str] = []

    for path in sorted(root.rglob("*")):
        rel_parts = path.relative_to(root).parts
        if any(part in IGNORED_DIRS for part in rel_parts):
            continue
        if path.is_file():
            files.append("/".join(rel_parts))
            if len(files) >= max_files:
                break

    git_status = ""
    proc = subprocess.run(
        ["git", "status", "--short"],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
    )
    if proc.returncode == 0:
        git_status = proc.stdout.strip() or "(clean working tree)"
    else:
        git_status = "(not a git repository)"

    tree_block = "\n".join(f"- {f}" for f in files) if files else "(empty directory)"
    return (
        f"Repository Root: {root}\n"
        f"Git Status:\n{git_status}\n\n"
        f"Files (up to {max_files}):\n{tree_block}"
    )
