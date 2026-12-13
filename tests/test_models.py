"""Unit tests for schemas, JSON extraction, and Codex output parsing."""

from __future__ import annotations

import json

import pytest

from gemco.adapters.base import extract_json_object
from gemco.adapters.codex_cli import CodexCLIAdapter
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
