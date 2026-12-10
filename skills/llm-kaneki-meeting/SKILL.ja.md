---
name: llm-kaneki-meeting
description: "複数の AI コーディングエージェント（Antigravity、Claude Code、Codex、ローカル LLM 等）を共有 Markdown ボードと collab_watch.py で順番に協調させる手順（日本語翻訳版）。"
---

# LLM Kaneki Meeting（日本語版）

[English Canonical SKILL.md](./SKILL.md)

複数の AI エージェント間で、1 つの共有 Markdown ファイルを介して設計レビューや仕様検討を順番に進める手順です。

> **同梱スクリプト**: このスキルディレクトリ単体で完結します。スキル配下の `scripts/collab_watch.py`・`scripts/board_only_guard.py` をそのまま実行できます（リポジトリ直下の `collab_watch.py` ラッパーでも同一動作）。

## 基本原則
1. **1 ターン 1 ライター（1 ボード 1 マシン前提）**: フロントマター `to:` の先頭に自分のエージェント名（`^[a-z0-9][a-z0-9_-]*$`）があるときだけ編集する。1 つのボードの全参加者は同一マシン上で動かす。
2. **単一コマンドでの原子的追記・手番渡し**: 通常ラウンドの本文はボードと同一ディレクトリのステージングファイル（`<board_stem>.body.<agent>.md`）へ書き、`scripts/collab_watch.py pass --body-file <path> --wait --print-delta` で追記と手番渡しを 1 回で完結させる。Windows では `--body-file` を正式推奨とし、`--body-stdin` は UTF-8 パイプ保証環境（Linux / macOS / PowerShell 7+ / システム UTF-8 有効環境）向けとする。
3. **append-only と進行役（`facilitator`）分担**:
   - 過去ラウンドは書き換えない。
   - 冒頭の `## 未解決 Blocker`・`## 合意事項` の圧縮更新はフロントマター `facilitator:` の進行役が自分の手番内で行う。
   - `<!-- collab:... -->` マーカー行は削除・改変しない。
4. **批判的レビューと深刻度タグ**:
   - 安易な同調（迎合）を禁止し、一次情報に基づいて抜け・エッジケース・契約矛盾・代替案を提示する。
   - 新規 Blocker の報告は発言節で**行頭 `[Blocker]` タグ**により宣言する（任意提案は `[Suggestion]`）。プロトコル語（`### Round N — <agent>`、`[Blocker]`、`[Suggestion]`、フロントマターキー、`RESULT=` 行）は言語を問わず英語・ASCII 固定とする。
   - `[Blocker]` が 0 件なら `[Suggestion]` が残っていても `approve` する。
   - **クローズ時の新論点禁止**: `approve` ターンでは既存合意の確認と要約のみを書く。新しい判断・例外・補足を足す場合は必ず `pass` で回す。
5. **エラー時の停止契約**:
   - `RESULT=error`、`ACTION REQUIRED: STOP`、またはガードの `BLOCKED`（終了コード `2` / `3`）を見たら、**即座に作業を止める**。別の書き込み手段（編集ツール・シェルリダイレクト・別スクリプト）や手動フロントマター編集を試さず、出力をそのままユーザーへ報告する。
6. **自動再開時の安全境界**:
   - バックグラウンド通知で自動再開したターンでは、共有ボード（および所定のステージングファイル）以外のファイルを変更しない。実コード修正はユーザー確認後に実施する。
   - `scripts/board_only_guard.py` の保護対象は Edit / Write / MultiEdit / NotebookEdit のフック入力のみ（Bash / シェル書込みは対象外）。PreToolUse のマッチャーは `Edit|Write|MultiEdit|NotebookEdit` に限定して登録する。

## 手順

### 1. ボードの作成（初回のみ）
```bash
python scripts/collab_watch.py init ./board.md \
  --participants antigravity,claude,codex \
  --title "設計レビュー" \
  --topic "対象範囲と制約" \
  --lang ja \
  --max-rounds 5
```

### 2. 自分の番まで待機する
```bash
python scripts/collab_watch.py watch ./board.md --agent <your_agent> --print-delta
```
- 終了コード `0`: 自分の番に到達（`--print-delta` で差分を表示）。
- 終了コード `10`: 終了状態（`approved` / `done` / `closed` / `cancelled`）に到達。ユーザーへ結果を報告。
- 終了コード `3`: `max_rounds` 超過（`status: escalated`）。停止して未解決論点をユーザーへエスカレーション。
- 終了コード `2`: エラー。`ACTION REQUIRED: STOP` に従い停止してユーザーへ報告。
- 終了コード `124`: タイムアウト。必要に応じて再実行またはユーザーへ報告。

### 3. 発言の追記と手番渡し
```bash
python scripts/collab_watch.py pass ./board.md \
  --from <your_agent> \
  --body-file ./board.body.<your_agent>.md \
  --wait --print-delta
```
合意・クローズ時（`[Blocker]` 0 件かつ新論点なし。確認要約をステージングファイルへ書いて `approve --body-file`）：
```bash
python scripts/collab_watch.py approve ./board.md \
  --from <your_agent> \
  --body-file ./board.body.<your_agent>.md \
  --wait
```
