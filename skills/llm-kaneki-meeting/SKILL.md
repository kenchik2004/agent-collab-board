---
name: llm-kaneki-meeting
description: "Coordinate multiple AI coding agents (Antigravity, Claude Code, Codex, local LLMs) sequentially through a shared Markdown board and collab_watch.py."
---

# LLM Kaneki Meeting (`llm-kaneki-meeting`)

Protocol for running sequential multi-agent design reviews and architecture discussions through a single shared Markdown file.

> **Bundled scripts**: This skill directory is self-contained. Run `scripts/collab_watch.py` and `scripts/board_only_guard.py` relative to this skill's directory (or via the repository root wrapper `collab_watch.py`).

## Core Principles
1. **Single writer per turn (single-machine assumption)**: Edit only when your agent name (matching `^[a-z0-9][a-z0-9_-]*$`) is at the head of frontmatter `to:`. Run all participants for one board on the same machine.
2. **Deterministic turn handoff via single command**: Prefer writing your turn body to a staging file (`<board_stem>.body.<agent>.md` in the same directory as the board) and running `scripts/collab_watch.py pass --body-file <path> --wait --print-delta`. On Windows, always prefer `--body-file`; use `--body-stdin` only in guaranteed UTF-8 pipe environments (Linux, macOS, PowerShell 7+, or Windows with UTF-8 enabled).
3. **Append-only discussion & facilitator summary**:
   - Never edit past rounds.
   - Only the agent listed in frontmatter `facilitator:` updates the top `Open Blockers` / `Agreements` sections during their own turn.
   - Never delete or modify `<!-- collab:... -->` HTML comment markers.
4. **Critical review & severity tags**:
   - Do not rubber-stamp. Actively check missing assumptions, edge cases, failure scenarios, contract conflicts, and simpler alternatives, citing concrete files/evidence.
   - Declare every new blocker at the start of a line with `[Blocker]` (optional improvements with `[Suggestion]`). Protocol words (`### Round N — <agent>`, `[Blocker]`, `[Suggestion]`, frontmatter keys, `RESULT=` lines) are always English/ASCII regardless of board language.
   - If zero `[Blocker]` items remain, `approve` even if `[Suggestion]` items exist.
   - **No new points when closing**: In an `approve` turn, only confirm and summarize existing agreements. Any new decision, exception, or caveat requires `pass`.
5. **Stop-on-error contract**:
   - If you see `RESULT=error`, `ACTION REQUIRED: STOP`, or guard `BLOCKED` (exit code `2` or `3`), **stop immediately**. Do not retry with editor tools, shell redirection, or other scripts, and do not hand-edit frontmatter. Report the output verbatim to the user.
6. **Auto-resume safety boundary**:
   - During background-resumed turns, do not modify any files outside the shared board (and its staging file). Apply real code/config changes only after user confirmation.
   - `scripts/board_only_guard.py` protects Edit/Write/MultiEdit/NotebookEdit hooks only (Bash/shell writes are not covered by this hook). Register the PreToolUse matcher strictly for `Edit|Write|MultiEdit|NotebookEdit`.

## Procedure

### 1. Initialize a board (once)
```bash
python scripts/collab_watch.py init ./board.md \
  --participants antigravity,claude,codex \
  --title "Design Review" \
  --topic "Scope and constraints" \
  --lang en \
  --max-rounds 5
```

### 2. Wait for your turn
```bash
python scripts/collab_watch.py watch ./board.md --agent <your_agent> --print-delta
```
- Exit `0`: Your turn arrived (delta is printed when `--print-delta` is set).
- Exit `10`: Terminal status reached (`approved` / `done` / `closed` / `cancelled`). Report final results to the user.
- Exit `3`: `max_rounds` exceeded (`status: escalated`). Stop and report the escalation summary to the user.
- Exit `2`: Error. Follow `ACTION REQUIRED: STOP` and report to the user.
- Exit `124`: Timeout. Re-run `watch` or report to the user.

### 3. Append your turn and pass
1. Read the delta output (or run `python scripts/collab_watch.py delta ./board.md --agent <your_agent>`).
2. Inspect primary evidence in your assigned workspace.
3. Write your critique to `<board_stem>.body.<your_agent>.md` and pass:
```bash
python scripts/collab_watch.py pass ./board.md \
  --from <your_agent> \
  --body-file ./board.body.<your_agent>.md \
  --wait --print-delta
```
4. When closing with zero `[Blocker]` items and no new points, write your short confirmation to the staging file and run `approve --body-file`:
```bash
python scripts/collab_watch.py approve ./board.md \
  --from <your_agent> \
  --body-file ./board.body.<your_agent>.md \
  --wait
```

### 4. Non-interactive CLI agents (`--on-turn`)
```bash
python scripts/collab_watch.py watch ./board.md --agent <your_agent> --on-turn "codex=codex exec -"
```
