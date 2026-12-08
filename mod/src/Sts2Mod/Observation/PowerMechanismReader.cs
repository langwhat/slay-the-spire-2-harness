using System.Collections.Concurrent;
using Godot;
using MegaCrit.Sts2.Core.Models;
using Sts2Mod.Core.Observation;

namespace Sts2Mod.Observation;

internal static class PowerMechanismReader
{
    private const string MultiplayerScalePrefix = "Applied stacks scaled by player count:";

    private sealed record CacheKey(
        string PowerId,
        string Language,
        int AscensionLevel,
        bool IsDread,
        MegaCrit.Sts2.Core.Runs.GameMode Mode,
        bool IncludeMultiplayerScale,
        bool CompatEnabled);

    private static readonly ConcurrentDictionary<CacheKey, (string? Text, MechanismCompleteness Completeness)> Cache = new();
    private static readonly ConcurrentDictionary<CacheKey, bool> StandaloneCache = new();
    private static readonly ConcurrentDictionary<string, byte> LoggedGaps = new(StringComparer.Ordinal);

    private static void PushWarning(string message)
    {
        if (MegaCrit.Sts2.Core.Nodes.NGame.Instance is not null)
            GD.PushWarning(message);
    }

    internal static bool IsStandaloneReadable(Type powerType, bool includeMultiplayerScale = false)
    {
        if (!typeof(PowerModel).IsAssignableFrom(powerType) || powerType.IsAbstract)
            return false;

        var id = MechanismCompatibility.SafeModelId(powerType);

        var runState = MegaCrit.Sts2.Core.Runs.RunManager.Instance.DebugOnlyGetState();
        var ascension = runState?.AscensionLevel ?? 0;
        var mode = runState?.GameMode ?? MegaCrit.Sts2.Core.Runs.GameMode.Standard;
        var isDread = MegaCrit.Sts2.Core.Helpers.AscensionHelper.IsDread();
        var compat = MechanismCompatibility.IsEnabled;
        var key = new CacheKey(id, "", ascension, isDread, mode, includeMultiplayerScale, compat);
        if (StandaloneCache.TryGetValue(key, out var cached))
            return cached;

        var readable = false;
        try
        {
            if (MechanismCompatibility.HasDeclaredMechanism(powerType))
            {
                readable = true;
            }
            else
            {
                var (described, gaps) = Describe(powerType, includeMultiplayerScale);
                readable = gaps.Count == 0 && !string.IsNullOrWhiteSpace(described);
            }
        }
        catch
        {
            readable = false;
        }

        StandaloneCache[key] = readable;
        return readable;
    }

    public static string? Read(Type powerType, string language, bool includeMultiplayerScale = false)
        => ReadWithCompleteness(powerType, language, includeMultiplayerScale).Text;

