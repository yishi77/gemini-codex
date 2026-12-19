"""Typer CLI entrypoint for gemco (supports both standalone CLI mode and Skill mode)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from gemco.adapters.base import resolve_executable
from gemco.config import load_config
from gemco.core.orchestrator import Orchestrator
from gemco.core.store import RunStore
from gemco.core.worker import TaskWorker
from gemco.models import ExecutionPlan, TaskSpec

app = typer.Typer(
    name="gemco",
    help="Gemini orchestrates, Codex executes: CLI & Skill bridge.",
    no_args_is_help=True,
)
console = Console()


def _probe_tool(name: str, executable: str) -> tuple[str, str]:
    path = resolve_executable(executable)
    if path is None:
        return "MISSING", f"Not found in PATH (`{executable}`)"
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            shell=False,
        )
        ver = (proc.stdout.strip() or proc.stderr.strip()).splitlines()
        version_str = ver[0] if ver else "installed"
    except Exception:
        version_str = "installed"
    return "OK", f"{path} ({version_str})"


@app.command()
def doctor(
    repo: Path = typer.Option(Path("."), "--repo", help="Target repository root."),
    config_file: Optional[Path] = typer.Option(None, "--config", help="Path to gemco.yaml."),
) -> None:
    """Check local environment for git, gemini CLI, and codex CLI."""
    cfg = load_config(config_file, repo_root=repo)
    table = Table(title="gemco Environment Doctor")
    table.add_column("Tool", style="cyan")
    table.add_column("Status", style="bold")
    table.add_column("Details")

    for label, exe in (
        ("git", "git"),
        ("gemini", cfg.gemini.executable),
        ("codex", cfg.codex.executable),
    ):
        status, detail = _probe_tool(label, exe)
        style = "green" if status == "OK" else "red"
        table.add_row(label, f"[{style}]{status}[/{style}]", detail)

    console.print(table)


@app.command("exec-task")
def exec_task(
    spec: Optional[Path] = typer.Option(None, "--spec", help="Path to TaskSpec JSON file."),
    goal: Optional[str] = typer.Option(None, "--goal", help="Quick inline goal (if --spec is omitted)."),
    title: str = typer.Option("Delegated Task", "--title", help="Task title when using --goal."),
    verify: list[str] = typer.Option([], "--verify", help="Verification command(s) when using --goal."),
    feedback: Optional[str] = typer.Option(None, "--feedback", help="Reviewer feedback from a prior attempt."),
    attempt: int = typer.Option(1, "--attempt", help="Attempt number."),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Override Codex model (e.g. gpt-5.4)."),
    reasoning_effort: Optional[str] = typer.Option(
        None,
        "--reasoning-effort",
        "-r",
        help="Override Codex reasoning effort (low, medium, high, xhigh).",
    ),
    resume: Optional[str] = typer.Option(
        None,
        "--resume",
        help="Resume an existing Codex thread_id (or 'last') instead of starting fresh.",
    ),
    timeout: Optional[int] = typer.Option(
        None,
        "--timeout",
        help="Override total wall-clock timeout in seconds (0 = unlimited).",
    ),
    idle_timeout: Optional[int] = typer.Option(
        None,
        "--idle-timeout",
        help="Override idle timeout in seconds without JSONL output (0 = disabled).",
    ),
    repo: Path = typer.Option(Path("."), "--repo", help="Target repository root."),
    config_file: Optional[Path] = typer.Option(None, "--config", help="Path to gemco.yaml."),
    json_output: bool = typer.Option(True, "--json/--no-json", help="Print ExecutionReport as JSON."),
) -> None:
    """Execute a single TaskSpec via Codex CLI and return a structured ExecutionReport.

    Ideal for Skill mode where the active Gemini conversation acts as Planner & Reviewer.
    """
    if spec is None and not goal:
        raise typer.BadParameter("Provide either --spec <task.json> or --goal <text>.")

    if spec is not None:
        task = TaskSpec.model_validate_json(spec.read_text(encoding="utf-8"))
    else:
        task = TaskSpec(task_id="T1", title=title, goal=goal or "", verify_commands=list(verify))

    if model is not None:
        task.model = model
    if reasoning_effort is not None:
        task.reasoning_effort = reasoning_effort
    if resume is not None:
        task.resume_thread_id = resume

    cfg = load_config(config_file, repo_root=repo)
    store = RunStore(repo.resolve() / cfg.orchestrator.runs_dir)
    store.save_json(f"{task.task_id}_spec.json", task)

    worker = TaskWorker(config=cfg, repo_root=repo)
    report = worker.execute_task(
        task,
        attempt=attempt,
        feedback=feedback,
        store=store,
        timeout_sec=timeout,
        idle_timeout_sec=idle_timeout,
    )

    if json_output:
        print(report.model_dump_json(indent=2))
    else:
        console.print(f"[bold]Task:[/bold] {report.task_id} (attempt {report.attempt})")
        console.print(f"[bold]Codex Exit:[/bold] {report.codex_exit_code}")
        if report.codex_thread_id:
            console.print(f"[bold]Codex Thread ID:[/bold] {report.codex_thread_id}")
        if report.codex_usage:
            console.print(f"[bold]Codex Usage:[/bold] {report.codex_usage}")
        console.print(f"[bold]Verify Passed:[/bold] {report.verify_passed}")
        console.print(f"[bold]Changed Files:[/bold] {report.changed_files}")
        if report.scope_violations:
            console.print(f"[red]Scope Violations:[/red] {report.scope_violations}")
        console.print(f"[dim]Artifacts saved to: {store.run_dir}[/dim]")

    if report.codex_exit_code != 0 or not report.verify_passed or report.scope_violations:
        raise typer.Exit(code=1)


@app.command()
def run(
    goal: str = typer.Argument(..., help="High-level goal for Gemini to plan and Codex to execute."),
    repo: Path = typer.Option(Path("."), "--repo", help="Target repository root."),
    config_file: Optional[Path] = typer.Option(None, "--config", help="Path to gemco.yaml."),
    max_retries: Optional[int] = typer.Option(None, "--max-retries", help="Max retries per task."),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Override Codex model for all tasks."),
    reasoning_effort: Optional[str] = typer.Option(
        None,
        "--reasoning-effort",
        "-r",
        help="Override Codex reasoning effort for all tasks (low, medium, high, xhigh).",
    ),
    timeout: Optional[int] = typer.Option(
        None,
        "--timeout",
        help="Override Codex total timeout in seconds (0 = unlimited).",
    ),
    idle_timeout: Optional[int] = typer.Option(
        None,
        "--idle-timeout",
        help="Override Codex idle timeout in seconds (0 = disabled).",
    ),
    confirm: bool = typer.Option(False, "--confirm", help="Ask for user confirmation after Gemini plans."),
) -> None:
    """Run the full autonomous Gemini (Planner/Reviewer) + Codex (Executor) loop."""
    cfg = load_config(config_file, repo_root=repo)
    if timeout is not None:
        cfg.codex.timeout_sec = timeout
    if idle_timeout is not None:
        cfg.codex.idle_timeout_sec = idle_timeout
    if model or reasoning_effort:
        from gemco.adapters.codex_cli import CodexCLIAdapter

        cfg.codex.args = CodexCLIAdapter._build_args(
            cfg.codex.args,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    def _confirm_plan(plan: ExecutionPlan) -> bool:
        console.print("\n[bold green]Proposed Plan:[/bold green]", plan.summary)
        for idx, t in enumerate(plan.tasks, start=1):
            console.print(f"  {idx}. [{t.task_id}] {t.title} — {t.goal}")
        return typer.confirm("\nProceed with Codex execution?", default=True)

    orchestrator = Orchestrator(
        config=cfg,
        repo_root=repo,
        confirm_plan_fn=_confirm_plan if confirm else None,
        log_fn=console.print,
    )
    summary = orchestrator.run(goal, max_retries=max_retries)

    status_label = "[bold green]SUCCEEDED[/bold green]" if summary.succeeded else "[bold red]FAILED[/bold red]"
    console.print(f"\nRun {summary.run_id}: {status_label}")
    console.print(f"Artifacts: {summary.run_dir}")
    if not summary.succeeded:
        raise typer.Exit(code=1)


@app.command("init-skill")
def init_skill(
    target_dir: Path = typer.Option(
        Path.home() / ".gemini" / "config" / "skills" / "codex",
        "--target",
        help="Destination directory to install SKILL.md.",
    ),
) -> None:
    """Install the on-demand codex SKILL.md into a target skill directory."""
    package_root = Path(__file__).resolve().parents[2]
    source = package_root / "skill" / "SKILL.md"
    if not source.is_file():
        console.print(f"[red]Skill template not found at {source}[/red]")
        raise typer.Exit(code=1)

    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / "SKILL.md"
    shutil.copyfile(source, dest)
    console.print(f"[green]Installed SKILL.md to:[/green] {dest.resolve()}")


if __name__ == "__main__":
    app()
