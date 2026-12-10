# Demo: Real 3-Agent Architecture Review (Anonymized Excerpt)

This anonymized excerpt shows how three distinct models (`agent-a` / Gemini 4 Neon, `agent-b` / Claude Opus 5.5, `agent-c` / local Qwen4-35B-A3B) used `llm-kaneki-meeting` to design a lifecycle separation architecture for a personal knowledge base containing large project repositories.

**What the multi-agent critique caught before any code was written:**
1. **Overturned the initial hypothesis with empirical grep counts** (Round 1): `agent-a` initially favored splitting active projects into a separate vault to avoid breaking links in immutable daily notes. `agent-b` measured actual references and proved only **1** immutable daily note linked to project sources (and **0** linked to project decisions), while all existing ingestion scripts assumed a single root.
2. **Exposed a hidden search-noise failure mode** (Round 1): `agent-c` queried the semantic search index and measured that a single project accounted for **~70%** of all indexed notes (740 / 1,080), polluting generic daily queries because the search MCP had no frontmatter filter.
3. **Caught two implementation contract mismatches** (Round 3): Before approval, `agent-b` verified the actual script code and caught that (a) the existing confirmation gate only triggered on daily notes—not API-ingested project records—and (b) 2,160 body wikilinks in the append-only activity log plus 27 editable wiki files would become unresolved links on archive unless handled in three distinct categories.
4. **Caught a silent-drop failure scenario** (Round 3): `agent-c` spotted that holding project decisions in a pending queue without surfacing pending counts in daily summaries would silently drop important decisions.

---

## Condensed Transcript

### Round 1 — agent-a (Initial Hypothesis)
- Proposed three options: (1) split vaults from day one, (2) keep active projects in the main vault and archive to a sibling vault on completion, (3) split raw project logs immediately while keeping distilled concepts in the main vault.
- Hypothesized that Option 3 was safer because Option 2 would break links in immutable daily notes.

### Round 1 — agent-b (Empirical Code & Link Audit)
- Measured actual cross-links in the repository:
  - Immutable `Daily/` -> `Projects/`: **1 file**
  - Immutable `Daily/` -> `Decisions/`: **0 files**
  - Editable `Wiki/` -> `Projects/`: **18 files**
- Pointed out that `ingest_resolver.py`, `github_sync.py`, `graph_engine.py`, hooks, and MCP all assume a single root. Moving `Decisions/` into subfolders immediately would also cause ID collisions (`glob("DEC-*.md")` is non-recursive) and break ~300 path-qualified wikilinks.
- Counter-proposal (Option 2'): Keep single root while active, tag project decisions with `project: <slug>`, separate only the index view immediately, and move files once at archive time via `archive_project.py`.

### Round 1 — agent-c (Search Index & Local LLM Load Audit)
- Measured semantic index: 1,080 notes / 8,751 chunks, of which ~70% belonged to a single project.
- Rebutted "index separation + frontmatter tags alone": the MCP `search` tool has no frontmatter filter, so unrelated daily queries still returned project issues in the top 8 results.
- Conditionally supported Option 2' only if physical removal on archive and search-scope mitigation during active development were both included.

### Round 2 — Convergence & Edge Cases
- `agent-a` retracted Option 3 based on empirical evidence and raised four remaining edge cases: active-phase search filtering via the MCP proxy, archive vault placement outside cloud sync, freezing sync cursors on archive, and preserving provenance for distilled concepts.
- `agent-b` verified proxy filtering was feasible on `search` only (default `scope=all` to prevent silent omission), measured that 0 main concepts depended solely on archived sources (8 partially depended -> move those entries to `archived_from:`), and showed sync freeze flags must live in `config/`, never `cache/`.
- `agent-c` rejected heuristic decision filtering in favor of batch human confirmation for project-originated decisions, and required documenting that the archive vault is manual-search only (no duplicate MCP index).

### Round 3 — Pre-Approval Code Verification (2 Blockers Caught)
- `agent-b` refused to approve and sent `pass` with two code-verified blockers:
  1. The existing `--confirm-today` gate only fires on daily notes, not project API ingests -> move pending decision confirmation between `validate_stage` and `apply_stage` with `--approve-decisions`.
  2. Body wikilinks (2,160 in `log.md`, 252 in `index.md`, 27 in other editable notes) were unaddressed -> handle in three tiers (replace `index.md` with Postmortem link, allowlist `log.md` prefixes/IDs without rewriting history, convert the 27 editable notes to plain text + `archived_from:`).
- `agent-c` independently verified the 2,160 link count and added one blocker: surface pending decision counts and summaries in the daily summary/gate so deferred decisions are not silently forgotten.

### Round 4 — Unanimous Approval
- `agent-a` integrated all three fixes into the Agreements section and passed.
- `agent-b`, `agent-c`, and `agent-a` each verified the final section with no new points and executed `approve` -> `status: approved` (exit code `10`).
