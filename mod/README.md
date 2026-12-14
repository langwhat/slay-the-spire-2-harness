# STS2 Agent Mod (`sts2agent`)

`mod/` contains the C# Slay the Spire 2 Mod that exposes the local loopback HTTP bridge (`127.0.0.1:17877` by default) and the in-game Start/Pause control for `sts2_harness`.

## Game Compatibility

The Mod supports **Slay the Spire 2 v0.115.0 only**. In Steam, select `public-beta`
under **Properties → Game Versions & Betas** and verify the installed game version
is v0.115.0.

## Layout

- `mod/src/Sts2Mod.Core/`: Game- and Godot-independent protocol contracts, observation/inspection/catalog readers, single-step admission and settlement gateway, viewer reason feed store, loopback HTTP server, and developer contracts.
- `mod/src/Sts2Mod/`: Godot/Harmony game adapter (`sts2agent.dll` + `mod_manifest.json`) targeting Slay the Spire 2 (`net9.0`), including GUI-only viewer presentation (portrait Start/Pause control, non-overlapping left-margin reason feed via `POST /display`, vertically centered map quill strokes, and brief choice focus highlights that bypass completely in headless mode).
- `mod/tests/Sts2Mod.Core.Tests/`: Offline xUnit test suite exercising `Sts2Mod.Core` without game or Godot assemblies.
- `mod/tools/NativeTemplate/`: Developer-only isolated profile initializer (`Settings` CLI + `sts2agent_template` Mod) paired with `sts2_harness.native_template`.

## Build and Verify

Run the offline unit tests and, when local game assemblies are available, compile all Release assemblies:

```sh
./scripts/check-mod
```

Pass `--filter <Expr>` for targeted test iteration (e.g., `./scripts/check-mod --native-only --filter FakeMerchant`), or `--offline-only` to skip native game builds.

To inspect reflected fields, properties, methods, or enum members of a type in `sts2.dll`, `0Harmony.dll`, or `Sts2Mod`, run:

```sh
./scripts/inspect-native-type <TypeNameSubstring> [sts2|0Harmony|Sts2Mod]
```

## Observation & Mechanism Navigation Map

Key files under `mod/src/Sts2Mod/Observation/`:

- `GameObserver.cs`: Top-level frame observation assembly (`CaptureRun`, `AddInventory`, screen routing; gates `MapObserver` `unknown_event_pool` to `RunScreen.Map`).
- `MapObserver.cs`: Map graph, reachable nodes, `normal_combats_this_act`, `weak_encounters_in_act`, and cached/read-only `unknown_event_pool` eligibility (`ObserveUnknownEventPoolCached`, `CaptureUnknownEventPool`, `IsProvenReadOnlyModifyNextEventMethod`).
- `NativeRuleText.cs`: Core IL rule decompilation, state-machine / hidden-move verification (`VerifyMoveLiteralInStateMethod`, `HasDerivedStateMachineOverride`), and `[approx]` redaction.
- `NativeRuleBody.cs` / `NativeRuleGuards.cs` / `NativeRuleCombatOperands.cs`: Method body lowering, branch guard formatting, and combat operand resolution.
- `NativeRuleMacroHooks.cs` / `NativeRuleAdvancedPowers.cs` / `NativeRuleChoicePowers.cs` / `NativeRuleGeneratedCards.cs`: Specialized hook/power/choice/card-generation extractors.
- `EventMechanismReader.cs`: Event option IL extraction and `FakeMerchant` combat/reward/closed-inventory verification.
- `MechanismCompatibility.cs` / `NativeRuleCompatibility.cs`: Always-on compatibility fallback (`[approx]` / `completeness="partial"`), third-party Mod declarations, pure-presentation proofs (`IsProvenPurePresentation`), and external Harmony patch detection.
- `EnemyMechanismReader.cs` / `EncounterMechanismReader.cs` / `PowerMechanismReader.cs` / `RelicMechanismReader.cs` / `ItemMechanismReader.cs` / `ModifierMechanismReader.cs`: Per-model mechanism readers and memoization caches.
- `EndTurnPreviewReader.cs`: Deterministic end-of-turn preview simulation and external Harmony patch certainty downgrade.

