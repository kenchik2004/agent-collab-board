#!/usr/bin/env python3
"""共有 Markdown ボードを用いた複数 AI エージェント協調スクリプト。

サブコマンド:
  init        : 共有ボードファイルをテンプレート形式で新規作成する（--lang en|ja, --max-rounds, --facilitator）。
  watch (既定): ボードを監視し、自分の番 (exit 0)・終了状態 (exit 10)・上限超過 (exit 3) まで待機する。
  delta       : フロントマター・未解決 Blocker・合意事項・自分の最終発言以降の新着ラウンドのみを出力する。
  pass        : フロントマターの from/to/round/status を排他ロック＋CAS＋読戻し検証付きで原子的に更新する。
  approve     : 自身の合意を記録し、全参加者が合意した時点で自動的に status: approved へ遷移する。

後方互換のため、サブコマンドを省略して `collab_watch.py <board> [options]` でも watch として動作する。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import locale
import os
import re
import shlex
import stat as stat_mod
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path
from typing import Callable

TERMINAL_STATUSES = {"approved", "done", "closed", "cancelled", "escalated"}
EXIT_MY_TURN = 0
EXIT_ERROR = 2
EXIT_MAX_ROUNDS = 3
EXIT_TERMINAL = 10
EXIT_TIMEOUT = 124

DEFAULT_MAX_ROUNDS = 5
DEFAULT_CLI_MAX_ROUNDS = 20
STALE_WRITE_LOCK_SECONDS = 60.0
WRITE_LOCK_WAIT_TIMEOUT = 15.0
WRITE_RETRY_BACKOFFS: tuple[float, ...] = (1.0, 2.0, 4.0)
WATCH_READ_MAX_CONSECUTIVE_FAILURES = 5

AGENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
ROUND_HEADING_RE = re.compile(
    r"^###\s+Round\s+(\d+)\s+[—―-]\s+(\S+)\s*$", re.MULTILINE | re.IGNORECASE
)
BLOCKER_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?\[Blocker\b", re.MULTILINE | re.IGNORECASE
)

STOP_ACTION_LINE = (
    "[collab_watch] ACTION REQUIRED: STOP. Do not retry with another write method "
    "(editor tools, shell redirection, other scripts). Do not edit the board or its "
    "frontmatter by hand. Report this message to the user and wait for instructions."
)

ERROR_CODES = {
    "E_TURN_MISMATCH",
    "E_HEADING_MISSING",
    "E_BOARD_NOT_FOUND",
    "E_FRONTMATTER",
    "E_DECODE",
    "E_UTF16_NO_BOM",
    "E_WRITE_RETRY_EXHAUSTED",
    "E_READ_RETRY_EXHAUSTED",
    "E_LOCKED",
    "E_CONFLICT",
    "E_BAD_AGENT_NAME",
    "E_RUNNER_FAILED",
    "E_INTERNAL",
    "E_MAX_ROUNDS",
}

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "topic_heading": "## Topic",
        "blockers_heading": "## Open Blockers",
        "agreements_heading": "## Agreements",
        "log_heading": "## Discussion Log",
        "empty_placeholder": "- (none yet)",
    },
    "ja": {
        "topic_heading": "## 議題・対象",
        "blockers_heading": "## 未解決 Blocker",
        "agreements_heading": "## 合意事項（暫定）",
        "log_heading": "## 議論ログ",
        "empty_placeholder": "- （未確定）",
    },
}

SECTION_FALLBACK_HEADINGS: dict[str, tuple[str, ...]] = {
    "topic": ("議題", "topic", "subject", "対象"),
    "blockers": ("未解決 blocker", "open blockers", "blockers"),
    "agreements": ("合意事項", "agreements", "consensus"),
    "log": ("議論ログ", "discussion log", "log"),
}


class CollabError(RuntimeError):
    """プロトコル違反・実行エラーを表す構造化例外（RuntimeError 互換）。"""

    def __init__(
        self,
        code: str,
        detail: str,
        status: str = "-",
        exit_code: int = EXIT_ERROR,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status
        self.exit_code = exit_code


def to_ascii_safe(text: str) -> str:
    """機械可読行・エラー詳細を ASCII のみへ正規化する。"""
    single_line = " ".join(text.splitlines()).strip()
    return single_line.encode("ascii", "backslashreplace").decode("ascii")


def emit_result_line(
    result: str,
    status: str = "-",
    code: str | None = None,
    extras: dict[str, str] | None = None,
    stream=None,
) -> None:
    """最終行に ASCII のみの RESULT マーカーを出力する。"""
    parts = [f"[collab_watch] RESULT={to_ascii_safe(result)}"]
    if code:
        parts.append(f"code={to_ascii_safe(code)}")
    parts.append(f"status={to_ascii_safe(status or '-')}")
    if extras:
        for k, v in extras.items():
            parts.append(f"{to_ascii_safe(k)}={to_ascii_safe(v)}")
    print(" ".join(parts), file=stream or sys.stdout, flush=True)


def emit_stop_error(
    code: str,
    detail: str,
    status: str = "-",
    exit_code: int = EXIT_ERROR,
) -> None:
    """終了コード 2 / 3 用の統一 3 行停止指示を stderr と stdout へ出力する。"""
    result_kind = "max_rounds" if exit_code == EXIT_MAX_ROUNDS else "error"
    final_status = "escalated" if exit_code == EXIT_MAX_ROUNDS else (status or "-")
    final_code = "E_MAX_ROUNDS" if exit_code == EXIT_MAX_ROUNDS else code
    header = (
        f"[collab_watch] RESULT={result_kind} "
        f"code={to_ascii_safe(final_code)} status={to_ascii_safe(final_status)}"
    )
    print(header, file=sys.stderr, flush=True)
    print(f"[collab_watch] DETAIL: {to_ascii_safe(detail)}", file=sys.stderr, flush=True)
    print(STOP_ACTION_LINE, file=sys.stderr, flush=True)
    print(header, file=sys.stdout, flush=True)


def validate_agent_name(name: str) -> str:
    """エージェント名を正規化し、ASCII 識別子規約を検証する。"""
    norm = name.strip().lower()
    if not norm or not AGENT_NAME_RE.match(norm):
        raise CollabError(
            "E_BAD_AGENT_NAME",
            f"Invalid agent name '{to_ascii_safe(name)}': must match ^[a-z0-9][a-z0-9_-]*$",
        )
    return norm


def configure_stdio() -> None:
    """非 UTF-8 端末でも stdout が UnicodeEncodeError で落ちないよう保護する。"""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="backslashreplace")
        except Exception:
            pass


def decode_input_bytes(
    data: bytes, explicit_encoding: str | None = None
) -> tuple[str, str, bool]:
    """入力バイト列を 5 段階安全デコードする。戻り値: (text, encoding, is_fallback)。"""
    if explicit_encoding:
        try:
            text = data.decode(explicit_encoding, errors="strict")
            used_enc = explicit_encoding
            is_fallback = False
        except (LookupError, UnicodeDecodeError) as exc:
            raise CollabError(
                "E_DECODE",
                f"Failed to decode input with explicit encoding '{explicit_encoding}': {exc}",
            ) from exc
    else:
        used_enc = ""
        is_fallback = False
        if data.startswith(b"\xef\xbb\xbf"):
            try:
                text = data.decode("utf-8-sig", errors="strict")
                used_enc = "utf-8-sig"
            except UnicodeDecodeError as exc:
                raise CollabError(
                    "E_DECODE",
                    "Failed to decode UTF-8 BOM input; ask user to re-run with --encoding <name>",
                ) from exc
        elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
            try:
                text = data.decode("utf-16", errors="strict")
                used_enc = "utf-16"
            except UnicodeDecodeError as exc:
                raise CollabError(
                    "E_DECODE",
                    "Failed to decode UTF-16 BOM input; ask user to re-run with --encoding <name>",
                ) from exc
        elif b"\x00" in data:
            raise CollabError(
                "E_UTF16_NO_BOM",
                "NUL bytes detected without BOM (likely UTF-16 without BOM); "
                "ask user to re-run with --encoding utf-16-le",
            )
        else:
            try:
                text = data.decode("utf-8", errors="strict")
                used_enc = "utf-8"
            except UnicodeDecodeError:
                pref = locale.getpreferredencoding(False) or ""
                pref_norm = pref.lower().replace("-", "").replace("_", "")
                if pref and pref_norm not in {"utf8", "cp65001"}:
                    try:
                        text = data.decode(pref, errors="strict")
                        used_enc = pref
                        is_fallback = True
                        print(
                            f"[collab_watch] warning: fallback encoding={to_ascii_safe(pref)}",
                            file=sys.stderr,
                            flush=True,
                        )
                    except (LookupError, UnicodeDecodeError) as exc:
                        raise CollabError(
                            "E_DECODE",
                            "Failed to decode input as UTF-8 or locale encoding; "
                            "ask user to re-run with --encoding <name>",
                        ) from exc
                else:
                    raise CollabError(
                        "E_DECODE",
                        "Failed to decode input as strict UTF-8; "
                        "ask user to re-run with --encoding <name>",
                    )

    if text.isascii() and "???" in text:
        print(
            "[collab_watch] warning: detected '???' in ASCII-only body "
            "(possible PowerShell $OutputEncoding=ASCII loss)",
            file=sys.stderr,
            flush=True,
        )
    return text, used_enc, is_fallback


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


def dedup_preserve_order(items: list[str]) -> list[str]:
    """順序を保ったまま重複を除去する。"""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def format_list_value(items: list[str]) -> str:
    """リストを `[a, b]` 形式へ整形する。"""
    return "[" + ", ".join(items) + "]"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write_lf(path: Path, content: str) -> None:
    """LF 固定・UTF-8 BOM なしでバックオフ付き原子的書き込みを行う。"""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(normalized)
        last_exc: OSError | None = None
        for attempt in range(len(WRITE_RETRY_BACKOFFS) + 1):
            try:
                os.replace(tmp_path, path)
                return
            except OSError as exc:
                last_exc = exc
                if attempt < len(WRITE_RETRY_BACKOFFS):
                    time.sleep(WRITE_RETRY_BACKOFFS[attempt])
        raise CollabError(
            "E_WRITE_RETRY_EXHAUSTED",
            f"os.replace failed after retries: {last_exc}",
        )
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class RunnerLock:
    """ランナー二重起動を防ぐ長寿命排他ロック（自動削除しない）。"""

    def __init__(self, board_path: Path) -> None:
        self.lock_path = board_path.with_name(f".{board_path.name}.runner.lock")
        self._fd: int | None = None

    def __enter__(self) -> RunnerLock:
        payload = json.dumps(
            {"pid": os.getpid(), "created_at": time.time(), "kind": "runner"},
            ensure_ascii=True,
        ).encode("ascii")
        try:
            self._fd = os.open(
                str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY
            )
            os.write(self._fd, payload)
        except FileExistsError as exc:
            raise CollabError(
                "E_LOCKED",
                f"Runner lock already exists: {self.lock_path}",
            ) from exc
        except OSError as exc:
            raise CollabError(
                "E_LOCKED",
                f"Failed to acquire runner lock {self.lock_path}: {exc}",
            ) from exc
        return self

    def __exit__(self, *_: object) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        if self.lock_path.exists():
            try:
                self.lock_path.unlink()
            except OSError:
                pass


# 後方互換エイリアス
BoardLock = RunnerLock


def _read_lock_metadata(lock_path: Path) -> dict[str, object] | None:
    try:
        raw = lock_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        return None
    return None


class WriteLock:
    """ボード更新（読込〜replace）専用の短寿命排他ロック（TOCTOU 防止 stale 回収付き）。"""

    def __init__(
        self,
        board_path: Path,
        stale_seconds: float | None = None,
        wait_timeout: float = WRITE_LOCK_WAIT_TIMEOUT,
    ) -> None:
        self.board_path = board_path
        self.lock_path = board_path.with_name(f".{board_path.name}.write.lock")
        self.stale_seconds = (
            STALE_WRITE_LOCK_SECONDS if stale_seconds is None else stale_seconds
        )
        self.wait_timeout = wait_timeout
        self.owner_token = uuid.uuid4().hex
        self._acquired = False

    def _try_create_lock(self) -> bool:
        payload = json.dumps(
            {
                "pid": os.getpid(),
                "created_at": time.time(),
                "owner_token": self.owner_token,
            },
            ensure_ascii=True,
        ).encode("ascii")
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            return False

    def _before_stale_rename_hook(self) -> None:
        """テストで TOCTOU 差し込みを行うための拡張点。"""
        return

    def _try_reclaim_stale(self) -> None:
        meta = _read_lock_metadata(self.lock_path)
        if meta is None:
            try:
                st = self.lock_path.stat()
                age = time.time() - st.st_mtime
                stale_token = ""
            except OSError:
                return
        else:
            created = meta.get("created_at")
            if isinstance(created, (int, float)):
                age = time.time() - float(created)
            else:
                try:
                    age = time.time() - self.lock_path.stat().st_mtime
                except OSError:
                    return
            stale_token = str(meta.get("owner_token", ""))

        if age <= self.stale_seconds:
            return

        self._before_stale_rename_hook()

        evac_path = self.board_path.with_name(
            f".{self.board_path.name}.write.lock.stale.{uuid.uuid4().hex[:8]}"
        )
        try:
            os.rename(self.lock_path, evac_path)
        except PermissionError:
            # Windows で他プロセスが開いたままのロックは使用中とみなし待ち直す
            return
        except FileNotFoundError:
            return
        except OSError:
            return

        evac_meta = _read_lock_metadata(evac_path)
        evac_token = str(evac_meta.get("owner_token", "")) if evac_meta else ""
        if stale_token and evac_token != stale_token:
            # 別のプロセスが作成した新ロックを動かしてしまったため安全復帰
            if not self.lock_path.exists():
                try:
                    os.rename(evac_path, self.lock_path)
                except OSError:
                    pass
            return

        print(
            f"[collab_watch] warning: reclaimed stale write lock {self.lock_path.name}",
            file=sys.stderr,
            flush=True,
        )
        try:
            evac_path.unlink()
        except OSError:
            pass

    def verify_owner(self) -> bool:
        meta = _read_lock_metadata(self.lock_path)
        if not meta:
            return False
        return str(meta.get("owner_token", "")) == self.owner_token

    def __enter__(self) -> WriteLock:
        deadline = time.monotonic() + self.wait_timeout
        while True:
            if self._try_create_lock():
                self._acquired = True
                return self
            self._try_reclaim_stale()
            if time.monotonic() >= deadline:
                raise CollabError(
                    "E_LOCKED",
                    f"Timed out waiting for write lock: {self.lock_path}",
                )
            time.sleep(0.05)

    def __exit__(self, *_: object) -> None:
        if not self._acquired:
            return
        self._acquired = False
        if self.verify_owner():
            try:
                self.lock_path.unlink()
            except OSError:
                pass


def init_board(
    board_path: Path,
    participants: list[str],
    title: str,
    topic: str,
    overwrite: bool = False,
    lang: str = "en",
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    facilitator: str | None = None,
) -> None:
    """共有ボードを新規作成する。"""
    if board_path.exists() and not overwrite:
        raise CollabError("E_CONFLICT", f"Board already exists: {board_path}")
    if not participants:
        raise CollabError("E_BAD_AGENT_NAME", "At least one participant is required.")

    validated = [validate_agent_name(p) for p in participants]
    validated = dedup_preserve_order(validated)
    fac = validate_agent_name(facilitator) if facilitator else validated[0]
    msg = MESSAGES.get(lang, MESSAGES["en"])

    content = (
        "---\n"
        f"title: {title}\n"
        "status: in_progress\n"
        "round: 1\n"
        f"max_rounds: {max_rounds}\n"
        f"facilitator: {fac}\n"
        f"participants: {format_list_value(validated)}\n"
        "approvals: []\n"
        "from: init\n"
        f"to: {format_list_value(validated)}\n"
        "---\n\n"
        f"# {title}\n\n"
        "<!-- collab:topic -->\n"
        f"{msg['topic_heading']}\n"
        f"{topic}\n\n"
        "<!-- collab:blockers -->\n"
        f"{msg['blockers_heading']}\n"
        f"{msg['empty_placeholder']}\n\n"
        "<!-- collab:agreements -->\n"
        f"{msg['agreements_heading']}\n"
        f"{msg['empty_placeholder']}\n\n"
        "<!-- collab:log -->\n"
        f"{msg['log_heading']}\n"
    )
    with WriteLock(board_path):
        atomic_write_lf(board_path, content)


def update_frontmatter_and_body(
    board_path: Path,
    updates: dict[str, str],
    append_section: str | None = None,
) -> None:
    """フロントマターを更新し、必要なら本文末尾へ節を追記して原子的に書き戻す。"""
    raw = board_path.read_text(encoding="utf-8")
    fm_lines, body = split_frontmatter(raw)
    if not fm_lines:
        raise CollabError("E_FRONTMATTER", f"Missing frontmatter in board: {board_path}")

    new_fm_lines = _build_updated_frontmatter(fm_lines, updates)
    new_body = body
    if append_section:
        new_body = new_body.rstrip("\n") + "\n\n" + append_section.strip() + "\n"

    assembled = "---\n" + "\n".join(new_fm_lines) + "\n---\n" + new_body.lstrip("\n")
    atomic_write_lf(board_path, assembled)


def _build_updated_frontmatter(
    fm_lines: list[str], updates: dict[str, str]
) -> list[str]:
    new_fm_lines: list[str] = []
    updated_keys: set[str] = set()
    for line in fm_lines:
        match = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line.strip())
        if match and match.group(1) in updates:
            key = match.group(1)
            new_fm_lines.append(f"{key}: {updates[key]}")
            updated_keys.add(key)
        else:
            new_fm_lines.append(line)
    for key, val in updates.items():
        if key not in updated_keys:
            new_fm_lines.append(f"{key}: {val}")
    return new_fm_lines


def _extract_section_by_marker_or_heading(body: str, key: str) -> str:
    """HTML コメントマーカー優先・見出し対応表フォールバックで H2 セクションを抽出する。"""
    marker = f"<!-- collab:{key} -->"
    lines = body.split("\n")
    start_idx: int | None = None

    for i, line in enumerate(lines):
        if line.strip() == marker:
            start_idx = i
            break

    if start_idx is None:
        aliases = SECTION_FALLBACK_HEADINGS.get(key, ())
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("## "):
                heading_text = stripped[3:].strip().lower()
                if any(alias in heading_text for alias in aliases):
                    start_idx = i
                    break

    if start_idx is None:
        return ""

    end_idx = len(lines)
    seen_heading = lines[start_idx].strip().startswith("## ")
    for j in range(start_idx + 1, len(lines)):
        s = lines[j].strip()
        if s.startswith("<!-- collab:") and s.endswith("-->"):
            end_idx = j
            break
        if s.startswith("## "):
            if seen_heading:
                end_idx = j
                break
            seen_heading = True
    return "\n".join(lines[start_idx:end_idx]).strip()


def _slice_after_last_heading_of(body: str, agent: str) -> tuple[str, bool]:
    """指定エージェントの最後の `### Round N — <agent>` 見出しより後を切り出す。"""
    matches = [
        m for m in ROUND_HEADING_RE.finditer(body) if m.group(2).lower() == agent.lower()
    ]
    if not matches:
        return body, False
    last_match = matches[-1]
    next_matches = [
        m for m in ROUND_HEADING_RE.finditer(body) if m.start() > last_match.start()
    ]
    if not next_matches:
        return "", True
    return body[next_matches[0].start() :].strip(), True


def _slice_for_heading_check(body: str, prev_sender: str) -> str:
    """`--require-heading` 用に、直前 `from` の最後の見出しより後を切り出す。"""
    if not prev_sender or prev_sender in {"init", "reopen"}:
        return body
    matches = [
        m
        for m in ROUND_HEADING_RE.finditer(body)
        if m.group(2).lower() == prev_sender.lower()
    ]
    if not matches:
        return body
    return body[matches[-1].end() :]


def _has_round_heading(text: str, round_num: int, sender: str) -> bool:
    for m in ROUND_HEADING_RE.finditer(text):
        if int(m.group(1)) == round_num and m.group(2).lower() == sender.lower():
            return True
    return False


def extract_delta(board_path: Path, agent: str) -> str:
    """フロントマター・Blocker・合意事項・自分の最終発言以降の新着ラウンドのみを返す。"""
    agent_norm = validate_agent_name(agent)
    raw_bytes = board_path.read_bytes()
    digest = sha256_bytes(raw_bytes)
    raw_text = raw_bytes.decode("utf-8")
    fm_lines, body = split_frontmatter(raw_text)
    if not fm_lines:
        raise CollabError("E_FRONTMATTER", f"Missing frontmatter in board: {board_path}")

    blockers = _extract_section_by_marker_or_heading(body, "blockers")
    agreements = _extract_section_by_marker_or_heading(body, "agreements")
    new_rounds, had_prior = _slice_after_last_heading_of(body, agent_norm)

    parts: list[str] = [
        "---",
        *fm_lines,
        "---",
        f"[collab_watch] board_sha256={digest} agent={agent_norm}",
    ]
    if not had_prior:
        topic = _extract_section_by_marker_or_heading(body, "topic")
        if topic:
            parts.append(topic)
    if blockers:
        parts.append(blockers)
    if agreements:
        parts.append(agreements)
    if had_prior:
        parts.append(new_rounds if new_rounds else "(no new rounds since your last turn)")
    else:
        log_sec = _extract_section_by_marker_or_heading(body, "log")
        parts.append(log_sec if log_sec else new_rounds)

    return "\n\n".join(p for p in parts if p).rstrip() + "\n"


def _compute_next_queue_and_round(
    participants: list[str],
    queue: list[str],
    sender_norm: str,
    current_round: int,
    next_agents: list[str] | None,
) -> tuple[list[str], int]:
    """計算型キュー規則と割り込み規則に従って次の (to, round) を決める。"""
    if sender_norm not in participants:
        # participants 外（割り込み）: 保存済み queue[1:] へ戻し round 据え置き
        rest = dedup_preserve_order(queue[1:])
        if next_agents:
            rest = dedup_preserve_order(next_agents + rest)
        if rest:
            return rest, current_round
        if participants:
            return list(participants), current_round + 1
        return [], current_round

    sender_idx = participants.index(sender_norm)

    if next_agents:
        first_next = next_agents[0]
        if first_next in participants:
            next_idx = participants.index(first_next)
            new_round = current_round + 1 if next_idx <= sender_idx else current_round
            tail = [p for p in participants[next_idx + 1 :] if p != sender_norm]
            new_queue = dedup_preserve_order(next_agents + tail)
            return new_queue, new_round
        # participants 外への割り込み: round 据え置き、残りの巡回を後ろに保持
        remaining = [a for a in queue[1:] if a != sender_norm]
        if not remaining:
            remaining = [p for p in participants[sender_idx + 1 :] if p != sender_norm]
        new_queue = dedup_preserve_order(next_agents + remaining)
        return new_queue, current_round

    # 通常ラウンドロビン
    remaining = dedup_preserve_order([a for a in queue[1:] if a != sender_norm])
    if remaining:
        return remaining, current_round

    # キューが空になったので次ラウンドへ
    new_round = current_round + 1
    if len(participants) >= 2 and participants[0] == sender_norm:
        new_queue = participants[1:] + [participants[0]]
    else:
        new_queue = list(participants)
    return new_queue, new_round


def _parse_board_max_rounds(state: dict[str, str]) -> int | None:
    raw = state.get("max_rounds", "").strip()
    if not raw:
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def _build_escalation_summary(body: str, participants: list[str], approvals: list[str]) -> str:
    unapproved = [p for p in participants if p not in approvals]
    blockers = _extract_section_by_marker_or_heading(body, "blockers")
    lines = [f"[collab_watch] ESCALATION SUMMARY: unapproved={format_list_value(unapproved)}"]
    if blockers:
        lines.append(blockers)
    return "\n".join(lines)


def _strip_fenced_code_blocks(text: str) -> str:
    """コードフェンス（``` または ~~~）内の行を除いた本文を返す。"""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        stripped = line.lstrip()
        if fence_char is None:
            m = re.match(r"^(`{3,}|~{3,})", stripped)
            if m:
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                continue
            out.append(line)
        else:
            if stripped.startswith(fence_char * fence_len) and stripped.strip(fence_char).strip() == "":
                fence_char = None
                fence_len = 0
    return "\n".join(out)


