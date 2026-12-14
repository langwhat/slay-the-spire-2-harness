using System.Reflection;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.MonsterMoves.Intents;
using MegaCrit.Sts2.Core.MonsterMoves.MonsterMoveStateMachine;
using static Sts2Mod.Observation.NativeRuleBody;

namespace Sts2Mod.Observation;

internal sealed partial class NativeRuleText
{
    internal bool AreConditionsLiveForCurrentRun(Test[] conditions)
        => conditions.All(IsCurrentRun);

    internal (string? GuardText, bool IsNever) TryFormatGuardForFallback(Test[] conditions, string? hookName = null)
    {
        if (conditions.Length == 0)
            return ("", false);
        var savedGaps = _gaps.ToArray();
        var savedHookName = _activeHookName;
        try
        {
            if (hookName is not null)
                _activeHookName = hookName;
            var guard = Guard(conditions);
            if (guard == Never)
                return (null, true);
            return (guard, false);
        }
        catch
        {
            return (null, false);
        }
        finally
        {
            _activeHookName = savedHookName;
            _gaps.Clear();
            foreach (var g in savedGaps)
                _gaps.Add(g);
        }
    }

    internal string? TryFormatValueForFallback(Value? value)
    {
        if (value is null)
            return null;
        var savedGaps = _gaps.ToArray();
        try
        {
            return ValueText(value);
        }
        catch
        {
            return null;
        }
        finally
        {
            _gaps.Clear();
            foreach (var g in savedGaps)
                _gaps.Add(g);
        }
    }

    internal (List<string> Effects, bool Incomplete, IReadOnlySet<(int Epoch, int Index, string ActionKey)> CoveredSteps) ReadEffectsForCompatibility(
        MethodInfo method,
        Type? power = null)
    {
        var covered = new HashSet<(int Epoch, int Index, string ActionKey)>();
        var previousCovered = _coveredTopLevelSteps;
        _coveredTopLevelSteps = covered;
        try
        {
            var (effects, incomplete) = ReadEffects(method, power);
            return (effects.Select(e => e.Text).ToList(), incomplete, covered);
        }
        finally
        {
            _coveredTopLevelSteps = previousCovered;
        }
    }

    internal (List<string> Effects, bool HasGap, bool KillsSelf) ReadMoveWithCompatibility(
        MethodInfo method,
        MoveState move)
    {
        var covered = new HashSet<(int Epoch, int Index, string ActionKey)>();
        var previousCovered = _coveredTopLevelSteps;
        _coveredTopLevelSteps = covered;
        (List<Effect> Effects, bool Incomplete) read;
        try
        {
            read = ReadEffects(method);
        }
        finally
        {
            _coveredTopLevelSteps = previousCovered;
        }

        var (effects, incomplete) = read;
        var hasAttackIntent = move.Intents.Any(intent => intent is AttackIntent);
        var hasAttackEffect = effects.Any(effect => effect.Attack);
        var intentMismatch = (hasAttackIntent && !hasAttackEffect)
            || (move.Intents.Any(intent => intent is BuffIntent or DebuffIntent or DefendIntent) && effects.Count == 0);
        var killsSelf = effects.Any(effect => effect.KillsSelf);

        if (!incomplete && !intentMismatch)
            return (effects.Select(effect => effect.Text).ToList(), false, killsSelf);

        Gap(move.Id);

        var rendered = effects.Select(e => e.Text).Where(t => !string.IsNullOrWhiteSpace(t)).ToList();
        var fallback = MechanismCompatibility.DescribeFallbackMethod(method, this, coveredSteps: covered);
        if (fallback is not null)
        {
            var tag = rendered.Count > 0 ? "[approx, order unconfirmed]" : "[approx]";
            var approx = $"{tag} {fallback}";
            if (!rendered.Contains(approx, StringComparer.Ordinal))
                rendered.Add(approx);
        }
        else if (hasAttackIntent && !hasAttackEffect)
        {
            var tag = rendered.Count > 0 ? "[approx, order unconfirmed]" : "[approx]";
            rendered.Add($"{tag} attack (unresolved move details)");
        }
        return (rendered, true, killsSelf);
    }

    internal (List<string> Lines, bool UsedFallback) ReadHooksCompatible(
        Type type,
        IEnumerable<MethodInfo>? dispatchedOverrides = null)
    {
        var power = typeof(PowerModel).IsAssignableFrom(type);
        var isRelic = typeof(RelicModel).IsAssignableFrom(type);
        var modelWithHooks = power || isRelic || typeof(AfflictionModel).IsAssignableFrom(type);
        var previousOwner = _hookOwner;
        _hookOwner = modelWithHooks ? type : null;
        try
        {
            return ReadHooksCompatibleCore(type, power, isRelic, dispatchedOverrides);
        }
        finally
        {
            _hookOwner = previousOwner;
        }
    }

