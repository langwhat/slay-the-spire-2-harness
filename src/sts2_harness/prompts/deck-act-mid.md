## Stage threshold: middle acts

Hands already hold chosen cards, normal fights hit hard early, and the deck needs fast core arrival plus coherent growth and mitigation for Elites and the Act Boss.

- Default toward skipping once a core and basic survival roles are in place: check `deck_stats.first_pass_turns`, `cycle_turns`, `non_circulating`, `run_added`, and cards at `observed_plays: 0` before expanding the draw pool further.
- Take a card when it clearly raises Boss ceiling or opening reliability: cheap scaling Powers, sustained defense engines, or decisive damage multipliers (or a decisive secondary scaling pivot if primary scaling is still absent—weighing real endgame scaling carefully before skipping it merely to keep drawing a modest single-card finisher faster), high-velocity 0-cost tempo/mitigation/cycle cantrips, true net draw, unconditional fetch, reliable energy, Status cleaners, or high-rate peak-mitigation and multi-enemy fixes that current hands miss.
- Lean strongly toward skipping mediocre 1-cost flat fillers, flat attacks that no longer shorten fights (especially duplicate copies of Act-1 flat transition attacks), paid zero-net-draw filters, slow side-engines, and extra 2+ cost cards or Powers when `high_cost_circulating` or `high_cost_powers` is elevated without matching energy or acceleration.
