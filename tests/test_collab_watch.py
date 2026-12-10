import json
import os
import stat as stat_mod
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "llm-kaneki-meeting" / "scripts"
GUARD_SCRIPT = SCRIPTS_DIR / "board_only_guard.py"
sys.path.insert(0, str(REPO_ROOT))

import collab_watch  # noqa: E402


def _cp932_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "0"
    env["PYTHONIOENCODING"] = "cp932"
    return env


class CollabWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.board = Path(self.tmpdir.name) / "board.md"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    # --- 既存テスト（後方互換） ---

    def test_init_board_lf_and_frontmatter(self) -> None:
        collab_watch.init_board(
            self.board,
            participants=["claude", "codex", "el"],
            title="Test Board",
            topic="Check LF and init",
        )
        raw_bytes = self.board.read_bytes()
        self.assertNotIn(b"\r\n", raw_bytes)
        self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"))

        fm_lines, _ = collab_watch.split_frontmatter(self.board.read_text(encoding="utf-8"))
        state = collab_watch.parse_frontmatter_lines(fm_lines)
        self.assertEqual(state["status"], "in_progress")
        self.assertEqual(state["round"], "1")
        self.assertEqual(state["max_rounds"], "5")
        self.assertEqual(state["facilitator"], "claude")
        self.assertEqual(state["to"], "[claude, codex, el]")

    def test_pass_turn_mismatch_rejected(self) -> None:
        collab_watch.init_board(self.board, ["claude", "el"], "T", "Topic")
        with self.assertRaises(RuntimeError):
            collab_watch.pass_turn(self.board, sender="el")

    def test_pass_turn_require_heading_and_round_rollover(self) -> None:
        collab_watch.init_board(self.board, ["claude", "el"], "T", "Topic")
        with self.assertRaises(RuntimeError):
            collab_watch.pass_turn(self.board, sender="claude", require_heading=True)

        collab_watch.update_frontmatter_and_body(
            self.board, {}, append_section="### Round 1 — claude\nFirst comment"
        )
        res1 = collab_watch.pass_turn(self.board, sender="claude", require_heading=True)
        self.assertEqual(res1["round"], "1")
        self.assertEqual(res1["to"], "[el]")

        collab_watch.update_frontmatter_and_body(
            self.board, {}, append_section="### Round 1 — el\nSecond comment"
        )
        res2 = collab_watch.pass_turn(self.board, sender="el", require_heading=True)
        self.assertEqual(res2["round"], "2")
        self.assertEqual(res2["to"], "[claude, el]")

    def test_pass_turn_next_insert_and_terminal_status(self) -> None:
        collab_watch.init_board(self.board, ["claude", "el"], "T", "Topic")
        res1 = collab_watch.pass_turn(self.board, sender="claude", next_agents=["codex"])
        self.assertEqual(res1["to"], "[codex, el]")
        self.assertEqual(res1["round"], "1")

        res2 = collab_watch.pass_turn(self.board, sender="codex", new_status="approved")
        self.assertEqual(res2["status"], "approved")
        self.assertEqual(res2["to"], "[el]")

        rc = collab_watch.watch_loop(
            self.board,
            my_agent="claude",
            interval=0.05,
            timeout=1.0,
            max_rounds=10,
            on_turn_map={},
        )
        self.assertEqual(rc, collab_watch.EXIT_TERMINAL)

    def test_board_lock_prevents_double_acquire(self) -> None:
        collab_watch.init_board(self.board, ["claude", "el"], "T", "Topic")
        with collab_watch.BoardLock(self.board):
            with self.assertRaises(RuntimeError):
                with collab_watch.BoardLock(self.board):
                    pass
        lock_file = self.board.with_name(f".{self.board.name}.runner.lock")
        self.assertFalse(lock_file.exists())

    def test_cli_pass_wait_with_on_turn_mock(self) -> None:
        collab_watch.init_board(self.board, ["el", "codex"], "T", "Topic")
        collab_watch.update_frontmatter_and_body(
            self.board, {}, append_section="### Round 1 — el\nInitial"
        )
        cmd = [
            sys.executable,
            str(SCRIPTS_DIR / "collab_watch.py"),
            "pass",
            str(self.board),
            "--from",
            "el",
            "--require-heading",
            "--wait",
            "--interval",
            "0.05",
            "--on-turn",
            f'codex="{sys.executable}" -c "print(\'Codex opinion\')"',
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        body = self.board.read_text(encoding="utf-8")
        self.assertIn("### Round 1 — codex\n\nCodex opinion", body)
        self.assertIn("round: 2", body)

    def test_pass_turn_rollover_never_bounces_to_sender(self) -> None:
        collab_watch.init_board(self.board, ["el-gemini", "el-claude"], "T", "Topic")
        collab_watch.update_frontmatter_and_body(self.board, {"to": "[el-gemini]"})
        res = collab_watch.pass_turn(self.board, sender="el-gemini")
        self.assertEqual(res["round"], "2")
        self.assertEqual(res["to"], "[el-claude, el-gemini]")

    def test_approve_turn_requires_all_participants_and_resets_on_pass(self) -> None:
        collab_watch.init_board(self.board, ["el-gemini", "el-claude"], "T", "Topic")
        r1 = collab_watch.approve_turn(self.board, sender="el-gemini")
        self.assertEqual(r1["status"], "in_progress")
        self.assertEqual(r1["approvals"], "[el-gemini]")
        self.assertEqual(r1["to"], "[el-claude]")

        r2 = collab_watch.pass_turn(self.board, sender="el-claude")
        self.assertEqual(r2["round"], "2")
        self.assertEqual(r2["to"], "[el-gemini, el-claude]")
        fm_lines, _ = collab_watch.split_frontmatter(self.board.read_text(encoding="utf-8"))
        self.assertEqual(collab_watch.parse_frontmatter_lines(fm_lines)["approvals"], "[]")

        r3 = collab_watch.approve_turn(self.board, sender="el-gemini")
        self.assertEqual(r3["status"], "in_progress")
        r4 = collab_watch.approve_turn(self.board, sender="el-claude")
        self.assertEqual(r4["status"], "approved")
        self.assertEqual(r4["to"], "[]")

    def test_board_only_guard_blocks_and_logs(self) -> None:
        guard_script = GUARD_SCRIPT
        log_file = Path(self.tmpdir.name) / "guard.jsonl"
        other_file = Path(self.tmpdir.name) / "code.cs"

        ok_proc = subprocess.run(
            [
                sys.executable,
                str(guard_script),
                "--board",
                str(self.board),
                "--target",
                str(self.board),
                "--log",
                str(log_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok_proc.returncode, 0)
        self.assertFalse(log_file.exists())

        ng_proc = subprocess.run(
            [
                sys.executable,
                str(guard_script),
                "--board",
                str(self.board),
                "--target",
                str(other_file),
                "--log",
                str(log_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ng_proc.returncode, 2)
        self.assertIn("E_GUARD_BLOCKED", ng_proc.stderr)
        self.assertIn("ACTION REQUIRED: STOP", ng_proc.stderr)
        self.assertTrue(log_file.exists())
        self.assertIn("blocked_write_outside_board", log_file.read_text(encoding="utf-8"))

    # --- 新規テスト: 計算型キュー・割り込み・require-heading ---

    def test_computed_queue_no_duplicates_and_round_advances_with_next(self) -> None:
        collab_watch.init_board(self.board, ["a", "b", "c"], "T", "Topic")
        r1 = collab_watch.pass_turn(self.board, sender="a", next_agents=["b"])
        self.assertEqual(r1["to"], "[b, c]")
        self.assertEqual(r1["round"], "1")
        r2 = collab_watch.pass_turn(self.board, sender="b", next_agents=["c"])
        self.assertEqual(r2["to"], "[c]")
        self.assertEqual(r2["round"], "1")
        r3 = collab_watch.pass_turn(self.board, sender="c", next_agents=["a"])
        self.assertEqual(r3["to"], "[a, b]")
        self.assertEqual(r3["round"], "2")

    def test_require_heading_scoped_after_previous_sender(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        collab_watch.pass_turn(self.board, sender="a", body_text="first")
        collab_watch.pass_turn(self.board, sender="b", body_text="second")
        # 故意に round を 1 へ戻しても、前回の b の見出しより後に Round 1 — a が無ければ拒否
        collab_watch.update_frontmatter_and_body(self.board, {"round": "1"})
        with self.assertRaises(collab_watch.CollabError) as ctx:
            collab_watch.pass_turn(self.board, sender="a", require_heading=True)
        self.assertEqual(ctx.exception.code, "E_HEADING_MISSING")

    # --- 新規テスト: 行頭 [Blocker] / 文中言及 / [Suggestion] 承認挙動 ---

    def test_approval_reset_rules_with_body(self) -> None:
        collab_watch.init_board(self.board, ["a", "b", "c"], "T", "Topic")
        collab_watch.approve_turn(self.board, sender="a")
        # Suggestion のみ + 文中 [Blocker] 言及 -> a の承認は維持、b 自身は未承認
        r1 = collab_watch.pass_turn(
            self.board,
            sender="b",
            body_text="- [Suggestion] minor note. Previous [Blocker] is resolved.",
        )
        self.assertEqual(r1["approvals"], "[a]")

        # 行頭 [blocker]（小文字）-> 全員リセット
        r2 = collab_watch.pass_turn(
            self.board,
            sender="c",
            body_text="- **[blocker]** critical issue found",
        )
        self.assertEqual(r2["approvals"], "[]")

    # --- 新規テスト: max_rounds 超過 escalated（pass / approve 双方） ---

    def test_max_rounds_escalated_on_pass_and_approve(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic", max_rounds=1)
        collab_watch.pass_turn(self.board, sender="a", body_text="r1a")
        r_esc = collab_watch.pass_turn(self.board, sender="b", body_text="r1b")
        self.assertEqual(r_esc["status"], "escalated")
        self.assertEqual(r_esc["to"], "[]")

        board2 = Path(self.tmpdir.name) / "board2.md"
        collab_watch.init_board(board2, ["a", "b"], "T2", "Topic", max_rounds=1)
        collab_watch.pass_turn(board2, sender="a", body_text="r1a")
        r_app_esc = collab_watch.approve_turn(board2, sender="b")
        self.assertEqual(r_app_esc["status"], "escalated")
        self.assertEqual(r_app_esc["to"], "[]")

    def test_cli_max_rounds_exit_code_3_and_format(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic", max_rounds=1)
        collab_watch.pass_turn(self.board, sender="a", body_text="r1a")
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "collab_watch.py"),
                "pass",
                str(self.board),
                "--from",
                "b",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 3)
        self.assertIn(
            "[collab_watch] RESULT=max_rounds code=E_MAX_ROUNDS status=escalated",
            proc.stderr,
        )
        self.assertIn("ACTION REQUIRED: STOP", proc.stderr)
        self.assertTrue(proc.stdout.strip().endswith(
            "[collab_watch] RESULT=max_rounds code=E_MAX_ROUNDS status=escalated"
        ))

    # --- 新規テスト: delta i18n（en / ja / 旧ボード） ---

    def test_delta_en_ja_and_legacy_board(self) -> None:
        for lang in ("en", "ja"):
            b = Path(self.tmpdir.name) / f"board_{lang}.md"
            collab_watch.init_board(b, ["a", "b"], "Title", "Topic text", lang=lang)
            collab_watch.pass_turn(b, sender="a", body_text="msg from a")
            collab_watch.pass_turn(b, sender="b", body_text="msg from b")
            delta_a = collab_watch.extract_delta(b, "a")
            self.assertIn("msg from b", delta_a)
            self.assertNotIn("msg from a", delta_a)
            self.assertIn("board_sha256=", delta_a)

        # マーカーなし旧ボード
        legacy = Path(self.tmpdir.name) / "legacy.md"
        legacy.write_text(
            "---\nstatus: in_progress\nround: 1\nparticipants: [a, b]\nfrom: b\nto: [a]\n---\n\n"
            "## 未解決 Blocker\n- old blocker\n\n"
            "## 合意事項（暫定）\n- agreed item\n\n"
            "## 議論ログ\n\n### Round 1 — a\nold a\n\n### Round 1 ― b\nnew b\n",
            encoding="utf-8",
            newline="\n",
        )
        d_legacy = collab_watch.extract_delta(legacy, "a")
        self.assertIn("old blocker", d_legacy)
        self.assertIn("agreed item", d_legacy)
        self.assertIn("new b", d_legacy)
        self.assertNotIn("old a", d_legacy)

    # --- 新規テスト: 2 層ロック 6 本 + watch 読込耐性 ---

    def test_runner_lock_does_not_deadlock_internal_pass(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        with collab_watch.RunnerLock(self.board):
            res = collab_watch.pass_turn(self.board, sender="a", body_text="inside runner")
        self.assertEqual(res["to"], "[b]")

    def test_parallel_same_agent_pass_conflicts_or_locks(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        results: list[str] = []
        errors: list[str] = []

        def worker() -> None:
            try:
                collab_watch.pass_turn(self.board, sender="a", body_text="race")
                results.append("ok")
            except collab_watch.CollabError as exc:
                errors.append(exc.code)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIn(errors[0], {"E_TURN_MISMATCH", "E_CONFLICT", "E_LOCKED"})

    def test_stale_write_lock_reclaimed_atomically_and_concurrently(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        wlock_path = self.board.with_name(f".{self.board.name}.write.lock")
        wlock_path.write_text(
            json.dumps({"pid": 99999, "created_at": time.time() - 120, "owner_token": "old"}),
            encoding="utf-8",
        )
        ok_count = 0
        lock_mu = threading.Lock()

        def try_acquire() -> None:
            nonlocal ok_count
            with collab_watch.WriteLock(self.board, stale_seconds=60.0):
                with lock_mu:
                    ok_count += 1
                time.sleep(0.05)

        t1 = threading.Thread(target=try_acquire)
        t2 = threading.Thread(target=try_acquire)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(ok_count, 2)
        self.assertFalse(wlock_path.exists())

    def test_stale_write_lock_toctou_mock_injection(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        wlock_path = self.board.with_name(f".{self.board.name}.write.lock")
        wlock_path.write_text(
            json.dumps({"pid": 1, "created_at": time.time() - 120, "owner_token": "stale_tok"}),
            encoding="utf-8",
        )

        class InjectingWriteLock(collab_watch.WriteLock):
            def __init__(self, *a, **kw) -> None:
                super().__init__(*a, **kw)
                self.injected = False

            def _before_stale_rename_hook(self) -> None:
                if not self.injected:
                    self.injected = True
                    # 別プロセスが新しいロックに差し替えた状態を再現
                    wlock_path.write_text(
                        json.dumps(
                            {
                                "pid": 2,
                                "created_at": time.time(),
                                "owner_token": "fresh_other_tok",
                            }
                        ),
                        encoding="utf-8",
                    )

        wl = InjectingWriteLock(self.board, stale_seconds=60.0, wait_timeout=0.3)
        with self.assertRaises(collab_watch.CollabError) as ctx:
            with wl:
                pass
        self.assertEqual(ctx.exception.code, "E_LOCKED")
        # 新ロックが復帰して残っていること
        meta = json.loads(wlock_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["owner_token"], "fresh_other_tok")
        wlock_path.unlink()

    def test_residual_runner_lock_returns_e_locked_with_stop_action(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        rlock = self.board.with_name(f".{self.board.name}.runner.lock")
        rlock.write_text('{"pid": 99999}', encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "collab_watch.py"),
                "watch",
                str(self.board),
                "--agent",
                "a",
                "--on-turn",
                "b=echo hi",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("RESULT=error code=E_LOCKED", proc.stderr)
        self.assertIn("ACTION REQUIRED: STOP", proc.stderr)
        rlock.unlink()

    def test_watch_loop_read_retry_resets_and_exhausts(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        # 連続 5 回 PermissionError で E_READ_RETRY_EXHAUSTED
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("locked")):
            with self.assertRaises(collab_watch.CollabError) as ctx:
                collab_watch.watch_loop(
                    self.board,
                    my_agent="a",
                    interval=0.01,
                    timeout=5.0,
                    max_rounds=5,
                    on_turn_map={},
                )
        self.assertEqual(ctx.exception.code, "E_READ_RETRY_EXHAUSTED")

        # 2 回失敗のあと成功すればリセットされて正常終了
        real_read_text = Path.read_text
        calls = {"n": 0}

        def flaky_read(self_path: Path, *a, **kw) -> str:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError("transient")
            return real_read_text(self_path, *a, **kw)

        with mock.patch.object(Path, "read_text", flaky_read):
            rc = collab_watch.watch_loop(
                self.board,
                my_agent="a",
                interval=0.01,
                timeout=5.0,
                max_rounds=5,
                on_turn_map={},
            )
        self.assertEqual(rc, collab_watch.EXIT_MY_TURN)

    # --- 新規テスト: ステージング自動削除 + symlink lstat ---

    def test_staging_body_file_auto_deleted_and_symlink_kept(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        staging = self.board.with_name("board.body.a.md")
        staging.write_text("hello from staging", encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "collab_watch.py"),
                "pass",
                str(self.board),
                "--from",
                "a",
                "--body-file",
                str(staging),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertFalse(staging.exists())

        # symlink 判定（権限不可環境では lstat モックで検証）
        fake_sym = self.board.with_name("board.body.b.md")
        fake_sym.write_text("sym body", encoding="utf-8")
        fake_stat = mock.Mock(st_mode=stat_mod.S_IFLNK | 0o777)
        with mock.patch("os.lstat", return_value=fake_stat):
            kept = collab_watch._cleanup_staging_body_file(self.board, fake_sym)
        self.assertTrue(kept)
        self.assertTrue(fake_sym.exists())

    # --- 新規テスト: cp932 再現テスト 4 種 ---

    def test_cp932_stdout_delta_and_pass(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "テスト", "日本語議題", lang="ja")
        body_f = self.board.with_name("board.body.a.md")
        body_f.write_text("日本語の本文です — テスト", encoding="utf-8")
        p1 = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "collab_watch.py"),
                "pass",
                str(self.board),
                "--from",
                "a",
                "--body-file",
                str(body_f),
            ],
            env=_cp932_env(),
            capture_output=True,
            check=False,
        )
        self.assertEqual(p1.returncode, 0, msg=p1.stderr)
        self.assertIn(b"[collab_watch] RESULT=ok status=in_progress", p1.stdout)

        p2 = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "collab_watch.py"),
                "delta",
                str(self.board),
                "--agent",
                "b",
            ],
            env=_cp932_env(),
            capture_output=True,
            check=False,
        )
        self.assertEqual(p2.returncode, 0, msg=p2.stderr)
        self.assertIn(b"[collab_watch] RESULT=ok status=in_progress", p2.stdout)

    def test_body_file_four_encodings_and_utf16_no_bom_and_qmark_warning(self) -> None:
        sample = "hello 日本語テスト本文\n"
        cases = [
            ("utf8", sample.encode("utf-8")),
            ("utf8sig", b"\xef\xbb\xbf" + sample.encode("utf-8")),
            ("utf16bom", sample.encode("utf-16")),
            ("cp932", sample.encode("cp932")),
        ]
        with mock.patch("locale.getpreferredencoding", return_value="cp932"):
            for name, raw in cases:
                text, _, _ = collab_watch.decode_input_bytes(raw)
                self.assertEqual(text, sample, msg=f"failed for {name}")

        # BOM なし UTF-16 LE -> E_UTF16_NO_BOM
        with self.assertRaises(collab_watch.CollabError) as ctx:
            collab_watch.decode_input_bytes(sample.encode("utf-16-le"))
        self.assertEqual(ctx.exception.code, "E_UTF16_NO_BOM")

        # ASCII のみで ??? を含む場合は警告（stderr）
        b = Path(self.tmpdir.name) / "qmark.md"
        collab_watch.init_board(b, ["a", "b"], "T", "Topic")
        bf = b.with_name("qmark.body.a.md")
        bf.write_text("lost japanese ??? text", encoding="ascii")
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "collab_watch.py"),
                "pass",
                str(b),
                "--from",
                "a",
                "--body-file",
                str(bf),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("possible PowerShell $OutputEncoding=ASCII loss", proc.stderr)

    def test_guard_cp932_stdin_japanese_path_and_tool_adapters(self) -> None:
        guard_script = GUARD_SCRIPT
        jp_dir = Path(self.tmpdir.name) / "マイドライブ"
        jp_dir.mkdir()
        jp_board = jp_dir / "board.md"
        jp_board.write_text("x", encoding="utf-8")
        jp_other = jp_dir / "other.ipynb"
        jp_staging = jp_dir / "board.body.claude.md"

        # 1. ボード本体許可 (0)
        payload_ok = json.dumps(
            {"tool_name": "Edit", "tool_input": {"file_path": str(jp_board)}},
            ensure_ascii=False,
        ).encode("utf-8")
        r_ok = subprocess.run(
            [sys.executable, str(guard_script), "--board", str(jp_board)],
            input=payload_ok,
            env=_cp932_env(),
            capture_output=True,
            check=False,
        )
        self.assertEqual(r_ok.returncode, 0, msg=r_ok.stderr)

        # 2. ステージング許可 (0)
        payload_st = json.dumps(
            {"tool_name": "Write", "tool_input": {"file_path": str(jp_staging)}},
            ensure_ascii=False,
        ).encode("utf-8")
        r_st = subprocess.run(
            [sys.executable, str(guard_script), "--board", str(jp_board)],
            input=payload_st,
            env=_cp932_env(),
            capture_output=True,
            check=False,
        )
        self.assertEqual(r_st.returncode, 0, msg=r_st.stderr)

        # 3. NotebookEdit の notebook_path でボード外拒否 (2)
        payload_nb = json.dumps(
            {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": str(jp_other)}},
            ensure_ascii=False,
        ).encode("utf-8")
        r_nb = subprocess.run(
            [sys.executable, str(guard_script), "--board", str(jp_board)],
            input=payload_nb,
            env=_cp932_env(),
            capture_output=True,
            check=False,
        )
        self.assertEqual(r_nb.returncode, 2)
        self.assertIn(b"E_GUARD_BLOCKED", r_nb.stderr)
        self.assertIn(b"ACTION REQUIRED: STOP", r_nb.stderr)

        # 4. 壊れた UTF-8 バイト列 -> E_GUARD_DECODE (2)
        r_bad = subprocess.run(
            [sys.executable, str(guard_script), "--board", str(jp_board)],
            input=b"\x82\xa0\xff\xfe",
            env=_cp932_env(),
            capture_output=True,
            check=False,
        )
        self.assertEqual(r_bad.returncode, 2)
        self.assertIn(b"E_GUARD_DECODE", r_bad.stderr)

        # 5. 未知ツール -> E_GUARD_UNPARSEABLE (2)
        payload_unk = json.dumps(
            {"tool_name": "UnknownTool", "tool_input": {"file_path": str(jp_board)}}
        ).encode("utf-8")
        r_unk = subprocess.run(
            [sys.executable, str(guard_script), "--board", str(jp_board)],
            input=payload_unk,
            env=_cp932_env(),
            capture_output=True,
            check=False,
        )
        self.assertEqual(r_unk.returncode, 2)
        self.assertIn(b"E_GUARD_UNPARSEABLE", r_unk.stderr)

        # 6. ログ書込失敗でもブロック優先 + log_write_failed=1
        bad_log_dir = Path(self.tmpdir.name) / "existing_dir"
        bad_log_dir.mkdir()
        r_logfail = subprocess.run(
            [
                sys.executable,
                str(guard_script),
                "--board",
                str(jp_board),
                "--target",
                str(jp_other),
                "--log",
                str(bad_log_dir),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r_logfail.returncode, 2)
        self.assertIn("log_write_failed=1", r_logfail.stderr)
        self.assertIn("E_GUARD_BLOCKED", r_logfail.stderr)

    def test_on_turn_runner_cp932_output(self) -> None:
        collab_watch.init_board(self.board, ["el", "codex"], "T", "Topic")
        collab_watch.pass_turn(self.board, sender="el", body_text="init")
        # codex の番。cp932 バイト列を標準出力へ出すモックランナー
        py_one_liner = (
            "import sys; sys.stdout.buffer.write('日本語ランナー出力'.encode('cp932'))"
        )
        rc = collab_watch.watch_loop(
            self.board,
            my_agent="el",
            interval=0.05,
            timeout=5.0,
            max_rounds=5,
            on_turn_map={"codex": f'"{sys.executable}" -c "{py_one_liner}"'},
            explicit_encoding="cp932",
        )
        self.assertEqual(rc, collab_watch.EXIT_MY_TURN)
        self.assertIn("日本語ランナー出力", self.board.read_text(encoding="utf-8"))

    # --- 新規テスト: 全エラー経路 ASCII 純粋性・終了コード 2 ---

    def test_error_paths_exit_2_stop_action_and_ascii_only(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        cases = [
            # 手番違い
            (["pass", str(self.board), "--from", "b"], "E_TURN_MISMATCH"),
            # 見出しなし
            (["pass", str(self.board), "--from", "a", "--require-heading"], "E_HEADING_MISSING"),
            # 不正エージェント名
            (["pass", str(self.board), "--from", "エル"], "E_BAD_AGENT_NAME"),
            # ボード不在
            (["pass", str(self.board) + ".nope", "--from", "a"], "E_BOARD_NOT_FOUND"),
        ]
        for args, expected_code in cases:
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "collab_watch.py"), *args],
                env=_cp932_env(),
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 2, msg=f"args={args} stderr={proc.stderr}")
            stderr_text = proc.stderr.decode("ascii")
            stdout_text = proc.stdout.decode("ascii")
            self.assertIn(f"RESULT=error code={expected_code}", stderr_text)
            self.assertIn("DETAIL:", stderr_text)
            self.assertIn("ACTION REQUIRED: STOP", stderr_text)
            self.assertIn(f"RESULT=error code={expected_code}", stdout_text)

    # --- ブラインドレビュー対策の追加テスト ---

    def test_approve_with_body_file_and_staging_cleanup(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        st_a = self.board.with_name("board.body.a.md")
        st_a.write_text("Approved with no blockers.", encoding="utf-8")
        p1 = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "collab_watch.py"),
                "approve",
                str(self.board),
                "--from",
                "a",
                "--body-file",
                str(st_a),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p1.returncode, 0, msg=p1.stderr)
        self.assertFalse(st_a.exists())
        text = self.board.read_text(encoding="utf-8")
        self.assertIn("### Round 1 — a\n\nApproved with no blockers.", text)
        self.assertIn("approvals: [a]", text)

    def test_blocker_inside_code_fence_does_not_reset_approvals(self) -> None:
        collab_watch.init_board(self.board, ["a", "b"], "T", "Topic")
        collab_watch.approve_turn(self.board, sender="a")
        body = "Example only:\n```markdown\n- [Blocker] inside code fence\n```\nNo real blocker."
        res = collab_watch.pass_turn(self.board, sender="b", body_text=body)
        self.assertEqual(res["approvals"], "[a]")

    def test_on_turn_quotes_space_path_and_passes_delta(self) -> None:
        space_dir = Path(self.tmpdir.name) / "My Drive"
        space_dir.mkdir()
        space_board = space_dir / "board.md"
        collab_watch.init_board(space_board, ["el", "codex"], "T", "Topic")
        collab_watch.pass_turn(space_board, sender="el", body_text="first msg")
        # {board} を引数として受け取り、stdin に board_sha256= (delta) が来ることを検証
        py_cmd = (
            "import sys; data=sys.stdin.read(); "
            "assert 'board_sha256=' in data; "
            "assert sys.argv[1].endswith('board.md'); "
            "print('codex ok')"
        )
        rc = collab_watch.watch_loop(
            space_board,
            my_agent="el",
            interval=0.05,
            timeout=5.0,
            max_rounds=5,
            on_turn_map={"codex": f'"{sys.executable}" -c "{py_cmd}" {{board}}'},
        )
        self.assertEqual(rc, collab_watch.EXIT_MY_TURN)
        self.assertIn("codex ok", space_board.read_text(encoding="utf-8"))

    def test_guard_rejects_symlink_before_resolve(self) -> None:
        import importlib.util

        guard_path = GUARD_SCRIPT
        spec = importlib.util.spec_from_file_location("guard_mod", guard_path)
        assert spec and spec.loader
        guard_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard_mod)

        fake_sym = self.board.with_name("board.body.a.md")
        fake_sym.write_text("x", encoding="utf-8")
        fake_stat = mock.Mock(st_mode=stat_mod.S_IFLNK | 0o777)
        with mock.patch("os.lstat", return_value=fake_stat):
            self.assertFalse(guard_mod.is_allowed_staging_file(self.board.resolve(), fake_sym))


if __name__ == "__main__":
    unittest.main()
