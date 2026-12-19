"""Unit tests for schemas, JSON extraction, and Codex output parsing."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from gemco.adapters.base import extract_json_object
from gemco.adapters.codex_cli import CodexCLIAdapter
from gemco.config import CLIToolConfig
from gemco.models import ExecutionPlan, ReviewDecision, TaskSpec


def test_extract_json_from_fenced_block() -> None:
    raw = 'Here is the plan:\n```json\n{"summary": "ok", "tasks": []}\n```\nDone.'
    data = extract_json_object(raw)
    plan = ExecutionPlan.model_validate(data)
    assert plan.summary == "ok"
    assert plan.tasks == []


def test_extract_json_from_gemini_wrapper() -> None:
    inner = json.dumps(
        {
            "status": "APPROVE",
            "summary": "Looks great",
            "feedback": None,
            "scope_violation": False,
        }
    )
    wrapped = json.dumps({"session_id": "abc", "response": f"```json\n{inner}\n```"})
    data = extract_json_object(wrapped)
    decision = ReviewDecision.model_validate(data)
    assert decision.status == "APPROVE"


def test_extract_json_raises_on_empty_input() -> None:
    with pytest.raises(ValueError):
        extract_json_object("")


def test_codex_jsonl_parser_extracts_last_agent_message() -> None:
    stdout = "\n".join(
        [
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "Implemented feature X and passed tests."},
                }
            ),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 120, "output_tokens": 45},
                }
            ),
        ]
    )
    events, summary, thread_id, usage = CodexCLIAdapter._parse_output(stdout, "")
    assert len(events) == 3
    assert summary == "Implemented feature X and passed tests."
    assert thread_id == "t1"
    assert usage == {"input_tokens": 120, "output_tokens": 45}


def test_task_spec_defaults() -> None:
    spec = TaskSpec(title="Add helper", goal="Create helper function")
    assert spec.task_id == "T1"
    assert spec.allowed_paths == []
    assert spec.forbidden_paths == []
    assert spec.model is None
    assert spec.reasoning_effort is None


def test_codex_build_args_injects_model_and_reasoning_before_stdin_dash() -> None:
    base = ["exec", "--json", "-s", "workspace-write", "-"]
    built = CodexCLIAdapter._build_args(
        base,
        model="gpt-5.4",
        reasoning_effort="high",
    )
    assert built == [
        "exec",
        "--json",
        "-s",
        "workspace-write",
        "-m",
        "gpt-5.4",
        "-c",
        "model_reasoning_effort=high",
        "-",
    ]


def test_codex_build_args_for_resume_strips_sandbox_and_places_session_id() -> None:
    base = [
        "exec",
        "--json",
        "-s",
        "workspace-write",
        "-c",
        "approval_policy=never",
        "--skip-git-repo-check",
        "-",
    ]
    built = CodexCLIAdapter._build_args(
        base,
        model="gpt-5.4",
        reasoning_effort="high",
        resume_thread_id="01a26f69-c29e-75b3-aa53-ec088a29d669",
    )
    assert built == [
        "exec",
        "resume",
        "--json",
        "-c",
        "approval_policy=never",
        "--skip-git-repo-check",
        "-m",
        "gpt-5.4",
        "-c",
        "model_reasoning_effort=high",
        "01a26f69-c29e-75b3-aa53-ec088a29d669",
        "-",
    ]

    built_last = CodexCLIAdapter._build_args(base, resume_thread_id="last")
    assert built_last[-2:] == ["--last", "-"]


def test_codex_idle_timeout_triggers_and_preserves_thread_id(tmp_path: Path) -> None:
    script = (
        "import json, sys, time; "
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'tid-idle-1'}), flush=True); "
        "time.sleep(5)"
    )
    adapter = CodexCLIAdapter(
        CLIToolConfig(
            executable=sys.executable,
            args=["-c", script],
            timeout_sec=10,
            idle_timeout_sec=1,
        )
    )
    events_log = tmp_path / "events.jsonl"
    out = adapter.execute("hello", cwd=tmp_path, events_log_path=events_log, progress_stderr=False)

    assert out.cli_result.timed_out is True
    assert out.cli_result.exit_code == 124
    assert out.timeout_reason == "idle_timeout (1s without output)"
    assert out.thread_id == "tid-idle-1"
    assert "tid-idle-1" in events_log.read_text(encoding="utf-8")


def test_codex_active_stream_survives_past_idle_timeout(tmp_path: Path) -> None:
    script = (
        "import json, time; "
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'tid-active-1'}), flush=True); "
        "time.sleep(0.4); "
        "print(json.dumps({'type': 'item.started', 'item': {'type': 'file_change'}}), flush=True); "
        "time.sleep(0.4); "
        "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'All done'}}), flush=True); "
        "time.sleep(0.4); "
        "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 5}}), flush=True)"
    )
    adapter = CodexCLIAdapter(
        CLIToolConfig(
            executable=sys.executable,
            args=["-c", script],
            timeout_sec=10,
            idle_timeout_sec=1,
        )
    )
    out = adapter.execute("hello", cwd=tmp_path, progress_stderr=False)

    assert out.cli_result.timed_out is False
    assert out.cli_result.exit_code == 0
    assert out.thread_id == "tid-active-1"
    assert out.summary == "All done"
    assert out.usage == {"input_tokens": 10, "output_tokens": 5}
