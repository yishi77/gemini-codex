"""Deterministic local verification runner (pytest, ruff, tsc, etc.)."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from gemco.models import VerifyCommandResult


def run_verify_commands(
    commands: list[str],
    *,
    cwd: Path,
    timeout_sec: int = 180,
    max_output_chars: int = 8000,
) -> tuple[bool, list[VerifyCommandResult]]:
    """Run verification commands sequentially; stop or collect all results."""
    results: list[VerifyCommandResult] = []
    all_passed = True

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    for command in commands:
        start = time.monotonic()
        try:
            proc = subprocess.run(
                command,
                cwd=str(cwd),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                shell=True,
            )
            combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
            if len(combined) > max_output_chars:
                combined = "...[truncated]...\n" + combined[-max_output_chars:]
            passed = proc.returncode == 0
            if not passed:
                all_passed = False
            results.append(
                VerifyCommandResult(
                    command=command,
                    exit_code=proc.returncode,
                    passed=passed,
                    output=combined,
                    duration_sec=round(time.monotonic() - start, 2),
                )
            )
        except subprocess.TimeoutExpired:
            all_passed = False
            results.append(
                VerifyCommandResult(
                    command=command,
                    exit_code=124,
                    passed=False,
                    output=f"Verification command timed out after {timeout_sec}s.",
                    duration_sec=round(time.monotonic() - start, 2),
                )
            )

    return all_passed, results
