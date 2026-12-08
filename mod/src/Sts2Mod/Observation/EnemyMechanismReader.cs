using System.Collections;
using System.Diagnostics;
using System.Globalization;
using System.Reflection;
using System.Runtime.CompilerServices;
using HarmonyLib;
using Godot;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.MonsterMoves;
using MegaCrit.Sts2.Core.MonsterMoves.Intents;
using MegaCrit.Sts2.Core.MonsterMoves.MonsterMoveStateMachine;
using Sts2Mod.Core.Observation;

namespace Sts2Mod.Observation;

internal static class EnemyMechanismReader
{
    internal sealed record SummonedMonsterRule(
        Type MonsterType,
        string DefinitionId,
        string Name,
        string? Text,
        MechanismCompleteness Completeness);

    private const string UnsetMoveId = "UNSET_MOVE";
    private sealed record Readout(
        string Language,
        bool CompatEnabled,
        string? Text,
        IReadOnlySet<string> InlinePowerIds,
        IReadOnlyList<Type> HoistedPowers,
        IReadOnlyList<SummonedMonsterRule> Summons,
        MechanismCompleteness Completeness);
    private static readonly ConditionalWeakTable<MonsterMoveStateMachine, Readout> Readouts = new();
    private static readonly ConditionalWeakTable<MoveState, StrongBox<bool>> AttackFirstCache = new();
    private static readonly System.Collections.Concurrent.ConcurrentDictionary<string, byte> LoggedGaps = new(StringComparer.Ordinal);
    private static readonly IReadOnlySet<string> EmptyPowers = new HashSet<string>(StringComparer.Ordinal);
    private static readonly IReadOnlyList<Type> EmptyHoistedPowers = [];
    private static readonly IReadOnlyList<SummonedMonsterRule> EmptySummons = [];
    private static readonly FieldInfo? InitialState = AccessTools.Field(typeof(MonsterMoveStateMachine), "_initialState");
    private static readonly FieldInfo? PerformMove = AccessTools.Field(typeof(MoveState), "_onPerform");
    private static readonly PropertyInfo? ConditionalStates = AccessTools.Property(typeof(ConditionalBranchState), "States");
    private static long _coldExtractionCount;
    private static long _coldExtractionTicks;
    private static long _cachedExtractionCount;
    private static long _cachedExtractionTicks;

    internal static (long ColdCount, double ColdMs, long CachedCount, double CachedMs) ReadLatencyMetrics() =>
        (
            System.Threading.Interlocked.Read(ref _coldExtractionCount),
            System.Threading.Interlocked.Read(ref _coldExtractionTicks) * 1000.0 / Stopwatch.Frequency,
            System.Threading.Interlocked.Read(ref _cachedExtractionCount),
            System.Threading.Interlocked.Read(ref _cachedExtractionTicks) * 1000.0 / Stopwatch.Frequency);

    internal static string FormatLatencySummary()
    {
        var enemy = ReadLatencyMetrics();
        var encounter = EncounterMechanismReader.ReadLatencyMetrics();
        return string.Create(
            CultureInfo.InvariantCulture,
            $"enemy_cold={enemy.ColdCount} ({enemy.ColdMs:F2}ms), enemy_cached={enemy.CachedCount} ({enemy.CachedMs:F2}ms), "
            + $"encounter_cold={encounter.ColdCount} ({encounter.ColdMs:F2}ms), encounter_cached={encounter.CachedCount} ({encounter.CachedMs:F2}ms)");
    }

    private static void PushWarning(string message)
    {
        if (MegaCrit.Sts2.Core.Nodes.NGame.Instance is not null)
            GD.PushWarning(message);
    }

    internal static MechanismCompleteness ClassifyCompleteness(string? text, int gapCount, bool failed = false)
    {
        if (failed)
            return MechanismCompleteness.Unavailable;
        if (gapCount > 0)
            return text is not null ? MechanismCompleteness.Partial : MechanismCompleteness.Unavailable;
        return MechanismCompleteness.Complete;
    }

    internal static bool IsPublicMove(MoveState move)
        => move.StateId != UnsetMoveId
            && move.Intents.Count > 0
            && !move.Intents.Any(intent => intent.IntentType is IntentType.Hidden or IntentType.Unknown);

