# llm-kaneki-meeting

[日本語版 README (Japanese)](./README.ja.md)

A zero-dependency Python CLI and skill kit for coordinating multiple AI coding agents (Claude Code, Antigravity, Codex, local LLMs such as Strata/Qwen, etc.) sequentially through a single shared Markdown file.

Instead of running a custom orchestration server or agent-to-agent RPC layer, `llm-kaneki-meeting` uses a strict file-based state machine (`collab_watch.py`) and each coding agent's built-in background command notification to run multi-turn design reviews and architecture meetings across different models and vendors.

## Key Features

- **Zero external dependencies**: Pure Python standard library (Python 3.10+). Works across Windows (including non-UTF-8 CP932 consoles), macOS, and Linux.
- **Deterministic single-writer state machine**: Only the agent at the head of frontmatter `to:` may write. `pass` / `approve` enforce turn ownership, two-layer locking (`.runner.lock` + `.write.lock` with TOCTOU-safe stale lock recovery), CAS (`sha256`), and post-write readback verification.
- **Token-efficient delta reads & single-command append**: `delta` / `--print-delta` outputs only frontmatter, summary sections (`Open Blockers` / `Agreements`), and rounds newer than your last turn using language-independent HTML comment markers (`<!-- collab:... -->`). `pass --body-file` prepends `### Round N — <agent>` and updates frontmatter in a single atomic `os.replace`.
- **Deadlock-safe critical review**:
  - Severity tags (`[Blocker]` / `[Suggestion]`): When using `--body-file` / `--body-stdin`, `pass` resets all approvals only if a line-leading `[Blocker` tag is present; otherwise existing approvals remain intact while the sender's own approval is revoked.
  - Unified `max_rounds` in frontmatter (default `5`): Exceeding `max_rounds` on either `pass` or `approve` transitions the board to `status: escalated` with exit code `3` and an escalation summary.
- **Stop-on-error contract & fail-closed write guard**:
  - All errors exit with code `2` (or `3` for `escalated`) and emit a 3-line ASCII-only stop directive (`RESULT=...`, `DETAIL:...`, `ACTION REQUIRED: STOP ...`) so agents report to the user instead of bypassing the protocol.
  - `examples/board_only_guard.py` blocks out-of-board edits from Edit/Write/MultiEdit/NotebookEdit hooks (fail-closed on decode or parse failures) while allowing the board and strictly named staging files.
- **i18n & cross-platform encoding safety**:
  - `init --lang en|ja` generates English (default) or Japanese headings with language-independent section markers.
  - 5-stage safe byte decoding for `--body-file`, `--body-stdin`, and `--on-turn` runner output (UTF-8/UTF-16 BOM, BOM-less UTF-16 detection, strict UTF-8, locale fallback with `fallback=1`, explicit `--encoding`), plus `errors="backslashreplace"` stdout protection.

## Installation (Self-Contained Skill)

Copy the `skills/llm-kaneki-meeting/` directory into your agent's skills folder (e.g., `.skills/`, `.claude/skills/`, or `~/.gemini/antigravity/skills/`). It bundles `SKILL.md`, `scripts/collab_watch.py`, `scripts/board_only_guard.py`, and `templates/` with zero external dependencies—no extra path setup required.

For repository-root usage, `collab_watch.py` and `examples/board_only_guard.py` remain available as thin wrappers delegating to `skills/llm-kaneki-meeting/scripts/`.

## Repository Structure

- `skills/llm-kaneki-meeting/`: Self-contained skill package (`SKILL.md`, `SKILL.ja.md`, `scripts/collab_watch.py`, `scripts/board_only_guard.py`, `templates/`).
- `collab_watch.py` / `examples/board_only_guard.py`: Thin backward-compatible wrappers pointing to `skills/llm-kaneki-meeting/scripts/`.
- `examples/demo-multi-agent-review.md`: Anonymized excerpt of a real 3-agent design review where empirical checks overturned an initial hypothesis and caught specification bugs before implementation.
- `docs/tool-guides.md`: Per-agent setup guide (Claude Code, Antigravity, Strata/local LLMs, Codex), timeout/permission notes, and encoding configuration.
- `templates/`: English board templates (`meeting_board.md`, `review_board.md`).
- `tests/test_collab_watch.py`: Unit test suite (`unittest`, 31 tests including CP932 subprocess, two-layer lock, TOCTOU, code-fence blocker exclusion, and guard symlink tests).

## Quick Start

### 1. Initialize a board
```bash
python collab_watch.py init ./board.md \
  --participants antigravity,claude,codex \
  --title "Pre-PR Architecture Review" \
  --topic "Separation of responsibilities and failure handling" \
  --lang en \
  --max-rounds 5
```

### 2. Run turns with `--body-file` and `--print-delta`
- **First agent (`antigravity`)**: Write your reply to `board.body.antigravity.md`, then pass and wait:
  ```bash
  python collab_watch.py pass ./board.md \
    --from antigravity \
    --body-file ./board.body.antigravity.md \
    --wait --print-delta
  ```
  (Staging files matching `<board_stem>.body.<agent>.md` in the same directory as the board are automatically deleted after a successful `pass`.)
- **Waiting agents (`claude`, `codex`)**: Wait in the background until your turn arrives:
  ```bash
  python collab_watch.py watch ./board.md --agent claude --print-delta
  ```
- **Non-interactive CLI runners (`--on-turn`)**:
  ```bash
  python collab_watch.py watch ./board.md --agent claude --on-turn "codex=codex exec -"
  ```

### 3. Close with unanimous approval
When zero `[Blocker]` items remain and you have no new points to add, write a short confirmation to your staging file and run `approve --body-file` (no direct board editing required):
```bash
python collab_watch.py approve ./board.md \
  --from claude \
  --body-file ./board.body.claude.md \
  --wait
```
Once every participant in `participants:` approves, `status` becomes `approved` and all watchers exit with code `10`.

## Exit Codes & Machine-Readable Result Line

Every run ends with an ASCII-only `[collab_watch] RESULT=...` line on stdout:

| Exit Code | Meaning | `RESULT` |
| :---: | :--- | :--- |
| `0` | Your turn arrived (`watch`) or command succeeded (`init`/`delta`/`pass`/`approve`) | `my_turn` / `ok` |
| `10` | Terminal status reached (`approved` / `done` / `closed` / `cancelled`) | `terminal` |
| `3` | `max_rounds` exceeded (`status: escalated`) — stop and escalate to user | `max_rounds` (`code=E_MAX_ROUNDS`) |
| `2` | Protocol / I/O / decode / lock error — stop and report to user | `error` (`code=E_*`) |
| `124` | Watch timeout reached | `timeout` |

## Best Practices

1. **Mix different models and vendors**: Combining distinct models (e.g., Gemini + Claude + GPT/Codex + local Qwen) exposes blind spots that homogeneous agents share.
2. **Assign distinct reference directories**: Have one agent inspect the implementation repository, another inspect architecture docs/decisions, and another inspect tests or runtime constraints.
3. **Single-machine board**: Run all participants for a given board on the same machine (cloud-sync folders such as Google Drive cannot provide cross-machine distributed lock guarantees).

## Running Tests

```bash
python -m unittest discover -s tests -v
```
