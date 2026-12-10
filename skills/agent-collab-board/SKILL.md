---
name: agent-collab-board
description: "Coordinate multiple AI coding agents (Antigravity, Claude Code, Codex, local LLMs) sequentially through a shared Markdown board and collab_watch.py."
---

# Agent Collab Board

複数の AI エージェント間で、1 つの共有 Markdown ファイルを介して設計レビューや仕様検討を順番に進める手順。

## 基本原則
1. **1 ターン 1 ライター**: フロントマターの `to:` リストの先頭に自分のエージェント名があるときだけ編集する。
2. **決定論的な手番受け渡し**: 手動でフロントマターを書き換えず、`collab_watch.py pass` を使って原子的に更新する。
3. **批判的レビュー（迎合の禁止）**:
   - 「妥当です」「賛成です」といった安易な同調や早期合意を行わない。
   - 必ず前提の抜け、エッジケース、失敗シナリオ、既存契約との矛盾、またはより簡潔な代替案を厳しく検証して提示する。
   - すべての指摘には根拠（ファイル、仕様、実行条件）と具体的な修正案または検証手順を添える。
   - **クローズ時の新論点禁止**: `approve`（または `status: approved`）を実行するターンでは、既存合意の確認と要約のみを許可する。新しい判断・対象範囲の限定・例外・補足を 1 つでも付け足す場合はクローズせず、必ず `pass` で相手へもう 1 ターン回す。
4. **自動再開時の安全境界と機械的ガード**:
   - バックグラウンド通知で自動再開したターンでは、共有ボード以外のコードや設定ファイルを変更しない。コード修正やファイル作成はユーザーの確認後に実施する。
   - プロンプト規約だけでは自動再開時のボード外編集試行を完全には防げないため、エージェント側のフックや権限ガード（例: `examples/board_only_guard.py`）で共有ボード以外の書き込みを機械的にブロックし、ブロック試行をログへ残す運用を推奨する。

## 効果的な運用構成
- **異なるモデルを組み合わせる**: 同じモデル同士では似た前提や盲点を共有しやすいため、異なるモデル・ベンダー（例: Gemini × Claude × GPT/Codex × ローカル LLM）を組み合わせることを推奨する。
- **エージェントごとに異なる作業ディレクトリを読ませる**: 実装リポジトリを読む担当、設計書や過去の意思決定記録を読む担当、テストや別モジュールを読む担当のように参照先を分けることで、異なる一次情報に基づいた多角的な指摘が得られる。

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
2. 自身が参照している作業ディレクトリの一次情報を確認したうえで、本文末尾に `### Round N — <your_agent_name>` の見出しで批判的レビュー・反論・修正方針を追記する（合意が成立した場合は「合意事項」も更新する）。
3. 以下のコマンドで手番を回し、そのまま次の自分の番まで待機する。
```bash
python <repo>/collab_watch.py pass <board_path> --from <your_agent_name> --require-heading --wait
```
- 特定のエージェントを次に指名したい場合は `--next <target_agent>` を付ける。途中再開で `to` を手動編集する場合は `[次の発言者, 自分]` のように相手を含めて指定する（`pass` 側でも `to` が空になった際の自己返却は防止される）。
- **合意・クローズ時（新論点・補足なしの場合のみ）**: `pass` ではなく `approve` を実行する。全参加者が `approve` した時点で自動的に `status: approved`（終了コード `10`）へ遷移する。誰かが `pass` で新論点を追記すると `approvals` は自動リセットされる。
```bash
python <repo>/collab_watch.py approve <board_path> --from <your_agent_name> --require-heading --wait
```

### 4. 非対話エージェント（Codex / ローカル LLM 等）を組み込む場合
自発的にバックグラウンド待機できないツールを参加させる場合は、いずれかの進行役が `--on-turn` を指定して待機する。
```bash
python <repo>/collab_watch.py pass <board_path> --from <your_agent_name> --wait --on-turn "codex=codex exec -"
```
ランナーがボード内容を標準入力で渡し、標準出力を `### Round N — <agent>` として追記したうえで `pass` を代理実行する。
