"""Git safety layer: checkpoints, diff extraction, scope checks, and rollback."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class GitCheckpoint:
    is_git_repo: bool
    preexisting_untracked: set[str] = field(default_factory=set)
    preexisting_dirty: bool = False


class GitGuard:
    """Provides snapshot/diff/scope/rollback primitives around a repository."""

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root.resolve()

    def _run_git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )

    def is_git_repo(self) -> bool:
        proc = self._run_git("rev-parse", "--is-inside-work-tree")
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"

    def is_clean(self) -> bool:
        if not self.is_git_repo():
            return True
        proc = self._run_git("status", "--porcelain")
        return proc.returncode == 0 and proc.stdout.strip() == ""

    def list_untracked_files(self) -> set[str]:
        if not self.is_git_repo():
            return set()
        proc = self._run_git("ls-files", "--others", "--exclude-standard")
        if proc.returncode != 0:
            return set()
        return {line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()}

    def create_checkpoint(self) -> GitCheckpoint:
        if not self.is_git_repo():
            return GitCheckpoint(is_git_repo=False)
        return GitCheckpoint(
            is_git_repo=True,
            preexisting_untracked=self.list_untracked_files(),
            preexisting_dirty=not self.is_clean(),
        )

    def changed_files(self, checkpoint: GitCheckpoint | None = None) -> list[str]:
        if not self.is_git_repo():
            return []
        files: set[str] = set()

        # Modified / staged / unstaged tracked files
        for cmd in (("diff", "--name-only"), ("diff", "--cached", "--name-only")):
            proc = self._run_git(*cmd)
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if line.strip():
                        files.add(line.strip().replace("\\", "/"))

        # Untracked files (excluding preexisting untracked if checkpoint provided)
        untracked = self.list_untracked_files()
        if checkpoint is not None:
            untracked = untracked - checkpoint.preexisting_untracked
        files.update(untracked)

        return sorted(files)

    def get_diff_stat(self) -> str:
        if not self.is_git_repo():
            return "(not a git repository)"
        proc = self._run_git("diff", "--stat")
        return proc.stdout.strip() if proc.returncode == 0 else ""

    def get_diff(self, max_chars: int = 16000) -> str:
        if not self.is_git_repo():
            return "(not a git repository)"
        proc = self._run_git("diff")
        diff_text = proc.stdout if proc.returncode == 0 else ""
        if len(diff_text) > max_chars:
            half = max_chars // 2
            return (
                diff_text[:half]
                + f"\n\n... [git diff truncated: {len(diff_text)} chars total] ...\n\n"
                + diff_text[-half:]
            )
        return diff_text

    def check_scope_violations(
        self,
        changed: list[str],
        allowed_paths: list[str],
        forbidden_paths: list[str],
    ) -> list[str]:
        """Return changed files that violate allowed_paths or forbidden_paths."""
        violations: list[str] = []
        norm_allowed = [p.strip().replace("\\", "/").rstrip("/") for p in allowed_paths if p.strip()]
        norm_forbidden = [p.strip().replace("\\", "/").rstrip("/") for p in forbidden_paths if p.strip()]

        for path in changed:
            norm = path.replace("\\", "/")
            if any(norm == f or norm.startswith(f + "/") for f in norm_forbidden):
                violations.append(f"forbidden:{norm}")
                continue
            if norm_allowed and not any(norm == a or norm.startswith(a + "/") for a in norm_allowed):
                violations.append(f"outside_allowed:{norm}")

        return violations

    def rollback(self, checkpoint: GitCheckpoint) -> bool:
        """Restore tracked files and delete untracked files created after checkpoint."""
        if not checkpoint.is_git_repo:
            return False

        # Restore tracked modifications
        self._run_git("checkout", "--", ".")

        # Remove newly created untracked files
        current_untracked = self.list_untracked_files()
        new_untracked = current_untracked - checkpoint.preexisting_untracked
        for rel_path in new_untracked:
            target = self.repo_root / rel_path
            if target.is_file():
                target.unlink(missing_ok=True)
        return True
