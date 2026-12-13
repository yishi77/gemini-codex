"""Codex CLI adapter with streaming JSONL reading and early completion handling."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from gemco.adapters.base import CLIResult, resolve_executable
from gemco.config import CLIToolConfig


@dataclass
class CodexExecutionOutput:
    cli_result: CLIResult
    summary: str
    raw_events: list[dict]
    thread_id: str | None = None
    usage: dict[str, int] = field(default_factory=dict)


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """Terminate a process and any child processes (Windows-safe)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            shell=False,
        )
    else:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()


class CodexCLIAdapter:
    """Invokes `codex` CLI via stdin, streams JSONL events, and extracts receipt metadata."""

    def __init__(self, config: CLIToolConfig) -> None:
        self.config = config

    def execute(
        self,
        prompt: str,
        cwd: Path,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> CodexExecutionOutput:
        resolved = resolve_executable(self.config.executable)
        effective_args = self._build_args(
            self.config.args,
            model=model,
            reasoning_effort=reasoning_effort,
        )
        cmd = [resolved or self.config.executable, *effective_args]
        if resolved is None:
            result = CLIResult(
                command=cmd,
                exit_code=127,
                stdout="",
                stderr=f"Executable not found in PATH: {self.config.executable}",
                duration_sec=0.0,
                not_found=True,
            )
            return CodexExecutionOutput(cli_result=result, summary="", raw_events=[])

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        start = time.monotonic()
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )

        # Feed prompt via stdin and close immediately so Codex receives EOF
        if proc.stdin is not None:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except OSError:
                pass

        stdout_queue: queue.Queue[str | None] = queue.Queue()
        stderr_chunks: list[str] = []

        def _drain_stdout() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    stdout_queue.put(line)
            finally:
                stdout_queue.put(None)

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            try:
                stderr_chunks.append(proc.stderr.read())
            except OSError:
                pass

        t_out = threading.Thread(target=_drain_stdout, daemon=True)
        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_out.start()
        t_err.start()

        stdout_lines: list[str] = []
        turn_completed = False
        turn_failed = False
        timed_out = False
        deadline = start + self.config.timeout_sec

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _terminate_process_tree(proc)
                break

            try:
                item = stdout_queue.get(timeout=min(0.25, remaining))
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue

            if item is None:
                break

            stdout_lines.append(item)
            stripped = item.strip()
            if not stripped:
                continue
            try:
                event = json.loads(stripped)
            except json.JSONDecodeError:
                continue

            if isinstance(event, dict):
                ev_type = event.get("type")
                if ev_type == "turn.completed":
                    turn_completed = True
                    # Give Codex up to 2s to exit cleanly; otherwise kill lingering Windows child handles
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        _terminate_process_tree(proc)
                    break
                if ev_type == "turn.failed":
                    turn_failed = True
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        _terminate_process_tree(proc)
                    break

        if proc.poll() is None:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                _terminate_process_tree(proc)

        t_err.join(timeout=1.0)
        stdout_text = "".join(stdout_lines)
        stderr_text = "".join(stderr_chunks)

        if timed_out:
            exit_code = 124
            stderr_text = f"{stderr_text}\nProcess timed out after {self.config.timeout_sec}s.".strip()
        elif turn_completed:
            exit_code = 0
        elif turn_failed:
            exit_code = proc.returncode if proc.returncode not in (None, 0) else 1
        else:
            exit_code = proc.returncode if proc.returncode is not None else 1

        duration = round(time.monotonic() - start, 2)
        cli_result = CLIResult(
            command=cmd,
            exit_code=exit_code,
            stdout=stdout_text,
            stderr=stderr_text,
            duration_sec=duration,
            timed_out=timed_out,
        )
        events, summary, thread_id, usage = self._parse_output(stdout_text, stderr_text)
        return CodexExecutionOutput(
            cli_result=cli_result,
            summary=summary,
            raw_events=events,
            thread_id=thread_id,
            usage=usage,
        )

    @staticmethod
    def _build_args(
        base_args: list[str],
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> list[str]:
        """Inject -m <model> and -c model_reasoning_effort=<level> before trailing '-'."""
        args = list(base_args)
        extra: list[str] = []
        if model:
            extra.extend(["-m", model.strip()])
        if reasoning_effort:
            # Avoid double quotes so Windows .CMD %* forwarding never breaks
            effort = reasoning_effort.strip().strip('"').strip("'")
            extra.extend(["-c", f"model_reasoning_effort={effort}"])

        if not extra:
            return args
        if args and args[-1] == "-":
            return [*args[:-1], *extra, "-"]
        return [*args, *extra]

    @staticmethod
    def _parse_output(stdout: str, stderr: str) -> tuple[list[dict], str, str | None, dict[str, int]]:
        events: list[dict] = []
        messages: list[str] = []
        thread_id: str | None = None
        usage: dict[str, int] = {}

        for line in stdout.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                event = json.loads(stripped)
            except json.JSONDecodeError:
                continue

            if isinstance(event, dict):
                events.append(event)
                if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str):
                    thread_id = event["thread_id"]
                if event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
                    usage = {
                        k: int(v)
                        for k, v in event["usage"].items()
                        if isinstance(v, (int, float))
                    }
                text = _extract_event_text(event)
                if text:
                    messages.append(text)

        if messages:
            return events, messages[-1][:2000], thread_id, usage

        fallback = stdout.strip() or stderr.strip()
        if len(fallback) > 2000:
            fallback = "...[truncated]...\n" + fallback[-2000:]
        return events, fallback, thread_id, usage


def _extract_event_text(event: dict) -> str | None:
    """Extract human-readable assistant message from common Codex JSONL event shapes."""
    item = event.get("item")
    if isinstance(item, dict):
        if item.get("type") in {"agent_message", "message"} and isinstance(item.get("text"), str):
            return item["text"].strip()
        content = item.get("content")
        if isinstance(content, list):
            parts = [
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            ]
            joined = "\n".join(p for p in parts if p).strip()
            if joined:
                return joined

    for key in ("text", "message", "summary", "output_text"):
        val = event.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    return None
