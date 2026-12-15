using System.Collections;
using System.Collections.Concurrent;
using System.Globalization;
using System.Reflection;
using System.Reflection.Emit;
using MegaCrit.Sts2.Core.CardSelection;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Ascension;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Merchant;
using MegaCrit.Sts2.Core.Events;
using MegaCrit.Sts2.Core.Factories;
using MegaCrit.Sts2.Core.Helpers;
using MegaCrit.Sts2.Core.Localization;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Rewards;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;
using MegaCrit.Sts2.Core.ValueProps;
using Sts2Mod.Core.Observation;
using static Sts2Mod.Observation.NativeRuleBody;

namespace Sts2Mod.Observation;

internal static class EventMechanismReader
{
    private const BindingFlags DeclaredInstance = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly;

    private static readonly PropertyInfo? OptionChosen = typeof(EventOption).GetProperty(
        "OnChosen",
        BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
    private static readonly ConcurrentDictionary<(bool HasWearyTraveler, bool IsDread, string Language), string?> ActCache = new();
    private static readonly ConcurrentDictionary<MethodInfo, NativeRuleBody> BodyCache = new();
    private static readonly ConcurrentDictionary<string, byte> LoggedGaps = new(StringComparer.Ordinal);

    private static void PushWarning(string message)
    {
        if (MegaCrit.Sts2.Core.Nodes.NGame.Instance is not null)
            Godot.GD.PushWarning(message);
    }

    private static NativeRuleBody ReadBody(MethodInfo method)
        => BodyCache.GetOrAdd(method, static m => NativeRuleBody.Read(m));

    internal static bool HasWearyTraveler(RunState run)
    {
        if (RunManager.Instance.IsInProgress)
            return RunManager.Instance.HasAscension(AscensionLevel.WearyTraveler);
        return HasWearyTraveler(run.AscensionLevel, run.GameMode);
    }

    internal static bool HasWearyTraveler(int ascensionLevel, GameMode gameMode)
    {
        if (gameMode == GameMode.Blitz)
        {
            for (var level = 1; level <= ascensionLevel; level++)
            {
                if (AscensionHelper.GetLevelForBlitz(level) == AscensionLevel.WearyTraveler)
                    return true;
            }
            return false;
        }
        return ascensionLevel >= (int)AscensionLevel.WearyTraveler;
    }

    public static string? ReadActTransition(RunState run)
    {
        try
        {
            if (run.CurrentActIndex + 1 >= run.Acts.Count)
                return null;

            var hasWearyTraveler = HasWearyTraveler(run);
            var isDread = run.GameMode == GameMode.Dread;
            var language = LocManager.Instance?.Language ?? "";
            var cacheKey = (hasWearyTraveler, isDread, language);
            if (ActCache.TryGetValue(cacheKey, out var cached))
                return cached;

            var text = DescribeActTransition(hasWearyTraveler, isDread);
            ActCache[cacheKey] = text;
            return text;
        }
        catch (Exception error)
        {
            if (LoggedGaps.TryAdd("AncientEventModel.BeforeEventStarted", 0))
                PushWarning($"[sts2agent] Act transition mechanism unavailable: {error.Message}");
            return null;
        }
    }

    internal static string? DescribeActTransition(bool hasWearyTraveler, bool isDread = false)
    {
        var method = typeof(AncientEventModel).GetMethod("BeforeEventStarted", DeclaredInstance);
        if (method is null)
            return null;

        var body = NativeRuleBody.Read(method);
        if (body.Incomplete)
            return null;

        decimal? wearyFactor = null;
        var hasFullMissingHpBranch = false;
        foreach (var step in body.Calls)
        {
            if (step.Call.Method.DeclaringType != typeof(CreatureCmd) || step.Call.Method.Name != nameof(CreatureCmd.Heal))
                continue;
            if (step.Conditions.Any(c => c is { Expected: true, Value: Operation { Operator: "isinst" } }))
                continue;
            if (step.Call.Arguments.Length < 2)
                continue;

            var healArg = step.Call.Arguments[1];
            var checksWearyTrue = step.Conditions.Any(cond =>
                cond is { Expected: true, Value: Call { Method.Name: "HasAscension", Arguments: [Constant { Data: (int)AscensionLevel.WearyTraveler }] } });
            var checksWearyFalse = step.Conditions.Any(cond =>
                cond is { Expected: false, Value: Call { Method.Name: "HasAscension", Arguments: [Constant { Data: (int)AscensionLevel.WearyTraveler }] } });

            if (checksWearyTrue
                && healArg is Call { Method.Name: "op_Multiply", Arguments: [var baseMissing, var factorArg] }
                && IsMissingHpExpression(baseMissing)
                && ReadDecimalLiteral(factorArg) is { } factor)
            {
                wearyFactor = factor;
            }
            else if (checksWearyFalse && IsMissingHpExpression(healArg))
            {
                hasFullMissingHpBranch = true;
            }
        }

        if (wearyFactor is null || !hasFullMissingHpBranch)
            return null;

        var healRule = hasWearyTraveler
            ? $"Entering the next act's opening Ancient room after defeating this act's boss(es) heals floor({wearyFactor.Value.ToString("0.########", CultureInfo.InvariantCulture)} × missing HP)."
            : "Entering the next act's opening Ancient room after defeating this act's boss(es) heals 100% of missing HP.";

        if (!isDread)
            return healRule;

        var dreadCurseRule = DescribeDreadActTransitionCurse();
        return dreadCurseRule is null
            ? $"{healRule} [approx] Dread mode act-transition effect could not be fully verified."
            : $"{healRule} {dreadCurseRule}";
    }

    private static string? DescribeDreadActTransitionCurse()
    {
        var method = typeof(MegaCrit.Sts2.Core.Models.Dread.DreadRunModel).GetMethod("AfterActEntered", DeclaredInstance);
        if (method is null)
            return null;

        var body = NativeRuleBody.Read(method);
        if (body.Incomplete)
            return null;

        var addStep = body.Calls.FirstOrDefault(step =>
            step.Call.Method.DeclaringType == typeof(CardPileCmd)
            && step.Call.Method.Name == nameof(CardPileCmd.AddCursesToDeck));
        if (addStep is null || addStep.Call.Arguments.Length < 2)
            return null;

        // Verify the call is guarded by CurrentActIndex > 0 (i.e. not Act 1 entry).
        var guardedPastFirstAct = addStep.Conditions.Any(c =>
            c.Value is Operation { Left: Call { Method.Name: "get_CurrentActIndex" }, Right: Constant { Data: 0 } } op
            && ((op.Operator is "ble" or "ble.un" && !c.Expected)
                || (op.Operator is "bgt" or "bgt.un" or "cgt" or "cgt.un" && c.Expected)));
        if (!guardedPastFirstAct)
            return null;

        // Verify the curse card flows directly into the first argument (single-element list wrapper) and targets run players.
        var cardType = FindCurseCardType(addStep.Call.Arguments[0]);
        var iteratesPlayers = body.Calls.Any(s => s.Order < addStep.Order && s.Call.Method.Name == "get_Players");
        if (cardType is null || !iteratesPlayers)
            return null;

        return $"Dread mode also adds 1 {NativeRuleText.ModelLabel(cardType)} to your deck upon entering the next act.";
    }

    private static Type? FindCurseCardType(Value? value) => value switch
    {
        null => null,
        Call { Method: { DeclaringType: var dt, Name: nameof(ModelDb.Card), IsGenericMethod: true } m }
            when dt == typeof(ModelDb) => m.GetGenericArguments()[0],
        Call call => call.Arguments.Select(FindCurseCardType).FirstOrDefault(t => t is not null)
                     ?? FindCurseCardType(call.Receiver),
        _ => null,
    };

    private static bool IsMissingHpExpression(Value expr) => expr switch
    {
        Call { Method.Name: "op_Implicit", Arguments: [var inner] } => IsMissingHpExpression(inner),
        Operation { Operator: "sub", Left: Call { Method.Name: "get_MaxHp" }, Right: Call { Method.Name: "get_CurrentHp" } } => true,
        _ => false,
    };

    public static string? ReadEvent(
        EventModel activeEvent,
        IReadOnlyList<(string Title, EventOption Option)> visibleOptions,
        bool isFakeMerchant)
        => ReadEventWithCompleteness(activeEvent, visibleOptions, isFakeMerchant).Text;

    public static bool ChosenOptionOffersEnchantment(EventModel activeEvent, EnchantmentModel enchantment)
    {
        var chosen = activeEvent.CurrentOptions
            .Where(option => option.WasChosen && option.Relic is null)
            .Select(option => (option.Title.GetFormattedText(), option))
            .ToArray();
        var matches = false;
        ReadEventWithCompleteness(activeEvent, chosen, false,
            (_, offered) => matches |= offered.Id == enchantment.Id);
        return matches;
    }

    public static (string? Text, MechanismCompleteness Completeness) ReadEventWithCompleteness(
        EventModel activeEvent,
        IReadOnlyList<(string Title, EventOption Option)> visibleOptions,
        bool isFakeMerchant,
        Action<EventOption, EnchantmentModel>? publishEnchantment = null,
        Action<EventOption, Type>? publishRelic = null,
        string language = "")
    {
        var eventId = activeEvent.Id.ToString();
        try
        {
            var eventType = activeEvent.GetType();
            var optionMethods = new List<MethodBase>();

            if (MechanismCompatibility.TryReadDeclaredMechanism(eventType, activeEvent, language) is { } declared)
            {
                var enchantments = new HashSet<EnchantmentModel>();
                var relics = publishRelic is not null ? new HashSet<Type>() : null;
                foreach (var (_, option) in visibleOptions)
                {
                    if (option.IsProceed || OptionChosen?.GetValue(option) is not Delegate onChosen)
                        continue;
                    var resolvedMethod = UnwrapOptionMethod(activeEvent, onChosen);
                    optionMethods.Add(onChosen.Method);
                    optionMethods.Add(resolvedMethod);
                    if (publishEnchantment is null && publishRelic is null)
                        continue;
                    enchantments.Clear();
                    relics?.Clear();
                    var (_, gap) = DescribeOption(activeEvent, option, onChosen, enchantments, relics);
                    if (gap is not null)
                        continue;
                    foreach (var enchantment in enchantments)
                        publishEnchantment?.Invoke(option, enchantment);
                    if (relics is not null)
                    {
                        foreach (var relicType in relics)
                            publishRelic?.Invoke(option, relicType);
                    }
                }

                if (optionMethods.Count > 0)
                {
                    var (patchLines, hasPatches) = MechanismCompatibility.ReadExternalHarmonyPatches(optionMethods);
                    if (hasPatches)
                    {
                        return (
                            MechanismCompatibility.AppendExternalPatchLines(declared, patchLines),
                            MechanismCompleteness.Partial);
                    }
                }

                return (declared, MechanismCompleteness.Complete);
            }

            // Method IL bodies are cached by MethodInfo; dynamic option values are always rendered
            // against the live activeEvent instance so stateful events (e.g. AbyssalBaths) stay fresh.
            var lines = new List<string>();
            var gapCount = 0;
            if (isFakeMerchant)
            {
                CollectFakeMerchantInspectableMethods(eventType, optionMethods);
                var (merchantLine, merchantGap) = DescribeFakeMerchant(eventType);
                if (merchantGap is not null)
                {
                    gapCount++;
                    var gapKey = $"{eventId}:FoulPotionThrown:{merchantGap}";
                    if (LoggedGaps.TryAdd(gapKey, 0))
                        PushWarning($"[sts2agent] Unresolved native event rule for {gapKey}");
                    if (merchantLine is not null)
                    {
                        lines.Add(merchantLine.StartsWith("[approx] ", StringComparison.Ordinal)
                            ? merchantLine
                            : $"[approx] {merchantLine}");
                    }
                }
                else if (merchantLine is not null)
                {
                    lines.Add(merchantLine);
                }
            }

            if (!activeEvent.IsFinished && activeEvent is not MegaCrit.Sts2.Core.Models.Events.TheArchitect)
            {
                var enchantments = new HashSet<EnchantmentModel>();
                var relics = publishRelic is not null ? new HashSet<Type>() : null;
                foreach (var (title, option) in visibleOptions)
                {
                    if (option.IsProceed || OptionChosen?.GetValue(option) is not Delegate onChosen)
                        continue;
                    var resolvedMethod = UnwrapOptionMethod(activeEvent, onChosen);
                    optionMethods.Add(onChosen.Method);
                    optionMethods.Add(resolvedMethod);
                    if (activeEvent is AncientEventModel && option.Relic is not null && IsSimpleAncientRelicPick(onChosen.Method))
                        continue;

                    enchantments.Clear();
                    relics?.Clear();
                    var (summary, gap) = DescribeOption(activeEvent, option, onChosen, enchantments, relics);
                    if (gap is not null)
                    {
                        gapCount++;
                        var gapKey = $"{eventId}:{resolvedMethod.Name}:{gap}";
                        if (LoggedGaps.TryAdd(gapKey, 0))
                            PushWarning($"[sts2agent] Unresolved native event option rule for {gapKey}");
                        if (MechanismCompatibility.DescribeFallbackMethod(resolvedMethod, new NativeRuleText()) is { } fallback)
                            lines.Add($"Option [{title}]: [approx] {fallback}");
                        continue;
                    }

                    if (summary is null)
                        continue;
                    lines.Add($"Option [{title}]: {summary}");
                    foreach (var enchantment in enchantments)
                        publishEnchantment?.Invoke(option, enchantment);
                    if (relics is not null)
                    {
                        foreach (var relicType in relics)
                            publishRelic?.Invoke(option, relicType);
                    }
                }
            }

            if (optionMethods.Count > 0)
            {
                var (patchLines, hasPatches) = MechanismCompatibility.ReadExternalHarmonyPatches(optionMethods);
                if (hasPatches)
                {
                    lines.AddRange(patchLines);
                    gapCount++;
                }
            }

            var text = lines.Count > 0 ? string.Join("\n", lines) : null;
            return (text, EnemyMechanismReader.ClassifyCompleteness(text, gapCount));
        }
        catch (Exception error)
        {
            if (LoggedGaps.TryAdd(eventId, 0))
                PushWarning($"[sts2agent] Event mechanism unavailable for {eventId}: {error.Message}");
            return (null, MechanismCompleteness.Unavailable);
        }
    }

    internal static (string? Text, IReadOnlySet<string> Gaps) DescribeEventTypeForProbe(Type eventType)
    {
        var gaps = new HashSet<string>(StringComparer.Ordinal);
        var lines = new List<string>();
        var describedFakeMerchant = false;
        if (eventType.Name == "FakeMerchant")
        {
            var (fmLine, fmGap) = DescribeFakeMerchant(eventType);
            if (fmLine is not null)
                lines.Add(fmLine);
            if (fmGap is not null)
                gaps.Add($"FoulPotionThrown/{fmGap}");
            describedFakeMerchant = true;
        }

        var canonical = ModelDb.GetByIdOrNull<EventModel>(ModelDb.GetId(eventType))
            ?? Activator.CreateInstance(eventType, nonPublic: true) as EventModel;
        if (canonical is null)
            return (null, gaps);

        foreach (var method in eventType.GetMethods(DeclaredInstance))
        {
            if (method.ReturnType != typeof(Task)
                || method.IsSpecialName
                || method.Name is "BeforeEventStarted" or "AfterEventStarted" or "Resume"
                || (describedFakeMerchant && method.Name == "FoulPotionThrown"))
            {
                continue;
            }

            var parameters = method.GetParameters();
            if (parameters.Length > 1 || (parameters.Length == 1 && !typeof(AbstractModel).IsAssignableFrom(parameters[0].ParameterType)))
                continue;

            var (summary, gap) = DescribeOptionMethod(canonical, null, method);
            if (gap is not null)
                gaps.Add($"{method.Name}/{gap}");
            else if (summary is not null)
                lines.Add($"{method.Name}: {summary}");
        }

        return (lines.Count > 0 ? string.Join("\n", lines) : null, gaps);
    }

    private enum ClosedInventoryCheck
    {
        Required,
        NotRequired,
        Unresolved,
    }

    private static void CollectFakeMerchantInspectableMethods(Type eventType, List<MethodBase> destination)
    {
        var foulPotionMethods = eventType.GetMethods(DeclaredInstance)
            .Where(m => m.Name == "FoulPotionThrown"
                && m.ReturnType == typeof(Task)
                && m.GetParameters() is [{ ParameterType: var pt }]
                && typeof(PotionModel).IsAssignableFrom(pt));
        foreach (var method in foulPotionMethods)
        {
            destination.Add(method);
            var potionType = method.GetParameters()[0].ParameterType;
            foreach (var targetMethod in potionType
                .GetMethods(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static)
                .Where(m => m.Name == "GetFoulPotionMerchantTarget"
                    && m.GetParameters() is [{ ParameterType: var rt }]
                    && typeof(AbstractRoom).IsAssignableFrom(rt)))
            {
                destination.Add(targetMethod);
            }
        }
    }

    internal static (string? Text, string? Gap) DescribeFakeMerchant(Type eventType)
    {
        var foulPotionMethods = eventType.GetMethods(DeclaredInstance)
            .Where(m => m.Name == "FoulPotionThrown"
                && m.ReturnType == typeof(Task)
                && m.GetParameters() is [{ ParameterType: var pt }]
                && typeof(PotionModel).IsAssignableFrom(pt))
            .ToList();
        if (foulPotionMethods.Count != 1)
            return (null, "unresolved-foul-potion-method");

        var method = foulPotionMethods[0];
        var body = ReadBody(method);
        if (body.Incomplete)
            return (null, "incomplete-foul-potion-body");

        var combatSteps = body.Calls
            .Where(step => step.Call.Method.Name == "EnterCombatWithoutExitingEvent")
            .ToList();
        var returnedTerminals = body.Terminals.Where(t => t.Returned).ToList();
        var combatIndices = combatSteps.Select(s => s.Index).ToHashSet();
        var entersCombatUnconditionally = combatSteps.Count > 0
            && returnedTerminals.Count > 0
            && returnedTerminals.All(t => t.Visited.Any(v => combatIndices.Contains(v.Index)));
        if (!entersCombatUnconditionally)
            return (null, "conditional-or-missing-combat-entry");

        var encounterTypes = combatSteps
            .Select(step => step.Call.Method.IsGenericMethod
                ? step.Call.Method.GetGenericArguments().FirstOrDefault(t => typeof(EncounterModel).IsAssignableFrom(t))
                : null)
            .Distinct()
            .ToList();
        if (encounterTypes.Count != 1 || encounterTypes[0] is not { } encounterType)
            return (null, "unresolved-combat-encounter");

        var encounter = ModelDb.GetByIdOrNull<EncounterModel>(ModelDb.GetId(encounterType))
            ?? Activator.CreateInstance(encounterType, nonPublic: true) as EncounterModel;
        if (encounter is null)
            return (null, "unresolved-encounter-model");

        var foulPotionType = method.GetParameters()[0].ParameterType;
        var potionLabel = NativeRuleText.ModelLabel(foulPotionType);
        var encounterLabel = NativeRuleText.ModelLabel(encounterType);

        var gaps = new List<string>();
        var closedCheck = CheckClosedInventoryForFakeMerchant(foulPotionType);
        if (closedCheck == ClosedInventoryCheck.Unresolved)
            gaps.Add("unresolved-inventory-check");

        // Verify exact extra rewards passed into EnterCombatWithoutExitingEvent<T>(extraRewards, ...).
        // Verify each combat-entry path's exact list instance independently and require every path
        // to produce the exact same fixed-relic and stocked-relic reward set.
        var rewardListRefs = combatSteps
            .Select(step => step.Call.Arguments.Length > 0 ? step.Call.Arguments[0] : null)
            .ToList();
        var allListCtors = rewardListRefs.Count > 0
            && rewardListRefs.All(v => v is Call { Method: ConstructorInfo { DeclaringType: var lt } }
                && lt == typeof(List<Reward>));

        var fixedRelicTypes = new List<Type>();
        var rewardsStockedRelics = false;
        if (allListCtors)
        {
            List<Type>? expectedFixedRelics = null;
            bool? expectedStockedRelics = null;
            var pathMismatchOrUnsafe = false;
            var allVerifiedAddSites = new HashSet<(int Epoch, int Index)>();

            for (var idx = 0; idx < combatSteps.Count; idx++)
            {
                var combatStep = combatSteps[idx];
                var listRef = rewardListRefs[idx]!;
                var listTouches = body.Calls
                    .Where(step => !combatSteps.Contains(step)
                        && (ReferenceEquals(step.Call.Receiver, listRef)
                            || step.Call.Arguments.Any(a => ReferenceEquals(a, listRef))))
                    .ToList();

                var pathFixedRelics = new List<Type>();
                var pathStockedRelics = false;
                var hasUnsafeListMutation = false;
                var seenAddSites = new HashSet<(int Epoch, int Index)>();
                foreach (var touch in listTouches)
                {
                    if (touch.Index >= combatStep.Index
                        || touch.Call.Method.Name != "Add"
                        || touch.Call.Arguments.Length != 1
                        || !ReferenceEquals(touch.Call.Receiver, listRef))
                    {
                        hasUnsafeListMutation = true;
                        break;
                    }

                    var siteKey = (touch.Epoch, touch.Index);
                    if (!seenAddSites.Add(siteKey))
                        continue;

                    // Verify EVERY execution of this Add site (across all paths) targets a combat-passed reward list
                    // with uniform semantics (blocks `(cond ? a : b).Add(rug)` where `b` is not passed to combat,
                    // and `a.Add(cond ? rug : vajra)` where different relics are added at the same site).
                    var allStepsAtSite = body.Calls
                        .Where(s => s.Epoch == touch.Epoch && s.Index == touch.Index)
                        .ToList();
                    if (!allStepsAtSite.All(s => s.Call.Method.Name == "Add"
                        && s.Call.Arguments.Length == 1
                        && rewardListRefs.Any(r => ReferenceEquals(s.Call.Receiver, r))))
                    {
                        hasUnsafeListMutation = true;
                        break;
                    }

                    if (TryExtractFixedRelicRewardType(touch.Call.Arguments[0], out var fixedRelicType))
                    {
                        // Require this Add on listRef to be condition-compatible with combatStep (blocks
                        // `(flag ? a : b).Add(rug); EnterCombat(flag ? b : a)` where every path passes an empty list).
                        var matchingTouchesOnList = allStepsAtSite
                            .Where(s => ReferenceEquals(s.Call.Receiver, listRef)
                                && !ConditionsContradict(combatStep.Conditions, s.Conditions))
                            .ToList();
                        if (matchingTouchesOnList.Count == 0
                            || !allStepsAtSite.All(s =>
                                TryExtractFixedRelicRewardType(s.Call.Arguments[0], out var siteRelicType)
                                && siteRelicType == fixedRelicType))
                        {
                            hasUnsafeListMutation = true;
                            break;
                        }
                        var isUnconditionalAdd = returnedTerminals
                            .Where(t => t.Visited.Contains((combatStep.Epoch, combatStep.Index)))
                            .All(t => t.Visited.Contains(siteKey));
                        if (!isUnconditionalAdd)
                        {
                            gaps.Add("conditional-fixed-relic-reward");
                            continue;
                        }
                        allVerifiedAddSites.Add(siteKey);
                        if (!pathFixedRelics.Contains(fixedRelicType))
                            pathFixedRelics.Add(fixedRelicType);
                        continue;
                    }

                    if (IsStockedShopRelicRewardAdd(touch))
                    {
                        if (!allStepsAtSite.All(IsStockedShopRelicRewardAdd))
                        {
                            hasUnsafeListMutation = true;
                            break;
                        }
                        allVerifiedAddSites.Add(siteKey);
                        if (allStepsAtSite.Any(s => ReferenceEquals(s.Call.Receiver, listRef)
                            && !ConditionsContradictIgnoringStockedFilter(combatStep.Conditions, s.Conditions)))
                        {
                            pathStockedRelics = true;
                        }
                        continue;
                    }

                    gaps.Add("unrecognized-reward-add");
                }

                if (hasUnsafeListMutation)
                {
                    pathMismatchOrUnsafe = true;
                    break;
                }

                pathFixedRelics.Sort((a, b) => StringComparer.Ordinal.Compare(a.FullName, b.FullName));
                if (expectedFixedRelics is null)
                {
                    expectedFixedRelics = pathFixedRelics;
                    expectedStockedRelics = pathStockedRelics;
                }
                else if (!expectedFixedRelics.SequenceEqual(pathFixedRelics) || expectedStockedRelics != pathStockedRelics)
                {
                    pathMismatchOrUnsafe = true;
                    break;
                }
            }

            // Prove no reward list escapes to fields/arrays/refs, no other reward-collection call
            // mutates an aliased reference, no non-async catch block skips adds, and no stocked-relic
            // loop breaks early before completing enumeration.
            if (!pathMismatchOrUnsafe
                && HasUnsafeRewardListAliasOrMutation(
                    method,
                    body,
                    combatSteps,
                    rewardListRefs,
                    allVerifiedAddSites,
                    hasStockedRelicLoop: expectedStockedRelics == true))
            {
                pathMismatchOrUnsafe = true;
            }

            if (pathMismatchOrUnsafe)
            {
                gaps.Add("ambiguous-reward-list");
            }
            else if (expectedFixedRelics is not null)
            {
                fixedRelicTypes.AddRange(expectedFixedRelics);
                rewardsStockedRelics = expectedStockedRelics == true;
            }
        }
        else if (rewardListRefs.Any(v => v is not null && v is not Constant { Data: null } && v is not Call { Method.Name: "Empty" }))
        {
            gaps.Add("ambiguous-reward-list");
        }

        var victoryRewards = new List<string>();
        if (encounter.ShouldGiveRewards && encounter.RoomType is RoomType.Monster or RoomType.Elite)
        {
            var minGold = encounter.MinGoldReward;
            var maxGold = encounter.MaxGoldReward;
            if (maxGold > 0)
            {
                victoryRewards.Add(minGold == maxGold
                    ? $"{minGold} Gold"
                    : $"{minGold}-{maxGold} Gold");
            }
            victoryRewards.Add("a card reward");
            victoryRewards.Add("a chance of a potion");
            if (encounter.RoomType == RoomType.Elite)
                victoryRewards.Add("a relic reward");
        }
        foreach (var relicType in fixedRelicTypes)
            victoryRewards.Add(NativeRuleText.ModelLabel(relicType));
        if (rewardsStockedRelics)
            victoryRewards.Add("any remaining stocked shop relics");

        var inventoryClause = closedCheck == ClosedInventoryCheck.Required
            ? " from the event screen (while the shop inventory is closed)"
            : "";
        var combatSentence = $"Using {potionLabel}{inventoryClause} immediately starts event combat ({encounterLabel}).";
        var rewardSentence = victoryRewards.Count > 0
            ? $" Victory normally awards {FormatEnglishList(victoryRewards)}."
            : "";
        var text = combatSentence + rewardSentence;
        return (text, gaps.Count > 0 ? string.Join(",", gaps.Distinct(StringComparer.Ordinal)) : null);
    }

    private static bool TryExtractFixedRelicRewardType(Value arg, out Type relicType)
    {
        relicType = null!;
        if (arg is not Call { Method: ConstructorInfo { DeclaringType: var rewardType }, Arguments.Length: >= 1 } ctor
            || rewardType != typeof(RelicReward))
        {
            return false;
        }

        var modelArg = ctor.Arguments[0];
        if (modelArg is Call { Method.Name: "ToMutable", Receiver: { } unwrapped })
            modelArg = unwrapped;

        if (modelArg is Call
            {
                Method: { DeclaringType: var declaring, Name: "Relic", IsGenericMethod: true } relicMethod
            }
            && declaring == typeof(ModelDb))
        {
            var candidate = relicMethod.GetGenericArguments()[0];
            if (typeof(RelicModel).IsAssignableFrom(candidate))
            {
                relicType = candidate;
                return true;
            }
        }

        return false;
    }

    private static bool IsStockedShopRelicRewardAdd(Step addStep)
    {
        if (addStep.Call.Arguments[0] is not Call
            {
                Method: ConstructorInfo { DeclaringType: var rewardType },
                Arguments:
                [
                    Call
                    {
                        Method.Name: "get_Model",
                        Receiver: Call
                        {
                            Method.Name: "get_Current",
                            Receiver: Call
                            {
                                Method.Name: "GetEnumerator",
                                Receiver: Call { Method.Name: "get_RelicEntries" }
                            }
                        }
                    },
                    ..
                ]
            }
            || rewardType != typeof(RelicReward))
        {
            return false;
        }

        return addStep.Conditions.Any(cond => cond is
        {
            Expected: true,
            Value: Call
            {
                Method.Name: "get_IsStocked",
                Receiver: Call
                {
                    Method.Name: "get_Current",
                    Receiver: Call
                    {
                        Method.Name: "GetEnumerator",
                        Receiver: Call { Method.Name: "get_RelicEntries" }
                    }
                }
            }
        });
    }

    private static ClosedInventoryCheck CheckClosedInventoryForFakeMerchant(Type foulPotionType)
    {
        var targetMethods = foulPotionType
            .GetMethods(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static)
            .Where(m => m.Name == "GetFoulPotionMerchantTarget"
                && m.GetParameters() is [{ ParameterType: var rt }]
                && typeof(AbstractRoom).IsAssignableFrom(rt))
            .ToList();
        if (targetMethods.Count != 1 || targetMethods[0].GetMethodBody() is not { } targetBody)
            return ClosedInventoryCheck.Unresolved;

        // Fail closed on exception handling clauses (try/catch/finally) because exception edges bypass normal CFG.
        if (targetBody.ExceptionHandlingClauses.Count > 0)
            return ClosedInventoryCheck.Unresolved;

        var instructions = NativeRuleBody.ReadOriginalInstructions(targetMethods[0]);
        var labelToIndex = new Dictionary<Label, int>();
        for (var i = 0; i < instructions.Count; i++)
        {
            foreach (var label in instructions[i].labels)
                labelToIndex[label] = i;
        }

        var buttonIndices = new List<int>();
        for (var i = 0; i < instructions.Count; i++)
        {
            if (instructions[i].operand is MethodBase { Name: "get_MerchantButton", DeclaringType.Name: "NFakeMerchant" })
                buttonIndices.Add(i);
        }
        if (buttonIndices.Count != 1)
            return ClosedInventoryCheck.Unresolved;

        var buttonIdx = buttonIndices[0];
        var fakeInventoryIdx = -1;
        for (var i = buttonIdx - 1; i >= 0; i--)
        {
            if (instructions[i].operand is MethodBase { Name: "get_Inventory", DeclaringType.Name: "NFakeMerchant" })
            {
                fakeInventoryIdx = i;
                break;
            }
        }
        if (fakeInventoryIdx < 0)
        {
            // Never assume "NotRequired" if helper calls or branches precede get_MerchantButton.
            for (var i = 0; i < buttonIdx; i++)
            {
                var op = instructions[i].opcode;
                if (op.FlowControl == FlowControl.Cond_Branch
                    || (op == OpCodes.Call || op == OpCodes.Callvirt)
                        && instructions[i].operand is MethodBase mb
                        && mb.DeclaringType?.Name is not ("NFakeMerchant" or "NEventRoom"))
                {
                    return ClosedInventoryCheck.Unresolved;
                }
            }
            return ClosedInventoryCheck.NotRequired;
        }

        var openChecks = new List<int>();
        for (var i = fakeInventoryIdx + 1; i < buttonIdx; i++)
        {
            if (instructions[i].operand is MethodBase { Name: "get_IsOpen", DeclaringType.Name: "NMerchantInventory" })
                openChecks.Add(i);
        }
        if (openChecks.Count == 0)
            return ClosedInventoryCheck.Unresolved;
        if (openChecks.Count != 1)
            return ClosedInventoryCheck.Unresolved;

        var openIdx = openChecks[0];
        if (openIdx + 1 >= instructions.Count)
            return ClosedInventoryCheck.Unresolved;
        if (!CanReachInstructionWithoutEdge(instructions, labelToIndex, buttonIdx, blockedFrom: null, blockedTo: null))
            return ClosedInventoryCheck.Unresolved;

        // Prove identical NFakeMerchant receiver between get_Inventory and get_MerchantButton (blocks `other.Inventory.IsOpen` vs `merchant.MerchantButton`,
        // ternary receivers, ref-alias writes, and post-check/post-button loop slot mutations), and prove get_IsOpen reads the inventory obtained from fakeInventoryIdx.
        if (!HaveSameUnmodifiedSlotReceiver(instructions, labelToIndex, fakeInventoryIdx, buttonIdx))
            return ClosedInventoryCheck.Unresolved;
        if (!InventoryGetterFeedsIsOpen(instructions, labelToIndex, fakeInventoryIdx, openIdx))
            return ClosedInventoryCheck.Unresolved;

        // Prove full CFG dominance: reading NFakeMerchant.Inventory must strictly dominate both get_IsOpen
        // and get_MerchantButton, and taking the IsOpen == false branch must strictly dominate get_MerchantButton.
        if (CanReachInstructionWithoutEdge(instructions, labelToIndex, openIdx, blockedFrom: fakeInventoryIdx, blockedTo: fakeInventoryIdx + 1))
            return ClosedInventoryCheck.Unresolved;
        if (CanReachInstructionWithoutEdge(instructions, labelToIndex, buttonIdx, blockedFrom: fakeInventoryIdx, blockedTo: fakeInventoryIdx + 1))
            return ClosedInventoryCheck.Unresolved;

        var branch = instructions[openIdx + 1];
        if (branch.labels.Count > 0)
            return ClosedInventoryCheck.Unresolved;
        if ((branch.opcode == OpCodes.Brtrue || branch.opcode == OpCodes.Brtrue_S)
            && branch.operand is Label skipLabel
            && labelToIndex.TryGetValue(skipLabel, out var skipDest)
            && openIdx + 2 < instructions.Count
            && !CanReachInstructionWithoutEdge(instructions, labelToIndex, buttonIdx, blockedFrom: openIdx + 1, blockedTo: openIdx + 2)
            && IsGuaranteedNullReturnPath(instructions, labelToIndex, skipDest)
            && AreAllReturnsNullOrClosedInventoryOrShopOnly(instructions, labelToIndex, openIdx + 1, openIdx + 2))
        {
            return ClosedInventoryCheck.Required;
        }

        if ((branch.opcode == OpCodes.Brfalse || branch.opcode == OpCodes.Brfalse_S)
            && branch.operand is Label enterLabel
            && labelToIndex.TryGetValue(enterLabel, out var enterDest)
            && openIdx + 2 < instructions.Count
            && !CanReachInstructionWithoutEdge(instructions, labelToIndex, buttonIdx, blockedFrom: openIdx + 1, blockedTo: enterDest)
            && IsGuaranteedNullReturnPath(instructions, labelToIndex, openIdx + 2)
            && AreAllReturnsNullOrClosedInventoryOrShopOnly(instructions, labelToIndex, openIdx + 1, enterDest))
        {
            return ClosedInventoryCheck.Required;
        }

        return ClosedInventoryCheck.Unresolved;
    }

    private static bool TryGetSimpleSlotLoad(HarmonyLib.CodeInstruction inst, out bool isArg, out int slot)
    {
        isArg = false;
        if (TryGetLdlocSlot(inst, out slot))
            return true;
        isArg = true;
        var op = inst.opcode;
        if (op == OpCodes.Ldarg_0) { slot = 0; return true; }
        if (op == OpCodes.Ldarg_1) { slot = 1; return true; }
        if (op == OpCodes.Ldarg_2) { slot = 2; return true; }
        if (op == OpCodes.Ldarg_3) { slot = 3; return true; }
        if ((op == OpCodes.Ldarg || op == OpCodes.Ldarg_S) && inst.operand is not null)
        {
            slot = inst.operand is ParameterInfo pi ? pi.Position : Convert.ToInt32(inst.operand);
            return true;
        }
        slot = -1;
        return false;
    }

    private static bool InstructionMutatesSlot(HarmonyLib.CodeInstruction inst, bool isArg, int slot)
    {
        if (!isArg)
        {
            if (TryGetStlocSlot(inst, out var stSlot) && stSlot == slot)
                return true;
            if (TryGetLdlocaSlot(inst, out var addrSlot) && addrSlot == slot)
                return true;
            return false;
        }
        var op = inst.opcode;
        if ((op == OpCodes.Starg || op == OpCodes.Starg_S || op == OpCodes.Ldarga || op == OpCodes.Ldarga_S)
            && inst.operand is not null)
        {
            var argSlot = inst.operand is ParameterInfo pi ? pi.Position : Convert.ToInt32(inst.operand);
            return argSlot == slot;
        }
        return false;
    }

    private static bool ConditionsContradict(Test[] first, Test[] second)
    {
        foreach (var a in first)
        {
            var keyA = NativeRuleText.ValueKey(a.Value);
            foreach (var b in second)
            {
                if (a.Expected != b.Expected && string.Equals(keyA, NativeRuleText.ValueKey(b.Value), StringComparison.Ordinal))
                    return true;
            }
        }
        return false;
    }

    private static bool IsStockedLoopFilterTest(Test test) =>
        test.Value is Call { Method.Name: "get_IsStocked" or "MoveNext" };

    private static bool ConditionsContradictIgnoringStockedFilter(Test[] first, Test[] second)
    {
        foreach (var a in first)
        {
            if (IsStockedLoopFilterTest(a))
                continue;
            var keyA = NativeRuleText.ValueKey(a.Value);
            foreach (var b in second)
            {
                if (IsStockedLoopFilterTest(b))
                    continue;
                if (a.Expected != b.Expected && string.Equals(keyA, NativeRuleText.ValueKey(b.Value), StringComparison.Ordinal))
                    return true;
            }
        }
        return false;
    }

    private static bool IsRewardCollectionType(Type? type) =>
        type is not null
        && (typeof(ICollection<Reward>).IsAssignableFrom(type)
            || typeof(IList<Reward>).IsAssignableFrom(type)
            || type == typeof(IList)
            || type == typeof(ICollection));

    private static bool CouldHoldRewardList(Type? type) =>
        type is not null
        && (type == typeof(object)
            || type.IsAssignableFrom(typeof(List<Reward>))
            || typeof(ICollection<Reward>).IsAssignableFrom(type)
            || typeof(IList<Reward>).IsAssignableFrom(type));

    private static bool HasUnsafeRewardListAliasOrMutation(
        MethodInfo method,
        NativeRuleBody body,
        IReadOnlyList<Step> combatSteps,
        IReadOnlyList<Value?> rewardListRefs,
        IReadOnlySet<(int Epoch, int Index)> verifiedAddSites,
        bool hasStockedRelicLoop)
    {
        foreach (var step in body.Calls)
        {
            if (combatSteps.Contains(step) || verifiedAddSites.Contains((step.Epoch, step.Index)))
                continue;
            if (step.Call.Method is ConstructorInfo && rewardListRefs.Any(r => ReferenceEquals(r, step.Call)))
                continue;
            if (IsRewardCollectionType(step.Call.Method.DeclaringType))
                return true;
            if (step.Call.Arguments.Any(a => rewardListRefs.Any(r => ReferenceEquals(a, r))))
                return true;
        }

        var execMethod = NativeRuleBody.ResolveExecutionMethod(method);
        if (execMethod is null)
            return true;
        var instructions = HarmonyLib.PatchProcessor.GetOriginalInstructions(execMethod);
        if (instructions is null || instructions.Count == 0)
            return true;

        var stateMachineType = execMethod.DeclaringType is { } edt
            && typeof(System.Runtime.CompilerServices.IAsyncStateMachine).IsAssignableFrom(edt)
            ? edt
            : null;
        var locals = execMethod.GetMethodBody()?.LocalVariables;
        var parameters = execMethod.GetParameters();
        var isInstance = !execMethod.IsStatic;

        var inHandlerStack = new Stack<bool>();
        var inCatchHandler = false;
        var catchBlockCount = 0;
        var sawSetExceptionInCurrentCatch = false;

        for (var instIdx = 0; instIdx < instructions.Count; instIdx++)
        {
            var inst = instructions[instIdx];
            foreach (var block in inst.blocks)
            {
                if (block.blockType == HarmonyLib.ExceptionBlockType.BeginExceptionBlock)
                {
                    inHandlerStack.Push(false);
                }
                else if (block.blockType == HarmonyLib.ExceptionBlockType.BeginFinallyBlock)
                {
                    if (inHandlerStack.Count > 0)
                        inHandlerStack.Pop();
                    inHandlerStack.Push(true);
                }
                else if (block.blockType == HarmonyLib.ExceptionBlockType.BeginCatchBlock)
                {
                    // Permit ONLY the single compiler-generated outer catch(Exception) of an async state machine
                    // that calls Async*.SetException; reject plain user catch blocks (which can swallow throws
                    // and skip fixed-relic Add calls before EnterCombat).
                    catchBlockCount++;
                    if (stateMachineType is null || catchBlockCount > 1)
                        return true;
                    inCatchHandler = true;
                    sawSetExceptionInCurrentCatch = false;
                    if (inHandlerStack.Count > 0)
                        inHandlerStack.Pop();
                    inHandlerStack.Push(true);
                }
                else if (block.blockType is HarmonyLib.ExceptionBlockType.BeginFaultBlock
                    or HarmonyLib.ExceptionBlockType.BeginExceptFilterBlock)
                {
                    return true;
                }
            }

            // NativeRuleBody skips exception handlers; inside any catch/finally handler, permit ONLY
            // compiler-generated enumerator Dispose and async state-machine SetException plumbing.
            if (inHandlerStack.Contains(true)
                && !IsBenignRewardMethodHandlerInstruction(instructions, instIdx, stateMachineType, locals))
            {
                return true;
            }

            if (inCatchHandler
                && (inst.opcode == OpCodes.Call || inst.opcode == OpCodes.Callvirt)
                && inst.operand is MethodBase catchCall
                && catchCall.Name == "SetException"
                && MechanismCompatibility.IsTrustedBclType(catchCall.DeclaringType)
                && catchCall.DeclaringType?.Namespace == "System.Runtime.CompilerServices"
                && catchCall.DeclaringType.Name.StartsWith("Async", StringComparison.Ordinal))
            {
                sawSetExceptionInCurrentCatch = true;
            }

            if (inst.opcode == OpCodes.Stelem_Ref
                || inst.opcode == OpCodes.Stelem
                || inst.opcode == OpCodes.Stind_Ref
                || inst.opcode == OpCodes.Stind_I)
            {
                return true;
            }

            if ((inst.opcode == OpCodes.Call || inst.opcode == OpCodes.Callvirt || inst.opcode == OpCodes.Newobj)
                && inst.operand is MethodBase called)
            {
                if (called is not ConstructorInfo
                    && IsRewardCollectionType(called.DeclaringType)
                    && called.Name != "Add")
                {
                    return true;
                }

                // Reject any call/constructor (other than EnterCombatWithoutExitingEvent) accepting a parameter
                // whose type could hold a List<Reward> (blocks `Erase(alias as List<Reward>)` or `Erase(object)`).
                if (called.Name != "EnterCombatWithoutExitingEvent"
                    && called.GetParameters().Any(p => CouldHoldRewardList(p.ParameterType)))
                {
                    return true;
                }
            }

            if ((inst.opcode == OpCodes.Stfld || inst.opcode == OpCodes.Stsfld)
                && inst.operand is FieldInfo fi
                && fi.DeclaringType != stateMachineType
                && CouldHoldRewardList(fi.FieldType))
            {
                return true;
            }

            if (inst.opcode == OpCodes.Newarr && inst.operand is Type elemType && CouldHoldRewardList(elemType))
                return true;

            if ((inst.opcode == OpCodes.Ldflda || inst.opcode == OpCodes.Ldsflda)
                && inst.operand is FieldInfo afi
                && CouldHoldRewardList(afi.FieldType))
            {
                return true;
            }

            if (TryGetLdlocaSlot(inst, out var locSlot)
                && (locals is null || locSlot < 0 || locSlot >= locals.Count || CouldHoldRewardList(locals[locSlot].LocalType)))
            {
                return true;
            }

            if ((inst.opcode == OpCodes.Ldarga || inst.opcode == OpCodes.Ldarga_S) && inst.operand is not null)
            {
                var argSlot = inst.operand is ParameterInfo pi ? pi.Position : Convert.ToInt32(inst.operand);
                var paramIdx = isInstance ? argSlot - 1 : argSlot;
                if (paramIdx >= 0 && paramIdx < parameters.Length && CouldHoldRewardList(parameters[paramIdx].ParameterType))
                    return true;
            }

            foreach (var block in inst.blocks)
            {
                if (block.blockType == HarmonyLib.ExceptionBlockType.EndExceptionBlock && inHandlerStack.Count > 0)
                {
                    if (inCatchHandler)
                    {
                        if (!sawSetExceptionInCurrentCatch)
                            return true;
                        inCatchHandler = false;
                    }
                    inHandlerStack.Pop();
                }
            }
        }

        if (hasStockedRelicLoop && HasEarlyBreakInStockedRelicLoop(instructions))
            return true;

        return false;
    }

    private static bool HasEarlyBreakInStockedRelicLoop(IReadOnlyList<HarmonyLib.CodeInstruction> instructions)
    {
        // Inside a `foreach (var entry in Inventory.RelicEntries)` loop, a complete iteration transfers
        // control after `list.Add(new RelicReward(entry.Model, Owner))` to `IEnumerator.MoveNext()`.
        // An early `break` emits `leave` / `leave.s` (or a branch to `leave`) before reaching `MoveNext()`.
        var labelToIndex = new Dictionary<Label, int>();
        for (var i = 0; i < instructions.Count; i++)
        {
            foreach (var label in instructions[i].labels)
                labelToIndex[label] = i;
        }

        for (var i = 0; i < instructions.Count; i++)
        {
            if (instructions[i].operand is not MethodBase { Name: "get_IsStocked" })
                continue;
            // Find the matching `List<Reward>.Add` inside this stocked branch before the loop's `MoveNext`.
            var addIdx = -1;
            for (var j = i + 1; j < instructions.Count; j++)
            {
                if (instructions[j].operand is MethodBase { Name: "MoveNext" })
                    break;
                if (instructions[j].operand is MethodBase { Name: "Add" } addMethod
                    && addMethod.DeclaringType == typeof(List<Reward>))
                {
                    addIdx = j;
                    break;
                }
            }
            if (addIdx < 0)
                return true;

            // Follow straight-line fallthrough / unconditional branches after `Add` and require it to reach
            // `IEnumerator.MoveNext` without hitting `leave` / `ret` / `EnterCombatWithoutExitingEvent`.
            var cur = addIdx + 1;
            var steps = 0;
            var reachedMoveNext = false;
            while (cur >= 0 && cur < instructions.Count && steps++ < 32)
            {
                var inst = instructions[cur];
                if (inst.operand is MethodBase { Name: "MoveNext" })
                {
                    reachedMoveNext = true;
                    break;
                }
                var op = inst.opcode;
                if (op == OpCodes.Leave || op == OpCodes.Leave_S || op == OpCodes.Ret)
                    return true;
                if ((op == OpCodes.Br || op == OpCodes.Br_S) && inst.operand is Label lbl)
                {
                    if (!labelToIndex.TryGetValue(lbl, out cur))
                        return true;
                    continue;
                }
                if (op.FlowControl == FlowControl.Cond_Branch)
                    return true;
                cur++;
            }
            if (!reachedMoveNext)
                return true;
        }

        return false;
    }

    private static bool HasSlotAddressTakenAnywhere(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        bool isArg,
        int slot)
    {
        for (var i = 0; i < instructions.Count; i++)
        {
            var inst = instructions[i];
            if (!isArg)
            {
                if (TryGetLdlocaSlot(inst, out var addrSlot) && addrSlot == slot)
                    return true;
            }
            else
            {
                var op = inst.opcode;
                if ((op == OpCodes.Ldarga || op == OpCodes.Ldarga_S) && inst.operand is not null)
                {
                    var argSlot = inst.operand is ParameterInfo pi ? pi.Position : Convert.ToInt32(inst.operand);
                    if (argSlot == slot)
                        return true;
                }
            }
        }
        return false;
    }

    private static bool HasSlotMutationReachableAfter(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        Dictionary<Label, int> labelToIndex,
        int startIdx,
        bool isArg,
        int slot)
    {
        if (startIdx < 0 || startIdx >= instructions.Count)
            return true;
        var visited = new bool[instructions.Count];
        var queue = new Queue<int>();
        visited[startIdx] = true;
        queue.Enqueue(startIdx);

        void TryEnqueue(int to)
        {
            if (to < 0 || to >= instructions.Count)
                return;
            if (!visited[to])
            {
                visited[to] = true;
                queue.Enqueue(to);
            }
        }

        while (queue.Count > 0)
        {
            var cur = queue.Dequeue();

            var inst = instructions[cur];
            if (InstructionMutatesSlot(inst, isArg, slot))
                return true;

            var op = inst.opcode;
            var fc = op.FlowControl;
            if (fc == FlowControl.Return || fc == FlowControl.Throw)
                continue;
            if (fc == FlowControl.Branch)
            {
                if (inst.operand is Label lbl && labelToIndex.TryGetValue(lbl, out var dest))
                    TryEnqueue(dest);
                else
                    return true;
                continue;
            }
            if (fc == FlowControl.Cond_Branch)
            {
                if (op == OpCodes.Switch)
                {
                    if (inst.operand is Label[] targets)
                    {
                        foreach (var lbl in targets)
                        {
                            if (labelToIndex.TryGetValue(lbl, out var dest))
                                TryEnqueue(dest);
                            else
                                return true;
                        }
                        TryEnqueue(cur + 1);
                    }
                    else
                    {
                        return true;
                    }
                }
                else if (inst.operand is Label lbl && labelToIndex.TryGetValue(lbl, out var dest))
                {
                    TryEnqueue(dest);
                    TryEnqueue(cur + 1);
                }
                else
                {
                    return true;
                }
                continue;
            }
            if (cur + 1 < instructions.Count)
                TryEnqueue(cur + 1);
        }

        return false;
    }

    private static bool HaveSameUnmodifiedSlotReceiver(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        Dictionary<Label, int> labelToIndex,
        int firstCallIdx,
        int secondCallIdx)
    {
        if (firstCallIdx <= 0 || secondCallIdx <= firstCallIdx)
            return false;
        // Require neither call instruction to be a branch target so no alternate branch can jump directly
        // into the call with a different receiver on the evaluation stack (blocks `(cond ? merchant : other).MerchantButton`).
        if (instructions[firstCallIdx].labels.Count > 0 || instructions[secondCallIdx].labels.Count > 0)
            return false;
        if (!TryGetSimpleSlotLoad(instructions[firstCallIdx - 1], out var isArg1, out var slot1))
            return false;
        if (!TryGetSimpleSlotLoad(instructions[secondCallIdx - 1], out var isArg2, out var slot2))
            return false;
        if (isArg1 != isArg2 || slot1 != slot2)
            return false;
        // Block indirect ref-alias writes (`ref var alias = ref merchant; ... alias = other;`) anywhere in the method,
        // and block any slot mutation reachable anywhere after `firstCallIdx` (including loops that mutate after `secondCallIdx`).
        if (HasSlotAddressTakenAnywhere(instructions, isArg1, slot1))
            return false;
        if (HasSlotMutationReachableAfter(instructions, labelToIndex, firstCallIdx + 1, isArg1, slot1))
            return false;
        return true;
    }

    private static bool InventoryGetterFeedsIsOpen(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        Dictionary<Label, int> labelToIndex,
        int fakeInventoryIdx,
        int openIdx)
    {
        if (instructions[openIdx].labels.Count > 0)
            return false;
        if (openIdx == fakeInventoryIdx + 1)
            return true;
        // Pattern: `var inv = fakeMerchant.Inventory; if (inv != null && !inv.IsOpen)`
        // Lowered to either `dup; brfalse ...; call get_IsOpen` or `stloc inv; ldloc inv; brfalse ...; ldloc inv; call get_IsOpen`.
        if (fakeInventoryIdx + 1 < openIdx
            && instructions[fakeInventoryIdx + 1].opcode == OpCodes.Dup
            && instructions[fakeInventoryIdx + 1].labels.Count == 0
            && instructions[fakeInventoryIdx + 2].labels.Count == 0
            && openIdx == fakeInventoryIdx + 3
            && (instructions[fakeInventoryIdx + 2].opcode == OpCodes.Brfalse || instructions[fakeInventoryIdx + 2].opcode == OpCodes.Brfalse_S))
        {
            return true;
        }
        if (fakeInventoryIdx + 1 < openIdx
            && instructions[fakeInventoryIdx + 1].labels.Count == 0
            && TryGetStlocSlot(instructions[fakeInventoryIdx + 1], out var invSlot)
            && TryGetLdlocSlot(instructions[openIdx - 1], out var openSlot)
            && invSlot == openSlot)
        {
            if (HasSlotAddressTakenAnywhere(instructions, isArg: false, invSlot))
                return false;
            if (HasSlotMutationReachableAfter(instructions, labelToIndex, fakeInventoryIdx + 2, isArg: false, invSlot))
                return false;
            return true;
        }
        return false;
    }

    private static bool IsBenignRewardMethodHandlerInstruction(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        int idx,
        Type? stateMachineType,
        IList<LocalVariableInfo>? locals)
    {
        var inst = instructions[idx];
        var op = inst.opcode;
        if (op == OpCodes.Nop
            || op == OpCodes.Ldarg_0
            || op == OpCodes.Ldc_I4_0
            || op == OpCodes.Ldc_I4_M1
            || op == OpCodes.Ldc_I4_S
            || op == OpCodes.Ldc_I4
            || op == OpCodes.Bge
            || op == OpCodes.Bge_S
            || op == OpCodes.Brfalse
            || op == OpCodes.Brfalse_S
            || op == OpCodes.Brtrue
            || op == OpCodes.Brtrue_S
            || op == OpCodes.Br
            || op == OpCodes.Br_S
            || op == OpCodes.Leave
            || op == OpCodes.Leave_S
            || op == OpCodes.Endfinally
            || op == OpCodes.Pop)
        {
            return true;
        }
        if (TryGetLdlocSlot(inst, out var ldSlot) || TryGetLdlocaSlot(inst, out ldSlot))
        {
            if (locals is null || ldSlot < 0 || ldSlot >= locals.Count)
                return false;
            var lt = locals[ldSlot].LocalType;
            return lt == typeof(int)
                || typeof(Exception).IsAssignableFrom(lt)
                || (MechanismCompatibility.IsTrustedBclType(lt)
                    && (lt == typeof(IEnumerator)
                        || (lt.IsGenericType
                            && (lt.GetGenericTypeDefinition() == typeof(IEnumerator<>)
                                || lt.GetGenericTypeDefinition() == typeof(List<>.Enumerator)))));
        }
        if (TryGetStlocSlot(inst, out var stSlot))
        {
            if (locals is null || stSlot < 0 || stSlot >= locals.Count)
                return false;
            return typeof(Exception).IsAssignableFrom(locals[stSlot].LocalType);
        }
        if (op == OpCodes.Stfld
            && inst.operand is FieldInfo stFi
            && stateMachineType is not null
            && stFi.DeclaringType == stateMachineType
            && stFi.Name == "<>1__state")
        {
            return true;
        }
        if (op == OpCodes.Ldflda
            && inst.operand is FieldInfo ldaFi
            && stateMachineType is not null
            && ldaFi.DeclaringType == stateMachineType
            && ldaFi.Name == "<>t__builder")
        {
            return true;
        }
        if (op == OpCodes.Constrained
            && inst.operand is Type ct
            && MechanismCompatibility.IsTrustedBclType(ct)
            && ct.IsGenericType
            && ct.GetGenericTypeDefinition() == typeof(List<>.Enumerator))
        {
            return true;
        }
        if ((op == OpCodes.Call || op == OpCodes.Callvirt) && inst.operand is MethodBase called)
        {
            if (called.Name == "Dispose" && called.DeclaringType == typeof(IDisposable))
            {
                if (idx <= 0 || inst.labels.Count > 0)
                    return false;
                var prev = instructions[idx - 1];
                if (prev.opcode == OpCodes.Constrained)
                    return prev.operand is Type pct && MechanismCompatibility.IsTrustedBclType(pct);
                if (TryGetLdlocSlot(prev, out var prevSlot)
                    && locals is not null && prevSlot >= 0 && prevSlot < locals.Count
                    && locals[prevSlot].LocalType == typeof(IEnumerator<MerchantRelicEntry>))
                {
                    // Prove every store to this enumerator slot comes directly from `IEnumerable<MerchantRelicEntry>.GetEnumerator()`.
                    var sawStore = false;
                    for (var sIdx = 0; sIdx < instructions.Count; sIdx++)
                    {
                        if (!TryGetStlocSlot(instructions[sIdx], out var storedSlot) || storedSlot != prevSlot)
                            continue;
                        sawStore = true;
                        if (sIdx == 0
                            || instructions[sIdx].labels.Count > 0
                            || instructions[sIdx - 1].operand is not MethodBase { Name: "GetEnumerator" } getEnum
                            || getEnum.DeclaringType != typeof(IEnumerable<MerchantRelicEntry>))
                        {
                            return false;
                        }
                    }
                    return sawStore && !HasSlotAddressTakenAnywhere(instructions, isArg: false, prevSlot);
                }
                return false;
            }
            if (called.Name == "SetException"
                && MechanismCompatibility.IsTrustedBclType(called.DeclaringType)
                && called.DeclaringType?.Namespace == "System.Runtime.CompilerServices"
                && called.DeclaringType.Name.StartsWith("Async", StringComparison.Ordinal))
            {
                return true;
            }
        }
        return false;
    }

    private static bool AreAllReturnsNullOrClosedInventoryOrShopOnly(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        Dictionary<Label, int> labelToIndex,
        int openBranchIdx,
        int closedEdgeDest)
    {
        // Identify an optional `if (room.RoomType == RoomType.Shop)` guard (`NMerchantRoom` branch,
        // mutually exclusive with EventRoom / FakeMerchant), verifying `get_RoomType` is called on the
        // unmodified `room` parameter (`ldarg.0`) rather than an unrelated room instance.
        int? shopBranchIdx = null;
        int? shopEnterDest = null;
        var roomArgImmutable = !HasSlotAddressTakenAnywhere(instructions, isArg: true, slot: 0)
            && !HasSlotMutationReachableAfter(instructions, labelToIndex, 0, isArg: true, slot: 0);
        if (roomArgImmutable)
        {
            for (var i = 1; i + 2 < instructions.Count; i++)
            {
                if (instructions[i - 1].opcode == OpCodes.Ldarg_0
                    && instructions[i].labels.Count == 0
                    && instructions[i].operand is MethodBase { Name: "get_RoomType" }
                    && TryGetConstInt(instructions[i + 1], out var roomTypeVal)
                    && roomTypeVal == (int)RoomType.Shop
                    && (instructions[i + 2].opcode == OpCodes.Bne_Un || instructions[i + 2].opcode == OpCodes.Bne_Un_S)
                    && instructions[i + 1].labels.Count == 0
                    && instructions[i + 2].labels.Count == 0)
                {
                    shopBranchIdx = i + 2;
                    shopEnterDest = i + 3;
                    break;
                }
            }
        }

        for (var i = 0; i < instructions.Count; i++)
        {
            if (instructions[i].opcode != OpCodes.Ret)
                continue;
            if (!CanReachInstructionWithoutEdge(instructions, labelToIndex, i, blockedFrom: null, blockedTo: null))
                continue;

            // 1. Return is strictly dominated by the verified `IsOpen == false` edge.
            if (!CanReachInstructionWithoutEdge(instructions, labelToIndex, i, blockedFrom: openBranchIdx, blockedTo: closedEdgeDest))
                continue;

            // 2. Return is a guaranteed null / `(null, null)` return instruction.
            if (IsGuaranteedNullReturnInstruction(instructions, i))
                continue;

            // 3. Return is strictly inside the `room.RoomType == RoomType.Shop` branch (unreachable for FakeMerchant).
            if (shopBranchIdx is { } sb && shopEnterDest is { } se
                && !CanReachInstructionWithoutEdge(instructions, labelToIndex, i, blockedFrom: sb, blockedTo: se))
            {
                continue;
            }

            return false;
        }

        return true;
    }

    private static bool TryGetConstInt(HarmonyLib.CodeInstruction inst, out int value)
    {
        var op = inst.opcode;
        if (op == OpCodes.Ldc_I4_0) { value = 0; return true; }
        if (op == OpCodes.Ldc_I4_1) { value = 1; return true; }
        if (op == OpCodes.Ldc_I4_2) { value = 2; return true; }
        if (op == OpCodes.Ldc_I4_3) { value = 3; return true; }
        if (op == OpCodes.Ldc_I4_4) { value = 4; return true; }
        if (op == OpCodes.Ldc_I4_5) { value = 5; return true; }
        if (op == OpCodes.Ldc_I4_6) { value = 6; return true; }
        if (op == OpCodes.Ldc_I4_7) { value = 7; return true; }
        if (op == OpCodes.Ldc_I4_8) { value = 8; return true; }
        if ((op == OpCodes.Ldc_I4_S || op == OpCodes.Ldc_I4) && inst.operand is not null)
        {
            value = Convert.ToInt32(inst.operand);
            return true;
        }
        value = 0;
        return false;
    }

    private static bool IsGuaranteedNullReturnInstruction(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        int retIdx)
    {
        if (retIdx <= 0 || instructions[retIdx].labels.Count > 0)
            return false;
        var prev = instructions[retIdx - 1];
        if (prev.opcode == OpCodes.Ldnull)
            return true;
        if (prev.opcode == OpCodes.Newobj
            && prev.labels.Count == 0
            && prev.operand is ConstructorInfo ctor
            && MechanismCompatibility.IsTrustedBclType(ctor.DeclaringType)
            && ctor.DeclaringType?.Name.StartsWith("ValueTuple`", StringComparison.Ordinal) == true)
        {
            var arity = ctor.GetParameters().Length;
            if (arity <= 0 || retIdx - 1 - arity < 0)
                return false;
            for (var k = 1; k <= arity; k++)
            {
                var argInst = instructions[retIdx - 1 - k];
                if (argInst.opcode != OpCodes.Ldnull)
                    return false;
                if (k < arity && argInst.labels.Count > 0)
                    return false;
            }
            return true;
        }
        return false;
    }

    private static bool IsGuaranteedNullReturnPath(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        Dictionary<Label, int> labelToIndex,
        int startIdx)
    {
        if (startIdx < 0 || startIdx >= instructions.Count)
            return false;

        var visited = new bool[instructions.Count];
        var queue = new Queue<int>();
        visited[startIdx] = true;
        queue.Enqueue(startIdx);
        var sawReturn = false;

        while (queue.Count > 0)
        {
            var cur = queue.Dequeue();
            var inst = instructions[cur];
            var op = inst.opcode;

            if (op == OpCodes.Nop || op == OpCodes.Ldnull)
            {
                if (cur + 1 >= instructions.Count)
                    return false;
                if (!visited[cur + 1])
                {
                    visited[cur + 1] = true;
                    queue.Enqueue(cur + 1);
                }
                continue;
            }

            if (op == OpCodes.Ret)
            {
                sawReturn = true;
                continue;
            }

            if (op == OpCodes.Br || op == OpCodes.Br_S)
            {
                if (inst.operand is not Label lbl || !labelToIndex.TryGetValue(lbl, out var dest))
                    return false;
                if (!visited[dest])
                {
                    visited[dest] = true;
                    queue.Enqueue(dest);
                }
                continue;
            }

            // Allow constructing `(null, null)` ValueTuple directly from preceding `ldnull` instructions.
            if (op == OpCodes.Newobj
                && inst.operand is ConstructorInfo ctor
                && MechanismCompatibility.IsTrustedBclType(ctor.DeclaringType)
                && ctor.DeclaringType?.Name.StartsWith("ValueTuple`", StringComparison.Ordinal) == true)
            {
                var arity = ctor.GetParameters().Length;
                if (arity <= 0 || cur - arity < 0)
                    return false;
                if (inst.labels.Count > 0)
                    return false;
                for (var k = 1; k <= arity; k++)
                {
                    var prev = instructions[cur - k];
                    if (prev.opcode != OpCodes.Ldnull)
                        return false;
                    if (k < arity && prev.labels.Count > 0)
                        return false;
                }
                if (cur + 1 >= instructions.Count)
                    return false;
                if (!visited[cur + 1])
                {
                    visited[cur + 1] = true;
                    queue.Enqueue(cur + 1);
                }
                continue;
            }

            return false;
        }

        return sawReturn;
    }

    private static bool CanReachInstructionWithoutEdge(
        IReadOnlyList<HarmonyLib.CodeInstruction> instructions,
        Dictionary<Label, int> labelToIndex,
        int targetIdx,
        int? blockedFrom,
        int? blockedTo)
    {
        if (instructions.Count == 0 || targetIdx < 0 || targetIdx >= instructions.Count)
            return false;

        var visited = new bool[instructions.Count];
        var queue = new Queue<int>();
        visited[0] = true;
        queue.Enqueue(0);

        void TryEnqueue(int from, int to)
        {
            if (to < 0 || to >= instructions.Count)
                return;
            if (blockedFrom == from && blockedTo == to)
                return;
            if (!visited[to])
            {
                visited[to] = true;
                queue.Enqueue(to);
            }
        }

        while (queue.Count > 0)
        {
            var cur = queue.Dequeue();
            if (cur == targetIdx)
                return true;

            var inst = instructions[cur];
            var op = inst.opcode;
            var fc = op.FlowControl;

            if (fc == FlowControl.Return || fc == FlowControl.Throw)
                continue;

            if (fc == FlowControl.Branch)
            {
                if (inst.operand is Label lbl && labelToIndex.TryGetValue(lbl, out var dest))
                    TryEnqueue(cur, dest);
                else
                    return true;
                continue;
            }

            if (fc == FlowControl.Cond_Branch)
            {
                if (op == OpCodes.Switch)
                {
                    if (inst.operand is Label[] targets)
                    {
                        foreach (var lbl in targets)
                        {
                            if (labelToIndex.TryGetValue(lbl, out var dest))
                                TryEnqueue(cur, dest);
                            else
                                return true;
                        }
                        TryEnqueue(cur, cur + 1);
                    }
                    else
                    {
                        return true;
                    }
                }
                else
                {
                    if (inst.operand is Label lbl && labelToIndex.TryGetValue(lbl, out var dest))
                    {
                        TryEnqueue(cur, dest);
                        TryEnqueue(cur, cur + 1);
                    }
                    else
                    {
                        return true;
                    }
                }
                continue;
            }

            TryEnqueue(cur, cur + 1);
        }

        return false;
    }

    private static string FormatEnglishList(IReadOnlyList<string> items) => items.Count switch
    {
        0 => string.Empty,
        1 => items[0],
        2 => $"{items[0]} and {items[1]}",
        _ => $"{string.Join(", ", items.Take(items.Count - 1))}, and {items[^1]}",
    };

    private static bool IsSimpleAncientRelicPick(MethodInfo method)
    {
        var body = NativeRuleBody.Read(method);
        if (body.Incomplete)
            return false;

        foreach (var step in body.Calls)
        {
            var declaring = step.Call.Method.DeclaringType;
            var name = step.Call.Method.Name;
            if (NativeRuleText.IsPresentationCall(step.Call.Method)
                || declaring?.Namespace is "System.Runtime.CompilerServices" or "System.Threading.Tasks"
                || name is "get_Owner" or "Obtain" or "Done" or "SetEventFinished" or "L10NLookup")
            {
                continue;
            }
            return false;
        }
        return true;
    }

    private static MethodInfo UnwrapOptionMethod(EventModel activeEvent, Delegate onChosen)
    {
        var method = onChosen.Method;
        if (method.DeclaringType != activeEvent.GetType() && method.DeclaringType?.DeclaringType == activeEvent.GetType())
        {
            var wrapper = NativeRuleBody.Read(method);
            var forwarded = wrapper.Calls
                .Select(step => step.Call.Method as MethodInfo)
                .FirstOrDefault(m => m is not null && m.DeclaringType == activeEvent.GetType() && m.ReturnType == typeof(Task));
            if (forwarded is not null)
                return forwarded;
        }
        return method;
    }

    private static (string? Summary, string? Gap) DescribeOption(
        EventModel activeEvent,
        EventOption option,
        Delegate onChosen,
        HashSet<EnchantmentModel> enchantments,
        HashSet<Type>? referencedRelics = null)
    {
        var closureTarget = onChosen.Target is { } target && !ReferenceEquals(target, activeEvent) ? target : null;
        var method = UnwrapOptionMethod(activeEvent, onChosen);
        return DescribeOptionMethod(activeEvent, option, method, enchantments: enchantments, closureTarget: closureTarget, referencedRelics: referencedRelics);
    }

    internal static (string? Summary, string? Gap) DescribeOptionMethod(
        EventModel activeEvent,
        EventOption? option,
        MethodInfo method,
        int depth = 0,
        IReadOnlyDictionary<string, Value>? bindings = null,
        bool inheritedSelection = false,
        HashSet<EnchantmentModel>? enchantments = null,
        object? closureTarget = null,
        IReadOnlyDictionary<string, int>? propertyEnumBindings = null,
        HashSet<MethodInfo>? visited = null,
        HashSet<Type>? referencedRelics = null)
    {
        visited ??= new HashSet<MethodInfo>();
        if (!visited.Add(method))
            return (null, "cyclic-event-state");

        var body = ReadBody(method);
        if (body.Incomplete)
            return (null, "incomplete");

        // On live (mutable) event instances only, resolve a dynamic current-item delegate option
        // (such as EndlessConveyor.GrabSomethingOffTheBelt) while keeping canonical probes fail-closed.
        if (activeEvent.IsMutable
            && TryDescribeLiveFieldDelegateOption(activeEvent, option, body, depth, enchantments, visited, referencedRelics, out var liveSummary, out var liveGap))
        {
            return (liveSummary, liveGap);
        }

        var steps = new List<string>();
        var localRelics = referencedRelics is not null ? new HashSet<Type>() : null;
        var hasSelection = inheritedSelection;
        var usesRandom = false;
        var hasUpgradedCardReward = false;
        var sawNonSelfLoopSetEventState = false;
        Dictionary<string, int>? localPropertyEnumBindings = propertyEnumBindings is not null
            ? new Dictionary<string, int>(propertyEnumBindings, StringComparer.Ordinal)
            : null;
        // Track pre-obtain property setters bound to the EXACT newly instantiated mutable relic reference.
        List<(Value RelicInstance, string PropertyName, string ValueText, int SetterIndex)>? localRelicInitializers = null;

        foreach (var group in body.Calls.GroupBy(s => (s.Epoch, s.Index))
            .OrderBy(g => (g.Key.Epoch, g.Max(s => s.Order), g.Key.Index)))
        {
            var distinctCalls = group.Select(s => s.Call).DistinctBy(NativeRuleText.CallKey).ToArray();
            if (distinctCalls.Length != 1)
            {
                if (distinctCalls.All(c => IsBenignEventHelperCall(c, activeEvent.GetType())))
                    continue;
                if (distinctCalls.All(c => IsPureNonTaskEventHelper(c, method, activeEvent.GetType())))
                    continue;
                if (distinctCalls.All(c => c.Method.DeclaringType == activeEvent.GetType()
                    && c.Method is MethodInfo vh && vh != method && vh.ReturnType == typeof(void)
                    && !vh.ContainsGenericParameters && !vh.IsGenericMethod
                    && IsPresentationOnlyVoidHelper(vh, activeEvent.GetType())))
                {
                    continue;
                }
                if (distinctCalls.All(c => typeof(EventModel).IsAssignableFrom(c.Method.DeclaringType) && c.Method.Name == "SetEventState"))
                {
                    if (!IsSelfLoopOrExitStateTransition(body, method, activeEvent.GetType()))
                        sawNonSelfLoopSetEventState = true;
                    continue;
                }
                return (null, "ambiguous-call-group");
            }

            var call = distinctCalls[0];
            var declaring = call.Method.DeclaringType;
            var name = call.Method.Name;
            var generic = call.Method.IsGenericMethod ? call.Method.GetGenericArguments()[0] : null;
            var enclosingLoop = body.Loops.FirstOrDefault(l => group.Key.Index >= l.Start && group.Key.Index < l.End);

            // Capture explicit abandon-run confirmation modals BEFORE IsPresentationCall swallows Core.Nodes.
            if (declaring?.Name == "NAbandonRunConfirmPopup" && name == "Create")
            {
                steps.Add("open the abandon-run confirmation popup (confirming abandons and ends the run immediately)");
                continue;
            }

            // Track constant enum/int property assignments on this event so delegated staging helpers
            // (e.g. TinkerTime.Attack -> ChooseRiderEffect) can resolve their switch branch.
            if (declaring == activeEvent.GetType()
                && name.StartsWith("set_", StringComparison.Ordinal)
                && call.Arguments is [Constant { Data: int enumInt }])
            {
                localPropertyEnumBindings ??= new Dictionary<string, int>(StringComparer.Ordinal);
                localPropertyEnumBindings[name[4..]] = enumInt;
            }

            if (IsBenignEventHelperCall(call, activeEvent.GetType()))
                continue;

            if (typeof(EventModel).IsAssignableFrom(declaring)
                && name is "SetEventFinished" or "Done")
            {
                continue;
            }
            if (typeof(EventModel).IsAssignableFrom(declaring) && name == "SetEventState")
            {
                // Multi-stage state transitions that introduce new follow-up options (e.g. ColossalFlower.ReachDeeper)
                // cannot be summarized accurately from the immediate step alone. Allow SetEventState immediately when
                // it only re-offers the current option, a chained self-loop, or pure exit options; otherwise defer so
                // verified multi-stage patterns and pure staging pages can resolve cleanly.
                if (!IsSelfLoopOrExitStateTransition(body, method, activeEvent.GetType()))
                    sawNonSelfLoopSetEventState = true;
                continue;
            }

            if (typeof(Delegate).IsAssignableFrom(declaring) || name == "Invoke")
                return (null, $"unresolved-delegate:{declaring?.Name}.{name}");

            if (IsPureNonTaskEventHelper(call, method, activeEvent.GetType()))
                continue;

            if (declaring == activeEvent.GetType() && call.Method is MethodInfo voidHelper && voidHelper != method
                && voidHelper.ReturnType == typeof(void)
                && !voidHelper.ContainsGenericParameters && !voidHelper.IsGenericMethod
                && IsPresentationOnlyVoidHelper(voidHelper, activeEvent.GetType()))
            {
                continue;
            }

            if (CallUsesRng(call) || group.Any(s => s.Conditions.Any(c => ValueUsesRng(c.Value))))
                usesRandom = true;

            var conditionalOnSelection = hasSelection && group.All(s => s.Conditions.Any(t => MentionsCardSelection(t.Value)));

            // Reject any gameplay call gated by a non-trivial condition (such as dish checks, RNG branches,
            // or dynamic state checks) unless every terminal execution path reaches this call unconditionally
            // or it matches a verified conditional rule (e.g. persistent save progress threshold relic).
            var isUnconditional = body.Terminals.Count > 0 && body.Terminals.All(t => t.Visited.Contains(group.Key));
            if (!isUnconditional && !AllConditionsAreBenignGuards(group))
            {
                if (declaring == typeof(RelicCmd)
                    && name == nameof(RelicCmd.Obtain)
                    && generic is not null
                    && typeof(RelicModel).IsAssignableFrom(generic)
                    && TryDescribeSaveProgressThresholdObtain(group, generic, activeEvent, bindings) is { } badgeClause)
                {
                    localRelics?.Add(generic);
                    steps.Add(badgeClause);
                    continue;
                }
                return (null, $"conditional-effect:{declaring?.Name}.{name}");
            }

            // Track strictly unconditional initial property assignments on a freshly instantiated mutable relic
            // bound by exact instance identity (ReferenceEquals) to a later unconditional RelicCmd.Obtain.
            if (isUnconditional
                && declaring is not null && typeof(RelicModel).IsAssignableFrom(declaring)
                && name.StartsWith("set_", StringComparison.Ordinal)
                && call.Arguments.Length == 1
                && call.Receiver is not null
                && IsUnconditionalPreObtainRelicSetter(call, group, group.Key.Index, body, activeEvent, bindings, closureTarget, out var initInstance, out var initVal))
            {
                localRelicInitializers ??= [];
                if (localRelicInitializers.Any(x => ReferenceEquals(x.RelicInstance, initInstance) && x.PropertyName == name[4..]))
                    return (null, $"conflicting-relic-setter:{declaring.Name}.{name}");
                localRelicInitializers.Add((initInstance!, name[4..], initVal!, group.Key.Index));
                continue;
            }

            if (declaring == activeEvent.GetType() && call.Method is MethodInfo helper && helper != method)
            {
                var isTaskHelper = helper.ReturnType == typeof(Task) || helper.ReturnType == typeof(Task<LocString>);
                if (helper.ContainsGenericParameters || !isTaskHelper || depth >= 2)
                    return (null, $"unresolved-helper:{helper.Name}");
                var helperParams = helper.GetParameters();
                Dictionary<string, Value>? childBindings = null;
                if (helperParams.Length > 0)
                {
                    childBindings = new Dictionary<string, Value>(StringComparer.Ordinal);
                    for (var i = 0; i < helperParams.Length && i < call.Arguments.Length; i++)
                    {
                        if (helperParams[i].Name is { } pName)
                        {
                            var boundVal = SubstituteBinding(call.Arguments[i], bindings);
                            if (boundVal is not Input { Name: var bn } || bn != pName)
                                childBindings[pName] = boundVal;
                        }
                    }
                }
                var (nested, nestedGap) = DescribeOptionMethod(
                    activeEvent, option, helper, depth + 1, childBindings, inheritedSelection: hasSelection,
                    enchantments: enchantments, closureTarget: closureTarget,
                    propertyEnumBindings: localPropertyEnumBindings,
                    referencedRelics: localRelics);
                if (nestedGap is not null)
                    return (null, nestedGap);
                if (nested is not null)
                    steps.Add(nested);
                continue;
            }

            if (declaring == typeof(CreatureCmd))
            {
                if (name == nameof(CreatureCmd.Damage))
                {
                    var amountParam = call.Method.GetParameters().FirstOrDefault(p => p.Name == "amount");
                    var propsParam = call.Method.GetParameters().FirstOrDefault(p => p.Name == "props");
                    var dmgVarParam = call.Method.GetParameters().FirstOrDefault(p => p.Name == "damageVar");
                    string? dmgText = null;
                    bool isUnblockable = true;
                    if (dmgVarParam is not null && dmgVarParam.Position < call.Arguments.Length)
                    {
                        var arg = call.Arguments[dmgVarParam.Position];
                        dmgText = ResolveEventAmount(activeEvent, arg);
                        try
                        {
                            if (ExtractEventDynamicKey(arg) is { } key
                                && activeEvent.DynamicVars.TryGetValue(key, out var dv)
                                && dv is MegaCrit.Sts2.Core.Localization.DynamicVars.DamageVar dmgVar)
                            {
                                isUnblockable = dmgVar.Props.HasFlag(ValueProp.Unblockable);
                            }
                        }
                        catch
                        {
                            // Canonical probe instances keep default unblockable when DynamicVars need live locale state.
                        }
                    }
                    else
                    {
                        dmgText = amountParam is not null && amountParam.Position < call.Arguments.Length
                            ? ResolveEventAmount(activeEvent, call.Arguments[amountParam.Position], bindings)
                            : null;
                        if (propsParam is not null && propsParam.Position < call.Arguments.Length
                            && call.Arguments[propsParam.Position] is Constant { Data: int rawProps })
                        {
                            isUnblockable = ((ValueProp)rawProps).HasFlag(ValueProp.Unblockable);
                        }
                    }
                    steps.Add(dmgText is not null
                        ? $"deal {dmgText} {(isUnblockable ? "unblockable" : "blockable")} damage to owner"
                        : $"deal {(isUnblockable ? "unblockable" : "blockable")} damage to owner");
                    continue;
                }
                if (name == nameof(CreatureCmd.Heal))
                {
                    var healArg = call.Arguments.ElementAtOrDefault(1);
                    if (healArg is not null && IsMissingHpExpression(healArg))
                    {
                        steps.Add("heal to full HP (100% of missing HP)");
                    }
                    else
                    {
                        var healText = ResolveEventAmount(activeEvent, healArg, bindings);
                        steps.Add(healText is not null ? $"heal {healText} HP" : "heal HP");
                    }
                    continue;
                }
                if (name == nameof(CreatureCmd.GainMaxHp))
                {
                    var maxHpText = ResolveEventAmount(activeEvent, call.Arguments.ElementAtOrDefault(1), bindings);
                    steps.Add(maxHpText is not null ? $"gain {maxHpText} Max HP" : "gain Max HP");
                    continue;
                }
                if (name == nameof(CreatureCmd.LoseMaxHp))
                {
                    var maxHpText = ResolveEventAmount(activeEvent, call.Arguments.ElementAtOrDefault(2), bindings);
                    steps.Add(maxHpText is not null ? $"lose {maxHpText} Max HP" : "lose Max HP");
                    continue;
                }
                return (null, $"unresolved-cmd:CreatureCmd.{name}");
            }

            if (declaring == typeof(PlayerCmd))
            {
                if (name == nameof(PlayerCmd.GainGold))
                {
                    var goldText = ResolveEventGoldAmount(activeEvent, call.Arguments.ElementAtOrDefault(0), bindings);
                    steps.Add(goldText is not null ? $"gain {goldText} Gold" : "gain Gold");
                    continue;
                }
                if (name == nameof(PlayerCmd.LoseGold))
                {
                    var goldText = ResolveEventGoldAmount(activeEvent, call.Arguments.ElementAtOrDefault(0), bindings);
                    steps.Add(goldText is not null ? $"lose {goldText} Gold" : "lose Gold");
                    continue;
                }
                if (name == nameof(PlayerCmd.MimicRestSiteHeal))
                {
                    string? healText = null;
                    try
                    {
                        if (activeEvent.DynamicVars.TryGetValue("Heal", out var hv) && hv.BaseValue > 0m)
                        {
                            var truncated = (int)decimal.Truncate(hv.BaseValue);
                            if (truncated > 0)
                                healText = truncated.ToString(CultureInfo.InvariantCulture);
                        }
                    }
                    catch
                    {
                        healText = null;
                    }
                    steps.Add(healText is not null
                        ? $"heal {healText} HP (Rest Site heal)"
                        : "heal as at a Rest Site (including Rest Site heal modifiers)");
                    continue;
                }
                return (null, $"unresolved-cmd:PlayerCmd.{name}");
            }

            if (declaring == typeof(PotionCmd))
            {
                if (name == nameof(PotionCmd.Discard))
                {
                    steps.Add("discard the chosen potion without triggering its on-use effect");
                    continue;
                }
                if (name == nameof(PotionCmd.TryToProcure))
                {
                    steps.Add("obtain a potion");
                    continue;
                }
                return (null, $"unresolved-cmd:PotionCmd.{name}");
            }

            if (declaring == typeof(CardSelectCmd))
            {
                hasSelection = true;
                var countText = ExtractSelectorCount(activeEvent, body, group.First(), call, bindings) ?? "eligible";
                var cardNoun = countText == "1" ? "card" : "card(s)";
                var hasFilter = HasSelectionFilterPredicate(call);
                var hasNonNullFilter = false;
                var redundantEnchantFilter = false;
                var enchantmentType = name == nameof(CardSelectCmd.FromDeckForEnchantment)
                    ? SelectorEnchantmentType(call, bindings)
                    : null;
                var filterDesc = hasFilter
                    ? DescribeGenericDeckFilter(call, body, bindings, enchantmentType, out hasNonNullFilter, out redundantEnchantFilter)
                    : null;
                if (filterDesc is null && hasNonNullFilter && !redundantEnchantFilter)
                    return (null, "unresolved-selection-filter");

                if (name == nameof(CardSelectCmd.FromDeckGeneric))
                {
                    var qualifiedNoun = filterDesc is not null ? $"{filterDesc} {cardNoun}" : cardNoun;
                    steps.Add($"select {countText} {qualifiedNoun} from deck");
                    continue;
                }
                if (name == nameof(CardSelectCmd.FromDeckForRemoval))
                {
                    var qualifiedNoun = filterDesc is not null
                        ? (filterDesc.Contains("removable", StringComparison.Ordinal) ? $"{filterDesc} {cardNoun}" : $"removable {filterDesc} {cardNoun}")
                        : $"removable {cardNoun}";
                    steps.Add($"select {countText} (or all remaining if fewer exist) {qualifiedNoun} from deck to remove");
                    continue;
                }
                if (name == nameof(CardSelectCmd.FromDeckForUpgrade))
                {
                    var qualifiedNoun = filterDesc is not null
                        ? (filterDesc.Contains("upgradable", StringComparison.Ordinal) ? $"{filterDesc} {cardNoun}" : $"upgradable {filterDesc} {cardNoun}")
                        : $"upgradable {cardNoun}";
                    steps.Add($"select {countText} {qualifiedNoun} from deck to upgrade");
                    continue;
                }
                if (name == nameof(CardSelectCmd.FromDeckForTransformation))
                {
                    var qualifiedNoun = filterDesc is not null
                        ? (filterDesc.Contains("transformable", StringComparison.Ordinal)
                            ? $"{filterDesc} {cardNoun}"
                            : $"transformable (removable non-Quest) {filterDesc} {cardNoun}")
                        : $"transformable (removable non-Quest) {cardNoun}";
                    steps.Add($"select {countText} {qualifiedNoun} from deck to transform");
                    continue;
                }
                if (name == nameof(CardSelectCmd.FromDeckForEnchantment))
                {
                    if (enchantmentType is null
                        || ModelDb.GetByIdOrNull<EnchantmentModel>(ModelDb.GetId(enchantmentType)) is not { } enchantment)
                        return (null, "unresolved-selection-enchantment");
                    enchantments?.Add(enchantment);
                    steps.Add(DescribeEnchantSelection(activeEvent, call, enchantment, countText, filterDesc, bindings));
                    continue;
                }
                steps.Add($"select {countText} {cardNoun}");
                continue;
            }

            if (declaring == typeof(CardPileCmd))
            {
                if (name == nameof(CardPileCmd.RemoveFromDeck))
                {
                    if (!hasSelection)
                        steps.Add("remove card(s) from deck");
                    continue;
                }
                if (name == nameof(CardPileCmd.AddCurseToDeck) && generic is not null)
                {
                    var unconditional = hasSelection && !conditionalOnSelection;
                    var suffix = unconditional ? " unconditionally (even if 0 cards were eligible for selection)" : "";
                    steps.Add($"add 1 {NativeRuleText.ModelLabel(generic)} to deck{suffix}");
                    continue;
                }
                if (name == nameof(CardPileCmd.AddCursesToDeck))
                {
                    var curseArg = call.Arguments.FirstOrDefault();
                    string? countPrefix = null;
                    Type? curseType = null;
                    if (curseArg is Call { Method.Name: nameof(Enumerable.Repeat), Arguments: [var repeatedCard, var repeatCount] } repeatCall
                        && repeatCall.Method.DeclaringType == typeof(Enumerable))
                    {
                        curseType = ExtractSingleCardType(repeatedCard);
                        if (ResolveEventAmount(activeEvent, repeatCount, bindings) is { } repeatText)
                            countPrefix = $"{repeatText} ";
                    }
                    curseType ??= ExtractSingleCardType(curseArg) ?? FindCardModelInBody(body);
                    var curseLabel = curseType is not null ? NativeRuleText.ModelLabel(curseType) : "curse card(s)";
                    var unconditional = hasSelection && !conditionalOnSelection;
                    var suffix = unconditional ? " unconditionally (even if 0 cards were eligible for selection)" : "";
                    steps.Add($"add {countPrefix}{curseLabel} to deck{suffix}");
                    continue;
                }
                if (name == nameof(CardPileCmd.Add))
                {
                    var pileParam = call.Method.GetParameters().FirstOrDefault(p => p.Name is "pileType" or "targetPile");
                    var isDeck = pileParam is null
                        || (pileParam.Position < call.Arguments.Length
                            && call.Arguments[pileParam.Position] is Constant { Data: (int)PileType.Deck });
                    if (isDeck)
                    {
                        var addedArg = call.Arguments.FirstOrDefault();
                        if (MentionsCloneCard(addedArg))
                        {
                            steps.Add(IsDeckCardsCount(enclosingLoop?.Count)
                                ? "duplicate all deck cards directly into deck"
                                : "duplicate deck card(s) directly into deck");
                        }
                        else if (ExtractSingleCardType(addedArg) is { } cardType)
                        {
                            steps.Add($"add {NativeRuleText.ModelLabel(cardType)} directly to deck");
                        }
                        else if (TryDescribeAddedCardArray(addedArg) is { } arrayCardDesc)
                        {
                            steps.Add($"add {arrayCardDesc} directly to deck");
                        }
                        else if (MentionsCreateCard(addedArg) && !ValueUsesRng(addedArg))
                        {
                            return (null, "unresolved-deck-card");
                        }
                        else
                        {
                            steps.Add("add card(s) directly to deck");
                        }
                    }
                    continue;
                }
                return (null, $"unresolved-cmd:CardPileCmd.{name}");
            }

            if (declaring == typeof(CardCmd))
            {
                if (name == nameof(CardCmd.Upgrade))
                {
                    if (!hasSelection)
                    {
                        var isRandom = usesRandom || CallUsesRng(call);
                        if (enclosingLoop?.Count is Constant { Data: int upgradeBound } && upgradeBound > 0)
                        {
                            steps.Add(isRandom
                                ? $"upgrade up to {upgradeBound} random upgradable card(s) in deck"
                                : $"upgrade up to {upgradeBound} upgradable card(s) in deck");
                        }
                        else
                        {
                            steps.Add(isRandom ? "upgrade random upgradable card(s) in deck" : "upgrade card(s) in deck");
                        }
                    }
                    continue;
                }
                if (name == nameof(CardCmd.Downgrade))
                {
                    var isRandom = usesRandom || CallUsesRng(call);
                    if (enclosingLoop?.Count is Constant { Data: int downgradeBound } && downgradeBound > 0)
                    {
                        steps.Add(isRandom
                            ? $"downgrade up to {downgradeBound} random upgraded card(s) in deck"
                            : $"downgrade up to {downgradeBound} upgraded card(s) in deck");
                    }
                    else
                    {
                        steps.Add(isRandom ? "downgrade random upgraded card(s) in deck" : "downgrade card(s) in deck");
                    }
                    continue;
                }
                if (name == nameof(CardCmd.TransformToRandom))
                {
                    if (!hasSelection)
                        steps.Add("transform card(s) in deck into random card(s)");
                    continue;
                }
                if (name == nameof(CardCmd.TransformTo))
                {
                    var targetType = generic is not null && typeof(CardModel).IsAssignableFrom(generic)
                        ? generic
                        : ExtractSingleCardType(call.Arguments.ElementAtOrDefault(1));
                    if (targetType is not null)
                    {
                        steps.Add($"transform {(hasSelection ? "chosen card" : "card(s)")} into {NativeRuleText.ModelLabel(targetType)}");
                        continue;
                    }
                    return (null, "unresolved-transform-target");
                }
                if (name == "Enchant")
                {
                    if (!hasSelection)
                    {
                        var enchLabel = generic is not null && typeof(EnchantmentModel).IsAssignableFrom(generic)
                            ? $" with {NativeRuleText.ModelLabel(generic)}"
                            : "";
                        steps.Add($"enchant card(s) in deck{enchLabel}");
                    }
                    continue;
                }
                return (null, $"unresolved-cmd:CardCmd.{name}");
            }

            if (declaring == typeof(RelicCmd))
            {
                if (name == nameof(RelicCmd.Obtain))
                {
                    var relicCount = enclosingLoop?.Count is Constant { Data: int rc } && rc > 1 ? rc : 1;
                    var relicArg = call.Arguments.FirstOrDefault();
                    if (generic is not null && typeof(RelicModel).IsAssignableFrom(generic))
                    {
                        localRelics?.Add(generic);
                        steps.Add(relicCount > 1
                            ? $"obtain {relicCount} copies of {NativeRuleText.ModelLabel(generic)} directly"
                            : $"obtain {NativeRuleText.ModelLabel(generic)} directly");
                    }
                    else if (TryResolveLiveBoundRelic(activeEvent, relicArg, bindings, closureTarget) is { } liveRelicType)
                    {
                        localRelics?.Add(liveRelicType);
                        var initSuffix = "";
                        if (localRelicInitializers is not null && relicArg is not null)
                        {
                            var unwrappedObtain = UnwrapRelicCastOnly(relicArg);
                            var props = localRelicInitializers
                                .Where(x => ReferenceEquals(x.RelicInstance, unwrappedObtain) && x.SetterIndex < group.Key.Index)
                                .Select(x => $"{x.PropertyName}={x.ValueText}")
                                .ToArray();
                            if (props.Length > 0)
                                initSuffix = $" ({string.Join(", ", props)})";
                        }
                        steps.Add(relicCount > 1
                            ? $"obtain {relicCount} copies of {NativeRuleText.ModelLabel(liveRelicType)}{initSuffix} directly"
                            : $"obtain {NativeRuleText.ModelLabel(liveRelicType)}{initSuffix} directly");
                    }
                    else if (TryResolveStaticRelicPool(activeEvent.GetType(), relicArg, bindings, out var poolRelics))
                    {
                        foreach (var rt in poolRelics)
                            localRelics?.Add(rt);
                        var labels = string.Join(", ", poolRelics.Select(NativeRuleText.ModelLabel));
                        steps.Add($"obtain {relicCount} random {(relicCount == 1 ? "relic" : "relics")} from [{labels}] directly");
                    }
                    else if (MentionsRelicFactoryPull(relicArg))
                    {
                        steps.Add(relicCount > 1
                            ? $"obtain {relicCount} random relics directly"
                            : "obtain a random relic directly");
                    }
                    else
                    {
                        steps.Add(relicCount > 1
                            ? $"obtain {relicCount} relics directly"
                            : "obtain a relic directly");
                    }
                    continue;
                }
                if (name == nameof(RelicCmd.Remove) || name == nameof(RelicCmd.Melt))
                {
                    steps.Add("lose/remove a relic");
                    continue;
                }
                return (null, $"unresolved-cmd:RelicCmd.{name}");
            }

            if (declaring?.Name == "CardReward" && name == "add_AfterGenerated")
            {
                if (IsUpgradeCardRewardSubscription(call, activeEvent.GetType()))
                {
                    hasUpgradedCardReward = true;
                    continue;
                }
                return (null, "unresolved-call:CardReward.add_AfterGenerated");
            }

            if (declaring == typeof(RewardsCmd) && name == nameof(RewardsCmd.OfferCustom))
            {
                var rewardDesc = DescribeCustomRewards(body, hasUpgradedCardReward);
                steps.Add(rewardDesc is not null
                    ? $"open an optional reward screen ({rewardDesc})"
                    : "open an optional reward screen");
                continue;
            }

            if (typeof(EventModel).IsAssignableFrom(declaring))
            {
                if (name is "SetEventFinished" or "Done" or "SetEventState")
                    continue;
                if (name == "SelectCardsToAddToDeckFromGrid")
                {
                    steps.Add("select card(s) from offered grid to add directly to deck");
                    continue;
                }
                if (name == "EnterCombatWithoutExitingEvent")
                {
                    var encType = generic is not null && typeof(EncounterModel).IsAssignableFrom(generic)
                        ? generic
                        : FindEncounterInCall(call);
                    var extraRewardsArg = FindExtraRewardsArgument(call);
                    var rewardSuffix = "";
                    if (extraRewardsArg is not null && !IsEmptyOrNullRewardCollection(extraRewardsArg))
                    {
                        if (DescribeBoundCombatExtraRewards(method, body, extraRewardsArg, group.Key.Index, hasUpgradedCardReward) is not { } boundRewards)
                            return (null, "unresolved-combat-extra-rewards");
                        if (boundRewards.Length > 0)
                            rewardSuffix = $" with extra rewards: {boundRewards}";
                    }
                    steps.Add(encType is not null
                        ? $"enter event combat ({NativeRuleText.ModelLabel(encType)}){rewardSuffix}"
                        : $"enter event combat{rewardSuffix}");
                    continue;
                }
                return (null, $"unresolved-event-call:{name}");
            }

            // Fail closed by default on any unrecognized non-benign call (including custom minigames or helpers).
            return (null, $"unresolved-call:{declaring?.Name}.{name}");
        }

        if (sawNonSelfLoopSetEventState)
        {
            var hasStateMutation = body.Writes.Count > 0 || body.FieldSteps.Count > 0
                || HasEventStateMutation(body, activeEvent.GetType());

            // Pattern A: Single deterministic follow-up option (e.g. RoundTeaParty.PickFight -> ContinueFight,
            // DenseVegetation.Rest -> Fight) with no state mutation.
            if (!hasStateMutation && !usesRandom
                && TryDescribeSingleFollowUpState(activeEvent, option, method, body, depth, enchantments, localRelics, out var singleFollowUp))
            {
                steps.Add($"leads to: {singleFollowUp}");
            }
            // Pattern B: Static relic pool selection with optional Take(k) (e.g. DollRoom.TakeSomeTime / Examine).
            else if (!hasStateMutation
                && TryDescribeStaticRelicPoolChoiceState(activeEvent.GetType(), body, localRelics, out var poolChoiceSummary))
            {
                steps.Add(poolChoiceSummary);
                usesRandom = false; // Pool choice text already states random subset when applicable.
            }
            // Pattern C: Enum-switched rider/variant staging (e.g. TinkerTime.ChooseRiderEffect).
            else if (TryDescribeEnumSwitchedChoiceState(
                activeEvent, option, body, depth, enchantments, localPropertyEnumBindings, localRelics, out var switchedSummary))
            {
                steps.Add(switchedSummary);
                usesRandom = false;
            }
            // Pattern D: Pure zero-side-effect multi-option / multi-branch staging (e.g. Trial.Accept, Trial.Reject,
            // TinkerTime.ChooseCardType). Keeps ColossalFlower.ReachDeeper fail-closed (has steps + state mutations).
            else if (depth == 0 && steps.Count == 0 && !hasStateMutation
                && TryDescribeMultiOptionStagingState(activeEvent, option, method, body, depth, enchantments, visited, referencedRelics, out var multiSummary))
            {
                return (multiSummary, null);
            }
            else if (depth > 0 || steps.Count > 0 || usesRandom || hasStateMutation)
            {
                return (null, "multi-stage-event-state");
            }
            else
            {
                return (null, null);
            }
        }

        if (steps.Count == 0)
            return (null, null);

        var distinctSteps = new List<string>(steps.Count);
        foreach (var step in steps)
        {
            if (distinctSteps.Count == 0 || distinctSteps[^1] != step)
                distinctSteps.Add(step);
        }

        if (localRelics is not null)
            referencedRelics!.UnionWith(localRelics);

        var prefix = usesRandom && !distinctSteps.Any(s => s.Contains("random", StringComparison.OrdinalIgnoreCase))
            ? "random outcome: "
            : "";
        return (prefix + string.Join(", then ", distinctSteps), null);
    }

    private static bool IsBenignEventHelperCall(Call call, Type eventType)
    {
        var declaring = call.Method.DeclaringType;
        var name = call.Method.Name;
        if (NativeRuleText.IsPresentationCall(call.Method)
            || declaring?.Namespace is "System.Runtime.CompilerServices" or "System.Threading.Tasks"
            || (declaring == typeof(System.Runtime.InteropServices.CollectionsMarshal)
                && name is "SetCount" or "AsSpan"
                && call.Method.IsGenericMethod
                && call.Method.GetGenericArguments() is [var cmElem] && cmElem == typeof(Reward))
            || (declaring == typeof(CancellationTokenSource) && name == nameof(CancellationTokenSource.Cancel)
                && call.Receiver is Field { Member: var ctsField } && ctsField.DeclaringType == eventType
                && IsPresentationCtsField(eventType, ctsField))
            || declaring == typeof(Enumerable)
            || declaring == typeof(Array)
            || declaring == typeof(LocString)
            || (declaring == typeof(string) && name is "Concat" or "Format" or "Join")
            || call.Method is ConstructorInfo
            || name.StartsWith("get_", StringComparison.Ordinal)
            || name.StartsWith("op_", StringComparison.Ordinal))
        {
            return true;
        }

        if (declaring == typeof(RelicFactory)
            && name is "PullNextRelicFromFront" or "PullNextRelicFromBack" or "PullNextRelicForRewardFromFront")
        {
            return true;
        }

        if (declaring == typeof(CardSelectorPrefs) && name.StartsWith("set_", StringComparison.Ordinal))
            return true;

        if (declaring is not null && typeof(CardModel).IsAssignableFrom(declaring)
            && name.StartsWith("set_", StringComparison.Ordinal)
            && call.Receiver is Call { Method.Name: "CreateCard" })
        {
            return true;
        }

        if (declaring == eventType && name.StartsWith("set_", StringComparison.Ordinal))
            return true;

        if (declaring?.Name == "ExtraPlayerFields"
            && name.StartsWith("set_", StringComparison.Ordinal)
            && typeof(MegaCrit.Sts2.Core.Saves.SaveManager).GetProperty("Progress")?.PropertyType.GetProperty(name[4..]) is not null)
        {
            return true;
        }

        if (declaring?.Name is "DynamicVar" or "DamageVar" or "HealVar" or "MaxHpVar" or "GoldVar" or "StringVar" or "IntVar"
            && name is "set_BaseValue" or "set_StringValue" or "set_IntValue")
        {
            return true;
        }

        if (declaring?.Namespace == "System.Collections.Generic" && name is "Add" or "Remove" or "Contains" or "GetEnumerator" or "Clear")
            return true;

        if (name is "L10NLookup" or "ToList" or "ToArray" or "FirstOrDefault" or "First" or "MoveNext" or "GetEnumerator" or "Dispose"
            or "ToMutable" or "CreateCard" or "PreviewCardPileAdd" or "WithFlags" or "ForNonCombatWithUniformOdds"
            or "ForNonCombatWithDefaultOdds" or "Enchantment" or "Card" or "Relic" or "Potion" or "Encounter" or "ToStringAndClear"
            or "Preview" or "CustomScaledWait" or "CloneCard" or "CardPool" or "PotionPool" or "GetUnlockedPotions"
            or "GetUnlockedCards" or "CreateForReward" or "GetPile" or "GetCards" or "GetFormattedText" or "NextFloat"
            or "NextDouble" or "NextInt" or "NextBool" or "NextItem" or "ThatDoesDamage" or "ThatWontSaveToChoiceHistory"
            or "ThatWillKillPlayerIf" or "WithOverridenHistoryName" or "StableShuffle" or "TakeRandom" or "AddChildSafely"
            or "Create" or "FromCardWithCardHoverTips" or "FromEnchantment" or "FromRelic" or "Static")
        {
            return true;
        }

        return false;
    }

    private static bool IsGameplaySideEffectCall(Call call)
    {
        var declaring = call.Method.DeclaringType;
        if (declaring is null)
            return true;
        if (NativeRuleText.IsPresentationCall(call.Method))
            return false;
        if (declaring.Namespace == typeof(CreatureCmd).Namespace)
            return declaring.Name is not ("SfxCmd" or "VfxCmd" or "TalkCmd" or "ThinkCmd" or "Cmd");
        if (typeof(CardModel).IsAssignableFrom(declaring)
            && call.Method.Name.StartsWith("set_", StringComparison.Ordinal)
            && call.Receiver is Call { Method.Name: "CreateCard" })
        {
            return false;
        }
        if (typeof(AbstractModel).IsAssignableFrom(declaring)
            || declaring.Name is "Player" or "Creature" or "CardPile" or "RunState" or "IRunState")
        {
            return call.Method is MethodInfo mi && (mi.ReturnType == typeof(void) || mi.ReturnType == typeof(Task));
        }
        return false;
    }

    private static bool AllConditionsAreBenignGuards(IGrouping<(int Epoch, int Index), Step> group)
    {
        foreach (var step in group)
        {
            foreach (var cond in step.Conditions)
            {
                if (!IsBenignEventGuard(cond))
                    return false;
            }
        }
        return true;
    }

    private static bool IsBenignEventGuard(Test cond)
    {
        if (MentionsCardSelection(cond.Value))
            return true;
        // Null/non-empty checks on rolled/selected candidates (e.g. `if (cardModel != null)`, `if (list.Count != 0)`, `if (cards.Any())`).
        return cond.Value switch
        {
            Call { Method.Name: nameof(Enumerable.Any) or nameof(Enumerable.Count) or "get_Count" } => true,
            Operation { Operator: "ceq" or "cgt" or "cgt.un" or "clt" or "clt.un" or "beq" or "bne.un" or "ble" or "bge" or "blt" or "bgt",
                Left: Call { Method.Name: "get_Count" or nameof(Enumerable.Count) or nameof(Enumerable.Any) },
                Right: Constant { Data: 0 } } => true,
            Call { Method.Name: "get_Card", Method.DeclaringType.Name: "CardCreationResult" } => true,
            Operation { Operator: "ceq" or "beq" or "bne.un",
                Left: Call { Method.Name: "get_Card", Method.DeclaringType.Name: "CardCreationResult" },
                Right: Constant { Data: null } } => true,
            Call { Method.Name: "NextItem" or "FirstOrDefault" or "CreateCard" or "ToMutable" } => true,
            Operation { Operator: "ceq" or "beq" or "bne.un",
                Left: Call { Method.Name: "NextItem" or "FirstOrDefault" or "CreateCard" or "ToMutable" },
                Right: Constant { Data: null } } => true,
            _ => false,
        };
    }

    private static bool MentionsRelicFactoryPull(Value? value) => value switch
    {
        null => false,
        Call { Method.DeclaringType: var dt, Method.Name: "PullNextRelicFromFront" or "PullNextRelicFromBack" or "PullNextRelicForRewardFromFront" }
            when dt == typeof(RelicFactory) => true,
        Call call => MentionsRelicFactoryPull(call.Receiver) || call.Arguments.Any(MentionsRelicFactoryPull),
        Operation op => MentionsRelicFactoryPull(op.Left) || MentionsRelicFactoryPull(op.Right),
        _ => false,
    };

    private static bool IsDeckCardsCount(Value? value)
        => value is Call
        {
            Method.Name: "get_Count",
            Receiver: Call
            {
                Method.Name: "get_Cards",
                Receiver: Call { Method.Name: "get_Deck" }
            }
        };

    private static bool HasEventStateMutation(NativeRuleBody body, Type eventType)
        => body.Calls.Any(s =>
            (s.Call.Method.DeclaringType == eventType && s.Call.Method.Name.StartsWith("set_", StringComparison.Ordinal))
            || (s.Call.Method.DeclaringType?.Name is "DynamicVar" or "DamageVar" or "HealVar" or "MaxHpVar" or "GoldVar" or "StringVar" or "IntVar"
                && s.Call.Method.Name is "set_BaseValue" or "set_StringValue" or "set_IntValue"));

    private static bool IsPureNonTaskEventHelper(Call call, MethodInfo currentMethod, Type eventType)
    {
        if (call.Method.DeclaringType != eventType || call.Method is not MethodInfo pureHelper || pureHelper == currentMethod
            || pureHelper.ReturnType == typeof(Task) || pureHelper.ReturnType == typeof(void)
            || typeof(Task).IsAssignableFrom(pureHelper.ReturnType)
            || pureHelper.ContainsGenericParameters || pureHelper.IsGenericMethod)
        {
            return false;
        }
        var pureBody = ReadBody(pureHelper);
        if (pureBody.Incomplete)
        {
            if (pureHelper.ReturnType == typeof(string))
                return IsPureStringLookupInstructions(pureHelper);
            return false;
        }
        var onlyClosureWrites = pureBody.Writes.All(w => w.DeclaringType != eventType && w.DeclaringType?.DeclaringType == eventType)
            && pureBody.FieldSteps.All(fs => fs.Assignment.Target.Member.DeclaringType != eventType && fs.Assignment.Target.Member.DeclaringType?.DeclaringType == eventType);
        return onlyClosureWrites && !pureBody.Calls.Any(s => IsGameplaySideEffectCall(s.Call));
    }

    private static bool IsPureStringLookupInstructions(MethodInfo method)
    {
        if (method.GetMethodBody() is null)
            return false;
        foreach (var inst in NativeRuleBody.ReadOriginalInstructions(method))
        {
            if (inst.opcode == System.Reflection.Emit.OpCodes.Stfld || inst.opcode == System.Reflection.Emit.OpCodes.Stsfld)
                return false;
            if (inst.operand is MethodBase called)
            {
                var dt = called.DeclaringType;
                if (dt == typeof(string) || dt == typeof(LocString)
                    || (dt is not null && typeof(Exception).IsAssignableFrom(dt))
                    || NativeRuleText.IsPresentationCall(called))
                {
                    continue;
                }
                return false;
            }
        }
        return true;
    }

    private static bool IsPresentationOnlyVoidHelper(MethodInfo helper, Type eventType)
    {
        var body = ReadBody(helper);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return false;

        foreach (var step in body.Calls)
        {
            var m = step.Call.Method;
            var dt = m.DeclaringType;
            var name = m.Name;
            if (NativeRuleText.IsPresentationCall(m)
                || dt?.Namespace is "System.Runtime.CompilerServices" or "System.Threading.Tasks"
                || dt == typeof(LocString)
                || (dt == typeof(string) && name is "Concat" or "Format" or "Join")
                || (typeof(EventModel).IsAssignableFrom(dt) && name is "SetEventFinished" or "Done")
                || m is ConstructorInfo
                || name.StartsWith("get_", StringComparison.Ordinal)
                || name.StartsWith("op_", StringComparison.Ordinal)
                || name is "L10NLookup" or "GetFormattedText" or "GetRawText" or "ToStringAndClear")
            {
                continue;
            }
            // Allow clearing a presentation-only handle property (e.g. DollRoom.StopAudio setting AmbienceHandle = null).
            if (dt == eventType && m is MethodInfo setter && name.StartsWith("set_", StringComparison.Ordinal)
                && IsPresentationHandleProperty(eventType, name[4..]))
            {
                continue;
            }
            if (dt == eventType && m is MethodInfo nested && nested != helper
                && nested.ReturnType != typeof(Task) && nested.ReturnType != typeof(void)
                && !nested.ContainsGenericParameters && !nested.IsGenericMethod)
            {
                var nestedBody = ReadBody(nested);
                if (!nestedBody.Incomplete && nestedBody.Writes.Count == 0 && nestedBody.FieldSteps.Count == 0
                    && !nestedBody.Calls.Any(s => IsGameplaySideEffectCall(s.Call)))
                {
                    continue;
                }
            }
            return false;
        }
        return true;
    }

    private static bool IsUpgradeCardRewardSubscription(Call call, Type eventType)
    {
        if (call.Arguments is not [Call { Method: ConstructorInfo, Arguments: [_, Constant { Data: MethodInfo handlerMethod }] }])
            return false;

        var handlerBody = ReadBody(handlerMethod);
        if (handlerBody.Incomplete || handlerBody.Writes.Count > 0 || handlerBody.FieldSteps.Count > 0)
            return false;

        var sawUpgrade = false;
        foreach (var step in handlerBody.Calls)
        {
            if (step.Conditions.Any(cond => !IsBenignEventGuard(cond)))
                return false;

            var m = step.Call.Method;
            if (m.DeclaringType == typeof(CardCmd) && m.Name == nameof(CardCmd.Upgrade))
            {
                if (!MentionsCardRewardElement(step.Call.Arguments.FirstOrDefault()))
                    return false;
                sawUpgrade = true;
                continue;
            }
            if (IsBenignEventHelperCall(step.Call, eventType))
                continue;
            return false;
        }
        return sawUpgrade;
    }

    private static bool MentionsCardRewardElement(Value? value) => value switch
    {
        null => false,
        Call { Method.Name: "get_Cards", Method.DeclaringType.Name: "CardReward" } => true,
        Call call => MentionsCardRewardElement(call.Receiver) || call.Arguments.Any(MentionsCardRewardElement),
        Operation op => MentionsCardRewardElement(op.Left) || MentionsCardRewardElement(op.Right),
        _ => false,
    };

    private static bool MentionsCloneCard(Value? value) => value switch
    {
        null => false,
        Call call => call.Method.Name == "CloneCard"
            || MentionsCloneCard(call.Receiver)
            || call.Arguments.Any(MentionsCloneCard),
        Operation op => MentionsCloneCard(op.Left) || MentionsCloneCard(op.Right),
        _ => false,
    };

    private static Type? FindCardModelInBody(NativeRuleBody body)
    {
        foreach (var step in body.Calls)
        {
            if (step.Call.Method is { Name: "Card", IsGenericMethod: true } m && m.DeclaringType == typeof(ModelDb))
                return m.GetGenericArguments()[0];
        }
        return null;
    }

    private static Type? FindEncounterInCall(Call call)
    {
        foreach (var arg in call.Arguments)
        {
            if (arg is Call { Method: { Name: "Encounter", IsGenericMethod: true } m } && m.DeclaringType == typeof(ModelDb))
                return m.GetGenericArguments()[0];
        }
        return null;
    }

    private static string? DescribeCustomRewards(NativeRuleBody body, bool hasUpgradedCardReward = false)
    {
        var kinds = new List<string>();
        foreach (var step in body.Calls)
        {
            var dt = step.Call.Method.DeclaringType?.Name;
            var loopCount = body.Loops.FirstOrDefault(l => step.Index >= l.Start && step.Index < l.End)?.Count is Constant { Data: int lc } && lc > 1
                ? lc
                : 1;
            if (dt == "CardReward")
            {
                var cardLabel = loopCount > 1
                    ? (hasUpgradedCardReward ? $"{loopCount} upgraded card rewards" : $"{loopCount} card rewards")
                    : (hasUpgradedCardReward ? "upgraded card reward" : "card reward");
                if (!kinds.Contains(cardLabel))
                    kinds.Add(cardLabel);
            }
            else if (dt == "SpecialCardReward")
            {
                var specialCardType = step.Call.Arguments.FirstOrDefault() is Call { Method: { Name: "CreateCard", IsGenericMethod: true } cm }
                    && typeof(CardModel).IsAssignableFrom(cm.GetGenericArguments()[0])
                    ? cm.GetGenericArguments()[0]
                    : null;
                var specialLabel = specialCardType is not null
                    ? $"special card reward ({NativeRuleText.ModelLabel(specialCardType)})"
                    : "special card reward";
                if (!kinds.Contains(specialLabel))
                    kinds.Add(specialLabel);
            }
            else if (dt == "RelicReward")
            {
                var relicLabel = loopCount > 1 ? $"{loopCount} relic rewards" : "relic reward";
                if (!kinds.Contains(relicLabel))
                    kinds.Add(relicLabel);
            }
            else if (dt == "GoldReward" && !kinds.Contains("Gold reward"))
                kinds.Add("Gold reward");
            else if (dt == "PotionReward")
            {
                var potionType = body.Calls
                    .Where(s => s.Call.Method is { Name: "Potion", IsGenericMethod: true } pm && pm.DeclaringType == typeof(ModelDb))
                    .Select(s => s.Call.Method.GetGenericArguments()[0])
                    .FirstOrDefault();
                var label = potionType is not null ? $"{NativeRuleText.ModelLabel(potionType)} reward" : "potion reward";
                if (!kinds.Contains(label))
                    kinds.Add(label);
            }
        }
        return kinds.Count > 0 ? string.Join(", ", kinds) : null;
    }

    private static bool IsSelfLoopOrExitStateTransition(NativeRuleBody body, MethodInfo currentMethod, Type eventType, int depth = 0)
    {
        var optionCtors = body.Calls
            .Where(s => s.Call.Method is ConstructorInfo { DeclaringType: var dt } && dt == typeof(EventOption))
            .ToArray();
        if (optionCtors.Length == 0)
            return false;

        foreach (var ctor in optionCtors)
        {
            var delegateArg = ctor.Call.Arguments.ElementAtOrDefault(1);
            if (delegateArg is Constant { Data: null })
                continue;
            if (delegateArg is not Call { Method: ConstructorInfo, Arguments: [_, Constant { Data: MethodInfo targetMethod }] })
                return false;
            if (targetMethod == currentMethod)
                continue;
            // Allow follow-up options that are pure exit/finish (e.g. ExitBaths) or whose handler is the current method.
            if (targetMethod.DeclaringType == eventType && IsPureFinishEventMethod(targetMethod))
                continue;
            // Allow a single-hop continuation into a self-looping option with the same effect pattern (e.g. Immerse -> Linger).
            if (depth == 0 && targetMethod.DeclaringType == eventType && targetMethod.ReturnType == typeof(Task))
            {
                var targetBody = ReadBody(targetMethod);
                if (!targetBody.Incomplete
                    && IsSelfLoopOrExitStateTransition(targetBody, targetMethod, eventType, depth + 1)
                    && SharesEffectPattern(body, targetBody, eventType))
                {
                    continue;
                }
            }
            return false;
        }
        return true;
    }

    private static bool SharesEffectPattern(NativeRuleBody sourceBody, NativeRuleBody targetBody, Type eventType)
    {
        static HashSet<MethodBase> EffectMethods(NativeRuleBody body, Type eventType)
        {
            var set = new HashSet<MethodBase>();
            foreach (var step in body.Calls)
            {
                var call = step.Call;
                var declaring = call.Method.DeclaringType;
                var name = call.Method.Name;
                if (IsBenignEventHelperCall(call, eventType))
                    continue;
                if (typeof(EventModel).IsAssignableFrom(declaring)
                    && name is "SetEventState" or "SetEventFinished" or "Done")
                {
                    continue;
                }
                if (declaring == eventType && call.Method is MethodInfo pureHelper
                    && pureHelper.ReturnType != typeof(Task) && pureHelper.ReturnType != typeof(void)
                    && !pureHelper.ContainsGenericParameters && !pureHelper.IsGenericMethod)
                {
                    var pureBody = ReadBody(pureHelper);
                    if (!pureBody.Incomplete && pureBody.Writes.Count == 0 && pureBody.FieldSteps.Count == 0
                        && !pureBody.Calls.Any(s => IsGameplaySideEffectCall(s.Call)))
                    {
                        continue;
                    }
                }
                set.Add(call.Method);
            }
            return set;
        }

        var sourceEffects = EffectMethods(sourceBody, eventType);
        var targetEffects = EffectMethods(targetBody, eventType);
        return sourceEffects.Count > 0 && sourceEffects.SetEquals(targetEffects);
    }

    private static bool IsPureFinishEventMethod(MethodInfo method)
    {
        var b = ReadBody(method);
        if (b.Incomplete)
            return false;
        return b.Calls.All(s =>
            IsBenignEventHelperCall(s.Call, method.DeclaringType ?? typeof(EventModel))
            || (typeof(EventModel).IsAssignableFrom(s.Call.Method.DeclaringType)
                && s.Call.Method.Name is "SetEventFinished" or "Done"));
    }

    private static string DescribeEnchantSelection(
        EventModel activeEvent,
        Call call,
        EnchantmentModel enchantment,
        string countText,
        string? filterDesc,
        IReadOnlyDictionary<string, Value>? bindings = null)
    {
        var label = NativeRuleText.ModelLabel(enchantment.GetType());
        var amountParam = call.Method.GetParameters().FirstOrDefault(p => p.Name == "amount");
        var amountText = amountParam is not null && amountParam.Position < call.Arguments.Length
            ? ResolveEventAmount(activeEvent, call.Arguments[amountParam.Position], bindings)
            : null;
        var amountClause = amountText is not null && (enchantment.ShowAmount || amountText != "1")
            ? $" ({amountText})"
            : "";
        var qualifier = filterDesc is not null ? $"{filterDesc} " : "eligible ";
        var prefix = countText == "eligible" ? $"{qualifier}deck card(s)" : $"{countText} {qualifier}deck card(s)";
        return $"select {prefix} to enchant with {label}{amountClause}";
    }

    private static bool CallUsesRng(Call call)
        => ValueUsesRng(call.Receiver) || call.Arguments.Any(ValueUsesRng);

    private static bool ValueUsesRng(Value? value) => value switch
    {
        null => false,
        Call { Method.DeclaringType.Name: "Rng", Method.Name: "NextFloat" or "NextDouble" or "NextInt" or "NextBool" or "NextItem" } => true,
        Call call => ValueUsesRng(call.Receiver) || call.Arguments.Any(ValueUsesRng),
        Operation op => ValueUsesRng(op.Left) || ValueUsesRng(op.Right),
        Field field => ValueUsesRng(field.Receiver),
        _ => false,
    };

    private static string? ExtractSelectorCount(
        EventModel activeEvent,
        NativeRuleBody body,
        Step selectStep,
        Call call,
        IReadOnlyDictionary<string, Value>? bindings = null)
    {
        var parameters = call.Method.GetParameters();
        var prefsParam = parameters.FirstOrDefault(p => p.ParameterType.Name == "CardSelectorPrefs");
        if (prefsParam is not null && prefsParam.Position < call.Arguments.Length)
        {
            var prefsArg = call.Arguments[prefsParam.Position];
            if (prefsArg is Call { Method: ConstructorInfo } directCtor
                && ReadPrefsCount(activeEvent, directCtor, bindings) is { } directCount)
            {
                return directCount;
            }
            // In async state machines, struct CardSelectorPrefs may be initialized via `call .ctor` on the same receiver.
            var prefsKey = NativeRuleText.ValueKey(prefsArg);
            var precedingCtor = body.Calls
                .Where(s => s.Call.Method is ConstructorInfo { DeclaringType.Name: "CardSelectorPrefs" }
                    && (s.Epoch < selectStep.Epoch || (s.Epoch == selectStep.Epoch && s.Order < selectStep.Order))
                    && s.Call.Receiver is not null
                    && NativeRuleText.ValueKey(s.Call.Receiver) == prefsKey)
                .OrderByDescending(s => (s.Epoch, s.Order))
                .FirstOrDefault();
            if (precedingCtor is not null && ReadPrefsCount(activeEvent, precedingCtor.Call, bindings) is { } ctorCount)
                return ctorCount;

            return null;
        }

        // Only inspect explicit count parameters when no CardSelectorPrefs is present (never enchantment `amount`).
        var countParam = parameters.FirstOrDefault(p => p.ParameterType == typeof(int) && p.Name is "count" or "numCards");
        if (countParam is not null && countParam.Position < call.Arguments.Length)
            return ResolveEventAmount(activeEvent, call.Arguments[countParam.Position], bindings);

        return null;
    }

    private static string? ReadPrefsCount(EventModel activeEvent, Call prefsCtor, IReadOnlyDictionary<string, Value>? bindings)
    {
        if (prefsCtor.Arguments is [_, var singleCount]
            && ResolveEventAmount(activeEvent, singleCount, bindings) is { } singleText)
        {
            return singleText;
        }
        if (prefsCtor.Arguments is [_, var minArg, var maxArg])
        {
            var minText = ResolveEventAmount(activeEvent, minArg, bindings);
            var maxText = ResolveEventAmount(activeEvent, maxArg, bindings);
            if (minText is not null && maxText is not null)
            {
                if (minText == maxText)
                    return minText;
                if (int.TryParse(maxText, CultureInfo.InvariantCulture, out var maxNum) && maxNum > 99)
                    return $"{minText}+";
                return $"{minText}–{maxText}";
            }
        }
        return null;
    }

    private static bool HasSelectionFilterPredicate(Call call)
        => call.Method.GetParameters().Any(p => p.ParameterType == typeof(Func<CardModel, bool>));

    private static bool HasNonNullFilterArgument(Call call)
    {
        var filterParam = call.Method.GetParameters().FirstOrDefault(p => p.ParameterType == typeof(Func<CardModel, bool>));
        if (filterParam is null || filterParam.Position >= call.Arguments.Length)
            return false;
        return call.Arguments[filterParam.Position] is not Constant { Data: null };
    }

    private static string? DescribeGenericDeckFilter(
        Call call,
        NativeRuleBody callerBody,
        IReadOnlyDictionary<string, Value>? bindings,
        Type? enchantmentType,
        out bool hasNonNullFilter,
        out bool redundantEnchantFilter)
    {
        hasNonNullFilter = false;
        redundantEnchantFilter = false;
        var filterParam = call.Method.GetParameters().FirstOrDefault(p => p.ParameterType == typeof(Func<CardModel, bool>));
        if (filterParam is null || filterParam.Position >= call.Arguments.Length)
            return null;
        if (call.Arguments[filterParam.Position] is Constant { Data: null })
            return null;
        hasNonNullFilter = true;
        if (call.Arguments[filterParam.Position] is not Call { Method: ConstructorInfo, Arguments: [var closureReceiver, Constant { Data: MethodInfo predMethod }] })
            return null;

        var closureFields = ExtractClosureFields(callerBody, closureReceiver, predMethod.DeclaringType, bindings);
        if (enchantmentType is not null && IsRedundantEnchantmentCanEnchantFilter(enchantmentType, predMethod, closureFields))
        {
            redundantEnchantFilter = true;
            return null;
        }

        return DescribeCardFilterPredicate(predMethod, boundTag: null, depth: 0, closureFields);
    }

    private static IReadOnlyDictionary<FieldInfo, Value>? ExtractClosureFields(
        NativeRuleBody callerBody,
        Value closureReceiver,
        Type? closureType,
        IReadOnlyDictionary<string, Value>? bindings)
    {
        if (closureType is null || callerBody.FieldSteps.Count == 0)
            return null;
        var receiverKey = NativeRuleText.ValueKey(closureReceiver);
        Dictionary<FieldInfo, Value>? fields = null;
        HashSet<FieldInfo>? ambiguous = null;
        foreach (var fs in callerBody.FieldSteps)
        {
            var targetField = fs.Assignment.Target.Member;
            if (targetField.DeclaringType != closureType || fs.Assignment.Target.Receiver is null)
                continue;
            if (NativeRuleText.ValueKey(fs.Assignment.Target.Receiver) != receiverKey)
                continue;
            var assigned = SubstituteBinding(fs.Assignment.Assigned, bindings);
            fields ??= [];
            if (fields.TryGetValue(targetField, out var existing))
            {
                if (NativeRuleText.ValueKey(existing) != NativeRuleText.ValueKey(assigned))
                {
                    ambiguous ??= [];
                    ambiguous.Add(targetField);
                }
            }
            else
            {
                fields[targetField] = assigned;
            }
        }
        if (fields is not null && ambiguous is not null)
        {
            foreach (var f in ambiguous)
                fields.Remove(f);
        }
        return fields is { Count: > 0 } ? fields : null;
    }

    private static Value ResolveClosureField(Value value, IReadOnlyDictionary<FieldInfo, Value>? closureFields)
        => value is Field { Member: var field, Receiver: Input { Name: "this" } }
            && closureFields is not null
            && closureFields.TryGetValue(field, out var bound)
            ? bound
            : value;

    private static Type? SelectorEnchantmentType(Call selectCall, IReadOnlyDictionary<string, Value>? bindings)
    {
        var enchParam = selectCall.Method.GetParameters().FirstOrDefault(p => typeof(EnchantmentModel).IsAssignableFrom(p.ParameterType));
        return enchParam is not null && enchParam.Position < selectCall.Arguments.Length
            ? ExtractEnchantmentType(SubstituteBinding(selectCall.Arguments[enchParam.Position], bindings))
            : null;
    }

    private static bool IsRedundantEnchantmentCanEnchantFilter(
        Type targetEnchantment, MethodInfo predMethod, IReadOnlyDictionary<FieldInfo, Value>? closureFields)
    {
        var candidateParam = predMethod.GetParameters().FirstOrDefault(p => typeof(CardModel).IsAssignableFrom(p.ParameterType));
        if (candidateParam?.Name is not { } candidateName)
            return false;

        var body = ReadBody(predMethod);
        if (body.Incomplete || body.Returns is not [{ Conditions.Length: 0, Value: Call { Method.Name: "CanEnchant", Receiver: { } rec, Arguments: [Input { Name: var argName }] } }]
            || argName != candidateName)
            return false;
        return ExtractEnchantmentType(ResolveClosureField(rec, closureFields)) == targetEnchantment;
    }

    private static Type? ExtractEnchantmentType(Value? value) => value switch
    {
        Call { Method.Name: "ToMutable", Receiver: var inner } => ExtractEnchantmentType(inner),
        Call { Method: { Name: "Enchantment", IsGenericMethod: true } lookup } when lookup.DeclaringType == typeof(ModelDb)
            => lookup.GetGenericArguments()[0],
        _ => null,
    };

    private static string? DescribeCardFilterPredicate(
        MethodInfo predMethod,
        CardTag? boundTag,
        int depth,
        IReadOnlyDictionary<FieldInfo, Value>? closureFields = null)
    {
        if (depth > 1)
            return null;
        var body = ReadBody(predMethod);
        if (body.Incomplete || body.Returns.Count == 0)
            return null;

        // If the predicate simply delegates to a helper (e.g. `(c) => IsValid(CardTag.Strike, c)`), inline it once.
        if (body.Returns is [{ Conditions.Length: 0, Value: Call { Method: MethodInfo helper } helperCall }]
            && helper.ReturnType == typeof(bool) && helper != predMethod
            && helper.DeclaringType is { } dt && typeof(EventModel).IsAssignableFrom(dt))
        {
            CardTag? passedTag = boundTag;
            foreach (var arg in helperCall.Arguments)
            {
                if (arg is Constant { Data: int rawTag } && Enum.IsDefined(typeof(CardTag), rawTag))
                    passedTag = (CardTag)rawTag;
            }
            return DescribeCardFilterPredicate(helper, passedTag, depth + 1, closureFields);
        }

        var positiveReturns = body.Returns.Where(r => r.Value is not Constant { Data: 0 or false }).ToArray();
        if (positiveReturns.Length == 0)
            return null;

        var qualifiers = new List<string>();
        var rarities = new List<CardRarity>();
        var cardTypes = new List<CardType>();
        var tags = new List<CardTag>();
        var requiresTransformable = false;
        var requiresRemovable = false;
        var requiresUpgradable = false;

        foreach (var ret in positiveReturns)
        {
            var pathTests = new List<Test>(ret.Conditions);
            if (ret.Value is not Constant { Data: 1 or true })
                pathTests.Add(new Test(ret.Value, true));

            foreach (var rawTest in pathTests)
            {
                var expr = rawTest.Value;
                var expected = rawTest.Expected;
                while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
                {
                    expr = inner;
                    expected = !expected;
                }

                if (expr is Call { Method.Name: "get_IsTransformable" })
                {
                    if (!expected)
                        return null;
                    requiresTransformable = true;
                }
                else if (expr is Call { Method.Name: "get_IsRemovable" })
                {
                    if (!expected)
                        return null;
                    requiresRemovable = true;
                }
                else if (expr is Call { Method.Name: "get_IsUpgradable" })
                {
                    if (!expected)
                        return null;
                    requiresUpgradable = true;
                }
                else if (expr is Operation { Operator: "ceq" or "beq" or "bne.un", Left: Call { Method.Name: "get_Rarity" }, Right: Constant { Data: int rawRarity } } rarityOp
                    && Enum.IsDefined(typeof(CardRarity), rawRarity))
                {
                    var isEquality = rarityOp.Operator == "bne.un" ? !expected : expected;
                    if (!isEquality)
                        return null;
                    if (!rarities.Contains((CardRarity)rawRarity))
                        rarities.Add((CardRarity)rawRarity);
                }
                else if (expr is Operation { Operator: "ceq" or "beq" or "bne.un", Left: var typeLeft, Right: var typeRight } typeOp
                    && (IsCardModelTypeGetter(typeLeft) || IsCardModelTypeGetter(typeRight)))
                {
                    var rawVal = IsCardModelTypeGetter(typeLeft) ? typeRight : typeLeft;
                    var resolved = rawVal is not null ? ResolveClosureField(rawVal, closureFields) : null;
                    if (resolved is not Constant { Data: int rawCardType } || !Enum.IsDefined(typeof(CardType), rawCardType))
                        return null;
                    var isEquality = typeOp.Operator == "bne.un" ? !expected : expected;
                    if (!isEquality)
                        return null;
                    if (!cardTypes.Contains((CardType)rawCardType))
                        cardTypes.Add((CardType)rawCardType);
                }
                else if (expr is Call { Method.Name: "Contains", Arguments: [var tagArg] } containsCall
                    && (containsCall.Receiver is Call { Method.Name: "get_Tags" }
                        || containsCall.Arguments.Any(a => a is Call { Method.Name: "get_Tags" })))
                {
                    if (!expected)
                        return null;
                    var tag = tagArg is Constant { Data: int rawTag } && Enum.IsDefined(typeof(CardTag), rawTag)
                        ? (CardTag?)rawTag
                        : boundTag;
                    if (tag is null)
                        return null;
                    if (!tags.Contains(tag.Value))
                        tags.Add(tag.Value);
                }
                else if (expr is Call { Method.Name: "Contains", Arguments: [Call { Method.Name: "get_Tags" }, var extTagArg] })
                {
                    if (!expected)
                        return null;
                    var tag = extTagArg is Constant { Data: int rawTag } && Enum.IsDefined(typeof(CardTag), rawTag)
                        ? (CardTag?)rawTag
                        : boundTag;
                    if (tag is null)
                        return null;
                    if (!tags.Contains(tag.Value))
                        tags.Add(tag.Value);
                }
                else if (expr is Input { Type: var inputType } && typeof(CardModel).IsAssignableFrom(inputType) && expected)
                {
                    // Null check `card != null`.
                    continue;
                }
                else
                {
                    return null;
                }
            }
        }

        if (requiresTransformable)
            qualifiers.Add("transformable");
        else if (requiresRemovable)
            qualifiers.Add("removable");
        if (requiresUpgradable)
            qualifiers.Add("upgradable");
        if (rarities.Count > 0)
            qualifiers.Add(string.Join("/", rarities));
        if (cardTypes.Count > 0)
            qualifiers.Add(string.Join("/", cardTypes));
        if (tags.Count > 0)
            qualifiers.Add(string.Join("/", tags));

        return qualifiers.Count > 0 ? string.Join(" ", qualifiers) : null;
    }

    private static bool IsCardModelTypeGetter(Value? value)
        => value is Call { Method.Name: "get_Type", Method.DeclaringType: var dt } && dt == typeof(CardModel);

    private static Type? ExtractSingleCardType(Value? value) => value switch
    {
        Call { Method.Name: ".ctor", Arguments: [var single] } => ExtractSingleCardType(single),
        Call { Method: { Name: "Card", IsGenericMethod: true } lookup } when lookup.DeclaringType == typeof(ModelDb)
            => lookup.GetGenericArguments()[0],
        Call { Method: { Name: "CreateCard", IsGenericMethod: true } create }
            when create.DeclaringType is { } cd
                && (typeof(ICardScope).IsAssignableFrom(cd) || typeof(MegaCrit.Sts2.Core.Combat.ICombatState).IsAssignableFrom(cd))
                && typeof(CardModel).IsAssignableFrom(create.GetGenericArguments()[0])
            => create.GetGenericArguments()[0],
        Call { Method.Name: "CreateCard", Arguments: [var cardModelArg, ..] } createNonGeneric
            when createNonGeneric.Method.DeclaringType is { } cd2
                && (typeof(ICardScope).IsAssignableFrom(cd2) || typeof(MegaCrit.Sts2.Core.Combat.ICombatState).IsAssignableFrom(cd2))
            => ExtractSingleCardType(cardModelArg),
        _ => null,
    };

    private static string? TryDescribeAddedCardArray(Value? value)
    {
        if (value is not ArrayValue { Elements.Length: > 0 } arr)
            return null;
        var resolved = new List<Type>(arr.Elements.Length);
        foreach (var elem in arr.Elements)
        {
            if (ExtractSingleCardType(elem) is not { } elemType)
                return null;
            resolved.Add(elemType);
        }
        if (resolved.Distinct().Count() == 1)
            return resolved.Count == 1
                ? NativeRuleText.ModelLabel(resolved[0])
                : $"{resolved.Count} {NativeRuleText.ModelLabel(resolved[0])}";
        return string.Join(", ", resolved.Select(NativeRuleText.ModelLabel));
    }

    private static bool MentionsCreateCard(Value? value) => value switch
    {
        null => false,
        Call { Method.Name: "CreateCard" } => true,
        ArrayValue arr => arr.Elements.Any(MentionsCreateCard),
        Call c => MentionsCreateCard(c.Receiver) || c.Arguments.Any(MentionsCreateCard),
        Operation o => MentionsCreateCard(o.Left) || MentionsCreateCard(o.Right),
        Field f => MentionsCreateCard(f.Receiver),
        _ => false,
    };

    private static Value UnwrapRelicCastOnly(Value value)
    {
        while (value is Operation { Operator: "castclass" or "isinst", Left: var inner })
            value = inner;
        return value;
    }

    private static bool IsUnconditionalPreObtainRelicSetter(
        Call setterCall,
        IEnumerable<Step> setterSteps,
        int setterIndex,
        NativeRuleBody body,
        EventModel activeEvent,
        IReadOnlyDictionary<string, Value>? bindings,
        object? closureTarget,
        out Value? relicInstance,
        out string? resolvedValue)
    {
        relicInstance = null;
        resolvedValue = null;
        var unwrapped = UnwrapRelicCastOnly(setterCall.Receiver!);
        // Receiver must be a freshly created mutable relic (ModelDb.Relic<T>().ToMutable()),
        // and EVERY execution path reaching this setter site must target that exact same instance
        // (rejects `(cond ? w1 : w2).MaxHp = 60` which share the same structural CallKey).
        if (unwrapped is not Call { Method.Name: "ToMutable" })
            return false;
        if (!setterSteps.All(s => s.Call.Receiver is not null && ReferenceEquals(UnwrapRelicCastOnly(s.Call.Receiver), unwrapped)))
            return false;
        if (setterCall.Method is not MethodInfo setterInfo || !IsPureSimpleRelicPropertySetter(setterInfo))
            return false;
        // Must be passed by exact instance identity to a later strictly unconditional RelicCmd.Obtain in the same method,
        // with every execution of that Obtain site receiving the exact same instance (rejects conditional/two-instance obtains).
        var laterObtainSites = body.Calls
            .Where(s => s.Index > setterIndex
                && s.Call.Method.DeclaringType == typeof(RelicCmd)
                && s.Call.Method.Name == nameof(RelicCmd.Obtain)
                && s.Call.Arguments.Length >= 1
                && ReferenceEquals(UnwrapRelicCastOnly(s.Call.Arguments[0]), unwrapped))
            .Select(s => (s.Epoch, s.Index))
            .Distinct()
            .ToArray();
        if (laterObtainSites.Length != 1)
            return false;
        var obtainSite = laterObtainSites[0];
        if (body.Terminals.Count == 0 || !body.Terminals.All(t => t.Visited.Contains(obtainSite)))
            return false;
        if (!body.Calls.Where(s => (s.Epoch, s.Index) == obtainSite).All(s =>
                s.Call.Arguments.Length >= 1 && ReferenceEquals(UnwrapRelicCastOnly(s.Call.Arguments[0]), unwrapped)))
            return false;
        if (TryResolveLiveBoundRelic(activeEvent, unwrapped, bindings, closureTarget) is null)
            return false;
        if (ResolveEventAmount(activeEvent, setterCall.Arguments[0], bindings) is not { } valText)
            return false;
        relicInstance = unwrapped;
        resolvedValue = valText;
        return true;
    }

    private static bool IsPureSimpleRelicPropertySetter(MethodInfo setter)
    {
        if (setter.GetParameters() is not [{ Name: { } valueParam }])
            return false;
        var sb = ReadBody(setter);
        if (sb.Incomplete || sb.Writes.Count > 0)
            return false;
        var dt = setter.DeclaringType;
        static bool IsSetterValueInput(Value v, string pName)
            => v is Input { Name: var n } && n == pName
                || (v is Call { Method.DeclaringType: var md, Method.Name: "op_Implicit", Arguments: [Input { Name: var n2 }] }
                    && md == typeof(decimal) && n2 == pName);

        return sb.FieldSteps.All(fs =>
                fs.Assignment.Target.Member.DeclaringType == dt
                && IsSetterValueInput(fs.Assignment.Assigned, valueParam))
            && sb.Calls.All(s =>
            {
                var m = s.Call.Method;
                if (m.DeclaringType == typeof(RelicModel) || m.DeclaringType == typeof(AbstractModel)
                    || m.Name is "AssertMutable" or "InvokeDisplayAmountChanged")
                    return true;
                if (m.DeclaringType == typeof(decimal) && m.Name == "op_Implicit")
                    return true;
                if (m.DeclaringType?.Namespace == "MegaCrit.Sts2.Core.Localization.DynamicVars")
                {
                    if (m.Name.StartsWith("get_", StringComparison.Ordinal))
                        return true;
                    if (m.Name == "set_BaseValue" && s.Call.Arguments is [var baseValArg]
                        && IsSetterValueInput(baseValArg, valueParam))
                        return true;
                }
                return false;
            });
    }

    private static bool IsPresentationCtsField(Type eventType, FieldInfo ctsField)
    {
        // Prove across ALL methods (and nested async state machines / lambdas) of eventType that ctsField is:
        // 1) created only inside AfterEventStarted via `new CancellationTokenSource()` (or cleared to null),
        // 2) never has `.Token` accessed or `.Register(...)` called or passed out as an argument,
        // 3) only ever called for `Cancel()`, `Dispose()`, or `get_IsCancellationRequested()` inside pure presentation methods.
        var afterStarted = eventType.GetMethod("AfterEventStarted", DeclaredInstance);
        if (afterStarted is null)
            return false;

        var sawCreationInAfterStarted = false;
        foreach (var candidateMethod in EnumerateAllTypeAndNestedMethods(eventType))
        {
            if (candidateMethod.GetMethodBody() is null)
                continue;
            var insts = NativeRuleBody.ReadOriginalInstructions(candidateMethod);
            var labelToIndex = new Dictionary<Label, int>();
            for (var li = 0; li < insts.Count; li++)
            {
                foreach (var lbl in insts[li].labels)
                    labelToIndex[lbl] = li;
            }
            var readsCancellationRequested = false;
            for (var i = 0; i < insts.Count; i++)
            {
                var op = insts[i].opcode;
                if (!Equals(insts[i].operand, ctsField))
                    continue;
                if (op == OpCodes.Ldflda)
                    return false;
                if (op == OpCodes.Stfld)
                {
                    var isNullStore = i > 0 && insts[i - 1].opcode == OpCodes.Ldnull;
                    var isCtorStore = i > 0 && insts[i - 1].opcode == OpCodes.Newobj
                        && insts[i - 1].operand is ConstructorInfo ci
                        && ci.DeclaringType == typeof(CancellationTokenSource)
                        && ci.GetParameters().Length == 0;
                    if (isCtorStore && IsMethodOrStateMachineOf(candidateMethod, afterStarted))
                    {
                        sawCreationInAfterStarted = true;
                        continue;
                    }
                    if (isNullStore)
                        continue;
                    return false;
                }
                if (op == OpCodes.Ldfld)
                {
                    // Allow null-conditional `_cts?.Cancel()` (`dup; brtrue target; pop; br ...; target: callvirt Cancel`)
                    // or direct `Cancel()` / `Dispose()` / `get_IsCancellationRequested()`.
                    var j = i + 1;
                    while (j < insts.Count && insts[j].opcode == OpCodes.Dup)
                        j++;
                    if (j < insts.Count && (insts[j].opcode == OpCodes.Brtrue || insts[j].opcode == OpCodes.Brtrue_S)
                        && insts[j].operand is Label trueTarget && labelToIndex.TryGetValue(trueTarget, out var trueIdx))
                    {
                        j = trueIdx;
                    }
                    else if (j < insts.Count && (insts[j].opcode == OpCodes.Brfalse || insts[j].opcode == OpCodes.Brfalse_S))
                    {
                        j++;
                    }
                    if (j < insts.Count && insts[j].operand is MethodBase called
                        && called.DeclaringType == typeof(CancellationTokenSource))
                    {
                        if (called.Name is nameof(CancellationTokenSource.Cancel) or nameof(CancellationTokenSource.Dispose))
                            continue;
                        if (called.Name == "get_IsCancellationRequested")
                        {
                            readsCancellationRequested = true;
                            continue;
                        }
                    }
                    return false;
                }
                return false;
            }

            if (readsCancellationRequested && !IsPurePresentationAsyncLoop(candidateMethod, eventType))
                return false;
        }
        return sawCreationInAfterStarted;
    }

    private static IEnumerable<MethodBase> EnumerateAllTypeAndNestedMethods(Type rootType)
    {
        const BindingFlags AllMethods = BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly;
        foreach (var m in rootType.GetMethods(AllMethods))
            yield return m;
        foreach (var c in rootType.GetConstructors(AllMethods))
            yield return c;
        foreach (var nested in rootType.GetNestedTypes(BindingFlags.Public | BindingFlags.NonPublic))
        {
            foreach (var nm in EnumerateAllTypeAndNestedMethods(nested))
                yield return nm;
        }
    }

    private static bool IsMethodOrStateMachineOf(MethodBase candidate, MethodInfo target)
    {
        if (candidate == target)
            return true;
        var sm = target.GetCustomAttribute<System.Runtime.CompilerServices.AsyncStateMachineAttribute>()?.StateMachineType;
        return sm is not null && candidate.DeclaringType == sm && candidate.Name == "MoveNext";
    }

    private static bool IsPurePresentationAsyncLoop(MethodBase method, Type eventType)
    {
        foreach (var inst in NativeRuleBody.ReadOriginalInstructions(method))
        {
            if (inst.operand is not MethodBase called)
                continue;
            var dt = called.DeclaringType;
            var name = called.Name;
            if (dt == typeof(CancellationTokenSource) && name == "get_IsCancellationRequested")
                continue;
            if (dt == typeof(CancellationToken) && name.Contains("Register", StringComparison.Ordinal))
                return false;
            if (dt is not null && dt.Namespace == typeof(CreatureCmd).Namespace)
            {
                var allowed = (dt == typeof(CreatureCmd) && name == "TriggerAnim")
                    || dt.Name is "Cmd" or "VfxCmd" or "SfxCmd" or "TalkCmd" or "ThinkCmd";
                if (!allowed)
                    return false;
            }
            if (dt == eventType && !name.StartsWith("get_", StringComparison.Ordinal))
                return false;
        }
        return true;
    }

    private static Value? FindExtraRewardsArgument(Call enterCombatCall)
    {
        var parameters = enterCombatCall.Method.GetParameters();
        for (var i = 0; i < parameters.Length && i < enterCombatCall.Arguments.Length; i++)
        {
            var pt = parameters[i].ParameterType;
            if (typeof(IEnumerable<Reward>).IsAssignableFrom(pt))
                return enterCombatCall.Arguments[i];
        }
        return null;
    }

    private static bool IsEmptyOrNullRewardCollection(Value arg)
    {
        if (arg is Constant { Data: null })
            return true;
        if (arg is Call { Method.DeclaringType: var ad, Method.Name: nameof(Array.Empty) } && ad == typeof(Array))
            return true;
        return false;
    }

    private static string? DescribeBoundCombatExtraRewards(
        MethodInfo method,
        NativeRuleBody body,
        Value extraRewardsArg,
        int enterCombatIndex,
        bool hasUpgradedCardReward)
    {
        if (extraRewardsArg is not Call { Method: ConstructorInfo { DeclaringType: { IsGenericType: true } listType } } listCtor
            || listType.GetGenericTypeDefinition() != typeof(List<>)
            || listType.GetGenericArguments()[0] != typeof(Reward))
        {
            return null;
        }

        // Collect EVERY call touching this exact listCtor before enterCombatIndex; reject Clear/Remove/Insert/AddRange
        // or any unknown mutation on the list.
        var listTouches = body.Calls
            .Where(s => s.Index < enterCombatIndex
                && (ReferenceEquals(s.Call.Receiver, listCtor)
                    || s.Call.Arguments.Any(a => ReferenceEquals(a, listCtor))))
            .ToArray();

        var directAdds = new List<Step>();
        var setCountSteps = new List<Step>();
        var asSpanSteps = new List<Step>();
        foreach (var touch in listTouches)
        {
            var m = touch.Call.Method;
            if (ReferenceEquals(touch.Call.Receiver, listCtor)
                && m.DeclaringType == listType
                && m.Name == nameof(List<Reward>.Add)
                && touch.Call.Arguments.Length == 1)
            {
                directAdds.Add(touch);
                continue;
            }
            if (m.DeclaringType == typeof(System.Runtime.InteropServices.CollectionsMarshal)
                && m.Name == "SetCount"
                && touch.Call.Arguments.Length == 2
                && ReferenceEquals(touch.Call.Arguments[0], listCtor)
                && touch.Call.Arguments[1] is Constant { Data: int })
            {
                setCountSteps.Add(touch);
                continue;
            }
            if (m.DeclaringType == typeof(System.Runtime.InteropServices.CollectionsMarshal)
                && m.Name == "AsSpan"
                && touch.Call.Arguments.Length == 1
                && ReferenceEquals(touch.Call.Arguments[0], listCtor))
            {
                asSpanSteps.Add(touch);
                continue;
            }
            // Any other call touching listCtor (Clear, Remove, AddRange, helper passing list, etc.) fails closed.
            return null;
        }

        // Fail closed on mixed collection-expression (SetCount/AsSpan) + direct Add initialization.
        if (directAdds.Count > 0 && (setCountSteps.Count > 0 || asSpanSteps.Count > 0))
            return null;

        // Case 1: explicit unconditional List<Reward>.Add(...) calls on this exact listCtor instance.
        if (directAdds.Count > 0)
        {
            if (body.Terminals.Count == 0)
                return null;
            var labels = new List<string>();
            foreach (var addStep in directAdds.OrderBy(s => (s.Epoch, s.Index)))
            {
                if (!body.Terminals.All(t => t.Visited.Contains((addStep.Epoch, addStep.Index))))
                    return null;
                if (DescribeSingleRewardCtorValue(addStep.Call.Arguments[0], hasUpgradedCardReward) is not { } rl)
                    return null;
                labels.Add(rl);
            }
            return FormatRewardListSummary(labels);
        }

        // Case 2: Roslyn C# 12 collection-expression lowered to CollectionsMarshal.SetCount(list, N) + AsSpan(list) + span[i] = new Reward(...).
        if (setCountSteps.Count != 1 || asSpanSteps.Count != 1)
            return null;
        var setCountStep = setCountSteps[0];
        var asSpanStep = asSpanSteps[0];
        if (asSpanStep.Index <= setCountStep.Index || body.Terminals.Count == 0
            || !body.Terminals.All(t => t.Visited.Contains((setCountStep.Epoch, setCountStep.Index)))
            || !body.Terminals.All(t => t.Visited.Contains((asSpanStep.Epoch, asSpanStep.Index))))
        {
            return null;
        }

        var expectedCount = (int)((Constant)setCountStep.Call.Arguments[1]).Data!;
        if (expectedCount == 0)
            return "";
        if (expectedCount < 0)
            return null;

        // Verify the exact Span<Reward> local slot, consecutive element indices (0..expectedCount-1),
        // and Reward constructors written into that exact span between AsSpan and EnterCombatWithoutExitingEvent.
        var execMethod = NativeRuleBody.ResolveExecutionMethod(method);
        if (execMethod is null)
            return null;
        var insts = NativeRuleBody.ReadOriginalInstructions(execMethod);
        if (asSpanStep.Index + 1 >= insts.Count || !TryGetStlocSlot(insts[asSpanStep.Index + 1], out var spanSlot))
            return null;

        var spanRewardSteps = new List<string>();
        int? counterSlot = null;
        var nextExpectedIndex = 0;
        var limit = Math.Min(enterCombatIndex, insts.Count);
        for (var i = asSpanStep.Index + 2; i < limit; i++)
        {
            // Track Roslyn's `int num = 0;` counter initialization before first span[num] store.
            if (counterSlot is null && i > asSpanStep.Index + 2
                && insts[i - 1].opcode == OpCodes.Ldc_I4_0
                && TryGetStlocSlot(insts[i], out var initSlot) && initSlot != spanSlot)
            {
                counterSlot = initSlot;
                continue;
            }
            if (insts[i].opcode != OpCodes.Stind_Ref)
                continue;

            var newObjIdx = i - 1;
            if (newObjIdx <= asSpanStep.Index || insts[newObjIdx].opcode != OpCodes.Newobj
                || insts[newObjIdx].operand is not ConstructorInfo rewardCtor
                || !typeof(Reward).IsAssignableFrom(rewardCtor.DeclaringType))
            {
                return null;
            }

            // Walk back to the Span<Reward>.get_Item(int) feeding this stind.ref and prove it targets `spanSlot` at `nextExpectedIndex`.
            var getItemIdx = -1;
            for (var k = newObjIdx - 1; k > asSpanStep.Index; k--)
            {
                if (insts[k].opcode == OpCodes.Stind_Ref)
                    break;
                if (insts[k].operand is MethodBase mb && mb.Name == "get_Item"
                    && mb.DeclaringType is { IsGenericType: true } sdt
                    && sdt.GetGenericTypeDefinition() == typeof(Span<>)
                    && sdt.GetGenericArguments()[0] == typeof(Reward))
                {
                    getItemIdx = k;
                    break;
                }
            }
            if (getItemIdx < asSpanStep.Index + 3)
                return null;
            if (!TryGetLdlocaSlot(insts[getItemIdx - 2], out var targetSpanSlot) || targetSpanSlot != spanSlot)
                return null;

            // Index at getItemIdx - 1 must match either constant `nextExpectedIndex` or the sequential counter local.
            var idxInst = insts[getItemIdx - 1];
            if (TryGetLdcI4(idxInst, out var constIdx))
            {
                if (constIdx != nextExpectedIndex)
                    return null;
            }
            else if (counterSlot is not null && TryGetLdlocSlot(idxInst, out var usedCounter) && usedCounter == counterSlot)
            {
                // For nextExpectedIndex > 0, verify the counter was incremented by 1 since the previous store.
                if (nextExpectedIndex > 0 && !WasCounterIncrementedSincePreviousStore(insts, asSpanStep.Index + 2, getItemIdx - 1, counterSlot.Value, nextExpectedIndex))
                    return null;
            }
            else
            {
                return null;
            }

            var ctorStep = body.Calls.FirstOrDefault(s => s.Index == newObjIdx);
            if (ctorStep is null)
                return null;
            if (DescribeSingleRewardCtorValue(ctorStep.Call, hasUpgradedCardReward) is not { } rl)
                return null;
            spanRewardSteps.Add(rl);
            nextExpectedIndex++;
        }

        if (spanRewardSteps.Count != expectedCount)
            return null;

        return FormatRewardListSummary(spanRewardSteps);
    }

    private static bool TryGetStlocSlot(HarmonyLib.CodeInstruction inst, out int slot)
    {
        if (inst.opcode == OpCodes.Stloc_0) { slot = 0; return true; }
        if (inst.opcode == OpCodes.Stloc_1) { slot = 1; return true; }
        if (inst.opcode == OpCodes.Stloc_2) { slot = 2; return true; }
        if (inst.opcode == OpCodes.Stloc_3) { slot = 3; return true; }
        if ((inst.opcode == OpCodes.Stloc_S || inst.opcode == OpCodes.Stloc) && inst.operand is LocalBuilder lb) { slot = lb.LocalIndex; return true; }
        if ((inst.opcode == OpCodes.Stloc_S || inst.opcode == OpCodes.Stloc) && inst.operand is LocalVariableInfo lvi) { slot = lvi.LocalIndex; return true; }
        if ((inst.opcode == OpCodes.Stloc_S || inst.opcode == OpCodes.Stloc) && inst.operand is int idx) { slot = idx; return true; }
        if ((inst.opcode == OpCodes.Stloc_S || inst.opcode == OpCodes.Stloc) && inst.operand is byte b) { slot = b; return true; }
        slot = -1;
        return false;
    }

    private static bool TryGetLdlocSlot(HarmonyLib.CodeInstruction inst, out int slot)
    {
        if (inst.opcode == OpCodes.Ldloc_0) { slot = 0; return true; }
        if (inst.opcode == OpCodes.Ldloc_1) { slot = 1; return true; }
        if (inst.opcode == OpCodes.Ldloc_2) { slot = 2; return true; }
        if (inst.opcode == OpCodes.Ldloc_3) { slot = 3; return true; }
        if ((inst.opcode == OpCodes.Ldloc_S || inst.opcode == OpCodes.Ldloc) && inst.operand is LocalBuilder lb) { slot = lb.LocalIndex; return true; }
        if ((inst.opcode == OpCodes.Ldloc_S || inst.opcode == OpCodes.Ldloc) && inst.operand is LocalVariableInfo lvi) { slot = lvi.LocalIndex; return true; }
        if ((inst.opcode == OpCodes.Ldloc_S || inst.opcode == OpCodes.Ldloc) && inst.operand is int idx) { slot = idx; return true; }
        if ((inst.opcode == OpCodes.Ldloc_S || inst.opcode == OpCodes.Ldloc) && inst.operand is byte b) { slot = b; return true; }
        slot = -1;
        return false;
    }

    private static bool TryGetLdlocaSlot(HarmonyLib.CodeInstruction inst, out int slot)
    {
        if ((inst.opcode == OpCodes.Ldloca_S || inst.opcode == OpCodes.Ldloca) && inst.operand is LocalBuilder lb) { slot = lb.LocalIndex; return true; }
        if ((inst.opcode == OpCodes.Ldloca_S || inst.opcode == OpCodes.Ldloca) && inst.operand is LocalVariableInfo lvi) { slot = lvi.LocalIndex; return true; }
        if ((inst.opcode == OpCodes.Ldloca_S || inst.opcode == OpCodes.Ldloca) && inst.operand is int idx) { slot = idx; return true; }
        if ((inst.opcode == OpCodes.Ldloca_S || inst.opcode == OpCodes.Ldloca) && inst.operand is byte b) { slot = b; return true; }
        slot = -1;
        return false;
    }

    private static bool TryGetLdcI4(HarmonyLib.CodeInstruction inst, out int value)
    {
        if (inst.opcode == OpCodes.Ldc_I4_0) { value = 0; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_1) { value = 1; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_2) { value = 2; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_3) { value = 3; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_4) { value = 4; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_5) { value = 5; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_6) { value = 6; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_7) { value = 7; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_8) { value = 8; return true; }
        if (inst.opcode == OpCodes.Ldc_I4_S && inst.operand is sbyte sb) { value = sb; return true; }
        if (inst.opcode == OpCodes.Ldc_I4 && inst.operand is int iv) { value = iv; return true; }
        value = 0;
        return false;
    }

    private static bool WasCounterIncrementedSincePreviousStore(
        List<HarmonyLib.CodeInstruction> insts, int startIdx, int endIdx, int counterSlot, int expectedIncs)
    {
        var incCount = 0;
        for (var k = startIdx; k + 3 <= endIdx; k++)
        {
            if (TryGetLdlocSlot(insts[k], out var s1) && s1 == counterSlot
                && insts[k + 1].opcode == OpCodes.Ldc_I4_1
                && insts[k + 2].opcode == OpCodes.Add
                && TryGetStlocSlot(insts[k + 3], out var s2) && s2 == counterSlot)
            {
                incCount++;
            }
        }
        return incCount == expectedIncs;
    }

    private static string? DescribeSingleRewardCtorValue(Value value, bool hasUpgradedCardReward)
    {
        if (value is not Call { Method: ConstructorInfo { DeclaringType: var rType }, Arguments: var args })
            return null;
        if (rType == typeof(CardReward))
            return hasUpgradedCardReward ? "upgraded card reward" : "card reward";
        if (rType == typeof(SpecialCardReward))
        {
            var cardType = args.Length >= 1 ? ExtractSingleCardType(args[0]) : null;
            return cardType is not null
                ? $"special card reward ({NativeRuleText.ModelLabel(cardType)})"
                : null;
        }
        if (rType == typeof(RelicReward))
            return "relic reward";
        if (rType == typeof(PotionReward))
            return "potion reward";
        if (rType == typeof(GoldReward))
            return "Gold reward";
        return null;
    }

    private static string FormatRewardListSummary(List<string> labels)
    {
        var grouped = new List<string>();
        foreach (var g in labels.GroupBy(x => x, StringComparer.Ordinal))
        {
            var item = g.Key;
            if (g.Count() > 1)
                grouped.Add(item.EndsWith(" reward", StringComparison.Ordinal) ? $"{g.Count()} {item}s" : $"{g.Count()}× {item}");
            else
                grouped.Add(item);
        }
        return string.Join(", ", grouped);
    }

    private static bool MentionsCardSelection(Value value) => value switch
    {
        Call call => call.Method.DeclaringType == typeof(CardSelectCmd)
            || (call.Receiver is not null && MentionsCardSelection(call.Receiver))
            || call.Arguments.Any(MentionsCardSelection),
        Operation op => MentionsCardSelection(op.Left) || (op.Right is not null && MentionsCardSelection(op.Right)),
        _ => false,
    };

    private static Value SubstituteBinding(Value value, IReadOnlyDictionary<string, Value>? bindings)
    {
        if (bindings is null)
            return value;
        if (value is Input { Name: var name } && bindings.TryGetValue(name, out var bound))
            return bound;
        return value;
    }

    private static string? ResolveEventGoldAmount(EventModel activeEvent, Value? expr, IReadOnlyDictionary<string, Value>? bindings = null)
    {
        if (!TryResolveEventNumericAmount(activeEvent, expr, bindings, out var rawAmount, out var fromDynamicVar))
            return null;

        // Canonical DynamicVar placeholders (e.g. DenseVegetation GoldVar(0) before CalculateVars) stay unspecified.
        if (fromDynamicVar && rawAmount <= 0m)
            return null;

        // Match native PlayerCmd.GainGold / LoseGold integer truncation ((int)amount) and non-positive guard.
        if (rawAmount <= 0m)
            return "0";

        var truncated = (int)decimal.Truncate(rawAmount);
        return truncated.ToString(CultureInfo.InvariantCulture);
    }

    private static string? ResolveEventAmount(EventModel activeEvent, Value? expr, IReadOnlyDictionary<string, Value>? bindings = null)
    {
        if (!TryResolveEventNumericAmount(activeEvent, expr, bindings, out var rawAmount, out var fromDynamicVar))
            return null;
        if (fromDynamicVar && rawAmount <= 0m)
            return null;
        return rawAmount.ToString("0.########", CultureInfo.InvariantCulture);
    }

    private static bool TryResolveEventNumericAmount(
        EventModel activeEvent,
        Value? expr,
        IReadOnlyDictionary<string, Value>? bindings,
        out decimal amount,
        out bool fromDynamicVar)
    {
        amount = 0m;
        fromDynamicVar = false;
        var appliedBinding = false;
        for (var guard = 0; guard < 16; guard++)
        {
            if (!appliedBinding && expr is Input { Name: var inputName } && bindings is not null
                && bindings.TryGetValue(inputName, out var boundExpr))
            {
                expr = boundExpr;
                appliedBinding = true;
            }
            else if (expr is Call { Method.Name: "op_Implicit", Arguments: [var implicitInner] })
                expr = implicitInner;
            else if (expr is Operation { Operator: "castclass" or "isinst", Left: var castInner })
                expr = castInner;
            else
                break;
        }
        if (expr is null)
            return false;

        if (expr is Constant { Data: int literal })
        {
            amount = literal;
            return true;
        }
        if (ReadDecimalLiteral(expr) is { } dec)
        {
            amount = dec;
            return true;
        }

        try
        {
            if (ExtractEventDynamicKey(expr) is { } key
                && activeEvent.DynamicVars.TryGetValue(key, out var dynVar))
            {
                amount = dynVar.BaseValue;
                fromDynamicVar = true;
                return true;
            }

            if (expr is Call { Method.Name: "get_BaseValue" or "get_IntValue", Receiver: var rec }
                && ExtractEventDynamicKey(rec) is { } recKey
                && activeEvent.DynamicVars.TryGetValue(recKey, out var recDyn))
            {
                amount = recDyn.BaseValue;
                fromDynamicVar = true;
                return true;
            }
        }
        catch
        {
            // Canonical probe instances fall back to null when DynamicVars require live locale state.
        }

        return false;
    }

    private static bool IsPresentationHandleProperty(Type eventType, string propertyName)
    {
        var prop = eventType.GetProperty(propertyName, DeclaredInstance);
        if (prop is null)
            return false;
        var underlying = Nullable.GetUnderlyingType(prop.PropertyType) ?? prop.PropertyType;
        if (underlying != typeof(int) && underlying != typeof(string)
            && underlying.Namespace?.StartsWith("Godot", StringComparison.Ordinal) != true)
        {
            return false;
        }

        var getterName = "get_" + propertyName;
        var sawPresentationUse = false;
        foreach (var method in eventType.GetMethods(DeclaredInstance))
        {
            if (method.IsSpecialName || method.ContainsGenericParameters || method.GetMethodBody() is null)
                continue;
            var body = ReadBody(method);
            if (body.Incomplete)
                continue;
            foreach (var step in body.Calls)
            {
                if (step.Call.Method.DeclaringType == eventType && step.Call.Method.Name == getterName)
                    continue;
                if (!MentionsGetter(step.Call, eventType, getterName))
                    continue;
                if (NativeRuleText.IsPresentationCall(step.Call.Method)
                    || step.Call.Method.DeclaringType == typeof(int?)
                    || step.Call.Method.Name is "get_HasValue" or "get_Value")
                {
                    sawPresentationUse = true;
                    continue;
                }
                return false;
            }
        }
        return sawPresentationUse;

        static bool MentionsGetter(Value? v, Type ownerType, string name) => v switch
        {
            null => false,
            Call c when c.Method.DeclaringType == ownerType && c.Method.Name == name => true,
            Call c => MentionsGetter(c.Receiver, ownerType, name) || c.Arguments.Any(a => MentionsGetter(a, ownerType, name)),
            Operation op => MentionsGetter(op.Left, ownerType, name) || MentionsGetter(op.Right, ownerType, name),
            Field f => MentionsGetter(f.Receiver, ownerType, name),
            _ => false,
        };
    }

    private static Type? TryResolveLiveBoundRelic(
        EventModel activeEvent,
        Value? expr,
        IReadOnlyDictionary<string, Value>? bindings,
        object? closureTarget)
    {
        var unwrapped = UnwrapRelicExpr(expr, bindings);
        if (unwrapped is null)
            return null;

        if (unwrapped is Call { Method: { Name: "Relic", IsGenericMethod: true } dbRelic }
            && dbRelic.DeclaringType == typeof(ModelDb)
            && typeof(RelicModel).IsAssignableFrom(dbRelic.GetGenericArguments()[0]))
        {
            return dbRelic.GetGenericArguments()[0];
        }

        if (activeEvent.IsMutable
            && unwrapped is Call { Method: MethodInfo getter, Receiver: Input { Name: "this" }, Arguments.Length: 0 }
            && getter.DeclaringType == activeEvent.GetType()
            && typeof(RelicModel).IsAssignableFrom(getter.ReturnType))
        {
            try
            {
                if (getter.Invoke(activeEvent, null) is RelicModel liveRelic)
                    return liveRelic.GetType();
            }
            catch
            {
                return null;
            }
        }

        if (closureTarget is not null
            && unwrapped is Field { Member: FieldInfo relicField }
            && typeof(RelicModel).IsAssignableFrom(relicField.FieldType))
        {
            try
            {
                foreach (var cf in closureTarget.GetType().GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic))
                {
                    var val = cf.GetValue(closureTarget);
                    if (val is null)
                        continue;
                    if (val is RelicModel directRelic)
                        return directRelic.GetType();
                    if (relicField.DeclaringType?.IsInstanceOfType(val) == true
                        && relicField.GetValue(val) is RelicModel nestedRelic)
                    {
                        return nestedRelic.GetType();
                    }
                }
            }
            catch
            {
                return null;
            }
        }

        return null;
    }

