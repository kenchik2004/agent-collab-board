#!/usr/bin/env python3
"""共有 Markdown ボードを用いた複数 AI エージェント協調スクリプト。

サブコマンド:
  init        : 共有ボードファイルをテンプレート形式で新規作成する。
  watch (既定): ボードを監視し、自分の番 (exit 0) または終了状態 (exit 10) で終了する。
  pass        : フロントマターの from/to/round/status を原子的に更新する（--wait で連続監視）。
  approve     : 自身の合意を記録し、全参加者が合意した時点で自動的に status: approved へ遷移する。

後方互換のため、サブコマンドを省略して `collab_watch.py <board> [options]` でも watch として動作する。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

TERMINAL_STATUSES = {"approved", "done", "closed", "cancelled"}
EXIT_MY_TURN = 0
EXIT_TERMINAL = 10
EXIT_ERROR = 2
EXIT_MAX_ROUNDS = 3
EXIT_TIMEOUT = 124


def split_frontmatter(text: str) -> tuple[list[str], str]:
    """Markdown をフロントマター行リストと本文に分割する。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != "---":
        return [], normalized

    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            fm_lines = lines[1:idx]
            body = "\n".join(lines[idx + 1 :])
            return fm_lines, body
    return [], normalized


def parse_frontmatter_lines(fm_lines: list[str]) -> dict[str, str]:
    """フロントマター行リストから key: value 辞書を作る。"""
    data: dict[str, str] = {}
    for line in fm_lines:
        stripped = line.strip()
        match = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", stripped)
        if match:
            key = match.group(1)
            val = match.group(2).strip().strip('"').strip("'")
            data[key] = val
    return data


def parse_list_value(raw_value: str) -> list[str]:
    """`a, b` や `[a, b]` を小文字リストへ変換する。"""
    cleaned = raw_value.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if not cleaned:
        return []
    return [
        item.strip().strip('"').strip("'").lower()
        for item in cleaned.split(",")
        if item.strip()
    ]


def format_list_value(items: list[str]) -> str:
    """リストを `[a, b]` 形式へ整形する。"""
    return "[" + ", ".join(items) + "]"


def atomic_write_lf(path: Path, content: str) -> None:
    """LF 固定・UTF-8 BOM なしで一時ファイル経由の原子的書き込みを行う。"""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(normalized)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def init_board(
    board_path: Path,
    participants: list[str],
    title: str,
    topic: str,
    overwrite: bool = False,
) -> None:
    """共有ボードを新規作成する。"""
    if board_path.exists() and not overwrite:
        raise FileExistsError(f"Board already exists: {board_path}")
    if not participants:
        raise ValueError("At least one participant is required.")

    content = (
        "---\n"
        f"title: {title}\n"
        "status: in_progress\n"
        "round: 1\n"
        f"participants: {format_list_value(participants)}\n"
        "approvals: []\n"
        "from: init\n"
        f"to: {format_list_value(participants)}\n"
        "---\n\n"
        f"# {title}\n\n"
        "## 議題・対象\n"
        f"{topic}\n\n"
        "## 議論ルール（批判的レビュー原則）\n"
        "- 無条件の同意や表面的な肯定を避け、前提の抜け・エッジケース・リスク・代替案を必ず検証する。\n"
        "- 指摘には根拠（ファイル・仕様・実行条件）と具体的な改善案または検証手順を添える。\n"
        "- クローズ（`approve` / `status: approved`）するターンでは既存合意の確認と要約のみを許可し、新判断・対象限定・補足を足す場合は必ず `pass` で相手へもう 1 ターン回す。\n\n"
        "## 合意事項（暫定）\n"
        "- （合意した事項をここにまとめる）\n\n"
        "## 議論ログ\n"
    )
    atomic_write_lf(board_path, content)