    internal static bool IsMoveProvablyAttackFirst(MonsterModel monster, MoveState move)
    {
        if (!IsPublicMove(move))
            return false;

        if (AttackFirstCache.TryGetValue(move, out var cached))
            return cached.Value;

        var result = false;
        try
        {
            if (PerformMove?.GetValue(move) is Delegate handler)
            {
                var reader = new NativeRuleText(monster);
                result = reader.IsMoveProvablyAttackFirst(handler.Method, move);
            }
        }
        catch
        {
            result = false;
        }

        AttackFirstCache.AddOrUpdate(move, new StrongBox<bool>(result));
        return result;
    }

    public static string? Read(Creature creature, string language)
        => ReadWithPowers(creature, language).Text;

    public static (string? Text, IReadOnlySet<string> InlinePowerIds, IReadOnlyList<Type> HoistedPowers, MechanismCompleteness Completeness) ReadWithPowers(Creature creature, string language)
    {
        var (text, inlinePowers, hoistedPowers, _, completeness) = ReadWithDetails(creature, language);
        return (text, inlinePowers, hoistedPowers, completeness);
    }

    public static (
        string? Text,
        IReadOnlySet<string> InlinePowerIds,
        IReadOnlyList<Type> HoistedPowers,
        IReadOnlyList<SummonedMonsterRule> Summons,
        MechanismCompleteness Completeness) ReadWithDetails(Creature creature, string language)
    {
        var started = Stopwatch.GetTimestamp();
        MonsterMoveStateMachine? machine = null;
        string monsterId = "unknown";
        try
        {
            if (creature.Monster is not { MoveStateMachine: { } stateMachine } monster)
                return (null, EmptyPowers, EmptyHoistedPowers, EmptySummons, MechanismCompleteness.Complete);
            machine = stateMachine;
            monsterId = monster.Id.ToString();
            if (monster.NextMove.StateId == UnsetMoveId)
                return (null, EmptyPowers, EmptyHoistedPowers, EmptySummons, MechanismCompleteness.Complete);

            var compat = MechanismCompatibility.IsEnabled;
            var monsterType = monster.GetType();
            Readout baseReadout;
            if (compat
                && MechanismCompatibility.HasInstanceDeclaredMechanism(monsterType)
                && MechanismCompatibility.TryReadDeclaredMechanism(monsterType, monster, language) is { } liveDeclared)
            {
                baseReadout = new Readout(language, compat, liveDeclared, EmptyPowers, EmptyHoistedPowers, EmptySummons, MechanismCompleteness.Complete);
            }
            else if (Readouts.TryGetValue(machine, out var cached) && cached.Language == language && cached.CompatEnabled == compat)
            {
                System.Threading.Interlocked.Increment(ref _cachedExtractionCount);
                System.Threading.Interlocked.Add(ref _cachedExtractionTicks, Stopwatch.GetTimestamp() - started);
                baseReadout = cached;
            }
            else if (MechanismCompatibility.TryReadDeclaredMechanism(monsterType, instance: null, language, allowCanonicalFallback: false) is { } declared)
            {
                System.Threading.Interlocked.Increment(ref _coldExtractionCount);
                System.Threading.Interlocked.Add(ref _coldExtractionTicks, Stopwatch.GetTimestamp() - started);
                baseReadout = new Readout(language, compat, declared, EmptyPowers, EmptyHoistedPowers, EmptySummons, MechanismCompleteness.Complete);
                Readouts.AddOrUpdate(machine, baseReadout);
            }
            else
            {
                // Unresolved native paths are extractor work items. They stay in the diagnostics log;
                // completeness tells the consumer when a readout omits or approximates unresolved paths.
                var (text, gaps, inlinePowerIds, hoistedPowers, summons) = DescribeWithDetails(monster, allowCompatFallback: compat);
                var completeness = ClassifyCompleteness(text, gaps.Count);
                if (gaps.Count > 0 && LoggedGaps.TryAdd(monsterId, 0))
                    PushWarning($"[sts2agent] Unresolved native enemy rules for {monsterId}: {string.Join(", ", gaps.Order(StringComparer.Ordinal))}");

                System.Threading.Interlocked.Increment(ref _coldExtractionCount);
                System.Threading.Interlocked.Add(ref _coldExtractionTicks, Stopwatch.GetTimestamp() - started);
                baseReadout = new Readout(language, compat, text, inlinePowerIds, hoistedPowers, summons, completeness);
                Readouts.AddOrUpdate(machine, baseReadout);
            }

            var finalText = baseReadout.Text;
            var finalCompleteness = baseReadout.Completeness;
            if (compat)
            {
                var methods = CollectEnemyInspectableMethods(monster, machine);
                var (patchLines, hasPatches) = MechanismCompatibility.ReadExternalHarmonyPatches(methods);
                if (hasPatches)
                {
                    finalText = MechanismCompatibility.AppendExternalPatchLines(finalText, patchLines);
                    finalCompleteness = MechanismCompleteness.Partial;
                }
            }

            return (finalText, baseReadout.InlinePowerIds, baseReadout.HoistedPowers, baseReadout.Summons, finalCompleteness);
        }
        catch (Exception error)
        {
            if (LoggedGaps.TryAdd(monsterId, 0))
                PushWarning($"[sts2agent] Enemy mechanism unavailable for {monsterId}: {error.Message}");
            System.Threading.Interlocked.Increment(ref _coldExtractionCount);
            System.Threading.Interlocked.Add(ref _coldExtractionTicks, Stopwatch.GetTimestamp() - started);
            return (null, EmptyPowers, EmptyHoistedPowers, EmptySummons, MechanismCompleteness.Unavailable);
        }
    }