    private static Value? UnwrapRelicExpr(Value? expr, IReadOnlyDictionary<string, Value>? bindings)
    {
        for (var i = 0; i < 8 && expr is not null; i++)
        {
            if (expr is Input { Name: var name } && bindings is not null && bindings.TryGetValue(name, out var bound))
                expr = bound;
            else if (expr is StateFieldAddress { Member.Name: var stateName } && bindings is not null && bindings.TryGetValue(stateName, out var stateBound))
                expr = stateBound;
            else if (expr is Call { Method.Name: "ToMutable", Receiver: var rec })
                expr = rec;
            else if (expr is Operation { Operator: "castclass" or "isinst", Left: var inner })
                expr = inner;
            else
                break;
        }
        return expr;
    }

    private static bool TryResolveStaticRelicPool(
        Type eventType,
        Value? expr,
        IReadOnlyDictionary<string, Value>? bindings,
        out Type[] relicTypes)
    {
        relicTypes = [];
        var staticField = FindStaticCollectionField(eventType, expr, bindings);
        if (staticField is null)
            return false;
        return TryExtractRelicsFromStaticField(staticField, out relicTypes);
    }

    private static FieldInfo? FindStaticCollectionField(Type eventType, Value? expr, IReadOnlyDictionary<string, Value>? bindings, int depth = 0)
    {
        if (expr is null || depth > 12)
            return null;
        if (expr is Input { Name: var name } && bindings is not null && bindings.TryGetValue(name, out var bound))
            return FindStaticCollectionField(eventType, bound, null, depth + 1);
        if (expr is StateFieldAddress { Member.Name: var stateName } && bindings is not null && bindings.TryGetValue(stateName, out var stateBound))
            return FindStaticCollectionField(eventType, stateBound, null, depth + 1);
        if (expr is Field { Member: { IsStatic: false } smField } && bindings is not null && bindings.TryGetValue(smField.Name, out var smBound))
            return FindStaticCollectionField(eventType, smBound, null, depth + 1);
        if (expr is Field { Member: { IsStatic: true } sf } && sf.DeclaringType == eventType)
            return sf;
        if (expr is Field { Receiver: var fieldRec })
            return FindStaticCollectionField(eventType, fieldRec, bindings, depth + 1);
        if (expr is Call call)
        {
            if (FindStaticCollectionField(eventType, call.Receiver, bindings, depth + 1) is { } fromRec)
                return fromRec;
            foreach (var arg in call.Arguments)
            {
                if (FindStaticCollectionField(eventType, arg, bindings, depth + 1) is { } fromArg)
                    return fromArg;
            }
        }
        if (expr is Operation op)
            return FindStaticCollectionField(eventType, op.Left, bindings, depth + 1)
                ?? FindStaticCollectionField(eventType, op.Right, bindings, depth + 1);
        return null;
    }

