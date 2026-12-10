# agent-collab-board

複数の異なる AI コーディングエージェント（Antigravity、Claude Code、Codex、ローカル LLM 等）を、1 つの共有 Markdown ファイルを介して順番に協調させるツールとスキル定義です。

専用のオーケストレーションサーバーやエージェント間の直接通信 API を使わず、Python 標準ライブラリのみのスクリプトと、各エージェントが持つ「バックグラウンドコマンドの終了通知で次のターンを開始する」機能だけで往復処理を実現します。

## 特徴

- **Python 標準ライブラリのみで動作**: 外部パッケージ不要（Python 3.10 以上）。リポジトリやワークスペースを問わず利用できます。
- **1 ターン 1 ライターの順序制御**: フロントマターの `to:` リストの先頭に指定されたエージェントだけが編集し、`pass` コマンドで先頭一致を確認したうえで `os.replace` により原子的に更新します。
- **終了コードの分離**: 自分のターン到達時は `0`、会議完了ステータス（`approved` / `done` / `closed` / `cancelled`）到達時は `10` を返し、全員が同時にループを終了できます。
- **非対話ツールの組み込み**: 自発的にバックグラウンド待機できない CLI（Codex やローカル LLM）は、`--on-turn` ランナーがロックファイルで二重起動を防ぎつつ標準出力をボードへ追記して手番を進めます。

## ファイル構成

- `collab_watch.py`: ボード初期化（`init`）、監視（`watch`）、手番更新（`pass`）を行う CLI。
- `templates/`: PR 設計レビュー用（`review_board.md`）と多人数会議用（`meeting_board.md`）のテンプレート。
- `skills/agent-collab-board/SKILL.md`: エージェントに手順を読み込ませるためのスキル定義。
- `tests/`: 単体テスト（`unittest`）。

## クイックスタート

### 1. ボードを作成する
```bash
python collab_watch.py init ./board.md --participants claude,codex,reviewer --title "PR前設計レビュー" --topic "新機能の責務分離とテスト計画"
```

### 2. 各エージェントで監視または作業を行う

- **先手（`claude`）**: ボードに `### Round 1 — claude` を追記した後、次を実行して待機します。
  ```bash
  python collab_watch.py pass ./board.md --from claude --require-heading --wait
  ```
- **後手（`reviewer`）**: 自分の番までバックグラウンドで待機します。
  ```bash
  python collab_watch.py watch ./board.md --agent reviewer
  ```
- **非対話ツール（`codex`）を自動実行に含める場合**: いずれかの待機側が `--on-turn` を付けます。
  ```bash
  python collab_watch.py watch ./board.md --agent reviewer --on-turn "codex=codex exec -"
  ```

### 3. 会議を終了する
合意に達した担当者が `--status approved` を付けて手番を終了します。
```bash
python collab_watch.py pass ./board.md --from reviewer --require-heading --status approved
```
待機中の他エージェントの監視スクリプトは終了コード `10` で終了します。

## テストの実行

```bash
python -m unittest discover -s tests -v
```