def update_frontmatter_and_body(
    board_path: Path,
    updates: dict[str, str],
    append_section: str | None = None,
) -> None:
    """フロントマターのキーを更新（未存在キーは末尾追加）し、必要なら本文末尾へ追記する。"""
    raw = board_path.read_text(encoding="utf-8")
    fm_lines, body = split_frontmatter(raw)
    if not fm_lines:
        raise ValueError(f"Frontmatter not found in {board_path}")

    remaining = dict(updates)
    new_fm_lines: list[str] = []
    for line in fm_lines:
        match = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line.strip())
        if match and match.group(1) in remaining:
            key = match.group(1)
            new_fm_lines.append(f"{key}: {remaining.pop(key)}")
        else:
            new_fm_lines.append(line)

    for key, val in remaining.items():
        new_fm_lines.append(f"{key}: {val}")

    new_body = body
    if append_section:
        new_body = new_body.rstrip("\n") + "\n\n" + append_section.strip("\n") + "\n"

    assembled = "---\n" + "\n".join(new_fm_lines) + "\n---\n" + new_body.lstrip("\n")
    atomic_write_lf(board_path, assembled)


def pass_turn(
    board_path: Path,
    sender: str,
    next_agents: list[str] | None = None,
    new_status: str | None = None,
    require_heading: bool = False,
    append_section: str | None = None,
) -> dict[str, str]:
    """to/turn の先頭が sender と一致することを検証し、次の番へ進める。"""
    raw = board_path.read_text(encoding="utf-8")
    fm_lines, body = split_frontmatter(raw)
    state = parse_frontmatter_lines(fm_lines)

    sender_norm = sender.strip().lower()
    target_key = "to" if "to" in state else "turn"
    queue = parse_list_value(state.get(target_key, ""))

    if not queue or queue[0] != sender_norm:
        raise RuntimeError(
            f"Turn mismatch: head of `{target_key}` is {queue[0] if queue else 'empty'}, expected `{sender_norm}`"
        )

    try:
        current_round = int(state.get("round", "1"))
    except ValueError:
        current_round = 1

    if require_heading and not append_section:
        expected_heading = f"### Round {current_round} — {sender_norm}"
        if expected_heading.lower() not in body.lower():
            raise RuntimeError(f"Missing expected heading: `{expected_heading}`")

    new_queue = queue[1:]
    if next_agents:
        new_queue = [a.strip().lower() for a in next_agents if a.strip()] + new_queue

    status_val = (new_status or state.get("status", "in_progress")).strip().lower()
    new_round = current_round

    if not new_queue and status_val not in TERMINAL_STATUSES:
        participants = parse_list_value(state.get("participants", ""))
        if participants:
            new_round = current_round + 1
            if len(participants) >= 2 and participants[0] == sender_norm:
                new_queue = participants[1:] + [participants[0]]
            else:
                new_queue = list(participants)

    updates: dict[str, str] = {
        "from": sender_norm,
        target_key: (
            format_list_value(new_queue)
            if target_key == "to"
            else (new_queue[0] if new_queue else "")
        ),
        "round": str(new_round),
    }
    if "approvals" in state and status_val not in TERMINAL_STATUSES:
        updates["approvals"] = "[]"
    if new_status:
        updates["status"] = status_val

    update_frontmatter_and_body(board_path, updates, append_section=append_section)
    return {
        "status": status_val,
        "round": str(new_round),
        "from": sender_norm,
        "to": format_list_value(new_queue),
    }