    private static bool TryExtractRelicsFromStaticField(FieldInfo staticField, out Type[] relicTypes)
    {
        relicTypes = [];
        try
        {
            if (staticField.GetValue(null) is not IEnumerable items)
                return false;
            var found = new List<Type>();
            foreach (var item in items)
            {
                if (item is null)
                    continue;
                if (item is RelicModel directRelic)
                {
                    found.Add(directRelic.GetType());
                    continue;
                }
                var relicField = item.GetType()
                    .GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
                    .FirstOrDefault(f => typeof(RelicModel).IsAssignableFrom(f.FieldType));
                if (relicField?.GetValue(item) is RelicModel nestedRelic)
                    found.Add(nestedRelic.GetType());
            }
            if (found.Count == 0)
                return false;
            relicTypes = found.ToArray();
            return true;
        }
        catch
        {
            return false;
        }
    }

    private static string? TryDescribeSaveProgressThresholdObtain(
        IGrouping<(int Epoch, int Index), Step> group,
        Type relicType,
        EventModel activeEvent,
        IReadOnlyDictionary<string, Value>? bindings)
    {
        foreach (var step in group)
        {
            foreach (var cond in step.Conditions)
            {
                if (!TryParseProgressThresholdCondition(cond, bindings, out var progressGetter, out var threshold, out var earnedPoints))
                    continue;

                var relicLabel = NativeRuleText.ModelLabel(relicType);
                int? currentProgress = null;
                if (MegaCrit.Sts2.Core.Nodes.NGame.Instance is not null)
                {
                    try
                    {
                        object? target = progressGetter.DeclaringType == typeof(MegaCrit.Sts2.Core.Unlocks.UnlockState)
                            ? activeEvent.Owner?.UnlockState
                            : MegaCrit.Sts2.Core.Saves.SaveManager.Instance?.Progress;
                        if (target is not null && progressGetter.Invoke(target, null) is int currentVal)
                            currentProgress = currentVal;
                    }
                    catch
                    {
                        currentProgress = null;
                    }
                }

                if (currentProgress is { } livePoints)
                {
                    var rem = livePoints % threshold;
                    if (rem + earnedPoints >= threshold)
                    {
                        return $"earn {earnedPoints} progress points (reaches {threshold}; obtains {relicLabel} directly)";
                    }
                    var remainingAfter = threshold - (rem + earnedPoints);
                    return $"earn {earnedPoints} progress points ({remainingAfter} more needed for {relicLabel} at {threshold})";
                }

                return $"earn {earnedPoints} progress points (obtains {relicLabel} directly upon reaching {threshold})";
            }
        }
        return null;
    }

