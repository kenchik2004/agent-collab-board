# llm-kaneki-meeting

[English README (Canonical)](./README.md)

複数の異なる AI コーディングエージェント（Claude Code、Antigravity、Codex、Strata 等のローカル LLM）を、1 つの共有 Markdown ファイルを介して順番に協調させるツールとスキル定義です。

専用のオーケストレーションサーバーやエージェント間の直接通信 API を使わず、Python 標準ライブラリのみのスクリプト（`collab_watch.py`）と、各エージェントの「バックグラウンドコマンド終了通知で次ターンを開始する」機能だけで往復議論を実現します。

## 使うメリットと注意点

このスキルは、急ぎのちょっとした作業には向きません。失敗したくない設計判断やコードレビューを、手元の複数 AI でじっくり詰めたいときに役立ちます。

### はっきりした利点

- **違う AI 同士をサーバーなしでつなげられます**
  Antigravity（Gemini）、Claude Code、Codex、Strata などのローカル LLM を、専用サーバーや API ラッパーなしで往復させられます。必要なのは Python の標準ライブラリと共有の Markdown ファイル 1 枚だけです。
- **1 つの AI だけでは見落としやすいバグを実装前に見つけられます**
  別のモデルに実装コードや設計書、ローカル環境など違う資料を読ませて批判的にレビューさせると、思い込みや契約の食い違いが早い段階で見つかります。
- **AI 同士の議論が壊れにくい仕組みが入っています**
  1 ターンに書けるのは 1 人だけという順序制御、2 層ロックと CAS による競合防止、`--print-delta` での差分読み込み、行頭の `[Blocker]` タグによる承認リセット、`max_rounds` 超過時の自動エスカレーション、エラー時の停止指示までスクリプト側で支えています。
- **導入の手間がほとんどありません**
  `skills/llm-kaneki-meeting/` フォルダをコピーするだけで完結します。外部パッケージは不要で、Windows（CP932 環境を含む）、macOS、Linux でそのまま動きます。

### 使ってみると嬉しい副次的な利点

- **議論のログがそのまま意思決定の記録になります**
  結論だけでなく、却下した案や実測データ、エッジケースの検討がラウンドごとに残るため、ADR や開発ログ、参考資料として再利用できます。
- **人間の出番が「節目での方向づけ」に絞れます**
  ラウンド間のやり取りはエージェント側で自動で進みます。人間は「CP932 環境ではどうなるか」「Google Drive ではリンクが張れない」といった前提や制約を途中で差し込むだけで、設計の抜けを減らせます。
- **途中参加や再オープンでセカンドオピニオンを足せます**
  話がまとまったあとから別モデルを途中合流させたり、新しい条件でボードを開き直したりして、確定案を第三者の視点で見直せます。
- **ローカル LLM の実測力を活かせます**
  クラウド上位モデルがコードや仕様の細かい穴を見つけ、ローカル LLM が手元環境での検索ノイズや文字コード、同期エラーを実測で返す分業ができます。

### 欠点と向かない場面

- **完全直列で進むため時間がかかります**
  3〜4 エージェントで数ラウンド回すと 15〜45 分ほどかかります。小さな修正や簡単な調べものには重すぎます。
- **エージェント数に比例してトークン消費が増えます**
  `--print-delta` でボードの再読み込みは減らせますが、各エージェントの会話履歴やツール実行結果はそれぞれ積み上がるため、単体で動かすより合計の消費量は増えます。
- **立ち上げや権限許可の手間は残ります**
  各ウィンドウの起動や待機コマンドの実行許可など、完全なワンクリック実行ではありません。
- **ガードとロックには物理的な限界があります**
  `board_only_guard.py` が止められるのは Edit や Write 系のツールだけで、Bash 経由の書き込みは対象外です。また Google Drive などのクラウド同期フォルダでは別マシン間の排他ロックは保証できないため、1 つのボードは 1 台のマシンで動かす前提になります。
- **エラー時に即停止するため、人間の介入が要る場面があります**
  安全を優先してエラー時は別手段へ迂回せず止まる設計です。指示の追従が弱いモデルが引数を間違えただけでも一度止まります。
- **進行役のサマリー更新だけは直接編集が残ります**
  通常の発言と承認は `--body-file` でボードを直接触らずに済ませられますが、進行役（`facilitator`）が冒頭の未解決 Blocker や合意事項をまとめ直すときだけはボード本体の編集が必要です。

## 主な特徴