    private (List<string> Lines, bool UsedFallback) ReadHooksCompatibleCore(
        Type type,
        bool power,
        bool isRelic,
        IEnumerable<MethodInfo>? dispatchedOverrides)
    {
        var targetLines = new List<string>();
        var usedFallback = false;
        var powerPrefix = power ? PowerLabel(type) + " · " : "";
        var handledSlots = new HashSet<MethodInfo>();
        var preHandled = new HashSet<string>(StringComparer.Ordinal);

        if (power || isRelic)
        {
            if (power)
            {
                ReadSpecialPowerHooks(type, powerPrefix, preHandled, targetLines);
                ReadDamageCapHooks(type, powerPrefix, preHandled, targetLines);
            }
            ReadFoolHooks(type, powerPrefix, preHandled, targetLines);
            ReadCrossCharHooks(type, powerPrefix, preHandled, targetLines);
            ReadPlayerResourceHooks(type, powerPrefix, preHandled, targetLines);
            ReadPowerReceptionHooks(type, powerPrefix, preHandled, targetLines);
            ReadMacroHooks(type, powerPrefix, preHandled, targetLines);
            foreach (var name in preHandled)
            {
                if (FindOverride(type, name) is { } preMethod)
                    handledSlots.Add(preMethod.GetBaseDefinition());
            }
        }

        if (power && MutableDynamicKeys(type) is { Count: > 0 } mutableKeys
            && TryGetCanonicalPower(type) is { } canonicalPower)
        {
            var displayedKey = DisplayedDynamicKey(type);
            var nonZeroDefaults = mutableKeys.Order(StringComparer.Ordinal)
                .Where(k => k != "DisplayAmount" && canonicalPower.DynamicVars.TryGetValue(k, out var v) && v.BaseValue != 0m)
                .Select(k => $"counter {HumanizeLower(k)} starts at {Number(canonicalPower.DynamicVars[k].BaseValue)}{(string.Equals(k, displayedKey, StringComparison.Ordinal) ? " (shown as display_amount)" : "")}")
                .ToArray();
            if (nonZeroDefaults.Length > 0)
                targetLines.Add($"{powerPrefix}Initial state: {string.Join("; ", nonZeroDefaults)}");
        }

        foreach (var (name, rawTiming) in Hooks)
        {
            if (FindOverride(type, name) is not { } method || !handledSlots.Add(method.GetBaseDefinition()))
                continue;
            var timing = name == "AfterOstyRevived"
                ? $"After {ModelLabel(typeof(MegaCrit.Sts2.Core.Models.Monsters.Osty))} revives"
                : rawTiming;
            AppendHookEffectsWithFallback(method, power ? type : null, powerPrefix, timing, targetLines, ref usedFallback);
        }

        var includeMultiplayer = IsMultiplayer();
        foreach (var (name, neutral, timing, format) in ValueHooks)
        {
            if (FindOverride(type, name) is not { } hook || !handledSlots.Add(hook.GetBaseDefinition()))
                continue;
            if (name == "GetScaledAmountForMultiplayer" && !includeMultiplayer)
                continue;
            var rendered = ReadValueHook(hook, neutral, format, out var adjusters);
            if (rendered is null)
            {
                Gap($"{type.Name}.{name}");
                if (MechanismCompatibility.DescribeFallbackMethod(hook, this) is { } fallback)
                {
                    targetLines.Add($"{powerPrefix}{timing}: [approx] {fallback}");
                    usedFallback = true;
                }
                continue;
            }
            if (rendered.Count == 0)
                continue;
            var adjusted = adjusters.Count == 0 ? "" : $" (then adjusted by {string.Join(", ", adjusters)} when present)";
            targetLines.Add($"{powerPrefix}{timing}: {string.Join("; ", rendered)}{adjusted}");
        }

        if (FindOverride(type, "TryModifyKeywordsInCombat") is { } keywordHook
            && handledSlots.Add(keywordHook.GetBaseDefinition()))
        {
            var rendered = ReadKeywordHook(keywordHook);
            if (rendered is null)
            {
                Gap($"{type.Name}.{keywordHook.Name}");
                if (MechanismCompatibility.DescribeFallbackMethod(keywordHook, this) is { } fallback)
                {
                    targetLines.Add($"{powerPrefix}Card keywords in combat: [approx] {fallback}");
                    usedFallback = true;
                }
            }
            else if (rendered.Count != 0)
            {
                targetLines.Add($"{powerPrefix}Card keywords in combat: {string.Join("; ", rendered)}");
            }
        }

        if (FindOverride(type, "TryModifyRestSiteOptions") is { } restOptionHook
            && handledSlots.Add(restOptionHook.GetBaseDefinition()))
        {
            var rendered = ReadRestSiteOptionHook(restOptionHook);
            if (rendered is null)
            {
                Gap($"{type.Name}.{restOptionHook.Name}");
                if (MechanismCompatibility.DescribeFallbackMethod(restOptionHook, this) is { } fallback)
                {
                    targetLines.Add($"{powerPrefix}Rest site options: [approx] {fallback}");
                    usedFallback = true;
                }
            }
            else if (rendered.Count != 0)
            {
                targetLines.Add($"{powerPrefix}Rest site options: {string.Join("; ", rendered)}");
            }
        }

        foreach (var query in type.GetMethods(Declared).Where(method => method.ReturnType == typeof(bool)
            && (method.Name.StartsWith("Should", StringComparison.Ordinal) || method.Name == "get_OwnerIsSecondaryEnemy")
            && IsHookOverride(method)
            && method.GetBaseDefinition().DeclaringType != typeof(MonsterModel)))
        {
            if (!handledSlots.Add(query.GetBaseDefinition()))
                continue;
            var rendered = ReadQuery(query);
            if (rendered is null)
            {
                Gap($"{type.Name}.{query.Name}");
                if (MechanismCompatibility.DescribeFallbackMethod(query, this) is { } fallback)
                {
                    targetLines.Add($"{powerPrefix}{QueryLabel(query.Name)}: [approx] {fallback}");
                    usedFallback = true;
                }
            }
            else if (rendered.Count != 0)
            {
                targetLines.Add($"{powerPrefix}{QueryLabel(query.Name)}: {string.Join("; ", rendered)}");
            }
        }

        var allUnhandled = UnhandledHookOverrides(dispatchedOverrides ?? NativeHookDispatch.Overrides(type), handledSlots).ToArray();
        if (isRelic
            && (targetLines.Count > 0 || usedFallback || allUnhandled.Any(u => u.Name != "AfterObtained"))
            && FindOverride(type, "AfterObtained") is { } obtainedHook
            && handledSlots.Add(obtainedHook.GetBaseDefinition()))
        {
            var prevHook = _activeHookName;
            _activeHookName = "AfterObtained";
            try
            {
                var beforeCount = targetLines.Count;
                AppendHookEffectsWithFallback(obtainedHook, null, powerPrefix, "On obtaining this relic", targetLines, ref usedFallback);
                if (targetLines.Count == beforeCount + 1)
                {
                    var line = targetLines[^1];
                    targetLines.RemoveAt(targetLines.Count - 1);
                    targetLines.Insert(0, line);
                }
            }
            finally
            {
                _activeHookName = prevHook;
            }
        }

        foreach (var unhandled in allUnhandled.Where(u => !handledSlots.Contains(u.GetBaseDefinition())))
        {
            Gap($"{unhandled.DeclaringType?.Name}.{unhandled.Name}");
            var timing = MechanismCompatibility.HumanizeHookTiming(unhandled.Name);
            if (unhandled.ReturnType == typeof(Task) || unhandled.ReturnType == typeof(void))
            {
                AppendHookEffectsWithFallback(unhandled, power ? type : null, powerPrefix, timing, targetLines, ref usedFallback, markFallbackEvenIfClean: true);
            }
            else if (MechanismCompatibility.DescribeFallbackMethod(unhandled, this) is { } fallback)
            {
                targetLines.Add($"{powerPrefix}{timing}: [approx] {fallback}");
                usedFallback = true;
            }
        }

        return (targetLines, usedFallback);
    }

