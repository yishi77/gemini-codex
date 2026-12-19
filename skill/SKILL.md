---
name: codex
description: Delegate concrete coding, refactoring, or test-fixing tasks to the local Codex CLI via `gemco exec-task`, while you (Gemini) act as Lead Architect and Code Reviewer. ONLY use this skill when the user explicitly triggers it (e.g., "@codex", "/codex", "use codex", "用 codex", or mentions `gemco`), or requests delegation for a substantial multi-file implementation task. Do NOT use for simple Q&A, explanations, or trivial single-line edits.
---

# Codex Executor Skill (Gemini Orchestrates, Codex Executes)

When this skill is active, **you (Gemini) are the Architect & Reviewer**, and **Codex CLI is the Executor**.

## Workflow

1. **Plan & Scope First**
   - Inspect the repository structure and relevant files yourself.
   - Break large requests into 1–5 small, cohesive, independently verifiable tasks (aim for 1–3 files per task so each step finishes quickly and is easy to review).
   - For each task, prepare a JSON file matching `TaskSpec`:

```json
{
  "task_id": "T1",
  "title": "Short imperative title",
  "goal": "Exact technical specification of what Codex should implement",
  "context_files": ["src/path/to/file.py"],
  "allowed_paths": ["src/path/to"],
  "forbidden_paths": [],
  "constraints": ["Keep existing public API intact"],
  "verify_commands": ["pytest tests/test_target.py"],
  "model": null,
  "reasoning_effort": "medium"
}
```

   - **Model & Reasoning Effort**:
     - If the user specifies a model or reasoning effort (e.g. "用 high 推理", "用 gpt-5.4"), pass them via `TaskSpec` fields or `--model` / `--reasoning-effort`.
     - Otherwise, leave `model` as `null` (uses Codex's default) and choose `reasoning_effort` based on task complexity (`low` for simple edits/boilerplate, `medium` for standard feature work, `high` for complex debugging/refactoring).

2. **Dispatch to Codex via `gemco exec-task`**
   - Save the `TaskSpec` JSON to a temporary file (e.g. `.runs/task_T1.json`) and run:
     ```bash
     gemco exec-task --spec .runs/task_T1.json --repo . --json
     ```
   - You can also override per invocation on the CLI:
     ```bash
     gemco exec-task --spec .runs/task_T1.json --model gpt-5.4 --reasoning-effort high --idle-timeout 240 --timeout 1800 --repo . --json
     ```
   - `gemco` automatically:
     - Pipes the rendered prompt to `codex` CLI via `stdin` (Windows-safe)
     - Uses **idle timeout** (default 180s without any JSONL event) + generous total timeout (default 1800s) so active long tasks are not prematurely killed
     - Streams live progress heartbeats to `stderr` and appends raw events to `.runs/<run-id>/*_events.jsonl`
     - Runs your `verify_commands`
     - Checks `allowed_paths` / `forbidden_paths` scope violations
     - Returns a compact JSON `ExecutionReport` containing `codex_thread_id`, `codex_usage`, `codex_summary`, `changed_files`, `git_diff`, `timed_out`, and `verify_results`

3. **Review & Resume / Retry**
   - Inspect `codex_exit_code`, `timed_out`, `scope_violations`, `verify_passed`, and `git_diff`.
   - **If `timed_out` is true and `codex_thread_id` is present**, resume seamlessly instead of starting over:
     ```bash
     gemco exec-task --spec .runs/task_T1.json --resume <codex_thread_id> --attempt 2 --repo . --json
     ```
   - If anything is wrong or tests failed, do **not** blindly accept: re-run `gemco exec-task` with `--attempt 2 --feedback "<specific actionable fix>"` (up to 3 attempts).
   - If the diff is clean and all checks pass, move to the next task or summarize the final result to the user.

## Safety Rules
- Never trigger this skill for simple questions the user wants answered directly by Gemini.
- Always set `verify_commands` when tests or linters exist in the repository.
- Always review `git_diff` before reporting completion.