def _quote_shell_path(path: Path) -> str:
    """shell=True テンプレート展開用にパスを安全にクォートする。"""
    raw = str(path)
    if os.name == "nt":
        return subprocess.list2cmdline([raw])
    return shlex.quote(raw)


def _locked_board_update(
    board_path: Path,
    stale_lock_seconds: float | None,
    mutate_fn: Callable[
        [list[str], dict[str, str], str],
        tuple[dict[str, str], str | None, dict[str, str]],
    ],
) -> dict[str, str]:
    """WriteLock＋CAS（1 回内部リトライ）＋読戻し検証を共通化した原子的更新ヘルパー。"""
    with WriteLock(board_path, stale_seconds=stale_lock_seconds) as wlock:
        for cas_attempt in range(2):
            raw_bytes = board_path.read_bytes()
            before_sha = sha256_bytes(raw_bytes)
            raw = raw_bytes.decode("utf-8")
            fm_lines, body = split_frontmatter(raw)
            if not fm_lines:
                raise CollabError(
                    "E_FRONTMATTER", f"Missing frontmatter in board: {board_path}"
                )
            state = parse_frontmatter_lines(fm_lines)
            status_curr = state.get("status", "in_progress").strip().lower()
            target_key = "to" if "to" in state else "turn"

            updates, append_section, result = mutate_fn(fm_lines, state, body)

            new_fm_lines = _build_updated_frontmatter(fm_lines, updates)
            new_body = body
            if append_section:
                new_body = new_body.rstrip("\n") + "\n\n" + append_section.strip() + "\n"
            assembled = "---\n" + "\n".join(new_fm_lines) + "\n---\n" + new_body.lstrip("\n")

            if not wlock.verify_owner():
                raise CollabError(
                    "E_CONFLICT",
                    "Write lock ownership lost before atomic replace",
                    status=status_curr,
                )

            current_sha = sha256_bytes(board_path.read_bytes())
            if current_sha != before_sha:
                if cas_attempt == 0:
                    continue
                raise CollabError(
                    "E_CONFLICT",
                    "Board content changed concurrently (CAS sha256 mismatch)",
                    status=status_curr,
                )

            atomic_write_lf(board_path, assembled)

            verify_fm, verify_body = split_frontmatter(board_path.read_text(encoding="utf-8"))
            verify_state = parse_frontmatter_lines(verify_fm)
            expected_from = updates.get("from", "").lower()
            expected_round = updates.get("round", "")
            expected_to = updates.get(target_key, "")
            if (
                verify_state.get("from", "").lower() != expected_from
                or verify_state.get("round", "") != expected_round
                or verify_state.get(target_key, "") != expected_to
            ):
                raise CollabError(
                    "E_CONFLICT",
                    "Post-write readback verification failed",
                    status=result.get("status", status_curr),
                )

            if result.get("status") == "escalated":
                participants = parse_list_value(state.get("participants", ""))
                approvals = parse_list_value(result.get("approvals", ""))
                result["escalation_summary"] = _build_escalation_summary(
                    verify_body, participants, approvals
                )
            return result

    raise CollabError("E_CONFLICT", "CAS retry exhausted")