    private static bool TryParseProgressThresholdCondition(
        Test cond,
        IReadOnlyDictionary<string, Value>? bindings,
        out MethodInfo progressGetter,
        out int threshold,
        out int earnedPoints)
    {
        progressGetter = null!;
        threshold = 0;
        earnedPoints = 0;

        var expr = cond.Value;
        var expected = cond.Expected;
        while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
        {
            expr = inner;
            expected = !expected;
        }

        // Expect `((progress % threshold) + earned) >= threshold` (IL: `clt` expected=false or `blt` expected=false or `bge` expected=true).
        if (expr is not Operation { Operator: "clt" or "blt" or "bge", Left: var lhs, Right: Constant { Data: int rhs } } op)
            return false;
        var isGte = op.Operator == "bge" ? expected : !expected;
        if (!isGte || rhs <= 0)
            return false;

        if (lhs is not Operation { Operator: "add", Left: var addLeft, Right: { } addRight })
            return false;

        if (TryExtractModProgress(addLeft, rhs, out var pg1) && TryResolveConstantInt(addRight, bindings, out var pts1))
        {
            progressGetter = pg1;
            threshold = rhs;
            earnedPoints = pts1;
            return true;
        }
        if (TryExtractModProgress(addRight, rhs, out var pg2) && TryResolveConstantInt(addLeft, bindings, out var pts2))
        {
            progressGetter = pg2;
            threshold = rhs;
            earnedPoints = pts2;
            return true;
        }
        return false;

        static bool TryExtractModProgress(Value value, int expectedMod, out MethodInfo getter)
        {
            getter = null!;
            if (value is Operation
                {
                    Operator: "rem",
                    Left: Call { Method: MethodInfo m, Receiver: Call { Method.Name: "get_Progress" or "get_UnlockState" } },
                    Right: Constant { Data: int mod },
                }
                && mod == expectedMod
                && m.ReturnType == typeof(int)
                && m.GetParameters().Length == 0)
            {
                getter = m;
                return true;
            }
            return false;
        }

        static bool TryResolveConstantInt(Value value, IReadOnlyDictionary<string, Value>? map, out int number)
        {
            number = 0;
            if (value is Input { Name: var name } && map is not null && map.TryGetValue(name, out var bound))
                value = bound;
            if (value is Constant { Data: int i } && i > 0)
            {
                number = i;
                return true;
            }
            return false;
        }
    }