    public static (string? Text, MechanismCompleteness Completeness) ReadWithCompleteness(
        Type powerType,
        string language,
        bool includeMultiplayerScale = false,
        PowerModel? instance = null)
    {
        if (!typeof(PowerModel).IsAssignableFrom(powerType) || powerType.IsAbstract)
            return (null, MechanismCompleteness.Complete);

        var id = MechanismCompatibility.SafeModelId(powerType);
        var compat = MechanismCompatibility.IsEnabled;

        (string? Text, MechanismCompleteness Completeness) baseResult;
        if (compat
            && MechanismCompatibility.HasInstanceDeclaredMechanism(powerType)
            && MechanismCompatibility.TryReadDeclaredMechanism(
                powerType,
                instance,
                language,
                allowCanonicalFallback: instance is null) is { } liveDeclared)
        {
            baseResult = (liveDeclared, MechanismCompleteness.Complete);
        }
        else
        {
            var runState = MegaCrit.Sts2.Core.Runs.RunManager.Instance.DebugOnlyGetState();
            var ascension = runState?.AscensionLevel ?? 0;
            var mode = runState?.GameMode ?? MegaCrit.Sts2.Core.Runs.GameMode.Standard;
            var isDread = MegaCrit.Sts2.Core.Helpers.AscensionHelper.IsDread();
            var key = new CacheKey(id, language, ascension, isDread, mode, includeMultiplayerScale, compat);
            if (!Cache.TryGetValue(key, out baseResult))
            {
                string? text = null;
                var completeness = MechanismCompleteness.Complete;
                try
                {
                    if (MechanismCompatibility.TryReadDeclaredMechanism(powerType, instance: null, language, allowCanonicalFallback: false) is { } declared)
                    {
                        text = declared;
                    }
                    else
                    {
                        var (described, gaps) = Describe(powerType, includeMultiplayerScale);
                        if (gaps.Count > 0)
                        {
                            if (LoggedGaps.TryAdd(id, 0))
                            {
                                PushWarning(
                                    $"[sts2agent] Unresolved native power rules for {id}: {string.Join(", ", gaps.Order(StringComparer.Ordinal))}");
                            }
                            if (compat)
                            {
                                text = DescribeFallback(powerType, includeMultiplayerScale);
                                completeness = text is not null
                                    ? MechanismCompleteness.Partial
                                    : MechanismCompleteness.Unavailable;
                            }
                        }
                        else
                        {
                            text = described;
                        }
                    }
                }
                catch (Exception error)
                {
                    if (LoggedGaps.TryAdd(id, 0))
                        PushWarning($"[sts2agent] Power mechanism unavailable for {id}: {error.Message}");
                    return (null, MechanismCompleteness.Unavailable);
                }

                baseResult = (text, completeness);
                Cache[key] = baseResult;
            }
        }

        if (compat)
        {
            var (patchLines, hasPatches) = MechanismCompatibility.ReadExternalHarmonyPatches(
                MechanismCompatibility.CollectInspectableMethods(powerType));
            if (hasPatches)
            {
                return (
                    MechanismCompatibility.AppendExternalPatchLines(baseResult.Text, patchLines),
                    MechanismCompleteness.Partial);
            }
        }

        return baseResult;
    }

    private static string? DescribeFallback(Type powerType, bool includeMultiplayerScale)
    {
        var reader = new NativeRuleText();
        var (rawLines, _) = reader.ReadHooksCompatible(powerType);
        var prefix = NativeRuleText.ModelLabel(powerType) + " · ";
        var cleaned = new List<string>(rawLines.Count);
        foreach (var raw in rawLines)
        {
            var line = raw.StartsWith(prefix, StringComparison.Ordinal)
                ? raw[prefix.Length..]
                : raw;
            if (!includeMultiplayerScale && line.StartsWith(MultiplayerScalePrefix, StringComparison.Ordinal))
                continue;
            if (!string.IsNullOrWhiteSpace(line) && !cleaned.Contains(line, StringComparer.Ordinal))
                cleaned.Add(line);
        }

        reader.ReadGeneratedCards(cleaned);
        if (cleaned.Count == 0)
            return null;

        try
        {
            var canonical = ModelDb.GetByIdOrNull<PowerModel>(ModelDb.GetId(powerType));
            if (canonical is { AllowNegative: false }
                && canonical.Type is MegaCrit.Sts2.Core.Entities.Powers.PowerType.Buff or MegaCrit.Sts2.Core.Entities.Powers.PowerType.Debuff
                && powerType.GetProperty(
                    nameof(PowerModel.TypeForCurrentAmount),
                    System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.DeclaredOnly) is null)
            {
                cleaned.Insert(0, $"Type: {canonical.Type}");
            }
        }
        catch
        {
            // Omit polarity line if canonical metadata cannot be resolved.
        }

        return string.Join("\n", cleaned);
    }