def pass_turn(
    board_path: Path,
    sender: str,
    next_agents: list[str] | None = None,
    new_status: str | None = None,
    require_heading: bool = False,
    append_section: str | None = None,
    body_text: str | None = None,
    stale_lock_seconds: float | None = None,
) -> dict[str, str]:
    """to/turn の先頭が sender と一致することを検証し、排他ロック＋CAS＋読戻し検証で次へ進める。"""
    sender_norm = validate_agent_name(sender)
    validated_next = (
        [validate_agent_name(a) for a in next_agents] if next_agents else None
    )

    def _mutate(
        fm_lines: list[str], state: dict[str, str], body: str
    ) -> tuple[dict[str, str], str | None, dict[str, str]]:
        target_key = "to" if "to" in state else "turn"
        queue = parse_list_value(state.get(target_key, ""))
        status_curr = state.get("status", "in_progress").strip().lower()

        if not queue or queue[0] != sender_norm:
            raise CollabError(
                "E_TURN_MISMATCH",
                f"Turn mismatch: head of `{target_key}` is "
                f"{queue[0] if queue else 'empty'}, expected `{sender_norm}`",
                status=status_curr,
            )

        try:
            current_round = int(state.get("round", "1"))
        except ValueError:
            current_round = 1

        effective_append = append_section
        has_structured_body = body_text is not None or append_section is not None
        if body_text is not None:
            effective_append = f"### Round {current_round} — {sender_norm}\n\n{body_text.strip()}"

        if require_heading and not effective_append:
            prev_sender = state.get("from", "").strip().lower()
            search_slice = _slice_for_heading_check(body, prev_sender)
            if not _has_round_heading(search_slice, current_round, sender_norm):
                raise CollabError(
                    "E_HEADING_MISSING",
                    f"Missing expected heading `### Round {current_round} — {sender_norm}` "
                    f"after previous sender `{prev_sender or 'init'}`",
                    status=status_curr,
                )

        participants = parse_list_value(state.get("participants", ""))
        status_val = (new_status or status_curr).strip().lower()
        if status_val in TERMINAL_STATUSES:
            new_queue = dedup_preserve_order(queue[1:])
            new_round = current_round
        else:
            new_queue, new_round = _compute_next_queue_and_round(
                participants=participants,
                queue=queue,
                sender_norm=sender_norm,
                current_round=current_round,
                next_agents=validated_next,
            )

        board_max_rounds = _parse_board_max_rounds(state)
        escalated = False
        if (
            status_val not in TERMINAL_STATUSES
            and board_max_rounds is not None
            and new_round > board_max_rounds
        ):
            status_val = "escalated"
            new_queue = []
            escalated = True

        approvals = parse_list_value(state.get("approvals", ""))
        if "approvals" in state and status_val not in TERMINAL_STATUSES:
            if has_structured_body:
                scan_text = _strip_fenced_code_blocks(
                    body_text if body_text is not None else (effective_append or "")
                )
                if BLOCKER_LINE_RE.search(scan_text):
                    new_approvals: list[str] = []
                else:
                    new_approvals = [a for a in approvals if a != sender_norm]
            else:
                new_approvals = []
        else:
            new_approvals = approvals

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
            updates["approvals"] = format_list_value(new_approvals)
        if new_status or escalated:
            updates["status"] = status_val

        result = {
            "status": status_val,
            "round": str(new_round),
            "from": sender_norm,
            "to": format_list_value(new_queue),
            "approvals": format_list_value(new_approvals),
        }
        return updates, effective_append, result

    return _locked_board_update(board_path, stale_lock_seconds, _mutate)