    private static bool TryDescribeSingleFollowUpState(
        EventModel activeEvent,
        EventOption? option,
        MethodInfo currentMethod,
        NativeRuleBody body,
        int depth,
        HashSet<EnchantmentModel>? enchantments,
        HashSet<Type>? referencedRelics,
        out string followUpSummary)
    {
        followUpSummary = "";
        if (depth >= 2)
            return false;

        var optionCtors = body.Calls
            .Where(s => s.Call.Method is ConstructorInfo { DeclaringType: var dt } && dt == typeof(EventOption))
            .GroupBy(s => (s.Epoch, s.Index))
            .Select(g => g.First())
            .ToArray();
        if (optionCtors.Length != 1)
            return false;

        if (optionCtors[0].Call.Arguments.ElementAtOrDefault(1) is not Call
            {
                Method: ConstructorInfo,
                Arguments: [_, Constant { Data: MethodInfo targetMethod }],
            }
            || targetMethod.DeclaringType != activeEvent.GetType()
            || targetMethod == currentMethod
            || targetMethod.ReturnType != typeof(Task))
        {
            return false;
        }

        var localRelics = referencedRelics is not null ? new HashSet<Type>() : null;
        var (nested, nestedGap) = DescribeOptionMethod(
            activeEvent, option, targetMethod, depth + 1, enchantments: enchantments, referencedRelics: localRelics);
        if (nestedGap is not null || string.IsNullOrWhiteSpace(nested))
            return false;

        if (localRelics is not null)
            referencedRelics!.UnionWith(localRelics);
        followUpSummary = nested;
        return true;
    }