    internal static (string? Text, IReadOnlySet<string> Gaps) Describe(MonsterModel monster)
    {
        var (text, gaps, _, _, _) = DescribeWithDetails(monster);
        return (text, gaps);
    }

    internal static (string? Text, IReadOnlySet<string> Gaps, IReadOnlySet<string> InlinePowerIds, IReadOnlyList<Type> HoistedPowers) DescribeWithPowers(MonsterModel monster)
    {
        var (text, gaps, inlinePowers, hoisted, _) = DescribeWithDetails(monster);
        return (text, gaps, inlinePowers, hoisted);
    }

    internal static MethodInfo? ReadMoveHandlerMethod(MoveState move)
        => PerformMove?.GetValue(move) is Delegate handler ? handler.Method : null;

    internal static List<MethodBase> CollectEnemyInspectableMethods(MonsterModel monster, MonsterMoveStateMachine? machine)
    {
        HashSet<MethodInfo>? hiddenMoveMethods = null;
        var publicMoveMethods = new List<MethodInfo>();
        if (machine is not null)
        {
            foreach (var move in machine.States.Values.OfType<MoveState>())
            {
                if (PerformMove?.GetValue(move) is not Delegate handler)
                    continue;
                if (IsPublicMove(move))
                    publicMoveMethods.Add(handler.Method);
                else
                    (hiddenMoveMethods ??= []).Add(handler.Method);
            }
        }

        var methods = new List<MethodBase>();
        foreach (var method in MechanismCompatibility.CollectInspectableMethods(monster.GetType()))
        {
            // Never scan or report Harmony patches on hidden/unrevealed enemy moves.
            if (hiddenMoveMethods is not null && hiddenMoveMethods.Contains(method))
                continue;
            methods.Add(method);
        }
        methods.AddRange(publicMoveMethods);
        return methods;
    }

    internal static (
        string? Text,
        IReadOnlySet<string> Gaps,
        IReadOnlySet<string> InlinePowerIds,
        IReadOnlyList<Type> HoistedPowers,
        IReadOnlyList<SummonedMonsterRule> Summons) DescribeWithDetails(MonsterModel monster, bool allowCompatFallback = false)
    {
        var inlinePowers = new HashSet<string>(StringComparer.Ordinal);
        var hoisted = new HashSet<Type>();
        var summons = new List<SummonedMonsterRule>();
        var (text, gaps) = Describe(monster, [monster.GetType()], inlinePowers, hoisted, summons, allowCompatFallback);
        var orderedHoisted = hoisted.OrderBy(MechanismCompatibility.SafeModelId, StringComparer.Ordinal).ToArray();
        return (text, gaps, inlinePowers, orderedHoisted, summons);
    }