def approve_turn(
    board_path: Path,
    sender: str,
    require_heading: bool = False,
    append_section: str | None = None,
    body_text: str | None = None,
    stale_lock_seconds: float | None = None,
) -> dict[str, str]:
    """sender の合意を記録する。全参加者が合意したら status: approved、上限超過で escalated。"""
    sender_norm = validate_agent_name(sender)

    def _mutate(
        fm_lines: list[str], state: dict[str, str], body: str
    ) -> tuple[dict[str, str], str | None, dict[str, str]]:
        target_key = "to" if "to" in state else "turn"
        queue = parse_list_value(state.get(target_key, ""))
        status_curr = state.get("status", "in_progress").strip().lower()

        if not queue or queue[0] != sender_norm:
            raise CollabError(
                "E_TURN_MISMATCH",
                f"Turn mismatch: head of `{target_key}` is "
                f"{queue[0] if queue else 'empty'}, expected `{sender_norm}`",
                status=status_curr,
            )

        try:
            current_round = int(state.get("round", "1"))
        except ValueError:
            current_round = 1

        effective_append = append_section
        if body_text is not None:
            effective_append = f"### Round {current_round} — {sender_norm}\n\n{body_text.strip()}"

        if require_heading and not effective_append:
            prev_sender = state.get("from", "").strip().lower()
            search_slice = _slice_for_heading_check(body, prev_sender)
            if not _has_round_heading(search_slice, current_round, sender_norm):
                raise CollabError(
                    "E_HEADING_MISSING",
                    f"Missing expected heading `### Round {current_round} — {sender_norm}` "
                    f"after previous sender `{prev_sender or 'init'}`",
                    status=status_curr,
                )

        participants = parse_list_value(state.get("participants", ""))
        approvals = parse_list_value(state.get("approvals", ""))
        if sender_norm not in approvals:
            approvals.append(sender_norm)

        all_approved = bool(participants) and all(p in approvals for p in participants)
        new_queue = dedup_preserve_order(queue[1:])
        new_round = current_round

        if all_approved:
            status_val = "approved"
            new_queue = []
        else:
            status_val = status_curr
            if not new_queue and participants:
                new_round = current_round + 1
                unapproved = [p for p in participants if p not in approvals]
                if unapproved:
                    new_queue = unapproved
                elif len(participants) >= 2 and participants[0] == sender_norm:
                    new_queue = participants[1:] + [participants[0]]
                else:
                    new_queue = list(participants)

            board_max_rounds = _parse_board_max_rounds(state)
            if board_max_rounds is not None and new_round > board_max_rounds:
                status_val = "escalated"
                new_queue = []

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
        result = {
            "status": status_val,
            "round": str(new_round),
            "approvals": format_list_value(approvals),
            "from": sender_norm,
            "to": format_list_value(new_queue),
        }
        return updates, effective_append, result

    return _locked_board_update(board_path, stale_lock_seconds, _mutate)


