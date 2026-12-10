import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import collab_watch  # noqa: E402


class CollabWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.board = Path(self.tmpdir.name) / "board.md"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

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
        lock_file = self.board.with_name(f".{self.board.name}.lock")
        self.assertFalse(lock_file.exists())

    def test_cli_pass_wait_with_on_turn_mock(self) -> None:
        collab_watch.init_board(self.board, ["el", "codex"], "T", "Topic")
        collab_watch.update_frontmatter_and_body(
            self.board, {}, append_section="### Round 1 — el\nInitial"
        )
        cmd = [
            sys.executable,
            str(REPO_ROOT / "collab_watch.py"),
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
        self.assertIn("### Round 1 — codex\nCodex opinion", body)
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

        # Passing with a new caveat resets approvals
        r2 = collab_watch.pass_turn(self.board, sender="el-claude")
        self.assertEqual(r2["round"], "2")
        self.assertEqual(r2["to"], "[el-gemini, el-claude]")
        fm_lines, _ = collab_watch.split_frontmatter(self.board.read_text(encoding="utf-8"))
        self.assertEqual(collab_watch.parse_frontmatter_lines(fm_lines)["approvals"], "[]")

        # Now both approve -> auto-closes to approved
        r3 = collab_watch.approve_turn(self.board, sender="el-gemini")
        self.assertEqual(r3["status"], "in_progress")
        r4 = collab_watch.approve_turn(self.board, sender="el-claude")
        self.assertEqual(r4["status"], "approved")
        self.assertEqual(r4["to"], "[]")

    def test_board_only_guard_blocks_and_logs(self) -> None:
        guard_script = REPO_ROOT / "examples" / "board_only_guard.py"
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
        self.assertTrue(log_file.exists())
        self.assertIn("blocked_write_outside_board", log_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
