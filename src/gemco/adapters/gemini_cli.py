"""Gemini CLI adapter for planning and reviewing Codex execution."""

from __future__ import annotations

from pathlib import Path

from gemco.adapters.base import CLIResult, extract_json_object, run_cli_subprocess
from gemco.config import CLIToolConfig
from gemco.models import ExecutionPlan, ExecutionReport, ReviewDecision, TaskSpec

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


class GeminiCLIAdapter:
    """Invokes `gemini` CLI in non-interactive mode via stdin."""

    def __init__(self, config: CLIToolConfig) -> None:
        self.config = config

    def _invoke(self, prompt: str, cwd: Path) -> CLIResult:
        result = run_cli_subprocess(
            self.config.executable,
            self.config.args,
            cwd=cwd,
            stdin_text=prompt,
            timeout_sec=self.config.timeout_sec,
        )
        if result.not_found:
            raise RuntimeError(result.stderr)
        if result.exit_code != 0:
            raise RuntimeError(
                f"Gemini CLI failed (exit={result.exit_code}):\n"
                f"STDERR: {result.stderr[:1000]}\nSTDOUT: {result.stdout[:500]}"
            )
        return result

    def create_plan(self, goal: str, repo_context: str, cwd: Path) -> tuple[ExecutionPlan, str]:
        template = (PROMPTS_DIR / "planner.md").read_text(encoding="utf-8")
        prompt = (
            template.replace("{{GOAL}}", goal)
            .replace("{{REPO_CONTEXT}}", repo_context)
        )
        result = self._invoke(prompt, cwd=cwd)
        data = extract_json_object(result.stdout)
        return ExecutionPlan.model_validate(data), result.stdout

    def review_execution(
        self,
        task: TaskSpec,
        report: ExecutionReport,
        cwd: Path,
    ) -> tuple[ReviewDecision, str]:
        template = (PROMPTS_DIR / "reviewer.md").read_text(encoding="utf-8")
        prompt = (
            template.replace("{{TASK_JSON}}", task.model_dump_json(indent=2))
            .replace("{{REPORT_JSON}}", report.model_dump_json(indent=2))
        )
        result = self._invoke(prompt, cwd=cwd)
        data = extract_json_object(result.stdout)
        return ReviewDecision.model_validate(data), result.stdout
