---
title: マルチエージェント会議ボード
status: in_progress
round: 1
participants: [agent_a, agent_b, agent_c]
from: init
to: [agent_a, agent_b, agent_c]
---

# マルチエージェント会議ボード

## 運用ルール
1. `to:` リストの先頭にあるエージェントのみがこのファイルを編集する。
2. 自分の発言を `### Round N — <agent>` として追記した後、`collab_watch.py pass` で手番を回す。
3. 結論が出たら `status: approved`（または `done`）へ更新し、全参加者の待機を終了する。

## 議題
- （ここに議題・前提・確認したい観点を記入）

## 合意事項（暫定）
- （合意した事項をここにまとめる）

## 議論ログ
