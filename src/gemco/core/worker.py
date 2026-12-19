"""Single-task execution engine shared by both Skill mode and Orchestrator mode."""

from __future__ import annotations

import time
from pathlib import Path

from gemco.adapters.codex_cli import CodexCLIAdapter
from gemco.config import GemcoConfig
from gemco.core.git_guard import GitCheckpoint, GitGuard
from gemco.core.store import RunStore
from gemco.core.verifier import run_verify_commands
from gemco.models import ExecutionReport, TaskSpec

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def render_worker_prompt(task: TaskSpec, feedback: str | None = None) -> str:
    """Render the structured TaskSpec into a clear prompt for Codex CLI."""
    template = (PROMPTS_DIR / "worker.md").read_text(encoding="utf-8")

    def _fmt_list(items: list[str], empty_label: str) -> str:
        if not items:
            return empty_label
        return "\n".join(f"- {item}" for item in items)

    feedback_section = ""
    if feedback:
        feedback_section = f"## Reviewer Feedback From Previous Attempt (MUST ADDRESS)\n{feedback}\n"

    return (
        template.replace("{{TASK_ID}}", task.task_id)
        .replace("{{TITLE}}", task.title)
        .replace("{{GOAL}}", task.goal)
        .replace("{{CONTEXT_FILES}}", _fmt_list(task.context_files, "- (none specified)"))
        .replace("{{ALLOWED_PATHS}}", ", ".join(task.allowed_paths) if task.allowed_paths else "(any except forbidden)")
        .replace("{{FORBIDDEN_PATHS}}", ", ".join(task.forbidden_paths) if task.forbidden_paths else "(none)")
        .replace("{{CONSTRAINTS}}", _fmt_list(task.constraints, "- Follow repository conventions"))
        .replace("{{VERIFY_COMMANDS}}", _fmt_list(task.verify_commands, "- (none specified)"))
        .replace("{{FEEDBACK_SECTION}}", feedback_section)
    )


class TaskWorker:
    """Executes a single TaskSpec via Codex CLI, verifies it, and builds a compact report."""

    def __init__(
        self,
        config: GemcoConfig,
        repo_root: Path,
        codex_adapter: CodexCLIAdapter | None = None,
        git_guard: GitGuard | None = None,
    ) -> None:
        self.config = config
        self.repo_root = repo_root.resolve()
        self.codex = codex_adapter or CodexCLIAdapter(config.codex)
        self.git = git_guard or GitGuard(self.repo_root)

    def execute_task(
        self,
        task: TaskSpec,
        *,
        attempt: int = 1,
        feedback: str | None = None,
        checkpoint: GitCheckpoint | None = None,
        store: RunStore | None = None,
        timeout_sec: int | None = None,
        idle_timeout_sec: int | None = None,
    ) -> ExecutionReport:
        start = time.monotonic()
        active_checkpoint = checkpoint or self.git.create_checkpoint()

        if task.resume_thread_id:
            prompt = (
                f"Continue and complete the remaining work for task {task.task_id} ({task.title}).\n"
                f"Goal:\n{task.goal}\n"
            )
            if feedback:
                prompt += f"\nReviewer feedback:\n{feedback}\n"
        else:
            prompt = render_worker_prompt(task, feedback=feedback)

        events_log_path = None
        if store is not None:
            store.save_text(f"{task.task_id}_attempt_{attempt}_codex_prompt.md", prompt)
            events_log_path = store.run_dir / f"{task.task_id}_attempt_{attempt}_events.jsonl"

        codex_out = self.codex.execute(
            prompt,
            cwd=self.repo_root,
            model=task.model,
            reasoning_effort=task.reasoning_effort,
            resume_thread_id=task.resume_thread_id,
            timeout_sec=timeout_sec,
            idle_timeout_sec=idle_timeout_sec,
            events_log_path=events_log_path,
        )
        if store is not None:
            store.save_text(f"{task.task_id}_attempt_{attempt}_codex_stdout.log", codex_out.cli_result.stdout)
            if codex_out.cli_result.stderr:
                store.save_text(f"{task.task_id}_attempt_{attempt}_codex_stderr.log", codex_out.cli_result.stderr)

        changed = self.git.changed_files(active_checkpoint)
        violations = self.git.check_scope_violations(
            changed,
            allowed_paths=task.allowed_paths,
            forbidden_paths=task.forbidden_paths,
        )
        diff_stat = self.git.get_diff_stat()
        diff_text = self.git.get_diff(max_chars=self.config.orchestrator.max_diff_chars)

        if store is not None and diff_text:
            store.save_text(f"{task.task_id}_attempt_{attempt}.diff", diff_text)

        error_msg: str | None = None
        if codex_out.cli_result.not_found:
            error_msg = codex_out.cli_result.stderr
        elif codex_out.cli_result.timed_out:
            error_msg = codex_out.cli_result.stderr

        verify_passed = True
        verify_results = []
        if task.verify_commands and codex_out.cli_result.exit_code == 0 and not violations:
            verify_passed, verify_results = run_verify_commands(
                task.verify_commands,
                cwd=self.repo_root,
                max_output_chars=self.config.orchestrator.max_verify_output_chars,
            )
        elif codex_out.cli_result.exit_code != 0 or violations:
            verify_passed = False

        report = ExecutionReport(
            task_id=task.task_id,
            attempt=attempt,
            codex_exit_code=codex_out.cli_result.exit_code,
            codex_thread_id=codex_out.thread_id,
            codex_usage=codex_out.usage,
            codex_summary=codex_out.summary,
            changed_files=changed,
            scope_violations=violations,
            git_diff_stat=diff_stat,
            git_diff=diff_text,
            verify_passed=verify_passed,
            verify_results=verify_results,
            duration_sec=round(time.monotonic() - start, 2),
            timed_out=codex_out.cli_result.timed_out,
            timeout_reason=codex_out.timeout_reason,
            error=error_msg,
        )

        if store is not None:
            store.save_json(f"{task.task_id}_attempt_{attempt}_report.json", report)

        return report
