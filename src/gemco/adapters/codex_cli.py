"""Codex CLI adapter with streaming JSONL reading, idle timeout, resume, and live progress."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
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
    timeout_reason: str | None = None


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


def _format_progress_line(event: dict, elapsed_sec: float) -> str | None:
    """Build a concise stderr heartbeat message for important Codex JSONL events."""
    ev_type = event.get("type")
    ts = f"+{elapsed_sec:.0f}s"

    if ev_type == "thread.started":
        tid = event.get("thread_id", "")
        return f"[gemco/codex {ts}] thread.started ({tid})"

    if ev_type in {"item.started", "item.completed"}:
        item = event.get("item")
        if isinstance(item, dict):
            item_type = item.get("type", "item")
            if item_type == "command_execution":
                cmd = str(item.get("command", ""))[:80]
                return f"[gemco/codex {ts}] {ev_type}: command `{cmd}`"
            if item_type == "file_change":
                changes = item.get("changes")
                if isinstance(changes, list) and changes:
                    paths = ", ".join(str(c.get("path", "")) for c in changes[:3] if isinstance(c, dict))
                    return f"[gemco/codex {ts}] {ev_type}: file_change ({paths})"
                return f"[gemco/codex {ts}] {ev_type}: file_change"
            if item_type == "agent_message" and ev_type == "item.completed":
                return f"[gemco/codex {ts}] agent_message completed"

    if ev_type == "turn.completed":
        usage = event.get("usage")
        if isinstance(usage, dict):
            out_tok = usage.get("output_tokens", "?")
            in_tok = usage.get("input_tokens", "?")
            return f"[gemco/codex {ts}] turn.completed (in={in_tok}, out={out_tok})"
        return f"[gemco/codex {ts}] turn.completed"

    if ev_type == "turn.failed":
        return f"[gemco/codex {ts}] turn.failed"

    return None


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
        resume_thread_id: str | None = None,
        timeout_sec: int | None = None,
        idle_timeout_sec: int | None = None,
        events_log_path: Path | None = None,
        progress_stderr: bool = True,
    ) -> CodexExecutionOutput:
        resolved = resolve_executable(self.config.executable)
        effective_args = self._build_args(
            self.config.args,
            model=model,
            reasoning_effort=reasoning_effort,
            resume_thread_id=resume_thread_id,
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

        total_limit = self.config.timeout_sec if timeout_sec is None else timeout_sec
        idle_limit = self.config.idle_timeout_sec if idle_timeout_sec is None else idle_timeout_sec

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        start = time.monotonic()
        last_activity = start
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

        log_fp = None
        if events_log_path is not None:
            events_log_path.parent.mkdir(parents=True, exist_ok=True)
            log_fp = events_log_path.open("w", encoding="utf-8")

        stdout_lines: list[str] = []
        turn_completed = False
        turn_failed = False
        timed_out = False
        timeout_reason: str | None = None

        try:
            while True:
                now = time.monotonic()
                if total_limit > 0 and (now - start) >= total_limit:
                    timed_out = True
                    timeout_reason = f"total_timeout ({total_limit}s)"
                    _terminate_process_tree(proc)
                    break
                if idle_limit > 0 and (now - last_activity) >= idle_limit:
                    timed_out = True
                    timeout_reason = f"idle_timeout ({idle_limit}s without output)"
                    _terminate_process_tree(proc)
                    break

                wait_slice = 0.25
                if total_limit > 0:
                    wait_slice = min(wait_slice, max(0.05, total_limit - (now - start)))
                if idle_limit > 0:
                    wait_slice = min(wait_slice, max(0.05, idle_limit - (now - last_activity)))

                try:
                    item = stdout_queue.get(timeout=wait_slice)
                except queue.Empty:
                    if proc.poll() is not None:
                        break
                    continue

                if item is None:
                    break

                last_activity = time.monotonic()
                stdout_lines.append(item)
                if log_fp is not None:
                    log_fp.write(item)
                    log_fp.flush()

                stripped = item.strip()
                if not stripped:
                    continue
                try:
                    event = json.loads(stripped)
                except json.JSONDecodeError:
                    continue

                if isinstance(event, dict):
                    if progress_stderr:
                        msg = _format_progress_line(event, last_activity - start)
                        if msg:
                            print(msg, file=sys.stderr, flush=True)

                    ev_type = event.get("type")
                    if ev_type == "turn.completed":
                        turn_completed = True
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
        finally:
            if log_fp is not None:
                log_fp.close()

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
            stderr_text = f"{stderr_text}\nCodex timed out: {timeout_reason}.".strip()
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
            timeout_reason=timeout_reason,
        )

    @staticmethod
    def _build_args(
        base_args: list[str],
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        resume_thread_id: str | None = None,
    ) -> list[str]:
        """Build codex exec / codex exec resume args safely before trailing '-'."""
        args = list(base_args)
        has_stdin_dash = bool(args and args[-1] == "-")
        if has_stdin_dash:
            args = args[:-1]

        if resume_thread_id:
            # Convert `exec ...` -> `exec resume ...` and strip `-s/--sandbox` (unsupported by resume)
            filtered: list[str] = []
            idx = 0
            while idx < len(args):
                tok = args[idx]
                if tok in {"-s", "--sandbox"}:
                    idx += 2
                    continue
                if tok.startswith("--sandbox="):
                    idx += 1
                    continue
                filtered.append(tok)
                if tok == "exec" and (idx + 1 >= len(args) or args[idx + 1] != "resume"):
                    filtered.append("resume")
                idx += 1
            args = filtered

        extra: list[str] = []
        if model:
            extra.extend(["-m", model.strip()])
        if reasoning_effort:
            effort = reasoning_effort.strip().strip('"').strip("'")
            extra.extend(["-c", f"model_reasoning_effort={effort}"])

        args.extend(extra)

        if resume_thread_id:
            tid = resume_thread_id.strip()
            if tid.lower() in {"last", "--last"}:
                args.append("--last")
            else:
                args.append(tid)

        if has_stdin_dash:
            args.append("-")
        return args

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