def _cleanup_staging_body_file(board_path: Path, body_file: Path) -> bool:
    """ステージング命名規則＋lstat 通常ファイル＋同一親ディレクトリ一致時のみ自動削除する。
    戻り値: 命名規則一致なのに symlink だった場合 True（body_file_kept=1 用）。
    """
    staging_re = re.compile(
        rf"^{re.escape(board_path.stem)}\.body\.[a-z0-9_-]+\.md$", re.IGNORECASE
    )
    name_matches = bool(staging_re.match(body_file.name))

    try:
        lstat_res = os.lstat(body_file)
    except OSError:
        return False

    is_symlink = stat_mod.S_ISLNK(lstat_res.st_mode)
    is_regular = stat_mod.S_ISREG(lstat_res.st_mode)

    if is_symlink:
        print(
            f"[collab_watch] warning: refusing to delete symlink body file: {body_file.name}",
            file=sys.stderr,
            flush=True,
        )
        return name_matches

    if not is_regular:
        print(
            f"[collab_watch] warning: body file is not a regular file; kept: {body_file.name}",
            file=sys.stderr,
            flush=True,
        )
        return False

    try:
        same_parent = body_file.resolve().parent == board_path.resolve().parent
    except OSError:
        same_parent = False

    if same_parent and name_matches:
        try:
            body_file.unlink()
        except OSError as exc:
            print(
                f"[collab_watch] warning: failed to remove staging body file: {exc}",
                file=sys.stderr,
                flush=True,
            )
        return False

    print(
        f"[collab_watch] warning: keeping non-staging body file: {body_file.name}",
        file=sys.stderr,
        flush=True,
    )
    return False


