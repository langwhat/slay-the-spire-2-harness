## Making the card choice

Compare all available reward groups together—the full feasible joint plan, its strongest subsets, and skipping all groups—and default toward skipping any addition that fails to beat keeping the current deck thinner.

Before calling `run_deck_choice`, check in order:

1. **Main gap** (from `deck`, `deck_stats`, `fights`, and upcoming rooms/Bosses before reading candidates): urgent early frontload or multi-target reach, missing Boss growth or secondary scaling pivot, slow Cycle 1 or reshuffles (`first_pass_turns`, `cycle_turns`, `non_circulating`, `basic_cards`, `run_added`), cost-heavy hands (`high_cost_circulating`, `observed_plays: 0`), or short peak-turn mitigation?
2. **Marginal draw-pool test**: Does adding it clearly beat skipping on core arrival, Boss ceiling, or peak survival across remaining fights—by forming or multiplying a real core (including needed cheap scaling Powers while opening setup remains affordable), adding high-velocity 0-cost utility/cycle cantrips, true net draw, unconditional fetch, or reliable energy, or directly fixing step 1's gap?
3. **Weak grounds for taking** — lean toward `skip` when the case rests mainly on:
   - Merely beating basic starters once early survival is covered, adding mediocre 1-cost flat filler, repeating a single-job role already reliably covered by stronger owned cards, or conditional synergy slowing your strongest owned anchor;
   - Generic attack buffs, minor relic counters/triggers, one secondary card's conditional bonus, or plain exhaust/discard fodder;
   - Answering deck bloat or starters with middling draw, paid zero-net-draw filters, or redundant defense;
   - Duplicating a binary/first-time Power, self-limiting utility, or unbacked 2+ cost setup card, starting a bulky conflicting side-engine once a core exists, or adding zero-immediate-impact early energy/setup cards or low-impact 0-cost fillers without draw support;
   - Expanding an already large deck (around 30–35+ cards or high `first_pass_turns`) with marginal cards that delay core arrival in back-to-back final Bosses—raise the skip bar sharply unless the card accelerates arrival (true net draw, fetch, 0-cost cycle) or closes a missing Boss ceiling.