def approve_turn(
    board_path: Path,
    sender: str,
    require_heading: bool = False,
) -> dict[str, str]:
    """sender の合意を記録する。全参加者が合意したら自動で status: approved に遷移する。"""
    raw = board_path.read_text(encoding="utf-8")
    fm_lines, body = split_frontmatter(raw)
    state = parse_frontmatter_lines(fm_lines)

    sender_norm = sender.strip().lower()
    target_key = "to" if "to" in state else "turn"
    queue = parse_list_value(state.get(target_key, ""))

    if not queue or queue[0] != sender_norm:
        raise RuntimeError(
            f"Turn mismatch: head of `{target_key}` is {queue[0] if queue else 'empty'}, expected `{sender_norm}`"
        )

    try:
        current_round = int(state.get("round", "1"))
    except ValueError:
        current_round = 1

    if require_heading:
        expected_heading = f"### Round {current_round} — {sender_norm}"
        if expected_heading.lower() not in body.lower():
            raise RuntimeError(f"Missing expected heading: `{expected_heading}`")

    participants = parse_list_value(state.get("participants", ""))
    approvals = parse_list_value(state.get("approvals", ""))
    if sender_norm not in approvals:
        approvals.append(sender_norm)

    all_approved = bool(participants) and all(p in approvals for p in participants)
    new_queue = queue[1:]
    new_round = current_round

    if all_approved:
        status_val = "approved"
        new_queue = []
    else:
        status_val = state.get("status", "in_progress").strip().lower()
        if not new_queue and participants:
            new_round = current_round + 1
            unapproved = [p for p in participants if p not in approvals]
            if unapproved:
                new_queue = unapproved
            elif len(participants) >= 2 and participants[0] == sender_norm:
                new_queue = participants[1:] + [participants[0]]
            else:
                new_queue = list(participants)

    updates: dict[str, str] = {
        "status": status_val,
        "round": str(new_round),
        "approvals": format_list_value(approvals),
        "from": sender_norm,
        target_key: (
            format_list_value(new_queue)
            if target_key == "to"
            else (new_queue[0] if new_queue else "")
        ),
    }
    update_frontmatter_and_body(board_path, updates)
    return {
        "status": status_val,
        "round": str(new_round),
        "approvals": format_list_value(approvals),
        "from": sender_norm,
        "to": format_list_value(new_queue),
    }


class BoardLock:
    """ランナー二重起動を防ぐ排他ロック。"""

    def __init__(self, board_path: Path) -> None:
        self.lock_path = board_path.with_name(f".{board_path.name}.lock")
        self._fd: int | None = None

    def __enter__(self) -> BoardLock:
        try:
            self._fd = os.open(
                str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY
            )
            os.write(self._fd, str(os.getpid()).encode("ascii"))
        except FileExistsError as exc:
            raise RuntimeError(f"Runner lock already exists: {self.lock_path}") from exc
        return self

    def __exit__(self, *_: object) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        if self.lock_path.exists():
            try:
                self.lock_path.unlink()
            except OSError:
                pass


def run_on_turn_command(
    board_path: Path,
    agent: str,
    cmd_template: str,
    current_round: int,
) -> int:
    """非対話エージェント用コマンドを実行し、必要なら標準出力を追記して pass する。"""
    before_mtime = board_path.stat().st_mtime_ns
    board_text = board_path.read_text(encoding="utf-8")
    cmd_str = cmd_template.replace("{board}", str(board_path))

    print(f"[collab_watch] running on-turn for '{agent}': {cmd_str}", flush=True)
    proc = subprocess.run(
        cmd_str,
        input=board_text,
        text=True,
        encoding="utf-8",
        capture_output=True,
        shell=True,
        check=False,
    )
    if proc.returncode != 0:
        if proc.stderr:
            print(proc.stderr, file=sys.stderr, flush=True)
        return proc.returncode

    after_mtime = board_path.stat().st_mtime_ns
    if after_mtime == before_mtime:
        output = proc.stdout.strip()
        if not output:
            print(
                f"[collab_watch] '{agent}' produced empty output and did not edit board",
                file=sys.stderr,
            )
            return EXIT_ERROR
        section = f"### Round {current_round} — {agent}\n{output}"
        pass_turn(board_path, sender=agent, append_section=section)
    return 0


def parse_on_turn_specs(specs: list[str]) -> dict[str, str]:
    """`agent=command` 形式の指定を辞書化する。"""
    mapping: dict[str, str] = {}
    for spec in specs:
        if "=" not in spec:
            raise ValueError(f"Invalid --on-turn spec (expected agent=command): {spec}")
        agent, cmd = spec.split("=", 1)
        mapping[agent.strip().lower()] = cmd.strip()
    return mapping


