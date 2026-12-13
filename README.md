# gemco — Gemini Orchestrates, Codex Executes

`gemco` 是一个基于 Python 的轻量级协作引擎与 CLI/Skill 桥接工具：让 **Gemini** 负责全局理解、任务拆解与代码审查，让 **Codex CLI** 在受控边界内负责具体编码、重构与单测修复。

## 两种使用形态

1. **Skill 模式（按需启用，推荐在 Antigravity 中日常使用）**
   - 平时简单问题直接由 Gemini 回答，零额外开销。
   - 需要复杂编码时，在对话中输入 **`@codex 你的需求`**（或 **`用 codex ...`**），当前 Gemini 就会作为指挥官，调用 `gemco exec-task` 驱动本机 `codex` CLI 执行、自动校验并回收 `git diff` 与执行回执（含 `codex_thread_id` 与 token 用量）。
2. **独立 CLI 模式（全自动闭环）**
   - 运行 `gemco run "你的需求"`，自动调度 `gemini` CLI（Planner / Reviewer）与 `codex` CLI（Executor）完成 **Plan → Checkpoint → Execute → Verify → Review → Retry/Rollback** 闭环。

## 快速开始

### 1. 安装（推荐使用 `uv`）
```bash
# 注册为全局命令（任意项目可直接运行 gemco）
uv tool install --editable .

# 或在本地虚拟环境中安装开发依赖
uv venv
uv pip install -e ".[dev]"
```

### 2. 环境自检
确保本机已安装 `git` 与 `codex` CLI（若使用独立 CLI 模式还需 `gemini` CLI）：
```bash
gemco doctor
```
如需自定义 CLI 路径或参数，可复制 `config.example.yaml` 为 `gemco.yaml` 按需修改。

### 3. 安装全局 `codex` Skill
```bash
gemco init-skill
```
默认会将 [skill/SKILL.md](skill/SKILL.md) 安装到 `~/.gemini/config/skills/codex/SKILL.md`。安装后在 Antigravity 对话中即可通过 **`@codex`** 按需触发。

### 4. 使用示例

**单任务执行（Skill 模式底层命令）：**
```bash
gemco exec-task --goal "为 utils.py 添加单元测试" --verify "pytest tests/test_utils.py" --repo .
```

**全自动编排（独立 CLI 模式）：**
```bash
gemco run "重构认证模块并补齐单元测试" --repo . --confirm
```

所有运行轨迹（Plan、Prompt、Codex JSONL 日志、Diff、Review 结论）都会自动保存在目标仓库的 `.runs/<run-id>/` 目录下。
