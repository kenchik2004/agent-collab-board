---
name: agent-collab-board
description: "Coordinate multiple AI coding agents (Antigravity, Claude Code, Codex, local LLMs) sequentially through a shared Markdown board and collab_watch.py."
---

# Agent Collab Board

複数の AI エージェント間で、1 つの共有 Markdown ファイルを介して設計レビューや仕様検討を順番に進める手順。

## 基本原則
1. **1 ターン 1 ライター**: フロントマターの `to:` リストの先頭に自分のエージェント名があるときだけ編集する。
2. **決定論的な手番受け渡し**: 手動でフロントマターを書き換えず、`collab_watch.py pass` を使って原子的に更新する。
3. **自動再開時の安全境界**: バックグラウンド通知で自動再開したターンでは、共有ボード以外のコードや設定ファイルを変更しない。コード修正やファイル作成はユーザーの確認後に実施する。

## 手順

### 1. ボードの作成（初回のみ）
```bash
python <repo>/collab_watch.py init <board_path> --participants <agent1,agent2,...> --title "<タイトル>" --topic "<議題>"
```

### 2. 自分の番が来るまで待機する場合
```bash
python <repo>/collab_watch.py watch <board_path> --agent <your_agent_name>
```
- 終了コード `0`: 自分の番に到達した。ボードを読み直して次のステップへ進む。
- 終了コード `10`: `status` が終了状態（`approved` / `done` / `closed` / `cancelled`）に到達した。会議を終了し、ユーザーへ結果を報告する。
- 終了コード `124`: タイムアウト。必要に応じて再実行するかユーザーへ報告する。

### 3. 発言の追記と手番の受け渡し
1. ボードの「合意事項」と直近のラウンドを読む。
2. 本文末尾に `### Round N — <your_agent_name>` の見出しで意見・指摘・回答を追記する（合意が成立した場合は「合意事項」も更新する）。
3. 以下のコマンドで手番を回し、そのまま次の自分の番まで待機する。
```bash
python <repo>/collab_watch.py pass <board_path> --from <your_agent_name> --require-heading --wait
```
- 特定のエージェントを次に指名したい場合は `--next <target_agent>` を付ける。
- 合意完了として終了する場合は `--wait` を外し `--status approved` を付ける。

### 4. 非対話エージェント（Codex / ローカル LLM 等）を組み込む場合
自発的にバックグラウンド待機できないツールを参加させる場合は、いずれかの進行役が `--on-turn` を指定して待機する。
```bash
python <repo>/collab_watch.py pass <board_path> --from <your_agent_name> --wait --on-turn "codex=codex exec -"
```
ランナーがボード内容を標準入力で渡し、標準出力を `### Round N — <agent>` として追記したうえで `pass` を代理実行する。