def run_on_turn_command(
    board_path: Path,
    agent: str,
    cmd_template: str,
    current_round: int,
    explicit_encoding: str | None = None,
    pass_full_board: bool = False,
) -> int:
    """非対話エージェント用コマンドをバイト列で実行し、必要なら追記して pass する。"""
    before_mtime = board_path.stat().st_mtime_ns
    if pass_full_board:
        stdin_bytes = board_path.read_bytes()
    else:
        stdin_bytes = extract_delta(board_path, agent).encode("utf-8")
    cmd_str = cmd_template.replace("{board}", _quote_shell_path(board_path))

    print(f"[collab_watch] running on-turn for '{agent}': {cmd_str}", flush=True)
    proc = subprocess.run(
        cmd_str,
        input=stdin_bytes,
        capture_output=True,
        shell=True,
        check=False,
    )
    if proc.returncode != 0:
        if proc.stderr:
            err_text = proc.stderr.decode("utf-8", errors="replace")
            print(err_text, file=sys.stderr, flush=True)
        raise CollabError(
            "E_RUNNER_FAILED",
            f"Runner for '{agent}' exited with code {proc.returncode}",
        )

    after_mtime = board_path.stat().st_mtime_ns
    if after_mtime == before_mtime:
        out_text, _, _ = decode_input_bytes(proc.stdout or b"", explicit_encoding)
        output = out_text.strip()
        if not output:
            raise CollabError(
                "E_RUNNER_FAILED",
                f"Runner '{agent}' produced empty output and did not edit board",
            )
        pass_turn(board_path, sender=agent, body_text=output)
    return 0


def parse_on_turn_specs(specs: list[str]) -> dict[str, str]:
    """`agent=command` 形式の指定を辞書化する。"""
    mapping: dict[str, str] = {}
    for spec in specs:
        if "=" not in spec:
            raise CollabError(
                "E_RUNNER_FAILED",
                f"Invalid --on-turn spec (expected agent=command): {spec}",
            )
        agent, cmd = spec.split("=", 1)
        mapping[validate_agent_name(agent)] = cmd.strip()
    return mapping


