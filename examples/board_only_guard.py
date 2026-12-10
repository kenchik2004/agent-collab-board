#!/usr/bin/env python3
"""自動再開ターンで共有ボード以外の書き込みを機械的に阻止・記録するフック用ガード。

環境変数または引数で許可する共有ボードのパスを指定し、
PreToolUse フック等の標準入力（JSON）または `--target` から書き込み対象パスを読み取る。
対象が共有ボードと一致しない場合は終了コード 2 で拒否し、JSONL ログへ記録する。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def extract_target_path(payload: dict) -> str:
    """Claude Code 等のフック JSON から対象ファイルパスを抽出する。"""
    tool_input = payload.get("tool_input") or payload.get("input") or {}
    if isinstance(tool_input, dict):
        for key in ("file_path", "path", "target_file", "Path"):
            val = tool_input.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def log_block(log_path: Path, board_path: Path, target_path: str, reason: str) -> None:
    """ブロック記録を JSONL で追記する。"""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": "blocked_write_outside_board",
        "allowed_board": str(board_path),
        "target": target_path,
        "reason": reason,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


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
        help="Target file path to check (if omitted, reads JSON from stdin).",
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
    if not target_str and not sys.stdin.isatty():
        raw = sys.stdin.read().strip()
        if raw:
            try:
                payload = json.loads(raw)
                if isinstance(payload, dict):
                    target_str = extract_target_path(payload)
            except json.JSONDecodeError:
                pass

    if not target_str:
        return 0

    target_path = Path(target_str).resolve()
    if target_path == board_path:
        return 0

    reason = f"Write outside active collab board is forbidden during auto-resumed turns: {target_path}"
    if args.log:
        log_block(Path(args.log), board_path, str(target_path), reason)
    print(f"[board_only_guard] BLOCKED: {reason}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