    private static bool TryDescribeStaticRelicPoolChoiceState(
        Type eventType,
        NativeRuleBody body,
        HashSet<Type>? referencedRelics,
        out string summary)
    {
        summary = "";
        // Match: foreach (item in _staticPool.ToList().StableShuffle(Rng)[.Take(k)]) list.Add(OptionFromChoice(item)); SetEventState(..., list);
        var helperCall = body.Calls
            .FirstOrDefault(s => s.Call.Method is MethodInfo mi
                && mi.DeclaringType == eventType
                && mi.ReturnType == typeof(EventOption));
        if (helperCall is null)
            return false;

        FieldInfo? poolField = null;
        int? takeCount = null;
        foreach (var step in body.Calls)
        {
            if (poolField is null && FindStaticCollectionField(eventType, step.Call, null) is { } foundField)
                poolField = foundField;
            if (step.Call.Method.DeclaringType == typeof(Enumerable)
                && step.Call.Method.Name == nameof(Enumerable.Take)
                && step.Call.Arguments is [var src, Constant { Data: int k }]
                && k > 0
                && FindStaticCollectionField(eventType, src, null) is { } takeField)
            {
                poolField = takeField;
                takeCount = k;
            }
        }

        if (poolField is null || !TryExtractRelicsFromStaticField(poolField, out var poolRelics))
            return false;

        var helperMethod = (MethodInfo)helperCall.Call.Method;
        var helperBody = ReadBody(helperMethod);
        if (helperBody.Incomplete)
            return false;
        var hasOptionCtor = helperBody.Calls.Any(s =>
            s.Call.Method is ConstructorInfo { DeclaringType: var dt } && dt == typeof(EventOption));
        if (!hasOptionCtor)
            return false;

        foreach (var rt in poolRelics)
            referencedRelics?.Add(rt);
        var labels = string.Join(", ", poolRelics.Select(NativeRuleText.ModelLabel));
        if (takeCount is { } subset && subset < poolRelics.Length)
            summary = $"choose 1 of {subset} random relics from [{labels}]";
        else
            summary = $"choose 1 of {poolRelics.Length} relics from [{labels}]";
        return true;
    }