def watch_loop(
    board_path: Path,
    my_agent: str,
    interval: float,
    timeout: float,
    max_rounds: int,
    on_turn_map: dict[str, str],
    print_delta: bool = False,
    cli_max_rounds_explicit: bool = False,
    explicit_encoding: str | None = None,
) -> int:
    """ボードを監視し、自分の番 (0)・終了状態 (10)・上限超過 (3) まで待機する。"""
    my_agent_norm = validate_agent_name(my_agent)
    start_time = time.monotonic()
    last_mtime_ns: int | None = None
    invoked_for_mtime: int | None = None
    consecutive_read_failures = 0
    warned_cli_max_rounds = False

    while True:
        if time.monotonic() - start_time >= timeout:
            print(f"[collab_watch] timeout after {timeout:.0f}s", file=sys.stderr)
            emit_result_line("timeout", status="in_progress")
            return EXIT_TIMEOUT

        try:
            st = board_path.stat()
        except OSError as exc:
            consecutive_read_failures += 1
            print(
                f"[collab_watch] stat error ({consecutive_read_failures}/"
                f"{WATCH_READ_MAX_CONSECUTIVE_FAILURES}): {to_ascii_safe(str(exc))}",
                file=sys.stderr,
                flush=True,
            )
            if consecutive_read_failures >= WATCH_READ_MAX_CONSECUTIVE_FAILURES:
                raise CollabError(
                    "E_READ_RETRY_EXHAUSTED",
                    f"stat failed {consecutive_read_failures} consecutive times: {exc}",
                )
            time.sleep(min(interval, 0.2 * consecutive_read_failures))
            continue

        if st.st_mtime_ns != last_mtime_ns:
            try:
                raw_text = board_path.read_text(encoding="utf-8")
            except OSError as exc:
                consecutive_read_failures += 1
                print(
                    f"[collab_watch] read error ({consecutive_read_failures}/"
                    f"{WATCH_READ_MAX_CONSECUTIVE_FAILURES}): {to_ascii_safe(str(exc))}",
                    file=sys.stderr,
                    flush=True,
                )
                if consecutive_read_failures >= WATCH_READ_MAX_CONSECUTIVE_FAILURES:
                    raise CollabError(
                        "E_READ_RETRY_EXHAUSTED",
                        f"read failed {consecutive_read_failures} consecutive times: {exc}",
                    )
                time.sleep(min(interval, 0.2 * consecutive_read_failures))
                continue

            consecutive_read_failures = 0
            last_mtime_ns = st.st_mtime_ns

            fm_lines, body = split_frontmatter(raw_text)
            state = parse_frontmatter_lines(fm_lines)
            status = state.get("status", "").lower()
            sender = state.get("from", "").lower()
            queue = parse_list_value(state.get("to") or state.get("turn", ""))
            participants = parse_list_value(state.get("participants", ""))
            approvals = parse_list_value(state.get("approvals", ""))
            next_agent = queue[0] if queue else ""

            try:
                current_round = int(state.get("round", "0"))
            except ValueError:
                current_round = 0

            board_max_rounds = _parse_board_max_rounds(state)
            if board_max_rounds is not None:
                effective_max_rounds = board_max_rounds
                if cli_max_rounds_explicit and not warned_cli_max_rounds:
                    warned_cli_max_rounds = True
                    print(
                        f"[collab_watch] warning: ignoring CLI --max-rounds ({max_rounds}); "
                        f"using frontmatter max_rounds={board_max_rounds}",
                        file=sys.stderr,
                        flush=True,
                    )
            else:
                effective_max_rounds = max_rounds

            print(
                f"[collab_watch] status={status or '-'} round={current_round} "
                f"from={sender or '-'} to={queue or '-'}",
                flush=True,
            )

            if status == "escalated":
                summary = _build_escalation_summary(body, participants, approvals)
                print(summary, flush=True)
                emit_stop_error(
                    "E_MAX_ROUNDS",
                    f"Board escalated at round {current_round} (max_rounds={effective_max_rounds})",
                    status="escalated",
                    exit_code=EXIT_MAX_ROUNDS,
                )
                return EXIT_MAX_ROUNDS

            if status in TERMINAL_STATUSES:
                print(f"[collab_watch] reached terminal status: {status}", flush=True)
                emit_result_line("terminal", status=status)
                return EXIT_TERMINAL

            if current_round > effective_max_rounds:
                summary = _build_escalation_summary(body, participants, approvals)
                print(summary, flush=True)
                emit_stop_error(
                    "E_MAX_ROUNDS",
                    f"Exceeded max_rounds ({current_round} > {effective_max_rounds})",
                    status="escalated",
                    exit_code=EXIT_MAX_ROUNDS,
                )
                return EXIT_MAX_ROUNDS

            if next_agent == my_agent_norm:
                print(
                    f"[collab_watch] next target matched '{my_agent_norm}' (from={sender or '-'})",
                    flush=True,
                )
                if print_delta:
                    print(extract_delta(board_path, my_agent_norm), flush=True)
                emit_result_line("my_turn", status=status or "in_progress")
                return EXIT_MY_TURN

            if next_agent in on_turn_map and invoked_for_mtime != st.st_mtime_ns:
                invoked_for_mtime = st.st_mtime_ns
                run_on_turn_command(
                    board_path=board_path,
                    agent=next_agent,
                    cmd_template=on_turn_map[next_agent],
                    current_round=current_round or 1,
                    explicit_encoding=explicit_encoding,
                )
                last_mtime_ns = None
                continue
        else:
            consecutive_read_failures = 0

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
        default=None,
        help=f"Fallback safety limit on round number for legacy boards (default: {DEFAULT_CLI_MAX_ROUNDS}).",
    )
    subparser.add_argument(
        "--on-turn",
        action="append",
        default=[],
        help="Runner command for non-interactive agents: agent=command (repeatable).",
    )
    subparser.add_argument(
        "--print-delta",
        action="store_true",
        help="Print board delta for --agent when your turn arrives.",
    )
    subparser.add_argument(
        "--encoding",
        default=None,
        help="Explicit encoding for --on-turn runner stdout.",
    )