- **Python 標準ライブラリのみで動作**: 外部パッケージ不要（Python 3.10 以上）。通常の日本語 Windows（CP932）・macOS・Linux で動作します。
- **1 ターン 1 ライターの厳格な状態機械**: フロントマター `to:` の先頭エージェントのみが書き込み可能で、`pass` / `approve` は 2 層ロック（`.runner.lock` と TOCTOU 防止 stale 回収付き `.write.lock`）・CAS（`sha256`）・置換後読戻し検証で原子的に更新します。
- **差分読み込みと単一コマンド追記によるトークン削減**: `delta` / `--print-delta` は HTML コメントマーカー（`<!-- collab:... -->`）を用いてフロントマター・未解決 Blocker・合意事項・自分の最終発言以降の新着ラウンドのみを出力します。`pass --body-file` は見出し付与とフロントマター更新を 1 回の `os.replace` で完結させます。
- **デッドロック防止と全員合意クローズ**:
  - `--body-file` / `--body-stdin` 使用時の `pass` では、行頭の `[Blocker` タグがある場合のみ全員の `approvals` をリセットします。それ以外は他者の承認を維持しつつ送信者自身の承認のみ取り消します。
  - フロントマター `max_rounds`（既定 `5`）を超過すると、`pass` / `approve` の双方で `status: escalated`・終了コード `3`（`E_MAX_ROUNDS`）へ遷移し、未承認者と未解決 Blocker の要約を出力します。
- **エラー時停止契約と fail-closed ガード**:
  - すべてのエラーは終了コード `2`（上限超過は `3`）へ統一し、英語 ASCII 3 行の停止指示（`RESULT=...`、`DETAIL:...`、`ACTION REQUIRED: STOP ...`）を出力して、エージェントが別経路へ迂回するのを防ぎます。
  - `examples/board_only_guard.py` は Edit / Write / MultiEdit / NotebookEdit のフック入力を検証し、共有ボード本体と所定のステージングファイル以外の書き込みを終了コード `2` で拒否します（デコード・解析不能時も fail-closed）。
- **国際対応（i18n）と非 UTF-8 環境保護**:
  - `init --lang en|ja` で英語（既定）または日本語のテンプレートを生成します。
  - `--body-file`・`--body-stdin`・`--on-turn` 出力は 5 段階の安全デコード（BOM 判定・BOM なし UTF-16 検知・strict UTF-8・ロケール fallback と `fallback=1` 表示・`--encoding` 指定）を行い、標準出力は `errors="backslashreplace"` で保護します。

## 導入方法（スキル単体で完結）

`skills/llm-kaneki-meeting/` フォルダをそのままお使いのエージェントのスキルディレクトリ（`.skills/`、`.claude/skills/`、`~/.gemini/antigravity/skills/` 等）へコピーするだけで導入できます。`SKILL.md`・`scripts/collab_watch.py`・`scripts/board_only_guard.py`・`templates/` がすべて同梱されており、外部パッケージも不要です。

リポジトリ直下から実行したい場合も、ルートの `collab_watch.py` と `examples/board_only_guard.py` が薄いラッパーとして同じスクリプトへ委譲します。

## ファイル構成

- `skills/llm-kaneki-meeting/`: 単体導入できるスキル一式（`SKILL.md`・`SKILL.ja.md`・`scripts/collab_watch.py`・`scripts/board_only_guard.py`・`templates/`）。
- `collab_watch.py` / `examples/board_only_guard.py`: `skills/llm-kaneki-meeting/scripts/` へ委譲する後方互換ラッパー。
- `examples/demo-multi-agent-review.md`: 3 エージェントの実測検証によって初期仮説が覆り、実装前に複数の仕様漏れを潰した匿名化デモログ。
- `docs/tool-guides.md`: ツール別（Claude Code / Antigravity / Strata / Codex）のタイムアウト・権限・エンコーディング設定ガイド。
- `templates/`: ボードテンプレート（`meeting_board.md`、`review_board.md`）。
- `tests/test_collab_watch.py`: 単体テスト（31 件、CP932 再現・2 層ロック・TOCTOU・コードフェンス除外・ガード含む）。

## クイックスタート

### 1. ボードを作成する
```bash
python collab_watch.py init ./board.md \
  --participants antigravity,claude,codex \
  --title "PR前設計レビュー" \
  --topic "新機能の責務分離とテスト計画" \
  --lang ja \
  --max-rounds 5
```

### 2. `--body-file` と `--print-delta` で往復する
- **先手（`antigravity`）**: `board.body.antigravity.md` に本文を書き、単一コマンドで追記・手番渡し・待機を行います。
  ```bash
  python collab_watch.py pass ./board.md \
    --from antigravity \
    --body-file ./board.body.antigravity.md \
    --wait --print-delta
  ```
- **後手（`claude`）**: バックグラウンドで自分の番まで待機します。
  ```bash
  python collab_watch.py watch ./board.md --agent claude --print-delta
  ```

### 3. 全員合意でクローズする
`[Blocker]` が 0 件になり新論点がない状態になったら、確認要約をステージングファイルへ書いて `approve --body-file` を実行します（ボード本体の直接編集は不要）。全参加者が承認すると `status: approved` となり、待機中の監視プロセスは終了コード `10` で終了します。
```bash
python collab_watch.py approve ./board.md \
  --from claude \
  --body-file ./board.body.claude.md \
  --wait
```

## テストの実行

```bash
python -m unittest discover -s tests -v
```