`mod/Directory.Build.props` resolves `$(GameDir)` from `STS2_GAME_DIR` or standard Steam installation directories on macOS, Linux, and Windows.

For isolated headless runs, install the built Mod in a frozen game bundle and use
a native template generated from the same game assembly. Pass that bundle's
executable and the template manifest with `sts2 headless --game` and `--template`.

## Install for Local Gameplay

Build `mod/src/Sts2Mod/Sts2Mod.csproj` in `Release`:

```sh
dotnet build mod/src/Sts2Mod/Sts2Mod.csproj -c Release
```

If Steam is installed in a non-default location, set `STS2_GAME_DIR` (or pass `-p:GameDir=/path/to/Slay the Spire 2`). Then copy the two output files into `<SlayTheSpire2>/mods/sts2agent/`:

- `mod/src/Sts2Mod/bin/Release/net9.0/sts2agent.dll`
- `mod/src/Sts2Mod/bin/Release/net9.0/mod_manifest.json`

Typical `<SlayTheSpire2>` game directories:

- **Windows:** `C:\Program Files (x86)\Steam\steamapps\common\Slay the Spire 2`
- **macOS:** `~/Library/Application Support/Steam/steamapps/common/Slay the Spire 2/SlayTheSpire2.app/Contents/MacOS` (place `mods/sts2agent/` next to the game executable or inside the game directory's `mods/` folder)
- **Linux:** `~/.local/share/Steam/steamapps/common/Slay the Spire 2`

By default the Mod listens on `http://127.0.0.1:17877` (override with `STS2AGENT_PORT`). Developer checkpoint and laboratory endpoints are enabled only when running under Godot headless display mode with `STS2_ALLOW_CHECKPOINTS=true`.

## Mechanism Extraction & Mod Compatibility

Mechanism extraction always runs in compatibility mode:

- **Minor game updates:** `EndTurnHookRegistry` resolves its model classification tables at runtime by full name (missing non-modeled/benign/uncertain types are skipped with a warning instead of failing static initialization), unlisted hook overrides auto-derive timing labels from their names, and unresolved hooks, enemy moves, event options, modifiers, and gapped card rules degrade to guard-aware `[approx]` partial summaries (`completeness="partial"`) while preserving exact extractions and diagnostic warnings.
- **Third-party Mods (automatic):** Content Mods inheriting standard STS2 model classes (`PowerModel`, `RelicModel`, `CardModel`, `MonsterModel`, `EventModel`, etc.) automatically benefit from same-assembly static and base-class helper inlining, IL-proven pure presentation/logging call skipping, `[approx]` fallback summaries (with native hover-tips retained for partial powers; plain cards and potions continue to rely on their live localized descriptions), and live external Harmony `Prefix`/`Postfix`/`Transpiler`/`Finalizer` patch annotations (also downgrading `end_turn_preview` certainty when audited end-turn hooks, public enemy moves, or shared end-turn combat commands are externally patched).
- **Third-party Mods (explicit, zero-dependency):** Any Mod model class (or custom base class) can provide exact custom mechanism text without referencing `sts2agent.dll` using any of these conventions (checked in priority order; static/attribute declarations are cached per definition while instance members evaluate against the live object; delivered in `mechanisms` by definition ID, so prefer definition-level mechanics over per-copy dynamic state):
  - `string GetAgentMechanismText(string language)` or `string GetAgentMechanismText()` (static or instance)
  - `string AgentMechanismText { get; }` (static or instance)
  - `[Sts2AgentMechanism("...")]` or `[AgentMechanism("...")]` (any namespace, with a single string constructor argument or `Text`/`Mechanism`/`Description`/`Rule` named property)