    private void AppendHookEffectsWithFallback(
        MethodInfo method,
        Type? power,
        string powerPrefix,
        string timing,
        List<string> targetLines,
        ref bool usedFallback,
        bool markFallbackEvenIfClean = false)
    {
        var covered = new HashSet<(int Epoch, int Index, string ActionKey)>();
        var previousCovered = _coveredTopLevelSteps;
        _coveredTopLevelSteps = covered;
        (List<Effect> Effects, bool Incomplete) read;
        try
        {
            read = ReadEffects(method, power);
        }
        finally
        {
            _coveredTopLevelSteps = previousCovered;
        }

        var (effects, hookIncomplete) = read;
        if (!hookIncomplete && effects.Count != 0)
        {
            var trigger = effects.Select(effect => effect.Trigger).FirstOrDefault(trigger => trigger is not null) ?? timing;
            var bodyText = string.Join("; ", effects.Select(effect => effect.Text));
            (trigger, bodyText) = SimplifyTurnSideTrigger(trigger, bodyText, effects.Count);
            targetLines.Add($"{powerPrefix}{trigger}: {bodyText}");
            if (markFallbackEvenIfClean)
                usedFallback = true;
            return;
        }

        if (!hookIncomplete)
            return;

        var parts = new List<string>();
        foreach (var effect in effects)
        {
            if (!string.IsNullOrWhiteSpace(effect.Text))
                parts.Add(effect.Text);
        }

        if (MechanismCompatibility.DescribeFallbackMethod(method, this, coveredSteps: covered) is { } fallback)
        {
            var tag = parts.Count > 0 ? "[approx, order unconfirmed]" : "[approx]";
            parts.Add($"{tag} {fallback}");
        }

        if (parts.Count > 0)
        {
            var trigger = effects.Select(effect => effect.Trigger).FirstOrDefault(trigger => trigger is not null) ?? timing;
            targetLines.Add($"{powerPrefix}{trigger}: {string.Join("; ", parts)}");
            usedFallback = true;
        }
    }
}
