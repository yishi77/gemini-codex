"""Shared subprocess execution helpers for Windows-safe CLI invocation."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class CLIResult:
    command: list[str]
    exit_code: int
    stdout: str
    stderr: str
    duration_sec: float
    timed_out: bool = False
    not_found: bool = False


def resolve_executable(executable: str) -> str | None:
    """Resolve executable path across PATH (including Windows .cmd/.exe shims)."""
    direct = Path(executable)
    if direct.is_file():
        return str(direct)
    return shutil.which(executable)


def run_cli_subprocess(
    executable: str,
    args: list[str],
    *,
    cwd: Path,
    stdin_text: str | None = None,
    timeout_sec: int = 300,
    extra_env: dict[str, str] | None = None,
) -> CLIResult:
    """Run an external CLI safely with UTF-8 encoding and stdin piping."""
    resolved = resolve_executable(executable)
    cmd = [resolved or executable, *args]
    if resolved is None:
        return CLIResult(
            command=cmd,
            exit_code=127,
            stdout="",
            stderr=f"Executable not found in PATH: {executable}",
            duration_sec=0.0,
            not_found=True,
        )

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        env.update(extra_env)

    start = time.monotonic()
    try:
        completed = subprocess.run(
            cmd,
            input=stdin_text,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            shell=False,
        )
        return CLIResult(
            command=cmd,
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            duration_sec=round(time.monotonic() - start, 2),
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout.decode("utf-8", "replace") if exc.stdout else "")
        stderr = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr.decode("utf-8", "replace") if exc.stderr else "")
        return CLIResult(
            command=cmd,
            exit_code=124,
            stdout=stdout,
            stderr=f"{stderr}\nProcess timed out after {timeout_sec}s.".strip(),
            duration_sec=round(time.monotonic() - start, 2),
            timed_out=True,
        )


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from CLI output (raw JSON, fenced block, or wrapped response)."""
    text = raw_text.strip()
    if not text:
        raise ValueError("Empty response from CLI; expected JSON object.")

    # 1. Try direct JSON parse first
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            # Handle Gemini CLI `--output-format json` wrapper (`{"response": "..."}`)
            if "response" in parsed and isinstance(parsed["response"], str):
                try:
                    return extract_json_object(parsed["response"])
                except ValueError:
                    pass
            return parsed
    except json.JSONDecodeError:
        pass

    # 2. Try fenced ```json ... ``` blocks
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    for block in reversed(fenced):
        try:
            parsed = json.loads(block)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # 3. Fallback: scan from first '{' to last '}'
    first = text.find("{")
    last = text.rfind("}")
    if first != -1 and last != -1 and last > first:
        candidate = text[first : last + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    raise ValueError(f"Could not extract valid JSON object from output:\n{text[:500]}")
