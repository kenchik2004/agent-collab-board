#!/usr/bin/env python3
"""自動再開ターンで共有ボード以外の書き込みを機械的に阻止・記録するフック用ガード。

保護対象は Edit / Write / MultiEdit / NotebookEdit 等のファイル編集ツールのみ
（Bash / シェルリダイレクト経由の書き込みは対象外）。
PreToolUse フックの標準入力（UTF-8 JSON）または `--target` から書き込み対象パスを読み取り、
共有ボード本体および同一ディレクトリ内の所定ステージングファイル以外は終了コード 2 で拒否する。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat as stat_mod
import sys
from datetime import datetime, timezone
from pathlib import Path

TOOL_PATH_KEYS: dict[str, tuple[str, ...]] = {
    "Write": ("file_path",),
    "Edit": ("file_path",),
    "MultiEdit": ("file_path",),
    "NotebookEdit": ("notebook_path",),
}

GENERIC_PATH_KEYS: tuple[str, ...] = (
    "file_path",
    "notebook_path",
    "path",
    "target_file",
    "Path",
)

STOP_ACTION_LINE = (
    "[board_only_guard] ACTION REQUIRED: STOP. Do not retry with another write method "
    "(editor tools, shell redirection, other scripts). Do not edit the board or its "
    "frontmatter by hand. Report this message to the user and wait for instructions."
)


def to_ascii_safe(text: str) -> str:
    single_line = " ".join(text.splitlines()).strip()
    return single_line.encode("ascii", "backslashreplace").decode("ascii")


def extract_target_path(payload: dict) -> tuple[str, str | None]:
    """フック JSON から対象パスを抽出する。戻り値: (path, error_reason_or_none)。"""
    tool_name = payload.get("tool_name") or payload.get("tool")
    tool_input = payload.get("tool_input")
    if tool_input is None:
        tool_input = payload.get("input")

    if not isinstance(tool_input, dict):
        return "", "Missing or non-dict tool_input in hook payload"

    if isinstance(tool_name, str) and tool_name.strip():
        name = tool_name.strip()
        if name not in TOOL_PATH_KEYS:
            return "", f"Unsupported tool_name '{name}' in hook payload"
        keys = TOOL_PATH_KEYS[name]
    else:
        keys = GENERIC_PATH_KEYS

    for key in keys:
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip(), None

    return "", "Target file path could not be extracted from hook payload"


def _is_symlink_path(raw_path: Path) -> bool:
    """未解決パスに対して lstat を行い、シンボリックリンクかどうかを判定する。"""
    try:
        st = os.lstat(raw_path)
        return stat_mod.S_ISLNK(st.st_mode)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def is_allowed_staging_file(board_path: Path, raw_target: Path) -> bool:
    """未解決パスが symlink でなく、ボードと同一ディレクトリかつ厳密なステージング命名規則に一致するか判定する。"""
    if _is_symlink_path(raw_target):
        return False
    resolved_target = raw_target.resolve()
    staging_re = re.compile(
        rf"^{re.escape(board_path.stem)}\.body\.[a-z0-9_-]+\.md$", re.IGNORECASE
    )
    if not staging_re.match(resolved_target.name):
        return False
    if resolved_target.parent != board_path.parent:
        return False
    return True


def log_block(
    log_path: Path,
    board_path: Path,
    target_path: str,
    reason: str,
    code: str,
) -> bool:
    """ブロック記録を JSONL で追記する。失敗時は False を返し例外を送出しない。"""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": "blocked_write_outside_board",
        "code": code,
        "allowed_board": str(board_path),
        "target": target_path,
        "reason": reason,
    }
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def emit_block(
    code: str,
    reason: str,
    board_path: Path,
    target_str: str,
    log_arg: str,
) -> int:
    if log_arg:
        ok = log_block(Path(log_arg), board_path, target_str, reason, code)
        if not ok:
            print("[board_only_guard] log_write_failed=1", file=sys.stderr, flush=True)
    print(
        f"[board_only_guard] BLOCKED: code={to_ascii_safe(code)} "
        f"detail={to_ascii_safe(reason)}",
        file=sys.stderr,
        flush=True,
    )
    print(STOP_ACTION_LINE, file=sys.stderr, flush=True)
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Block file writes outside the active collab board and log attempts."
    )
    parser.add_argument(
        "--board",
        default=os.environ.get("COLLAB_BOARD_PATH", ""),
        help="Allowed shared board path (or set COLLAB_BOARD_PATH).",
    )
    parser.add_argument(
        "--target",
        default="",
        help="Target file path to check (if omitted, reads UTF-8 JSON from stdin).",
    )
    parser.add_argument(
        "--log",
        default=os.environ.get("COLLAB_GUARD_LOG", ""),
        help="Optional JSONL log path for blocked attempts.",
    )
    args = parser.parse_args()

    if not args.board:
        return 0

    board_path = Path(args.board).resolve()
    target_str = args.target.strip()

    if not target_str:
        if sys.stdin.isatty():
            return emit_block(
                "E_GUARD_UNPARSEABLE",
                "No --target specified and stdin is a TTY",
                board_path,
                "",
                args.log,
            )
        raw_bytes = sys.stdin.buffer.read()
        try:
            raw_text = raw_bytes.decode("utf-8", errors="strict").strip()
        except UnicodeDecodeError as exc:
            return emit_block(
                "E_GUARD_DECODE",
                f"Failed to decode hook stdin as UTF-8: {exc}",
                board_path,
                "",
                args.log,
            )
        if not raw_text:
            return emit_block(
                "E_GUARD_UNPARSEABLE",
                "Empty hook stdin payload while COLLAB_BOARD_PATH is set",
                board_path,
                "",
                args.log,
            )
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            return emit_block(
                "E_GUARD_UNPARSEABLE",
                f"Invalid JSON in hook stdin: {exc}",
                board_path,
                "",
                args.log,
            )
        if not isinstance(payload, dict):
            return emit_block(
                "E_GUARD_UNPARSEABLE",
                "Hook stdin JSON root is not an object",
                board_path,
                "",
                args.log,
            )
        target_str, err_reason = extract_target_path(payload)
        if err_reason or not target_str:
            return emit_block(
                "E_GUARD_UNPARSEABLE",
                err_reason or "Failed to extract target path",
                board_path,
                "",
                args.log,
            )

    raw_target = Path(target_str)
    if not _is_symlink_path(raw_target):
        resolved_target = raw_target.resolve()
        if resolved_target == board_path or is_allowed_staging_file(board_path, raw_target):
            return 0

    reason = (
        f"Write outside active collab board is forbidden during auto-resumed turns: "
        f"{raw_target}"
    )
    return emit_block("E_GUARD_BLOCKED", reason, board_path, str(raw_target), args.log)


if __name__ == "__main__":
    raise SystemExit(main())
