"""Full Plan -> Execute -> Verify -> Review state-machine orchestrator."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from gemco.adapters.codex_cli import CodexCLIAdapter
from gemco.adapters.gemini_cli import GeminiCLIAdapter
from gemco.config import GemcoConfig
from gemco.core.context import collect_repo_context
from gemco.core.git_guard import GitGuard
from gemco.core.store import RunStore
from gemco.core.worker import TaskWorker
from gemco.models import (
    ExecutionPlan,
    OrchestratorSummary,
    ReviewDecision,
    TaskRunOutcome,
)


class Orchestrator:
    """Coordinates Gemini (Planner/Reviewer) and Codex (Executor) in a closed loop."""

    def __init__(
        self,
        config: GemcoConfig,
        repo_root: Path,
        *,
        gemini_adapter: GeminiCLIAdapter | None = None,
        codex_adapter: CodexCLIAdapter | None = None,
        git_guard: GitGuard | None = None,
        confirm_plan_fn: Callable[[ExecutionPlan], bool] | None = None,
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self.repo_root = repo_root.resolve()
        self.gemini = gemini_adapter or GeminiCLIAdapter(config.gemini)
        self.git = git_guard or GitGuard(self.repo_root)
        self.worker = TaskWorker(
            config=config,
            repo_root=self.repo_root,
            codex_adapter=codex_adapter,
            git_guard=self.git,
        )
        self.confirm_plan_fn = confirm_plan_fn
        self.log = log_fn or (lambda _msg: None)

    def run(self, goal: str, *, max_retries: int | None = None) -> OrchestratorSummary:
        if self.config.orchestrator.require_clean_git and not self.git.is_clean():
            raise RuntimeError(
                "Git working tree is not clean. Commit/stash changes or set `require_clean_git: false`."
            )

        store = RunStore(self.repo_root / self.config.orchestrator.runs_dir)
        retries = max_retries if max_retries is not None else self.config.orchestrator.max_retries

        self.log(f"[bold cyan]Run ID:[/bold cyan] {store.run_id}")
        self.log("[cyan]Collecting repository context...[/cyan]")
        repo_context = collect_repo_context(self.repo_root)
        store.save_text("repo_context.txt", repo_context)

        self.log("[cyan]Requesting plan from Gemini...[/cyan]")
        plan, raw_plan = self.gemini.create_plan(goal, repo_context, cwd=self.repo_root)
        store.save_text("plan_raw.txt", raw_plan)
        store.save_json("plan.json", plan)

        if not plan.tasks:
            summary = OrchestratorSummary(
                run_id=store.run_id,
                goal=goal,
                succeeded=True,
                plan_summary=plan.summary,
                outcomes=[],
                run_dir=str(store.run_dir),
            )
            store.save_json("summary.json", summary)
            return summary

        if self.confirm_plan_fn is not None and not self.confirm_plan_fn(plan):
            summary = OrchestratorSummary(
                run_id=store.run_id,
                goal=goal,
                succeeded=False,
                plan_summary="Aborted by user before execution.",
                outcomes=[],
                run_dir=str(store.run_dir),
            )
            store.save_json("summary.json", summary)
            return summary

        outcomes: list[TaskRunOutcome] = []
        all_succeeded = True

        for task in plan.tasks:
            self.log(f"\n[bold yellow]>>> Task {task.task_id}: {task.title}[/bold yellow]")
            checkpoint = self.git.create_checkpoint()
            feedback: str | None = None
            last_report = None
            last_review: ReviewDecision | None = None
            task_succeeded = False
            rolled_back = False

            for attempt in range(1, retries + 1):
                self.log(f"[blue]  Attempt {attempt}/{retries}: dispatching to Codex...[/blue]")
                report = self.worker.execute_task(
                    task,
                    attempt=attempt,
                    feedback=feedback,
                    checkpoint=checkpoint,
                    store=store,
                )
                last_report = report

                if report.error and report.codex_exit_code == 127:
                    self.log(f"[red]  Codex executable error: {report.error}[/red]")
                    break

                self.log("[blue]  Submitting ExecutionReport to Gemini Reviewer...[/blue]")
                review, raw_review = self.gemini.review_execution(task, report, cwd=self.repo_root)
                store.save_text(f"{task.task_id}_attempt_{attempt}_review_raw.txt", raw_review)
                store.save_json(f"{task.task_id}_attempt_{attempt}_review.json", review)
                last_review = review

                self.log(f"  [bold]Review verdict:[/bold] {review.status} — {review.summary}")
                if review.status == "APPROVE":
                    task_succeeded = True
                    break
                if review.status == "ABORT":
                    break

                feedback = review.feedback or review.summary

            if not task_succeeded:
                all_succeeded = False
                if self.config.orchestrator.auto_rollback_on_failure:
                    rolled_back = self.git.rollback(checkpoint)
                    if rolled_back:
                        self.log(f"[yellow]  Rolled back changes for {task.task_id}.[/yellow]")

            outcomes.append(
                TaskRunOutcome(
                    task=task,
                    succeeded=task_succeeded,
                    attempts=last_report.attempt if last_report else 0,
                    last_report=last_report,
                    last_review=last_review,
                    rolled_back=rolled_back,
                )
            )
            if not task_succeeded:
                break

        summary = OrchestratorSummary(
            run_id=store.run_id,
            goal=goal,
            succeeded=all_succeeded,
            plan_summary=plan.summary,
            outcomes=outcomes,
            run_dir=str(store.run_dir),
        )
        store.save_json("summary.json", summary)
        return summary
