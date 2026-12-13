"""Unit tests for GitGuard checkpoint, scope violation check, and rollback."""

from __future__ import annotations

import subprocess
from pathlib import Path

from gemco.core.git_guard import GitGuard


def _init_temp_git_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8")
    (tmp_path / "secret.env").write_text("KEY=1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path), check=True, capture_output=True)
    return tmp_path


def test_git_guard_diff_scope_and_rollback(tmp_path: Path) -> None:
    repo = _init_temp_git_repo(tmp_path)
    guard = GitGuard(repo)
    assert guard.is_git_repo()
    assert guard.is_clean()

    cp = guard.create_checkpoint()

    # Modify tracked file and create new untracked file
    (repo / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
    (repo / "secret.env").write_text("KEY=2\n", encoding="utf-8")
    (repo / "src" / "new_file.py").write_text("x = 1\n", encoding="utf-8")

    changed = guard.changed_files(cp)
    assert "src/app.py" in changed
    assert "src/new_file.py" in changed
    assert "secret.env" in changed

    violations = guard.check_scope_violations(
        changed,
        allowed_paths=["src"],
        forbidden_paths=["secret.env"],
    )
    assert "forbidden:secret.env" in violations
    assert len(violations) == 1

    diff = guard.get_diff()
    assert "print('v2')" in diff

    # Rollback restores tracked and removes newly created untracked files
    assert guard.rollback(cp)
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "print('v1')\n"
    assert not (repo / "src" / "new_file.py").exists()
    assert guard.is_clean()