    private static bool TryDescribeEnumSwitchedChoiceState(
        EventModel activeEvent,
        EventOption? option,
        NativeRuleBody body,
        int depth,
        HashSet<EnchantmentModel>? enchantments,
        IReadOnlyDictionary<string, int>? propertyEnumBindings,
        HashSet<Type>? referencedRelics,
        out string summary)
    {
        summary = "";
        if (depth > 2 || propertyEnumBindings is null || propertyEnumBindings.Count == 0)
            return false;

        // Match TakeRandom(k) over an enum array selected by a property switch (e.g. TinkerTime.ChooseRiderEffect).
        var takeRandomStep = body.Calls.FirstOrDefault(s =>
            s.Call.Method.Name == "TakeRandom"
            && s.Call.Arguments is [var srcExpr, Constant { Data: int takeCount }, ..]
            && takeCount > 0);
        if (takeRandomStep is null)
            return false;

        var count = (int)((Constant)takeRandomStep.Call.Arguments[1]).Data!;
        var eventType = activeEvent.GetType();

        // Find the switched enum property name from conditions on array allocations in body.
        string? switchedPropName = null;
        int boundValue = 0;
        foreach (var (propName, val) in propertyEnumBindings)
        {
            if (body.Calls.Any(s => s.Conditions.Any(c => MentionsPropertyGetter(c.Value, eventType, "get_" + propName))))
            {
                switchedPropName = propName;
                boundValue = val;
                break;
            }
        }
        if (switchedPropName is null)
            return false;

        var enumNames = new List<string>();
        // Compiler-initialized enum arrays (RuntimeHelpers.InitializeArray) or element-wise ArrayValue.
        var initStep = body.Calls.FirstOrDefault(s =>
            s.Call.Method.DeclaringType == typeof(System.Runtime.CompilerServices.RuntimeHelpers)
            && s.Call.Method.Name == nameof(System.Runtime.CompilerServices.RuntimeHelpers.InitializeArray)
            && s.Call.Arguments is [var destArg, Constant { Data: FieldInfo dataField }]
            && ConditionsMatchBoundInt(s.Conditions, eventType, "get_" + switchedPropName, boundValue));
        if (initStep is not null
            && initStep.Call.Arguments is [var arrDest, Constant { Data: FieldInfo blobField }]
            && TryReadArrayShape(arrDest, out var blobElemType, out var blobLen)
            && blobElemType.IsEnum && blobLen is > 0 and <= 32)
        {
            var rawArray = Array.CreateInstance(blobElemType, blobLen);
            System.Runtime.CompilerServices.RuntimeHelpers.InitializeArray(rawArray, blobField.FieldHandle);
            foreach (var item in rawArray)
            {
                if (item is not null)
                    enumNames.Add(item.ToString()!);
            }
        }
        else
        {
            var matchingArrayStep = body.Calls.FirstOrDefault(s =>
                s.Call.Method is ConstructorInfo
                && s.Call.Arguments is [ArrayValue { Elements.Length: > 0 }]
                && ConditionsMatchBoundInt(s.Conditions, eventType, "get_" + switchedPropName, boundValue));
            if (matchingArrayStep?.Call.Arguments[0] is ArrayValue { ElementType: { IsEnum: true } elemType } arrayVal)
            {
                foreach (var elem in arrayVal.Elements)
                {
                    if (elem is Constant { Data: int rawEnum } && Enum.IsDefined(elemType, rawEnum))
                        enumNames.Add(Enum.ToObject(elemType, rawEnum).ToString()!);
                }
            }
        }
        if (enumNames.Count == 0)
            return false;

        // Find the follow-up handler invoked by the closure (e.g. RiderChosen).
        var followUpOptionCtor = body.Calls.FirstOrDefault(s =>
            s.Call.Method is ConstructorInfo { DeclaringType: var dt } && dt == typeof(EventOption));
        string? finalOutcome = null;
        if (followUpOptionCtor?.Call.Arguments.ElementAtOrDefault(1) is Call
            {
                Method: ConstructorInfo,
                Arguments: [_, Constant { Data: MethodInfo closureMethod }],
            })
        {
            var closureBody = ReadBody(closureMethod);
            var targetMethod = closureBody.Calls
                .Select(s => s.Call.Method as MethodInfo)
                .FirstOrDefault(m => m is not null && m.DeclaringType == eventType && m.ReturnType == typeof(Task));
            if (targetMethod is not null)
            {
                var localRelics = referencedRelics is not null ? new HashSet<Type>() : null;
                var (outcomeText, outcomeGap) = DescribeOptionMethod(activeEvent, option, targetMethod, depth + 1, enchantments: enchantments, referencedRelics: localRelics);
                if (outcomeGap is null && !string.IsNullOrWhiteSpace(outcomeText))
                {
                    if (localRelics is not null)
                        referencedRelics!.UnionWith(localRelics);
                    finalOutcome = outcomeText;
                }
            }
        }

        var propInfo = eventType.GetProperty(switchedPropName, DeclaredInstance);
        var boundLabel = propInfo is not null && propInfo.PropertyType.IsEnum && Enum.IsDefined(propInfo.PropertyType, boundValue)
            ? Enum.ToObject(propInfo.PropertyType, boundValue).ToString()!
            : boundValue.ToString(CultureInfo.InvariantCulture);

        var riderList = string.Join(", ", enumNames);
        summary = finalOutcome is not null
            ? $"choose {boundLabel}, then choose 1 of {count} random options from [{riderList}] to {finalOutcome}"
            : $"choose {boundLabel}, then choose 1 of {count} random options from [{riderList}]";
        return true;

        static bool TryReadArrayShape(Value v, out Type elemType, out int length)
        {
            elemType = null!;
            length = 0;
            switch (v)
            {
                case ArrayValue { ElementType: { } avt, Length: Constant { Data: int avl } }:
                    elemType = avt;
                    length = avl;
                    return true;
                case ArrayInit { ElementType: { } ait, Length: Constant { Data: int ail } }:
                    elemType = ait;
                    length = ail;
                    return true;
                case Operation { Operator: "newarr", Left: Constant { Data: int nal }, Right: Constant { Data: Type nat } }:
                    elemType = nat;
                    length = nal;
                    return true;
                default:
                    return false;
            }
        }

        static bool MentionsPropertyGetter(Value? v, Type ownerType, string getterName) => v switch
        {
            null => false,
            Call c when c.Method.DeclaringType == ownerType && c.Method.Name == getterName => true,
            Call c => MentionsPropertyGetter(c.Receiver, ownerType, getterName) || c.Arguments.Any(a => MentionsPropertyGetter(a, ownerType, getterName)),
            Operation op => MentionsPropertyGetter(op.Left, ownerType, getterName) || MentionsPropertyGetter(op.Right, ownerType, getterName),
            _ => false,
        };

        static bool ConditionsMatchBoundInt(Test[] conditions, Type ownerType, string getterName, int value)
        {
            var sawMatch = false;
            foreach (var cond in conditions)
            {
                if (!MentionsPropertyGetter(cond.Value, ownerType, getterName))
                    continue;
                if (TryEvalBoundIntCondition(cond, ownerType, getterName, value, out var result))
                {
                    if (!result)
                        return false;
                    sawMatch = true;
                }
            }
            return sawMatch;
        }

        static bool TryEvalBoundIntCondition(Test cond, Type ownerType, string getterName, int bound, out bool holds)
        {
            holds = false;
            var expr = cond.Value;
            var expected = cond.Expected;
            while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
            {
                expr = inner;
                expected = !expected;
            }
            if (expr is Operation { Operator: "ceq" or "beq" or "bne.un", Left: var l, Right: Constant { Data: int rhs } } eqOp
                && MentionsPropertyGetter(l, ownerType, getterName))
            {
                var eq = EvaluateOffsetExpr(l, ownerType, getterName, bound) == rhs;
                holds = eqOp.Operator == "bne.un" ? (eq != expected) : (eq == expected);
                return true;
            }
            if (expr is Operation { Operator: "bgt.un" or "cgt.un" or "ble.un" or "blt.un" or "clt.un" or "bge.un", Left: var ul, Right: Constant { Data: int urhs } } uOp
                && MentionsPropertyGetter(ul, ownerType, getterName))
            {
                var lhsVal = unchecked((uint)EvaluateOffsetExpr(ul, ownerType, getterName, bound));
                var rhsVal = unchecked((uint)urhs);
                var cmp = uOp.Operator switch
                {
                    "bgt.un" or "cgt.un" => lhsVal > rhsVal,
                    "ble.un" => lhsVal <= rhsVal,
                    "blt.un" or "clt.un" => lhsVal < rhsVal,
                    "bge.un" => lhsVal >= rhsVal,
                    _ => false,
                };
                holds = cmp == expected;
                return true;
            }
            return false;
        }

        static int EvaluateOffsetExpr(Value v, Type ownerType, string getterName, int bound) => v switch
        {
            Call c when c.Method.DeclaringType == ownerType && c.Method.Name == getterName => bound,
            Operation { Operator: "sub", Left: var inner, Right: Constant { Data: int d } } => EvaluateOffsetExpr(inner, ownerType, getterName, bound) - d,
            Operation { Operator: "add", Left: var inner, Right: Constant { Data: int d } } => EvaluateOffsetExpr(inner, ownerType, getterName, bound) + d,
            _ => bound,
        };
    }

