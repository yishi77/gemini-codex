"""End-to-end Orchestrator tests using mock Gemini and Codex adapters."""

from __future__ import annotations

import subprocess
from pathlib import Path

from gemco.adapters.base import CLIResult
from gemco.adapters.codex_cli import CodexExecutionOutput
from gemco.config import GemcoConfig
from gemco.core.orchestrator import Orchestrator
from gemco.models import ExecutionPlan, ReviewDecision, TaskSpec


class FakeGeminiAdapter:
    def __init__(self, reviews: list[ReviewDecision]) -> None:
        self._reviews = list(reviews)
        self.review_calls = 0

    def create_plan(self, goal: str, repo_context: str, cwd: Path) -> tuple[ExecutionPlan, str]:
        plan = ExecutionPlan(
            summary="Update hello.txt",
            tasks=[
                TaskSpec(
                    task_id="T1",
                    title="Write greeting",
                    goal="Write 'hello world' into hello.txt",
                    allowed_paths=["hello.txt"],
                )
            ],
        )
        return plan, plan.model_dump_json()

    def review_execution(self, task: TaskSpec, report, cwd: Path) -> tuple[ReviewDecision, str]:
        decision = self._reviews[self.review_calls]
        self.review_calls += 1
        return decision, decision.model_dump_json()


class FakeCodexAdapter:
    def __init__(self, write_contents: list[str]) -> None:
        self._contents = list(write_contents)
        self.calls = 0

    def execute(self, prompt: str, cwd: Path, **_kwargs) -> CodexExecutionOutput:
        text = self._contents[self.calls]
        self.calls += 1
        (cwd / "hello.txt").write_text(text, encoding="utf-8")
        return CodexExecutionOutput(
            cli_result=CLIResult(
                command=["codex", "exec"],
                exit_code=0,
                stdout="",
                stderr="",
                duration_sec=0.1,
            ),
            summary=f"Wrote {text!r}",
            raw_events=[],
        )


def _init_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    (tmp_path / "hello.txt").write_text("initial\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path), check=True, capture_output=True)
    return tmp_path


def test_orchestrator_retry_then_approve(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    fake_gemini = FakeGeminiAdapter(
        reviews=[
            ReviewDecision(
                status="REQUEST_CHANGES",
                summary="Missing exclamation mark",
                feedback="Change text to 'hello world!'",
            ),
            ReviewDecision(status="APPROVE", summary="Perfect"),
        ]
    )
    fake_codex = FakeCodexAdapter(["hello world\n", "hello world!\n"])

    orch = Orchestrator(
        config=GemcoConfig(),
        repo_root=repo,
        gemini_adapter=fake_gemini,  # type: ignore[arg-type]
        codex_adapter=fake_codex,  # type: ignore[arg-type]
    )
    summary = orch.run("Update greeting")
    assert summary.succeeded is True
    assert len(summary.outcomes) == 1
    assert summary.outcomes[0].attempts == 2
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "hello world!\n"


def test_orchestrator_rolls_back_on_exhausted_retries(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    fake_gemini = FakeGeminiAdapter(
        reviews=[
            ReviewDecision(status="REQUEST_CHANGES", summary="Still wrong", feedback="Fix it"),
            ReviewDecision(status="REQUEST_CHANGES", summary="Still wrong", feedback="Fix it"),
        ]
    )
    fake_codex = FakeCodexAdapter(["bad1\n", "bad2\n"])

    orch = Orchestrator(
        config=GemcoConfig(),
        repo_root=repo,
        gemini_adapter=fake_gemini,  # type: ignore[arg-type]
        codex_adapter=fake_codex,  # type: ignore[arg-type]
    )
    summary = orch.run("Update greeting", max_retries=2)
    assert summary.succeeded is False
    assert summary.outcomes[0].rolled_back is True
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "initial\n"