def watch_loop(
    board_path: Path,
    my_agent: str,
    interval: float,
    timeout: float,
    max_rounds: int,
    on_turn_map: dict[str, str],
) -> int:
    """ボードを監視し、自分の番 (0) または終了状態 (10) まで待機する。"""
    start_time = time.monotonic()
    last_mtime_ns: int | None = None
    invoked_for_mtime: int | None = None

    while True:
        if time.monotonic() - start_time >= timeout:
            print(f"[collab_watch] timeout after {timeout:.0f}s", file=sys.stderr)
            return EXIT_TIMEOUT

        try:
            stat = board_path.stat()
        except OSError as exc:
            print(f"[collab_watch] stat error: {exc}", file=sys.stderr)
            time.sleep(interval)
            continue

        if stat.st_mtime_ns != last_mtime_ns:
            last_mtime_ns = stat.st_mtime_ns
            fm_lines, _ = split_frontmatter(board_path.read_text(encoding="utf-8"))
            state = parse_frontmatter_lines(fm_lines)
            status = state.get("status", "").lower()
            sender = state.get("from", "").lower()
            queue = parse_list_value(state.get("to") or state.get("turn", ""))
            next_agent = queue[0] if queue else ""

            try:
                current_round = int(state.get("round", "0"))
            except ValueError:
                current_round = 0

            print(
                f"[collab_watch] status={status or '-'} round={current_round} "
                f"from={sender or '-'} to={queue or '-'}",
                flush=True,
            )

            if status in TERMINAL_STATUSES:
                print(f"[collab_watch] reached terminal status: {status}", flush=True)
                return EXIT_TERMINAL

            if current_round > max_rounds:
                print(
                    f"[collab_watch] exceeded max_rounds ({current_round} > {max_rounds})",
                    file=sys.stderr,
                )
                return EXIT_MAX_ROUNDS

            if next_agent == my_agent:
                print(
                    f"[collab_watch] next target matched '{my_agent}' (from={sender or '-'})",
                    flush=True,
                )
                return EXIT_MY_TURN

            if next_agent in on_turn_map and invoked_for_mtime != stat.st_mtime_ns:
                invoked_for_mtime = stat.st_mtime_ns
                rc = run_on_turn_command(
                    board_path=board_path,
                    agent=next_agent,
                    cmd_template=on_turn_map[next_agent],
                    current_round=current_round or 1,
                )
                if rc != 0:
                    return rc
                last_mtime_ns = None
                continue

        time.sleep(interval)


