# Coding Standards (Reviewer Checklist)

Reference for code review agents. Mechanical rules (formatting, imports, `Any` annotations via Ruff `ANN401`, strict Pyright, retired strict-mode toggles, and Harmony test collection attributes) are enforced deterministically by `./scripts/check` and `./scripts/check-mod`. Focus review judgment on the invariants below.

## Mod IL Static Verification (`mod/src/Sts2Mod/Observation/`)

- **Prove all paths, not just one:** Any rule that omits, suppresses, or classifies behavior (hidden moves, `[approx]` redaction, closed-inventory returns, pure presentation skipping) must verify **every** return/terminal path and dominating branch guard, not merely the existence of one matching path.
- **Check exception handlers:** Walk `ExceptionHandlingClause` blocks (non-async `catch`, `filter`, `fault`, `finally`) when proving reachability, purity, or non-swallowing behavior. Compiler-generated async `<>t__builder` / `<>1__state` plumbing and `IEnumerator.Dispose()` finally blocks need explicit provenance, not blanket exemption.
- **Track aliasing, casts, and escapes:** When proving a collection or argument is unmodified or closed (such as `List<Reward>` or `room` / `ldarg.0`), reject unverified helper calls, `castclass`-wrapped arguments, `ldarg` rewrites (`starg`), `ldflda`/`ldsflda` address-of escapes, and `stelem`/`stind` writes.
- **Fail closed on dynamic dispatch:** Unsealed virtual methods, interface calls, delegates, and non-BCL external helpers must fail closed unless explicitly proven read-only or pure across all relevant overrides.
- **Keep compatibility mode unified:** Mechanism extraction runs in compatibility mode only. Unresolved native paths degrade to `completeness="partial"` with `[approx]` markers and diagnostic warnings while preserving zero-regression exact extractions on resolved paths.

## Read-Only Observation & Cache Safety

- **Zero side effects during observation:** Read-only map/run/combat observation paths must never invoke third-party or Harmony-patched hooks that may mutate RNG, deck, relics, or run state. Prove read-only purity before invoking; otherwise fall back safely or bypass caching.
- **Complete cache keys:** Every cache key (`ConditionalWeakTable` or dictionary) must include all mutable dimensions affecting the cached result (for example: current language, floor/act, HP, gold, deck/relic/potion signatures, `RelicGrabBag`, and dynamic event variables).
- **Bypass caches on external patches:** When any participating model, act, event, or relic is third-party or has Harmony patches on an eligibility/selection hook, bypass memoization so dynamic conditions are never served stale.
- **Scope expensive or context-sensitive fields:** Attach fields like `unknown_event_pool` only on the screen where they are actionable (`RunScreen.Map` with a reachable unknown node) and filter already-visited events before running eligibility checks.

## Python Core & Cross-Layer Projection Contracts

- **Normalize wire boundaries cleanly:** Treat explicit JSON `null` and omitted fields consistently at typed IO boundaries (e.g., `MISSING` sentinel vs `None`), keeping opt-in projection flags (`allow_unknown_event_pool`) default-off.
- **Gate tool results identically to primary observations:** Any field suppressed or projected out of a role's primary observation (such as `unknown_event_pool` outside `RunScreen.Map` or `weak_combats_left` in Deck) must also be gated in `Context.append_tool_result` without mutating raw `ToolCatalog` outputs.
- **No behavioral side-channels:** Gameplay rules belong in the owning role's system prompt; tool argument guidance belongs in tool descriptions. Reject supplemental instructions injected through task payloads, tool results, notes, or knowledge blobs.
- **Preserve stable IDs alongside localized text:** Every API-exposed game concept with a stable ID keeps both its localized text and its stable ID, including repeated references.

## Tests & Module Boundaries

- **Test observable behavior:** Add regression tests for every fixed edge case against public interfaces or real native game models. Avoid brittle substring checks on prompts or tests that mirror private implementation details.
- **Serialize Harmony detours:** Any test class in `Sts2Mod.Native.Tests` that applies `Harmony.Patch` must carry `[Collection(HarmonyPatchCollection.Name)]` to avoid ARM64 macOS .NET 9 JIT detour races.
- **Avoid bloat in mega-files:** Prefer extracting self-contained IL verifiers or observation helpers into focused `internal static` classes rather than growing multi-thousand-line files further.
