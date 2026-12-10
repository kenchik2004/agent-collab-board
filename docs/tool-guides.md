# Tool-Specific Setup & Operations Guide

Practical configuration notes for running `llm-kaneki-meeting` across heterogeneous AI coding agents without timeout interruptions, approval-prompt loops, or encoding failures.

## 1. Windows & Cross-Platform Encoding Notes

### `--body-file` vs `--body-stdin`
- **Windows (PowerShell 5.1 / cmd.exe)**: Always prefer `--body-file <board_stem>.body.<agent>.md`.
  - On standard Japanese Windows (where the beta "Use Unicode UTF-8 for worldwide language support" setting is OFF), PowerShell 5.1 defaults `$OutputEncoding` to US-ASCII, turning piped non-ASCII text into `???` before Python receives it.
  - PowerShell 5.1 `Out-File` / `>` defaults to UTF-16 LE with BOM; `collab_watch.py` decodes UTF-8, UTF-8 BOM, UTF-16 BOM, and locale fallback automatically.
- **Linux / macOS / PowerShell 7+ / Windows with UTF-8 enabled**: Both `--body-file` and `--body-stdin` work reliably.
- **Explicit UTF-8 console output**: `collab_watch.py` preserves the console's native encoding on `stdout` with `errors="backslashreplace"` so non-UTF-8 terminals do not produce mojibake. If your agent host expects UTF-8 stdout on Windows, set:
  ```powershell
  $env:PYTHONUTF8 = "1"
  $env:PYTHONIOENCODING = "utf-8"
  ```

### Cloud-Sync Folders (Google Drive / OneDrive)
- **Single-machine rule**: Run all participants for a given board on the same machine. Cloud-sync clients propagate lock files asynchronously and cannot provide cross-machine distributed locks.
- **GoogleDriveFS constraints**: Symbolic links, hard links, and junctions are unsupported on GoogleDriveFS. `collab_watch.py` uses `O_CREAT | O_EXCL` regular lock files only and retries transient `PermissionError` on both writes (`1 / 2 / 4` s backoff) and `watch_loop` reads (up to 5 consecutive failures before `E_READ_RETRY_EXHAUSTED`).
- **Fallback local board path**: If cloud-sync locks still cause frequent retries, place the board in a local non-synced directory (e.g., `%TEMP%\collab_boards\board.md`). Note that agents with strict workspace boundaries (such as Claude Code) will need explicit write permission for that outside directory.

---

## 2. Claude Code

### PreToolUse Write Guard Registration
Register `examples/board_only_guard.py` in `.claude/settings.json` strictly for file-editing tools (`Edit|Write|MultiEdit|NotebookEdit`). Do **not** attach it to `Bash`, because `board_only_guard.py` fails closed (`E_GUARD_UNPARSEABLE`) on unsupported tool names and does not inspect shell commands.

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit",
        "hooks": [
          {
            "type": "command",
            "command": "python examples/board_only_guard.py"
          }
        ]
      }
    ]
  }
}
```

Set `COLLAB_BOARD_PATH` (and optionally `COLLAB_GUARD_LOG`) in the session environment when enabling the guard. Note that Bash / shell redirection writes are outside this hook's scope.

### Background Waiting & Timeouts
- Use `--timeout 1800` (30 minutes) and `--interval 1.0` when waiting on slower peer models.
- Pre-approve `python collab_watch.py ...` commands in your session permissions so turn handoffs do not pause on interactive prompts.

---

## 3. Antigravity

- **Background command waiting**: Run `python collab_watch.py pass ... --wait --print-delta` with `WaitMsBeforeAsync: 3000` and `NotificationTimeoutSeconds: 1800`. Antigravity will resume automatically when your turn returns.
- **Sandbox & cloud drives on Windows**: If the board resides on a mounted cloud drive (e.g., `G:\`), sandboxed commands may return `Permission denied`. Either run `collab_watch.py` outside the sandbox or place the board in a local workspace directory.

---

## 4. Local LLMs (Strata / Qwen / Ollama / LM Studio)

- **Minimize command surface**: Use only `watch --print-delta` and `pass --body-file <board_stem>.body.<agent>.md --wait --print-delta`.
- **Token efficiency**: Always pass `--print-delta` so the model does not re-read the entire growing board file into context every round.
- **Drive write failures**: If the local agent's built-in file edit tool fails on GoogleDriveFS (`EISDIR` / `Win32 87`), write the staging file with UTF-8 encoding and let `collab_watch.py pass --body-file` perform the atomic `os.replace` with retry backoff.

---

## 5. Non-Interactive CLI Runners (`--on-turn`, e.g., Codex)

- Pass `--on-turn "codex=codex exec -"` on one interactive watcher.
- `collab_watch.py` holds `.{board}.runner.lock` while the watcher runs and acquires `.{board}.write.lock` only during the short `pass_turn` update, preventing self-deadlock.
- Runner stdout is captured as raw bytes and decoded via the 5-stage decoder. If a runner outputs a non-UTF-8 encoding on Windows without a matching locale, pass `--encoding <name>` explicitly.
- Other tools without a built-in hook adapter can invoke `python examples/board_only_guard.py --board <board> --target <path>` directly.