    private static bool TryDescribeMultiOptionStagingState(
        EventModel activeEvent,
        EventOption? option,
        MethodInfo currentMethod,
        NativeRuleBody body,
        int depth,
        HashSet<EnchantmentModel>? enchantments,
        HashSet<MethodInfo> visited,
        HashSet<Type>? referencedRelics,
        out string summary)
    {
        summary = "";
        var eventType = activeEvent.GetType();
        var optionCtors = body.Calls
            .Where(s => s.Call.Method is ConstructorInfo { DeclaringType: var dt } && dt == typeof(EventOption))
            .GroupBy(s => (s.Epoch, s.Index))
            .Select(g => g.First())
            .ToArray();
        if (optionCtors.Length < 2)
            return false;

        // Check whether the options are sampled with TakeRandom(k) (e.g. TinkerTime.ChooseCardType).
        var takeRandomStep = body.Calls.FirstOrDefault(s =>
            s.Call.Method.Name == "TakeRandom"
            && s.Call.Arguments is [_, Constant { Data: int k }, ..]
            && k > 0);
        int? takeRandomCount = takeRandomStep is not null ? (int)((Constant)takeRandomStep.Call.Arguments[1]).Data! : null;

        // Group options by their condition signature (detects RNG-switched branches like Trial.Accept vs flat options like Trial.Reject).
        var groups = new List<(string CondKey, List<MethodInfo> Targets)>();
        var groupIndex = new Dictionary<string, int>(StringComparer.Ordinal);
        foreach (var ctor in optionCtors)
        {
            if (ctor.Call.Arguments.ElementAtOrDefault(1) is not Call
                {
                    Method: ConstructorInfo,
                    Arguments: [_, Constant { Data: MethodInfo targetMethod }],
                }
                || targetMethod.DeclaringType != eventType
                || targetMethod == currentMethod
                || targetMethod.ReturnType != typeof(Task))
            {
                return false;
            }

            var condKey = string.Join("&", ctor.Conditions.Select(c => $"{NativeRuleText.ValueKey(c.Value)}={c.Expected}"));
            if (!groupIndex.TryGetValue(condKey, out var idx))
            {
                idx = groups.Count;
                groupIndex[condKey] = idx;
                groups.Add((condKey, []));
            }
            if (!groups[idx].Targets.Contains(targetMethod))
                groups[idx].Targets.Add(targetMethod);
        }

        if (groups.Count == 1)
        {
            var targets = groups[0].Targets;
            var hasAbandonWarning = targets.Any(t =>
                ReadBody(t) is { Incomplete: false } tb
                && tb.Calls.Any(s => s.Call.Method.DeclaringType?.Name == "NAbandonRunConfirmPopup" && s.Call.Method.Name == "Create"));
            // Keep pure deterministic Continue/staging pages silent (e.g. MuseumOfTorture.ViewDisplay)
            // unless they sample a random subset (TakeRandom) or expose an abandon-run trap (Trial.Reject).
            if (takeRandomCount is null && !hasAbandonWarning)
                return false;

            var describedOptions = new List<string>(targets.Count);
            var localRelics = referencedRelics is not null ? new HashSet<Type>() : null;
            foreach (var target in targets)
            {
                var branchVisited = new HashSet<MethodInfo>(visited);
                var branchRelics = localRelics is not null ? new HashSet<Type>() : null;
                var (optText, optGap) = DescribeOptionMethod(activeEvent, option, target, depth + 1, enchantments: enchantments, visited: branchVisited, referencedRelics: branchRelics);
                if (optGap is not null)
                {
                    // Avoid infinite/deep recursion on staging loops (e.g. Reject -> Accept where Accept is depth 1 multi-branch);
                    // if a branch target itself is another staging page, label it cleanly if it resolves at depth 0 (cycle-guarded by visited).
                    var rootVisited = new HashSet<MethodInfo>(visited);
                    branchRelics?.Clear();
                    var (rootText, rootGap) = depth == 0 && optGap == "multi-stage-event-state"
                        ? DescribeOptionMethod(activeEvent, option, target, 0, enchantments: enchantments, visited: rootVisited, referencedRelics: branchRelics)
                        : (null, optGap);
                    if (rootGap is not null || string.IsNullOrWhiteSpace(rootText))
                        return false;
                    if (branchRelics is not null)
                        localRelics!.UnionWith(branchRelics);
                    describedOptions.Add($"{target.Name} ({rootText})");
                }
                else if (!string.IsNullOrWhiteSpace(optText))
                {
                    if (branchRelics is not null)
                        localRelics!.UnionWith(branchRelics);
                    describedOptions.Add($"{target.Name} ({optText})");
                }
                else
                {
                    if (branchRelics is not null)
                        localRelics!.UnionWith(branchRelics);
                    describedOptions.Add(target.Name);
                }
            }

            if (localRelics is not null)
                referencedRelics!.UnionWith(localRelics);
            summary = takeRandomCount is { } k && k < targets.Count
                ? $"choose 1 of {k} random options from: {string.Join("; ", describedOptions)}"
                : $"offers follow-up choices: {string.Join("; ", describedOptions)}";
            return true;
        }

        // Multiple mutually exclusive RNG branches (e.g. Trial.Accept's NextInt(3) switch).
        var caseSummaries = new List<string>(groups.Count);
        var branchGroupRelics = referencedRelics is not null ? new HashSet<Type>() : null;
        for (var i = 0; i < groups.Count; i++)
        {
            var branchParts = new List<string>(groups[i].Targets.Count);
            foreach (var target in groups[i].Targets)
            {
                var branchVisited = new HashSet<MethodInfo>(visited);
                var (optText, optGap) = DescribeOptionMethod(activeEvent, option, target, depth + 1, enchantments: enchantments, visited: branchVisited, referencedRelics: branchGroupRelics);
                if (optGap is not null || string.IsNullOrWhiteSpace(optText))
                    return false;
                branchParts.Add($"{target.Name}: {optText}");
            }
            caseSummaries.Add($"Case {i + 1}: [{string.Join(" | ", branchParts)}]");
        }

        if (branchGroupRelics is not null)
            referencedRelics!.UnionWith(branchGroupRelics);
        summary = $"random outcome ({groups.Count} cases): {string.Join("; ", caseSummaries)}";
        return true;
    }

    private static bool TryDescribeLiveFieldDelegateOption(
        EventModel activeEvent,
        EventOption? option,
        NativeRuleBody body,
        int depth,
        HashSet<EnchantmentModel>? enchantments,
        HashSet<MethodInfo> visited,
        HashSet<Type>? referencedRelics,
        out string? summary,
        out string? gap)
    {
        summary = null;
        gap = null;
        if (depth >= 2)
            return false;

        // Match an option that invokes a Func<Task> field on a live struct/object field of activeEvent
        // (e.g. EndlessConveyor._currentDish.action()) with optional conditional PlayerCmd.LoseGold.
        var invokeStep = body.Calls.FirstOrDefault(s =>
            s.Call.Method.DeclaringType == typeof(Func<Task>)
            && s.Call.Method.Name == "Invoke");
        if (invokeStep is null)
            return false;

        // Fail closed if the option performs any other gameplay command or unexpected Task-returning call.
        var loseGoldStep = body.Calls.FirstOrDefault(s =>
            s.Call.Method.DeclaringType == typeof(PlayerCmd)
            && s.Call.Method.Name == nameof(PlayerCmd.LoseGold));
        foreach (var step in body.Calls)
        {
            var dt = step.Call.Method.DeclaringType;
            var mn = step.Call.Method.Name;
            if (dt == typeof(Func<Task>) && mn == "Invoke")
                continue;
            if (dt == typeof(PlayerCmd) && mn == nameof(PlayerCmd.LoseGold))
                continue;
            if (typeof(EventModel).IsAssignableFrom(dt) && mn == "SetEventState")
                continue;
            if (dt?.Namespace == "MegaCrit.Sts2.Core.Commands")
                return false;
            if (step.Call.Method is MethodInfo mi && typeof(Task).IsAssignableFrom(mi.ReturnType))
                return false;
        }

        if (!TryFindOwnerMemberAndDelegateField(activeEvent.GetType(), invokeStep.Call.Receiver, out var ownerField, out var ownerGetter, out var actionField))
            return false;

        object? containerValue;
        try
        {
            containerValue = ownerField is not null
                ? ownerField.GetValue(activeEvent)
                : ownerGetter?.Invoke(activeEvent, null);
        }
        catch
        {
            return false;
        }
        if (containerValue is null)
            return false;

        if (actionField.GetValue(containerValue) is not Func<Task> liveAction)
            return false;

        var idField = containerValue.GetType()
            .GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
            .FirstOrDefault(f => f.FieldType == typeof(string) && f.Name.Equals("id", StringComparison.OrdinalIgnoreCase));
        var currentId = idField?.GetValue(containerValue) as string;
        if (string.IsNullOrEmpty(currentId))
            return false;

        // Inspect optional conditional PlayerCmd.LoseGold for free-item exception ID (e.g. _currentDish.id != "GOLDEN_FYSH").
        var parts = new List<string>();
        if (loseGoldStep is not null)
        {
            var goldText = ResolveEventGoldAmount(activeEvent, loseGoldStep.Call.Arguments.ElementAtOrDefault(0));
            var costLabel = goldText is not null ? $"{goldText} Gold" : "Gold";
            if (TryExtractInequalityStringConstant(loseGoldStep.Conditions, out var freeId))
            {
                if (string.Equals(currentId, freeId, StringComparison.Ordinal))
                    parts.Add($"free ({freeId} skips the {costLabel} cost)");
                else
                    parts.Add($"lose {costLabel}");
            }
            else if (loseGoldStep.Conditions.Length == 0)
            {
                parts.Add($"lose {costLabel}");
            }
            else
            {
                return false;
            }
        }

        var localRelics = referencedRelics is not null ? new HashSet<Type>() : null;
        var (actionSummary, actionGap) = DescribeOptionMethod(activeEvent, option, liveAction.Method, depth + 1, enchantments: enchantments, visited: new HashSet<MethodInfo>(visited), referencedRelics: localRelics);
        if (actionGap is not null || string.IsNullOrWhiteSpace(actionSummary))
        {
            summary = null;
            gap = actionGap ?? "unresolved-live-delegate-action";
            return true;
        }

        if (localRelics is not null)
            referencedRelics!.UnionWith(localRelics);
        parts.Add(actionSummary);

        // If the option re-enters SetEventState after rolling a new offering, note that the next offering is unknown.
        if (body.Calls.Any(s => typeof(EventModel).IsAssignableFrom(s.Call.Method.DeclaringType) && s.Call.Method.Name == "SetEventState"))
            parts.Add("rolls a new unknown offering and continues the event");

        summary = string.Join(", then ", parts);
        gap = null;
        return true;

        static bool TryFindOwnerMemberAndDelegateField(
            Type eventType,
            Value? receiver,
            out FieldInfo? fieldOnEvent,
            out MethodInfo? getterOnEvent,
            out FieldInfo delegateField)
        {
            fieldOnEvent = null;
            getterOnEvent = null;
            delegateField = null!;
            if (receiver is not Field { Member: var df, Receiver: var ownerExpr }
                || df.FieldType != typeof(Func<Task>))
            {
                return false;
            }
            delegateField = df;
            if (ownerExpr is Field { Member: var of, Receiver: Input { Name: "this" } } && of.DeclaringType == eventType)
            {
                fieldOnEvent = of;
                return true;
            }
            if (ownerExpr is Call { Method: MethodInfo gm, Receiver: Input { Name: "this" }, Arguments.Length: 0 }
                && gm.DeclaringType == eventType && gm.Name.StartsWith("get_", StringComparison.Ordinal))
            {
                getterOnEvent = gm;
                return true;
            }
            return false;
        }

        static bool TryExtractInequalityStringConstant(Test[] conditions, out string value)
        {
            value = "";
            foreach (var raw in conditions)
            {
                var expr = raw.Value;
                var expected = raw.Expected;
                while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
                {
                    expr = inner;
                    expected = !expected;
                }
                if (expr is Call { Method.DeclaringType: var dt, Method.Name: var mn, Arguments: [var a0, var a1] }
                    && dt == typeof(string)
                    && ((mn == "op_Inequality" && expected) || (mn == "op_Equality" && !expected)))
                {
                    if (a1 is Constant { Data: string s1 })
                    {
                        value = s1;
                        return true;
                    }
                    if (a0 is Constant { Data: string s0 })
                    {
                        value = s0;
                        return true;
                    }
                }
            }
            return false;
        }
    }

    private static string? ExtractEventDynamicKey(Value? expr) => expr switch
    {
        Operation { Operator: "castclass" or "isinst", Left: var inner } => ExtractEventDynamicKey(inner),
        Call { Method.Name: "get_Item", Arguments: [Constant { Data: string key }] } => key,
        Call { Method.Name: "get_Heal" } => "Heal",
        Call { Method.Name: "get_Damage" } => "Damage",
        Call { Method.Name: "get_HpLoss" } => "HpLoss",
        Call { Method.Name: "get_MaxHp" } => "MaxHp",
        Call { Method.Name: "get_Gold" } => "Gold",
        Call { Method.Name: "get_Cards" } => "Cards",
        _ => null,
    };

    private static decimal? ReadDecimalLiteral(Value value) => value switch
    {
        Constant { Data: int i } => i,
        Constant { Data: decimal d } => d,
        Call { Method: ConstructorInfo { DeclaringType: var t }, Arguments: [Constant { Data: int lo }, Constant { Data: int mid },
            Constant { Data: int hi }, Constant { Data: int neg }, Constant { Data: int scale }] } when t == typeof(decimal)
            => new decimal(lo, mid, hi, neg != 0, (byte)scale),
        Call { Method: ConstructorInfo { DeclaringType: var t }, Arguments: [Constant { Data: int val }] } when t == typeof(decimal)
            => val,
        _ => null,
    };
}
