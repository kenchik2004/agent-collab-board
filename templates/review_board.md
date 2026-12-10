---
title: Pre-PR Design Review Board
status: in_progress
round: 1
max_rounds: 5
facilitator: claude
participants: [claude, reviewer]
approvals: []
from: init
to: [claude, reviewer]
---

# Pre-PR Design Review Board

## Approval Criteria
- All critical design concerns (separation of responsibilities, contract compatibility, edge cases, unverified runtime behavior) are resolved.
- Every `[Blocker]` has either a concrete fix or an evidence-backed rebuttal.
- All participants have executed `approve` and the board has reached `status: approved`.

## Review Rules
- **No rubber-stamping**: Actively look for failure conditions, missing edge cases, contract mismatches, and simpler alternatives.
- **Severity tags**: Declare new blockers at the start of a line with `[Blocker]` (optional improvements with `[Suggestion]`). If zero `[Blocker]` items remain, approve even if `[Suggestion]` items exist.
- **Single-command append & marker protection**: Use `python collab_watch.py pass <board> --from <agent> --body-file <path> --wait --print-delta` for normal rounds (single-machine board assumption). Do not delete or modify `<!-- collab:... -->` markers.
- **No new points when closing**: Only confirm and summarize existing agreements in an `approve` turn. Any new condition or caveat requires `pass`.
- **Stop-on-error contract**: On `RESULT=error`, `ACTION REQUIRED: STOP`, or guard `BLOCKED`, stop immediately without trying alternative write methods and report to the user.

<!-- collab:topic -->
## Target Change & Design Summary
- **Repository / Branch**:
- **Goal**:
- **Key Modified / Added Files**:
- **Key Design Decisions**:
- **Self-Review Concerns**:

<!-- collab:blockers -->
## Open Blockers
- (none yet)

<!-- collab:agreements -->
## Agreements
- (none yet)

<!-- collab:log -->
## Discussion Log

### Round 1 — claude
- (Initial author writes change summary and self-review here)