    private static (string? Text, IReadOnlySet<string> Gaps) Describe(
        MonsterModel monster,
        HashSet<Type> described,
        HashSet<string>? inlinePowers = null,
        HashSet<Type>? hoistedPowers = null,
        List<SummonedMonsterRule>? summons = null,
        bool allowCompatFallback = false)
    {
        if (monster.MoveStateMachine is not { } machine)
            return (null, new HashSet<string>());
        if (InitialState?.GetValue(machine) is not MonsterState initial)
            throw new InvalidOperationException("The native initial move state is unavailable.");
        var text = new NativeRuleText(monster);
        string StateLabel(MonsterState state) => state is MoveState move && !IsPublicMove(move)
            ? "unrevealed move"
            : state.Id;
        var lines = new List<string>
        {
            initial.IsMove
                ? $"First move: {StateLabel(initial)}"
                : $"Initial selection: {StateLabel(initial)}",
        };
        foreach (var state in machine.States.Values.OfType<ConditionalBranchState>())
        {
            if (ConditionalStates?.GetValue(state) is not IEnumerable branches)
                continue;
            foreach (var branch in branches)
            {
                if (branch is not null && TryReadCondition(branch, out var condition) && condition is not null)
                    _ = text.ReadCondition(condition.Method);
            }
        }
        if (allowCompatFallback)
        {
            var (hookLines, _) = text.ReadHooksCompatible(monster.GetType());
            lines.AddRange(hookLines);
        }
        else
        {
            text.ReadHooks(monster.GetType(), lines);
        }
        var examined = new HashSet<string>();
        var pending = new Queue<MonsterState>();
        var powerLines = new List<string>();
        pending.Enqueue(initial);
        while (pending.Count > 0 || EnqueueForcedMoves())
        {
            var state = pending.Dequeue();
            if (!examined.Add(state.Id))
                continue;
            if (state is MoveState move)
            {
                var followUp = move.FollowUpState ?? (move.FollowUpStateId is { } followUpId
                    ? machine.States.GetValueOrDefault(followUpId)
                    : null);
                if (followUp is not null)
                    pending.Enqueue(followUp);
                // The game hides this move's intent. Withhold its ID and effects but keep walking the graph.
                if (!IsPublicMove(move))
                    continue;

                List<string> effects = [];
                var moveHasGap = false;
                var killsSelf = false;
                Delegate? moveHandler = PerformMove?.GetValue(move) as Delegate;
                if (moveHandler is not null)
                {
                    (effects, moveHasGap, killsSelf) = text.ReadMoveWithCompatibility(moveHandler.Method, move, allowCompatFallback);
                }
                else
                {
                    text.Gap(move.Id);
                    moveHasGap = true;
                }

                if (followUp is null && !killsSelf)
                {
                    text.Gap(move.Id);
                    moveHasGap = true;
                }

                if (moveHasGap && (!allowCompatFallback || (effects.Count == 0 && !killsSelf)))
                    continue;

                var transition = followUp is null ? "" : $" → {StateLabel(followUp)}";
                if (followUp is not null && move.MustPerformOnceBeforeTransitioning)
                    transition += " (only after performing this move once since entering it)";
                var value = string.Join("; ", effects);
                var label = text.MoveLabel(move.Id);
                lines.Add($"{label}{(value.Length > 0 ? $": {value}" : "")}{transition}");
            }
            else if (state is ConditionalBranchState conditional
                && ConditionalStates?.GetValue(conditional) is IEnumerable branches)
            {
                var terms = new List<string>();
                var destinations = new List<string>();
                var allRead = true;
                var allDestinationsKnown = true;
                foreach (var branch in branches)
                {
                    if (branch is null || AccessTools.Field(branch.GetType(), "id")?.GetValue(branch) is not string destination
                        || !machine.States.TryGetValue(destination, out var next))
                    {
                        text.Gap(state.Id);
                        allDestinationsKnown = false;
                        continue;
                    }
                    var known = TryReadCondition(branch, out var condition);
                    var rule = !known ? null : condition is null
                        ? "otherwise"
                        : text.ReadCondition(condition.Method);
                    if (rule is null)
                    {
                        text.Gap(state.Id);
                        allRead = false;
                    }
                    terms.Add($"{rule} → {StateLabel(next)}");
                    destinations.Add(StateLabel(next));
                    pending.Enqueue(next);
                    if (known && condition is null)
                        break;
                }
                // Only enumerate branch destinations when every destination in the branch table was resolved.
                if (allDestinationsKnown && destinations.Count > 0)
                {
                    lines.Add(allRead
                        ? $"{state.Id} (first matching branch): {string.Join("; ", terms)}"
                        : $"{state.Id}: one of {string.Join(", ", destinations.Distinct())}");
                }
            }
            else if (state is RandomBranchState random)
            {
                var terms = new List<string>();
                var destinations = new List<string>();
                var allWeightsRead = true;
                var allDestinationsKnown = true;
                foreach (var branch in random.States)
                {
                    if (!machine.States.TryGetValue(branch.stateId, out var next))
                    {
                        text.Gap(state.Id);
                        allWeightsRead = false;
                        allDestinationsKnown = false;
                        continue;
                    }
                    var weight = branch.weightLambda is { } lambda ? text.ReadWeight(lambda) : null;
                    if (weight is null)
                    {
                        text.Gap(state.Id);
                        allWeightsRead = false;
                    }
                    var repeat = branch.repeatType switch
                    {
                        MoveRepeatType.UseOnlyOnce => "once",
                        MoveRepeatType.CannotRepeat => "no consecutive use",
                        MoveRepeatType.CanRepeatXTimes => $"up to {branch.maxTimes.ToString(CultureInfo.InvariantCulture)} consecutive",
                        _ => "",
                    };
                    var cooldown = branch.cooldown > 0
                        ? $"excluded if used in last {branch.cooldown.ToString(CultureInfo.InvariantCulture)} moves"
                        : "";
                    terms.Add($"{StateLabel(next)} ({string.Join(", ", new[] { weight, repeat, cooldown }.Where(part => !string.IsNullOrEmpty(part)))})");
                    destinations.Add(StateLabel(next));
                    pending.Enqueue(next);
                }
                if (allDestinationsKnown && destinations.Count > 0)
                {
                    lines.Add(allWeightsRead
                        ? $"{state.Id} (eligible moves chosen by relative weight): {string.Join("; ", terms)}"
                        : $"{state.Id}: one of {string.Join(", ", destinations.Distinct())}");
                }
            }
            else
                text.Gap(state.Id);

        }
        lines.AddRange(powerLines);
        if (inlinePowers is not null)
        {
            foreach (var p in text.EmittedPowers)
                inlinePowers.Add(MechanismCompatibility.SafeModelId(p));
        }
        text.ReadGeneratedCards(lines);
        var gaps = new HashSet<string>(text.Gaps);
        foreach (var summon in text.Summons.Where(described.Add).OrderBy(type => type.FullName, StringComparer.Ordinal))
        {
            // A detached copy builds the summon's native graph without touching the combat.
            MonsterModel? copy = null;
            try
            {
                copy = ModelDb.GetByIdOrNull<MonsterModel>(ModelDb.GetId(summon))?.ToMutable() as MonsterModel;
            }
            catch
            {
                copy = null;
            }
            if (copy is null)
            {
                gaps.Add($"{summon.Name}/summoned move graph");
                continue;
            }
            text.ConfigureSummon(copy);
            copy.SetUpForCombat();
            var (nested, nestedGaps) = Describe(copy, described, inlinePowers, hoistedPowers, summons, allowCompatFallback);
            gaps.UnionWith(nestedGaps.Select(gap => $"{summon.Name}/{gap}"));
            var summonCompleteness = ClassifyCompleteness(nested, nestedGaps.Count);
            if (summons is not null)
            {
                if (nested is not null)
                {
                    var firstLine = nested.Split('\n')[0];
                    var startsStunned = copy.MoveStateMachine is { } summonMachine
                        && InitialState?.GetValue(summonMachine) is MoveState initialSummonMove
                        && initialSummonMove.Intents.Any(intent => intent.IntentType == IntentType.Stun);
                    lines.Add(startsStunned
                        ? $"Summoned {text.Label(summon)}: {firstLine} (starts stunned)"
                        : $"Summoned {text.Label(summon)}: {firstLine}");
                }
                if (nested is not null || summonCompleteness == MechanismCompleteness.Unavailable)
                {
                    var summonId = copy.Id.ToString();
                    var summonName = SafeMonsterTitle(copy, summonId);
                    summons.Add(new SummonedMonsterRule(summon, summonId, summonName, nested, summonCompleteness));
                }
            }
            else if (nested is not null)
            {
                lines.Add($"Summoned {text.Label(summon)}:");
                lines.AddRange(nested.Split('\n').Select(line => "  " + line));
            }
        }
        return (lines.Count > 1 ? string.Join("\n", lines) : null, gaps);

        bool EnqueueForcedMoves()
        {
            text.ReadPowerHooks(powerLines, hoistedPowers);
            foreach (var forced in text.ForcedMoves)
                if (!examined.Contains(forced) && machine.States.TryGetValue(forced, out var next))
                    pending.Enqueue(next);
            return pending.Count > 0;
        }
    }

    private static string SafeMonsterTitle(MonsterModel monster, string fallbackId)
    {
        try
        {
            var title = monster.Title.GetFormattedText();
            return string.IsNullOrWhiteSpace(title) ? fallbackId : title;
        }
        catch
        {
            return fallbackId;
        }
    }

    private static bool TryReadCondition(object branch, out Delegate? condition)
    {
        condition = null;
        if (AccessTools.Field(branch.GetType(), "_conditionalLambda") is not { } field)
            return false;
        var value = field.GetValue(branch);
        condition = value as Delegate;
        return value is null || condition is not null;
    }

}
