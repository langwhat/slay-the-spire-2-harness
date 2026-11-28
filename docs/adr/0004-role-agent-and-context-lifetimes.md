# Role agent and context lifetimes

Each role agent owns its context outright; the context has no task or lifecycle of its own. The lifetimes are:

- **Run agent and context: one native act.** A confirmed act change replaces the Run agent and its context with a fresh one starting from current public state, the strategy notes, and the act's guidance. Boss reward completion does not end the act. Within an act, Run keeps one append-only conversation across map nodes so stable definitions, mechanisms, and prefix caches are reused, while changed sections, notes, guidance, and battle evidence append incrementally. Capacity compaction handles long acts.
- **Deck agent and context: one native act.** Lazily created on the act's first card reward or card-adding selection and reset alongside Run only on a confirmed act change. Deck plans all visible card reward groups in the current node jointly; execution resolves them sequentially with per-group live re-validation. Across map nodes within the same act, Deck keeps one append-only conversation so its system prompt, act Boss/Elite mechanisms, stable definitions, and supplementary documents remain in the cached prefix, while fresh node `location`/`progress`/`choice` references and changed deck, statistics, relics, potions, route plan, notes, and battle evidence append incrementally. Capacity compaction bounds long acts.
- **Combat agent and context: one battle**, through its review and handoff. A terminal battle ends the run with no review.

Keeping Run and Deck contexts across nodes in an act preserves prefix cache reuse and avoids resending full act baselines at every room, while capping growth at act boundaries and via capacity compaction. Archives record these policies as `run_context_policy=act_local_v1` and `deck_context_policy=act_local_v1` (older archives omitting `deck_context_policy` default to `node_local_v1` and replay identically).

Strategy notes belong to the run session and outlive every agent. Pending combat handoffs and node reward progress belong to orchestration.
