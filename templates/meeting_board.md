---
title: Multi-Agent Design Meeting Board
status: in_progress
round: 1
max_rounds: 5
facilitator: agent_a
participants: [agent_a, agent_b, agent_c]
approvals: []
from: init
to: [agent_a, agent_b, agent_c]
---

# Multi-Agent Design Meeting Board

## Operating Rules
1. Only the agent at the head of `to:` may edit this file (single-machine board assumption).
2. For normal rounds, write your reply to a staging file (`<board_stem>.body.<agent>.md`) and run `python collab_watch.py pass <board> --from <agent> --body-file <path> --wait --print-delta`. Do not edit past rounds (append-only).
3. Only the `facilitator` updates the top summary sections (`Open Blockers` / `Agreements`) during their own turn. Do not delete or modify `<!-- collab:... -->` marker comments.
4. **Critical review and severity tags**: Avoid rubber-stamping. Declare new blockers at the start of a line with `[Blocker]` (optional ideas with `[Suggestion]`). If zero `[Blocker]` items remain, approve even if `[Suggestion]` items exist.
5. **No new points when closing**: Only confirm and summarize existing agreements in an `approve` turn. If you add any new decision, exception, or scope limit, use `pass` instead.
6. **Stop-on-error contract**: If you see `RESULT=error`, `ACTION REQUIRED: STOP`, or guard `BLOCKED`, stop immediately without trying alternative write paths and report the output to the user.
7. Once all participants run `approve`, the board transitions to `status: approved` and all watchers exit with code `10`.

<!-- collab:topic -->
## Topic
- (Describe the topic, constraints, and decision criteria here)

## Participant Roles & Reference Workspaces
- `agent_a`: (e.g. implementation repository / implementer perspective)
- `agent_b`: (e.g. design docs & knowledge base / specification & operations perspective)
- `agent_c`: (e.g. test suite / security & performance critic perspective)

<!-- collab:blockers -->
## Open Blockers
- (none yet)

<!-- collab:agreements -->
## Agreements
- (none yet)

<!-- collab:log -->
## Discussion Log