def _run_main(argv: list[str]) -> int:
    if argv and argv[0] not in {
        "init",
        "watch",
        "delta",
        "pass",
        "approve",
        "-h",
        "--help",
    }:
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
    init_parser.add_argument("--topic", default="(Enter topic here)", help="Board topic.")
    init_parser.add_argument(
        "--lang",
        choices=("en", "ja"),
        default="en",
        help="Template language for section headings (default: en).",
    )
    init_parser.add_argument(
        "--max-rounds",
        type=int,
        default=DEFAULT_MAX_ROUNDS,
        help=f"Maximum rounds written to frontmatter (default: {DEFAULT_MAX_ROUNDS}).",
    )
    init_parser.add_argument(
        "--facilitator",
        default=None,
        help="Agent responsible for updating summary sections (default: first participant).",
    )
    init_parser.add_argument("--force", action="store_true", help="Overwrite if exists.")

    watch_parser = subparsers.add_parser("watch", help="Watch board until your turn.")
    build_watch_parser(watch_parser)

    delta_parser = subparsers.add_parser(
        "delta", help="Print frontmatter, blockers, agreements, and new rounds for --agent."
    )
    delta_parser.add_argument("board", type=Path, help="Path to the shared Markdown board.")
    delta_parser.add_argument(
        "--agent", required=True, help="Agent name to compute delta from."
    )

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
        help="Fail if `### Round N — <from>` is missing after previous sender.",
    )
    body_group = pass_parser.add_mutually_exclusive_group()
    body_group.add_argument(
        "--body-file",
        type=Path,
        default=None,
        help="Path to file containing this turn's body (heading auto-prepended).",
    )
    body_group.add_argument(
        "--body-stdin",
        action="store_true",
        help="Read this turn's body from stdin bytes (heading auto-prepended).",
    )
    pass_parser.add_argument(
        "--encoding",
        default=None,
        help="Explicit encoding for --body-file / --body-stdin / --on-turn output.",
    )
    pass_parser.add_argument(
        "--wait",
        action="store_true",
        help="Immediately start watching for `--from` after passing.",
    )
    pass_parser.add_argument(
        "--print-delta",
        action="store_true",
        help="Print board delta when your next turn arrives (with --wait).",
    )
    pass_parser.add_argument("--interval", type=float, default=1.0)
    pass_parser.add_argument("--timeout", type=float, default=1800.0)
    pass_parser.add_argument("--max-rounds", type=int, default=None)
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
        help="Fail if `### Round N — <from>` is missing after previous sender.",
    )
    approve_body_group = approve_parser.add_mutually_exclusive_group()
    approve_body_group.add_argument(
        "--body-file",
        type=Path,
        default=None,
        help="Path to file containing this approval summary (heading auto-prepended).",
    )
    approve_body_group.add_argument(
        "--body-stdin",
        action="store_true",
        help="Read this approval summary from stdin bytes (heading auto-prepended).",
    )
    approve_parser.add_argument(
        "--wait",
        action="store_true",
        help="Wait for next turn or terminal approval if not all participants have approved yet.",
    )
    approve_parser.add_argument(
        "--print-delta",
        action="store_true",
        help="Print board delta when your next turn arrives (with --wait).",
    )
    approve_parser.add_argument("--interval", type=float, default=1.0)
    approve_parser.add_argument("--timeout", type=float, default=1800.0)
    approve_parser.add_argument("--max-rounds", type=int, default=None)
    approve_parser.add_argument("--on-turn", action="append", default=[])
    approve_parser.add_argument("--encoding", default=None)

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
            lang=args.lang,
            max_rounds=args.max_rounds,
            facilitator=args.facilitator,
        )
        print(f"[collab_watch] initialized: {board_path}", flush=True)
        emit_result_line("ok", status="in_progress")
        return 0

    if not board_path.exists():
        raise CollabError("E_BOARD_NOT_FOUND", f"Board not found: {board_path}")

    if args.command == "delta":
        print(extract_delta(board_path, args.agent), flush=True)
        emit_result_line("ok", status="in_progress")
        return 0

    on_turn_map = parse_on_turn_specs(args.on_turn)
    cli_max_rounds_explicit = args.max_rounds is not None
    cli_max_rounds = (
        args.max_rounds if args.max_rounds is not None else DEFAULT_CLI_MAX_ROUNDS
    )

    def _load_cli_body(
        body_file: Path | None, body_stdin: bool, encoding: str | None
    ) -> tuple[str | None, dict[str, str]]:
        extras_local: dict[str, str] = {}
        if body_file is not None:
            if not body_file.exists():
                raise CollabError("E_BOARD_NOT_FOUND", f"Body file not found: {body_file}")
            raw_body = body_file.read_bytes()
            text_val, used_enc, is_fb = decode_input_bytes(raw_body, encoding)
            if is_fb:
                extras_local["encoding"] = used_enc
                extras_local["fallback"] = "1"
            return text_val, extras_local
        if body_stdin:
            raw_body = sys.stdin.buffer.read()
            text_val, used_enc, is_fb = decode_input_bytes(raw_body, encoding)
            if is_fb:
                extras_local["encoding"] = used_enc
                extras_local["fallback"] = "1"
            return text_val, extras_local
        return None, extras_local

    if args.command == "pass":
        next_list = parse_list_value(args.next_agents) if args.next_agents else None
        body_text, extras = _load_cli_body(args.body_file, args.body_stdin, args.encoding)

        result = pass_turn(
            board_path=board_path,
            sender=args.sender,
            next_agents=next_list,
            new_status=args.status,
            require_heading=args.require_heading,
            body_text=body_text,
        )

        if args.body_file is not None:
            kept_symlink = _cleanup_staging_body_file(board_path, args.body_file)
            if kept_symlink:
                extras["body_file_kept"] = "1"

        print(
            f"[collab_watch] passed: status={result['status']} round={result['round']} "
            f"from={result['from']} to={result['to']}",
            flush=True,
        )
        if result["status"] == "escalated":
            if "escalation_summary" in result:
                print(result["escalation_summary"], flush=True)
            emit_stop_error(
                "E_MAX_ROUNDS",
                f"Exceeded max_rounds at round {result['round']}",
                status="escalated",
                exit_code=EXIT_MAX_ROUNDS,
            )
            return EXIT_MAX_ROUNDS
        if not args.wait:
            emit_result_line("ok", status=result["status"], extras=extras or None)
            return 0
        my_agent = validate_agent_name(args.sender)
    elif args.command == "approve":
        body_text, extras = _load_cli_body(args.body_file, args.body_stdin, args.encoding)
        result = approve_turn(
            board_path=board_path,
            sender=args.sender,
            require_heading=args.require_heading,
            body_text=body_text,
        )
        if args.body_file is not None:
            kept_symlink = _cleanup_staging_body_file(board_path, args.body_file)
            if kept_symlink:
                extras["body_file_kept"] = "1"
        print(
            f"[collab_watch] approved: status={result['status']} round={result['round']} "
            f"approvals={result['approvals']} from={result['from']} to={result['to']}",
            flush=True,
        )
        if result["status"] == "escalated":
            if "escalation_summary" in result:
                print(result["escalation_summary"], flush=True)
            emit_stop_error(
                "E_MAX_ROUNDS",
                f"Exceeded max_rounds at round {result['round']}",
                status="escalated",
                exit_code=EXIT_MAX_ROUNDS,
            )
            return EXIT_MAX_ROUNDS
        if result["status"] in TERMINAL_STATUSES:
            emit_result_line("terminal", status=result["status"], extras=extras or None)
            return EXIT_TERMINAL
        if not args.wait:
            emit_result_line("ok", status=result["status"], extras=extras or None)
            return 0
        my_agent = validate_agent_name(args.sender)
    else:
        my_agent = validate_agent_name(args.agent)

    if on_turn_map:
        with RunnerLock(board_path):
            return watch_loop(
                board_path=board_path,
                my_agent=my_agent,
                interval=args.interval,
                timeout=args.timeout,
                max_rounds=cli_max_rounds,
                on_turn_map=on_turn_map,
                print_delta=args.print_delta,
                cli_max_rounds_explicit=cli_max_rounds_explicit,
                explicit_encoding=args.encoding,
            )

    return watch_loop(
        board_path=board_path,
        my_agent=my_agent,
        interval=args.interval,
        timeout=args.timeout,
        max_rounds=cli_max_rounds,
        on_turn_map=on_turn_map,
        print_delta=args.print_delta,
        cli_max_rounds_explicit=cli_max_rounds_explicit,
        explicit_encoding=args.encoding,
    )


def main() -> int:
    configure_stdio()
    try:
        return _run_main(sys.argv[1:])
    except CollabError as exc:
        emit_stop_error(
            exc.code,
            exc.detail,
            status=exc.status,
            exit_code=exc.exit_code,
        )
        return exc.exit_code
    except SystemExit:
        raise
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        emit_stop_error(
            "E_INTERNAL",
            f"Unexpected internal error: {type(exc).__name__}: {exc}",
            status="-",
            exit_code=EXIT_ERROR,
        )
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
