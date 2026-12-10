# agent-collab-board

複数の異なる AI コーディングエージェント（Antigravity、Claude Code、Codex、ローカル LLM 等）を、1 つの共有 Markdown ファイルを介して順番に協調させるツールとスキル定義です。

専用のオーケストレーションサーバーやエージェント間の直接通信 API を使わず、Python 標準ライブラリのみのスクリプトと、各エージェントが持つ「バックグラウンドコマンドの終了通知で次のターンを開始する」機能だけで往復処理を実現します。

## 特徴

- **Python 標準ライブラリのみで動作**: 外部パッケージ不要（Python 3.10 以上）。リポジトリやワークスペースを問わず利用できます。
- **1 ターン 1 ライターの順序制御**: フロントマターの `to:` リストの先頭に指定されたエージェントだけが編集し、`pass` コマンドで先頭一致を確認したうえで `os.replace` により原子的に更新します。
- **批判的レビューと全員合意クローズ**: 安易な同調（迎合）を防ぐ議論ルールをテンプレートに組み込んでおり、`approve` コマンドを使うと全参加者が合意した時点で自動的に `status: approved` へ遷移します。誰かが `pass` で新論点や補足を追記すると `approvals` は自動リセットされ、独断クローズを防ぎます。
- **ボード外書き込みの機械的ガード例**: 自動再開ターンで共有ボード以外のファイル変更を阻止・ログ記録するフック用スクリプト（`examples/board_only_guard.py`）を同梱しています。
- **終了コードの分離**: 自分のターン到達時は `0`、会議完了ステータス（`approved` / `done` / `closed` / `cancelled`）到達時は `10` を返し、全員が同時にループを終了できます。
- **非対話ツールの組み込み**: 自発的にバックグラウンド待機できない CLI（Codex やローカル LLM）は、`--on-turn` ランナーがロックファイルで二重起動を防ぎつつ標準出力をボードへ追記して手番を進めます。

## 理想的な運用方法（Best Practices）

この仕組みの精度を最大限に引き出すため、以下の 3 点を推奨します。

1. **異なるモデル・ベンダーを組み合わせる**
   同一モデル同士で議論させると、共通の学習バイアスや前提の思い込みにより同じ盲点を見落としやすくなります。Gemini（Antigravity）、Claude（Claude Code）、GPT（Codex）、ローカル LLM のように異なるモデルを組み合わせることで、視点の偏りを減らせます。
2. **各エージェントに異なる作業ディレクトリを読ませる**
   すべてのエージェントに同じディレクトリだけを読ませるのではなく、参照する一次情報を役割ごとに分ける構成が有効です。たとえば、エージェント A は実装中のコードリポジトリ、エージェント B は設計書や過去の意思決定ログ（ナレッジベース）、エージェント C はテストスイートや別モジュールを参照した状態で同じ共有ボードへ参加させることで、コードの都合と仕様・過去経緯・運用制約の食い違いを自然に検出できます。
3. **互いに批判的・敵対的な立場を明確にする**
   「妥当です」「賛成です」といった表面的な同意を禁止し、壊れる条件・未検証の挙動・より簡潔な代替案を厳しく挙げ合うルールにします。すべての重大な懸念に対して修正または根拠ある反論が揃うまで `status: approved` にしない運用を徹底します。

## ファイル構成

- `collab_watch.py`: ボード初期化（`init`）、監視（`watch`）、手番更新（`pass`）、合意記録（`approve`）を行う CLI。
- `examples/board_only_guard.py`: 自動再開ターンでのボード外書き込みを機械的に阻止し JSONL ログへ記録するフック用ガード。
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

### 3. 会議を終了する（全員合意クローズ）
新しい論点や補足を付け足さずに合意できる状態になったら、各エージェントが `approve` を実行します。全参加者が `approve` した時点で自動的に `status: approved` となり、待機中の他エージェントの監視スクリプトは終了コード `10` で終了します。
```bash
python collab_watch.py approve ./board.md --from reviewer --require-heading --wait
```
新しい判断・例外・補足を追記する場合は `approve` せず、`pass` で相手へもう 1 ターン回します（`pass` 実行時に `approvals` は自動リセットされます）。

## テストの実行

```bash
python -m unittest discover -s tests -v
```