def build_watch_parser(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("board", type=Path, help="Path to the shared Markdown board.")
    subparser.add_argument(
        "--agent",
        "--target-turn",
        dest="agent",
        required=True,
        help="Agent name to wait for at the head of `to` or `turn`.",
    )
    subparser.add_argument(
        "--interval",
        type=float,
        default=1.0,
        help="Polling interval in seconds (default: 1.0).",
    )
    subparser.add_argument(
        "--timeout",
        type=float,
        default=1800.0,
        help="Maximum wait time in seconds (default: 1800).",
    )
    subparser.add_argument(
        "--max-rounds",
        type=int,
        default=20,
        help="Safety limit on round number (default: 20).",
    )
    subparser.add_argument(
        "--on-turn",
        action="append",
        default=[],
        help="Runner command for non-interactive agents: agent=command (repeatable).",
    )


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] not in {"init", "watch", "pass", "approve", "-h", "--help"}:
        argv = ["watch", *argv]

    parser = argparse.ArgumentParser(
        description="Coordinate multiple AI agents via a shared Markdown board."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Create a new shared board.")
    init_parser.add_argument("board", type=Path, help="Output path for the board.")
    init_parser.add_argument(
        "--participants",
        required=True,
        help="Comma-separated list of agent names (e.g. antigravity,claude,codex).",
    )
    init_parser.add_argument("--title", default="Agent Collab Board", help="Board title.")
    init_parser.add_argument("--topic", default="（ここに議題を記入）", help="Board topic.")
    init_parser.add_argument("--force", action="store_true", help="Overwrite if exists.")

    watch_parser = subparsers.add_parser("watch", help="Watch board until your turn.")
    build_watch_parser(watch_parser)

    pass_parser = subparsers.add_parser("pass", help="Validate and pass turn atomically.")
    pass_parser.add_argument("board", type=Path, help="Path to the shared Markdown board.")
    pass_parser.add_argument("--from", dest="sender", required=True, help="Current agent name.")
    pass_parser.add_argument(
        "--next",
        dest="next_agents",
        default=None,
        help="Optional agent(s) to prepend to `to` (comma-separated).",
    )
    pass_parser.add_argument("--status", default=None, help="Optional new status.")
    pass_parser.add_argument(
        "--require-heading",
        action="store_true",
        help="Fail if `### Round N — <from>` is missing in body.",
    )
    pass_parser.add_argument(
        "--wait",
        action="store_true",
        help="Immediately start watching for `--from` after passing.",
    )
    pass_parser.add_argument("--interval", type=float, default=1.0)
    pass_parser.add_argument("--timeout", type=float, default=1800.0)
    pass_parser.add_argument("--max-rounds", type=int, default=20)
    pass_parser.add_argument("--on-turn", action="append", default=[])

    approve_parser = subparsers.add_parser(
        "approve",
        help="Record approval; auto-closes to `approved` once all participants approve.",
    )
    approve_parser.add_argument("board", type=Path, help="Path to the shared Markdown board.")
    approve_parser.add_argument("--from", dest="sender", required=True, help="Current agent name.")
    approve_parser.add_argument(
        "--require-heading",
        action="store_true",
        help="Fail if `### Round N — <from>` is missing in body.",
    )
    approve_parser.add_argument(
        "--wait",
        action="store_true",
        help="Wait for next turn or terminal approval if not all participants have approved yet.",
    )
    approve_parser.add_argument("--interval", type=float, default=1.0)
    approve_parser.add_argument("--timeout", type=float, default=1800.0)
    approve_parser.add_argument("--max-rounds", type=int, default=20)
    approve_parser.add_argument("--on-turn", action="append", default=[])

    args = parser.parse_args(argv)
    board_path: Path = args.board.resolve()

    if args.command == "init":
        participants = parse_list_value(args.participants)
        init_board(
            board_path=board_path,
            participants=participants,
            title=args.title,
            topic=args.topic,
            overwrite=args.force,
        )
        print(f"[collab_watch] initialized: {board_path}", flush=True)
        return 0

    if not board_path.exists():
        print(f"[collab_watch] board not found: {board_path}", file=sys.stderr)
        return EXIT_ERROR

    on_turn_map = parse_on_turn_specs(args.on_turn)

    if args.command == "pass":
        next_list = parse_list_value(args.next_agents) if args.next_agents else None
        result = pass_turn(
            board_path=board_path,
            sender=args.sender,
            next_agents=next_list,
            new_status=args.status,
            require_heading=args.require_heading,
        )
        print(
            f"[collab_watch] passed: status={result['status']} round={result['round']} "
            f"from={result['from']} to={result['to']}",
            flush=True,
        )
        if not args.wait:
            return 0
        my_agent = args.sender.strip().lower()
    elif args.command == "approve":
        result = approve_turn(
            board_path=board_path,
            sender=args.sender,
            require_heading=args.require_heading,
        )
        print(
            f"[collab_watch] approved: status={result['status']} round={result['round']} "
            f"approvals={result['approvals']} from={result['from']} to={result['to']}",
            flush=True,
        )
        if result["status"] in TERMINAL_STATUSES:
            return EXIT_TERMINAL
        if not args.wait:
            return 0
        my_agent = args.sender.strip().lower()
    else:
        my_agent = args.agent.strip().lower()

    if on_turn_map:
        with BoardLock(board_path):
            return watch_loop(
                board_path=board_path,
                my_agent=my_agent,
                interval=args.interval,
                timeout=args.timeout,
                max_rounds=args.max_rounds,
                on_turn_map=on_turn_map,
            )

    return watch_loop(
        board_path=board_path,
        my_agent=my_agent,
        interval=args.interval,
        timeout=args.timeout,
        max_rounds=args.max_rounds,
        on_turn_map=on_turn_map,
    )


if __name__ == "__main__":
    raise SystemExit(main())
