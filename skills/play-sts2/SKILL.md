---
name: play-sts2
description: Play Slay the Spire 2 through a running STS2 Harness external HTTP backend, using a compact minimal-delta CLI helper with deterministic auto-advance.
---

Connect to the external HTTP tool backend, normally `http://127.0.0.1:17878` (or the port configured by the host). Discover tool definitions with `GET /tools` (grouped under `roles.run` and `roles.combat`) and invoke tools with `POST /tools/{name}`.

## Compact minimal-delta CLI helper (strongly recommended)

Raw `POST /tools/*` JSON replies average 30–60 KB because every reply repeats all card descriptions, relics, deck cards, map nodes, and mechanisms. **Always use [`scripts/sts2_cli.py`](scripts/sts2_cli.py) instead of dumping raw `curl` JSON into model context.** It uses only the Python 3 standard library and preserves every actionable `ref`, live number, preview, modifier, and choice. Define a portable POSIX/zsh/bash shell function (avoid storing flags in a string variable like `$CLI`, which fails with exit 127 in macOS default `zsh` because `zsh` does not word-split variables):

```sh
sts2_cli() { python3 /path/to/play-sts2/scripts/sts2_cli.py --url http://127.0.0.1:17878 --session game --auto "$@"; }
sts2_cli state run
sts2_cli act run '[{"kind":"interact","action":"..."}]' --reason "..."
sts2_cli act combat '[{"kind":"play_card","card":"...","target":"..."},{"kind":"end_turn"}]' --reason "..."
sts2_cli notes write '{"core":[...],"plan":"..."}'
sts2_cli call run_knowledge '{"mode":"lookup","ids":["CARD...."]}'
```

- **Minimal-delta output (`--session <id>`):** Renders `OFFERS`, active `SELECTION ACTIVE` blocks, `ACTIONS`, and `MAP` before `DECK` and lengthy `MECHANISMS` so actionable refs stay near the top even on long act-opening snapshots. Omits unreachable map moves (`enabled: false` with `destination`), deduplicates unchanged map topology across an act (always showing `legal_destinations`), suppresses unchanged relics/potions/non-hand combat piles, prints permanent deck changes as deltas after the first snapshot, and puts active `SELECTION ACTIVE` blocks before blocked `ACTIONS` so open card rewards or choices are resolved with `select` (or `reroll_card_reward` when `CAN_REROLL` is shown) rather than `interact`. Pass `--no-mechanisms` to omit `MECHANISMS` on a single call without marking them as seen.
- **Deterministic zero-branch auto-advance (`--auto`):** Automatically executes strictly mechanical Run steps after a completed call (claiming battle gold/relics and potions when slots are free, opening a sole remaining card reward, clicking `proceed` after an explicit `select []` card-reward skip when no other unclaimed rewards remain, opening an unvisited shop entrance, opening chests / claiming unambiguous chest relics, clicking a sole `proceed`, advancing single-option post-final-boss `EVENT.THE_ARCHITECT` epilogue pages, and traveling a sole legal map destination), reporting what it did in `AUTO_ADVANCED:` and stopping at the next real decision or battle Turn 1. Never makes strategic choices.
- **Self-controlled full refresh (`--full`) & local `run_notes` validation:** Whenever your conversation context is compacted—or you need to re-verify full deck, relics, potions, pile contents, or rules—run any command (e.g., `state run` or `state combat`) with `--full`. It prints a complete compact snapshot **and resets that `--session`'s delta baseline** so subsequent calls resume minimal-delta mode. Use `map <role>` to inspect full map topology on demand, or `--raw` for raw JSON. `sts2_cli.py` also pre-validates `run_notes` writes locally (e.g., `plan` <= 300 chars, `core` <= 5 distinct non-empty IDs, no `summary`) and prints the exact failing field before sending HTTP.
- **Minimize extra model turns:** Game `act` animations take ~3–10 seconds; set your shell command synchronous wait timeout to at least 10 seconds when calling `act` to avoid extra background-wait turns. Batch all deterministic actions (including `end_turn` in combat or multi-step shop/reward actions in run) into a single `act` call whenever no unrevealed draw/random result intervenes.

## Execution architecture

1. **Subagent-delegated Combat (recommended when your harness supports subagents):**
   - Mirror the built-in Run+Deck / Combat separation: keep the parent agent as the act-scoped Run+Deck coordinator (`--session run-<act> --auto --handoff`, rotating sessions cleanly at each new Act—Run sessions only emit `ROTATE_RECOMMENDED` at `session_calls >= 60`), reading [Run and Deck guide](references/run.md) and [Wire protocol](references/protocol.md), and delegate each battle (or a bounded Combat subagent rotated every battle or few battles—always rotating when `OUTCOME:` reports `ROTATE_RECOMMENDED` at `session_calls >= 24`, on an Act change, or before/after a Boss) using `--session combat-<k> --handoff` and [Combat guide](references/combat.md).
   - **Why:** A full run spans 250+ combat calls. Isolating Combat in bounded subagents prevents ~15× cache-read context snowball across turns while keeping the Run+Deck coordinator's strategic context compact and sharp.
   - **Strict single-flight:** Never issue Run and Combat HTTP calls concurrently. When Run enters `phase == "combat"`, pass a brief handoff (floor, room type, HP/potions, `core`/`plan`/`other`, upcoming route constraints) and wait for the Combat subagent to finish. When `state.phase != "combat"`, the Combat subagent stops immediately without calling `run_*` and returns a 3–5 line battle summary; the Run coordinator then resumes with `state run --auto` (or stops if `phase == "terminal"`).
2. **Direct single-agent fallback (for harnesses without subagents):**
   - Read [Run and Deck guide](references/run.md), [Combat guide](references/combat.md), and [Wire protocol](references/protocol.md) once, then drive both `phase == "run"` and `phase == "combat"` directly in one conversation using `--session game --auto`.
   - Keep responses concise (tool call only during routine turns; no long narration). If context grows large or gets compacted by the harness, run `--full state run` (or `--full state combat`) to reset the delta baseline cleanly.

## Connection, control, and recovery

- **External mode scope:** The backend runs no built-in gameplay model, automatic progression (use `--auto` in `sts2_cli.py` client-side instead), or automatic guidance injection.
- **Synchronous single-flight calls:** Each `POST /tools/{name}` returns its final outcome. Concurrent `POST`s (even reads) return `busy` with `state: null`. `GET /tools` is always available.
- **Pause and Start:** Newly attached games start paused (`control_intent == "paused"`) until in-game Start is pressed. Pause takes effect after any accepted call finishes. While paused, `run_act`, `combat_act`, and `run_notes` writes return `rejected` with `reason.code == "control_unavailable"` (surfaced by `sts2_cli.py` as `CONTROL: PAUSED`), while read-only inspects still succeed. Wait until unpaused rather than looping on writes.
- **Terminal state:** When a run ends, `state.phase == "terminal"`, `state.screen == "run_complete"`, `state.control == "unavailable"`, and `state.result` is `"victory"`, `"defeat"`, `"escaped"`, or `"unknown"`. Stop immediately and report the final outcome without submitting further actions or `run_notes` writes.
- **Transitions and disconnects:** After connecting, a new run, or a node/owner change, refresh with `state run` or `state combat` before writing (`reference_expired` otherwise). Disconnects do not cancel accepted calls; wait until not `busy`, inspect state, and never blindly replay an `unknown` or lost action.
- **External tool caveats:** `run_notes` uses structured fields (`core`, `plan`, `other`); do **not** send `summary` (rejected with `wrong_role`). `run_skill` and `combat_skill` have no documents configured in external mode (always empty)—skip calling them.