    internal static (string? Text, IReadOnlySet<string> Gaps) Describe(Type powerType, bool includeMultiplayerScale = false)
    {
        var reader = new NativeRuleText();
        var rawLines = new List<string>();
        reader.ReadHooks(powerType, rawLines);
        if (reader.Gaps.Count > 0)
        {
            if (reader.Gaps.Count == 1
                && reader.Gaps.Contains("AfterCardDrawn/CardEnergyCost.SetThisCombat")
                && DescribeDrawnCostRandomizer(powerType) is { } randomizerRule)
            {
                return (randomizerRule, new HashSet<string>());
            }
            return (null, reader.Gaps);
        }

        var prefix = NativeRuleText.ModelLabel(powerType) + " · ";
        var cleaned = new List<string>(rawLines.Count);
        foreach (var raw in rawLines)
        {
            var line = raw.StartsWith(prefix, StringComparison.Ordinal)
                ? raw[prefix.Length..]
                : raw;
            if (!includeMultiplayerScale && line.StartsWith(MultiplayerScalePrefix, StringComparison.Ordinal))
                continue;
            if (!string.IsNullOrWhiteSpace(line))
                cleaned.Add(line);
        }

        reader.ReadGeneratedCards(cleaned);
        if (reader.Gaps.Count > 0)
            return (null, reader.Gaps);

        if (cleaned.Count > 0)
        {
            try
            {
                var canonical = ModelDb.GetByIdOrNull<PowerModel>(ModelDb.GetId(powerType));
                if (canonical is { AllowNegative: false }
                    && canonical.Type is MegaCrit.Sts2.Core.Entities.Powers.PowerType.Buff or MegaCrit.Sts2.Core.Entities.Powers.PowerType.Debuff
                    && powerType.GetProperty(
                        nameof(PowerModel.TypeForCurrentAmount),
                        System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.DeclaredOnly) is null)
                {
                    cleaned.Insert(0, $"Type: {canonical.Type}");
                }
            }
            catch
            {
                // Omit polarity line if canonical metadata cannot be resolved.
            }
        }

        return (cleaned.Count > 0 ? string.Join("\n", cleaned) : null, reader.Gaps);
    }

    private static string? DescribeDrawnCostRandomizer(Type powerType)
    {
        const System.Reflection.BindingFlags declared =
            System.Reflection.BindingFlags.Instance
            | System.Reflection.BindingFlags.Public
            | System.Reflection.BindingFlags.NonPublic
            | System.Reflection.BindingFlags.DeclaredOnly;
        var afterDraw = powerType.GetMethod("AfterCardDrawn", declared);
        if (afterDraw is null)
            return null;
        var body = NativeRuleBody.Read(afterDraw);
        if (body.Incomplete)
            return null;
        var setCost = body.Calls.FirstOrDefault(s =>
            s.Call.Method.Name == "SetThisCombat"
            && s.Call.Method.DeclaringType?.Name == "CardEnergyCost");
        if (setCost is null)
            return null;
        var nextHelper = powerType.GetMethod("NextEnergyCost", declared);
        if (nextHelper is null)
            return null;
        if (setCost.Call.Arguments.FirstOrDefault() is not NativeRuleBody.Call { Method: System.Reflection.MethodInfo costGetter }
            || costGetter != nextHelper)
        {
            return null;
        }
        var helperBody = NativeRuleBody.Read(nextHelper);
        if (helperBody.Incomplete)
            return null;
        var rngUpper = helperBody.Returns
            .Select(r => r.Value)
            .OfType<NativeRuleBody.Call>()
            .FirstOrDefault(c => c.Method.Name == "NextInt" && c.Arguments is [NativeRuleBody.Constant { Data: int }]);
        if (rngUpper?.Arguments[0] is not NativeRuleBody.Constant { Data: int upper } || upper <= 1)
            return null;
        var prefix = "";
        try
        {
            var canonical = ModelDb.GetByIdOrNull<PowerModel>(ModelDb.GetId(powerType));
            if (canonical is { AllowNegative: false }
                && canonical.Type is MegaCrit.Sts2.Core.Entities.Powers.PowerType.Buff or MegaCrit.Sts2.Core.Entities.Powers.PowerType.Debuff)
            {
                prefix = $"Type: {canonical.Type}\n";
            }
        }
        catch
        {
            // Ignore canonical lookup failure.
        }
        return $"{prefix}After owner draws a card with nonnegative canonical Energy cost, randomizes its Energy cost to 0–{upper - 1} for the rest of combat.";
    }
}
