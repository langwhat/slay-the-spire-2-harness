using System.Collections.Concurrent;
using System.Globalization;
using System.Reflection;
using Godot;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Dread;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Rooms;
using Sts2Mod.Core.Observation;
using static Sts2Mod.Observation.NativeRuleBody;

namespace Sts2Mod.Observation;

/// <summary>
/// Extracts concise English mechanical rules for Dread mode Boss Dominions (<see cref="DominionModel"/>)
/// directly from native IL and model metadata, with compatibility fallback for custom or modified dominions.
/// </summary>
internal static class DominionMechanismReader
{
    private const BindingFlags AnyInstance =
        BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;

    private sealed record CacheKey(string DominionId, int PlayerCount, string Language);

    private sealed record CachedDominion(
        string? Text,
        MechanismCompleteness Completeness,
        IReadOnlyList<MethodBase> InspectableMethods);

    private static readonly ConcurrentDictionary<CacheKey, CachedDominion> Cache = new();
    private static readonly ConcurrentDictionary<string, byte> LoggedGaps = new(StringComparer.Ordinal);

    private static readonly string[] KnownHookNames =
    [
        "AfterRoomEntered",
        "AfterEnemiesEnteredCombat",
        "AfterCreatureAddedToCombat",
        "AfterPlayersEnteredCombat",
        "BeforeHandDraw",
    ];

    private static void PushWarning(string message)
    {
        if (MegaCrit.Sts2.Core.Nodes.NGame.Instance is not null)
            GD.PushWarning(message);
    }

    public static string? Read(DominionModel dominion, int playerCount, string language)
        => ReadWithCompleteness(dominion, playerCount, language).Text;

    public static (string? Text, MechanismCompleteness Completeness) ReadWithCompleteness(
        DominionModel dominion,
        int playerCount,
        string language)
    {
        var type = dominion.GetType();
        var id = MechanismCompatibility.SafeModelId(type);
        var normalizedPlayers = Math.Max(1, playerCount);

        CachedDominion entry;
        if (MechanismCompatibility.HasDeclaredMechanism(type))
        {
            var declared = MechanismCompatibility.TryReadDeclaredMechanism(type, dominion, language);
            var methods = MechanismCompatibility.CollectInspectableMethods(type);
            if (!string.IsNullOrWhiteSpace(declared))
            {
                entry = new CachedDominion(declared, MechanismCompleteness.Complete, methods);
            }
            else
            {
                entry = ComputeBase(type, id, normalizedPlayers, language);
            }
        }
        else
        {
            var key = new CacheKey(id, normalizedPlayers, language);
            entry = Cache.GetOrAdd(key, _ => ComputeBase(type, id, normalizedPlayers, language));
        }

        var (patchLines, hasExternalPatches) = MechanismCompatibility.ReadExternalHarmonyPatches(entry.InspectableMethods);
        if (!hasExternalPatches && patchLines.Count == 0)
            return (entry.Text, entry.Completeness);

        var combined = MechanismCompatibility.AppendExternalPatchLines(entry.Text, patchLines);
        var completeness = entry.Completeness == MechanismCompleteness.Unavailable
            ? MechanismCompleteness.Unavailable
            : MechanismCompleteness.Partial;
        return (combined, completeness);
    }

    private static CachedDominion ComputeBase(Type type, string id, int playerCount, string language)
    {
        var methods = new List<MethodBase>(MechanismCompatibility.CollectInspectableMethods(type));
        try
        {
            var (clauses, gaps, downstreamPartial, referencedTypes) = DescribeInternal(type, playerCount, language);
            foreach (var refType in referencedTypes)
                methods.AddRange(MechanismCompatibility.CollectInspectableMethods(refType));

            if (gaps.Count > 0 && LoggedGaps.TryAdd(id, 0))
            {
                PushWarning(
                    $"[sts2agent] Unresolved native dominion rules for {id}: {string.Join(", ", gaps.Order(StringComparer.Ordinal))}");
            }

            var parts = new List<string> { "Non-Boss combats only (removed on entering the Act Boss)." };
            parts.AddRange(clauses);
            if (gaps.Count > 0)
                parts.Add($"[approx] Unresolved dominion hooks: {string.Join(", ", gaps.Order(StringComparer.Ordinal))}.");

            var completeness = gaps.Count > 0 || downstreamPartial
                ? MechanismCompleteness.Partial
                : MechanismCompleteness.Complete;
            return new CachedDominion(
                string.Join(" ", parts),
                completeness,
                methods.Distinct().ToArray());
        }
        catch (Exception error)
        {
            if (LoggedGaps.TryAdd(id, 0))
                PushWarning($"[sts2agent] Dominion rule extraction failed for {id}: {error.Message}");
            return new CachedDominion(
                "Non-Boss combats only (removed on entering the Act Boss). [approx] Dominion extraction failed.",
                MechanismCompleteness.Partial,
                methods.Distinct().ToArray());
        }
    }

    internal static (IReadOnlyList<string> Clauses, IReadOnlySet<string> Gaps) Describe(
        Type dominionType,
        int playerCount,
        string language)
    {
        var (clauses, gaps, _, _) = DescribeInternal(dominionType, playerCount, language);
        return (clauses, gaps);
    }

    private static (
        IReadOnlyList<string> Clauses,
        IReadOnlySet<string> Gaps,
        bool DownstreamPartial,
        IReadOnlySet<Type> ReferencedTypes) DescribeInternal(
        Type dominionType,
        int playerCount,
        string language)
    {
        var clauses = new List<string>();
        var gaps = new HashSet<string>(StringComparer.Ordinal);
        var explainedPowers = new HashSet<Type>();
        var referencedTypes = new HashSet<Type>();
        var downstreamPartial = false;

        var afterRoom = ResolveEffectiveHook(dominionType, "AfterRoomEntered");
        var afterEnemies = ResolveEffectiveHook(dominionType, "AfterEnemiesEnteredCombat");
        var afterAdded = ResolveEffectiveHook(dominionType, "AfterCreatureAddedToCombat");
        var afterPlayers = ResolveEffectiveHook(dominionType, "AfterPlayersEnteredCombat");
        var beforeDraw = ResolveEffectiveHook(dominionType, "BeforeHandDraw");

        var handledRoomByEnemies = false;
        if (afterEnemies is not null)
        {
            var (enemyClauses, ok, partial) = DescribeEnemyEntryHook(
                afterEnemies.DeclaringType ?? dominionType,
                afterEnemies,
                afterRoom,
                playerCount,
                language,
                explainedPowers,
                referencedTypes,
                out handledRoomByEnemies);
            clauses.AddRange(enemyClauses);
            downstreamPartial |= partial;
            if (!ok)
                gaps.Add("AfterEnemiesEnteredCombat");
        }

        if (afterRoom is not null && !handledRoomByEnemies)
        {
            var (roomClauses, ok, partial) = DescribeAfterRoomEntered(
                afterRoom,
                afterAdded,
                playerCount,
                language,
                explainedPowers,
                referencedTypes,
                out var handledAdded);
            clauses.AddRange(roomClauses);
            downstreamPartial |= partial;
            if (!ok)
                gaps.Add("AfterRoomEntered");
            if (handledAdded)
                afterAdded = null;
        }

        if (afterAdded is not null)
        {
            var (addedClauses, ok, partial) = DescribeAfterCreatureAdded(
                afterAdded,
                playerCount,
                language,
                explainedPowers,
                referencedTypes);
            clauses.AddRange(addedClauses);
            downstreamPartial |= partial;
            if (!ok)
                gaps.Add("AfterCreatureAddedToCombat");
        }

        if (afterPlayers is not null)
        {
            var (playerClauses, ok, partial) = DescribeAfterPlayersEntered(
                afterPlayers,
                language,
                referencedTypes);
            clauses.AddRange(playerClauses);
            downstreamPartial |= partial;
            if (!ok)
                gaps.Add("AfterPlayersEnteredCombat");
        }

        if (beforeDraw is not null)
        {
            var (drawClauses, ok, partial) = DescribeBeforeHandDraw(
                beforeDraw,
                language,
                referencedTypes);
            clauses.AddRange(drawClauses);
            downstreamPartial |= partial;
            if (!ok)
                gaps.Add("BeforeHandDraw");
        }

        // Flag any additional overridden combat/run hooks on the dominion or its base classes below DominionModel.
        for (var cursor = dominionType; cursor is not null && cursor != typeof(DominionModel) && cursor != typeof(AbstractModel); cursor = cursor.BaseType)
        {
            foreach (var method in cursor.GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly))
            {
                if (method.IsSpecialName)
                    continue;
                var baseDecl = method.GetBaseDefinition().DeclaringType;
                if (baseDecl != typeof(AbstractModel) && baseDecl != typeof(DominionModel))
                    continue;
                if (!KnownHookNames.Contains(method.Name, StringComparer.Ordinal))
                    gaps.Add(method.Name);
            }
        }

        return (clauses, gaps, downstreamPartial, referencedTypes);
    }

    private static MethodInfo? ResolveEffectiveHook(Type dominionType, string hookName)
    {
        var method = dominionType.GetMethod(hookName, AnyInstance);
        if (method is null)
            return null;
        var decl = method.DeclaringType;
        return decl is not null && decl != typeof(DominionModel) && decl != typeof(AbstractModel)
            ? method
            : null;
    }

    private static (List<string> Clauses, bool Resolved, bool Partial) DescribeEnemyEntryHook(
        Type ownerType,
        MethodInfo afterEnemies,
        MethodInfo? afterRoom,
        int playerCount,
        string language,
        HashSet<Type> explainedPowers,
        HashSet<Type> referencedTypes,
        out bool handledRoom)
    {
        handledRoom = false;
        var clauses = new List<string>();
        var partial = false;
        var body = NativeRuleBody.Read(afterEnemies);
        if (body.Incomplete || HasUnhandledCommandCalls(body, allowPowerApply: true))
            return (clauses, false, false);

        var applySteps = body.Calls
            .Where(step => step.Call.Method.DeclaringType == typeof(PowerCmd)
                           && step.Call.Method.Name == nameof(PowerCmd.Apply)
                           && step.Call.Method.IsGenericMethod)
            .DistinctBy(step => step.Index)
            .ToArray();
        if (applySteps.Length == 0)
            return (clauses, false, false);

        var skipsMinions = VerifyNegatedMinionWhereFilter(body);
        if (!skipsMinions && body.Calls.Any(s => s.Call.Method.DeclaringType == typeof(Enumerable) && s.Call.Method.Name == nameof(Enumerable.Where)))
            return (clauses, false, false);

        foreach (var step in applySteps)
        {
            var powerType = step.Call.Method.GetGenericArguments()[0];
            referencedTypes.Add(powerType);
            var amountExpr = step.Call.Arguments.Length >= 3 ? step.Call.Arguments[2] : null;
            var targetDesc = skipsMinions
                ? "all non-Minion enemies at combat start and newly spawned non-Minion enemies during combat"
                : "all enemies at combat start and newly spawned enemies during combat";

            var unwrappedAmount = UnwrapImplicit(amountExpr);
            if (TryReadDecimal(unwrappedAmount) is { } rawAmount)
            {
                var scaled = ScaleForMultiplayer(powerType, playerCount, rawAmount);
                var (line, pPartial) = FormatPowerApplication(powerType, scaled, targetDesc, language, explainedPowers);
                clauses.Add(line);
                partial |= pPartial;
                continue;
            }

            if (unwrappedAmount is Call { Method: MethodInfo helper } && helper.DeclaringType == ownerType)
            {
                if (DescribeEncounterAmountHelper(helper) is { } breakdown)
                {
                    var powerLabel = NativeRuleText.ModelLabel(powerType);
                    var minionLabel = NativeRuleText.ModelLabel(typeof(MinionPower));
                    var canElideRoom = afterRoom is not null && AfterRoomOnlyAppliesSameHelper(afterRoom, powerType, helper);
                    var roomNote = canElideRoom
                        ? $"Applies {powerLabel} ({breakdown}) to all enemies at combat start, and to newly spawned non-{minionLabel} enemies during combat."
                        : $"Applies {powerLabel} ({breakdown}) to {targetDesc}.";
                    clauses.Add(roomNote);
                    partial |= AppendPowerDetail(clauses, powerType, language, explainedPowers);
                    if (canElideRoom)
                        handledRoom = true;
                    continue;
                }
            }

            return (clauses, false, partial);
        }

        return (clauses, true, partial);
    }

    private static bool AfterRoomOnlyAppliesSameHelper(MethodInfo afterRoom, Type powerType, MethodInfo helper)
    {
        var body = NativeRuleBody.Read(afterRoom);
        if (body.Incomplete || HasUnhandledCommandCalls(body, allowPowerApply: true))
            return false;

        var applySteps = body.Calls
            .Where(step => step.Call.Method.DeclaringType == typeof(PowerCmd)
                           && step.Call.Method.Name == nameof(PowerCmd.Apply)
                           && step.Call.Method.IsGenericMethod)
            .DistinctBy(step => step.Index)
            .ToArray();
        if (applySteps.Length != 1)
            return false;

        var step = applySteps[0];
        if (step.Call.Method.GetGenericArguments()[0] != powerType)
            return false;

        var amount = UnwrapImplicit(step.Call.Arguments.Length >= 3 ? step.Call.Arguments[2] : null);
        return amount is Call { Method: var called } && called == helper;
    }

    private static (List<string> Clauses, bool Resolved, bool Partial) DescribeAfterRoomEntered(
        MethodInfo afterRoom,
        MethodInfo? afterAdded,
        int playerCount,
        string language,
        HashSet<Type> explainedPowers,
        HashSet<Type> referencedTypes,
        out bool handledAdded)
    {
        handledAdded = false;
        var clauses = new List<string>();
        var partial = false;
        var body = NativeRuleBody.Read(afterRoom);
        if (body.Incomplete || HasUnhandledCommandCalls(body, allowPowerApply: true))
            return (clauses, false, false);

        var applySteps = body.Calls
            .Where(step => step.Call.Method.DeclaringType == typeof(PowerCmd)
                           && step.Call.Method.Name == nameof(PowerCmd.Apply)
                           && step.Call.Method.IsGenericMethod)
            .ToArray();
        if (applySteps.Length == 0)
            return (clauses, false, false);

        foreach (var group in applySteps.GroupBy(step => step.Call.Method.GetGenericArguments()[0]))
        {
            var powerType = group.Key;
            referencedTypes.Add(powerType);
            var stepsForPower = group.ToArray();
            var targetsArg = stepsForPower[0].Call.Arguments.Length >= 2 ? stepsForPower[0].Call.Arguments[1] : null;
            var targetKind = ClassifyRoomTarget(targetsArg, body);
            if (targetKind is null)
                return (clauses, false, partial);

            if (TryReadNormalVsEliteAmount(stepsForPower) is { } amounts)
            {
                var normal = ScaleForMultiplayer(powerType, playerCount, amounts.Normal);
                var elite = ScaleForMultiplayer(powerType, playerCount, amounts.Elite);
                var powerLabel = NativeRuleText.ModelLabel(powerType);
                var spawnClause = "";
                if (afterAdded is not null
                    && TryReadSoleSingleApplyAmount(afterAdded, powerType) is { } spawnRaw)
                {
                    var spawn = ScaleForMultiplayer(powerType, playerCount, spawnRaw);
                    spawnClause = $", and {FormatNum(spawn)} stack(s) to newly spawned enemies during combat";
                    handledAdded = true;
                }
                clauses.Add(
                    $"Applies {FormatNum(normal)} {powerLabel} to Normal enemies and {FormatNum(elite)} to Elite enemies at combat start{spawnClause}.");
                partial |= AppendPowerDetail(clauses, powerType, language, explainedPowers);
                continue;
            }

            if (stepsForPower.Length == 1
                && TryReadDecimal(stepsForPower[0].Call.Arguments.Length >= 3 ? stepsForPower[0].Call.Arguments[2] : null) is { } amount)
            {
                var scaled = ScaleForMultiplayer(powerType, playerCount, amount);
                var (line, pPartial) = FormatPowerApplication(powerType, scaled, targetKind, language, explainedPowers);
                clauses.Add(line);
                partial |= pPartial;
                continue;
            }

            return (clauses, false, partial);
        }

        return (clauses, true, partial);
    }

    private static (List<string> Clauses, bool Resolved, bool Partial) DescribeAfterCreatureAdded(
        MethodInfo afterAdded,
        int playerCount,
        string language,
        HashSet<Type> explainedPowers,
        HashSet<Type> referencedTypes)
    {
        var clauses = new List<string>();
        var partial = false;
        var body = NativeRuleBody.Read(afterAdded);
        if (body.Incomplete || HasUnhandledCommandCalls(body, allowPowerApply: true))
            return (clauses, false, false);

        var applySteps = body.Calls
            .Where(step => step.Call.Method.DeclaringType == typeof(PowerCmd)
                           && step.Call.Method.Name == nameof(PowerCmd.Apply)
                           && step.Call.Method.IsGenericMethod)
            .DistinctBy(step => step.Index)
            .ToArray();
        if (applySteps.Length == 0)
            return (clauses, false, false);

        foreach (var step in applySteps)
        {
            var powerType = step.Call.Method.GetGenericArguments()[0];
            referencedTypes.Add(powerType);
            if (TryReadDecimal(step.Call.Arguments.Length >= 3 ? step.Call.Arguments[2] : null) is not { } rawAmount)
                return (clauses, false, partial);
            var scaled = ScaleForMultiplayer(powerType, playerCount, rawAmount);
            var (line, pPartial) = FormatPowerApplication(
                powerType,
                scaled,
                "newly spawned enemies during combat",
                language,
                explainedPowers);
            clauses.Add(line);
            partial |= pPartial;
        }

        return (clauses, true, partial);
    }

    private static (List<string> Clauses, bool Resolved, bool Partial) DescribeAfterPlayersEntered(
        MethodInfo afterPlayers,
        string language,
        HashSet<Type> referencedTypes)
    {
        var clauses = new List<string>();
        var partial = false;
        var body = NativeRuleBody.Read(afterPlayers);
        if (body.Incomplete || HasUnhandledCommandCalls(body, allowCardPileAdd: true))
            return (clauses, false, false);

        var addSteps = body.Calls
            .Where(step => step.Call.Method.DeclaringType == typeof(CardPileCmd)
                           && step.Call.Method.Name == nameof(CardPileCmd.AddToCombatAndPreview)
                           && step.Call.Method.IsGenericMethod)
            .DistinctBy(step => step.Index)
            .ToArray();
        if (addSteps.Length == 0)
            return (clauses, false, false);

        foreach (var step in addSteps)
        {
            var cardType = step.Call.Method.GetGenericArguments()[0];
            referencedTypes.Add(cardType);
            if (step.Call.Arguments.Length < 5
                || TryReadDecimal(step.Call.Arguments[1]) is not { } pileVal
                || !Enum.IsDefined(typeof(PileType), (int)pileVal)
                || TryReadDecimal(step.Call.Arguments[2]) is not { } countVal
                || TryReadDecimal(step.Call.Arguments[4]) is not { } posVal
                || !Enum.IsDefined(typeof(CardPilePosition), (int)posVal))
            {
                return (clauses, false, partial);
            }

            var pile = (PileType)(int)pileVal;
            var count = (int)countVal;
            var pos = (CardPilePosition)(int)posVal;
            var cardLabel = NativeRuleText.ModelLabel(cardType);
            var (cardDetail, cardPartial) = DescribeStatusCard(cardType, language);
            partial |= cardPartial;
            clauses.Add(
                $"At combat start, adds {count} {cardLabel} to player's {pile.ToString().ToLowerInvariant()} pile ({pos.ToString().ToLowerInvariant()} position)."
                + (cardDetail is not null ? $" {cardDetail}" : ""));
        }

        return (clauses, true, partial);
    }

    private static (List<string> Clauses, bool Resolved, bool Partial) DescribeBeforeHandDraw(
        MethodInfo beforeDraw,
        string language,
        HashSet<Type> referencedTypes)
    {
        var clauses = new List<string>();
        var partial = false;
        var body = NativeRuleBody.Read(beforeDraw);
        if (body.Incomplete || HasUnhandledCommandCalls(body, allowChooseCard: true))
            return (clauses, false, false);

        var chooseStep = body.Calls.FirstOrDefault(step =>
            step.Call.Method.DeclaringType == typeof(CardSelectCmd)
            && step.Call.Method.Name == nameof(CardSelectCmd.FromChooseACardScreen));
        if (chooseStep is null)
            return (clauses, false, false);

        var isTurnOneOnly = chooseStep.Conditions.Any(c => IsLessThanOrEqual(c, "get_TurnNumber", 1));
        if (!isTurnOneOnly)
            return (clauses, false, false);

        var cardTypes = body.Calls
            .Where(step => step.Order < chooseStep.Order
                           && step.Call.Method.DeclaringType == typeof(ModelDb)
                           && step.Call.Method.Name == nameof(ModelDb.Card)
                           && step.Call.Method.IsGenericMethod)
            .Select(step => step.Call.Method.GetGenericArguments()[0])
            .Distinct()
            .ToArray();
        if (cardTypes.Length == 0)
            return (clauses, false, false);

        var optionTexts = new List<string>();
        foreach (var cardType in cardTypes)
        {
            referencedTypes.Add(cardType);
            var (optionDetail, optPartial) = DescribeChoosableBane(cardType, language, referencedTypes);
            partial |= optPartial;
            optionTexts.Add(optionDetail);
        }

        clauses.Add(
            $"Before Turn 1 hand draw, player chooses 1 of {cardTypes.Length} Banes (resolves immediately without entering a pile or deck): "
            + string.Join("; ", optionTexts) + ".");
        return (clauses, true, partial);
    }

    private static (string Text, bool Partial) DescribeChoosableBane(
        Type cardType,
        string language,
        HashSet<Type> referencedTypes)
    {
        var label = NativeRuleText.ModelLabel(cardType);
        var onChosen = cardType.GetMethod("OnChosen", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly);
        if (onChosen is null)
            return (label, true);

        var body = NativeRuleBody.Read(onChosen);
        if (body.Incomplete)
            return (label, true);

        var apply = body.Calls.FirstOrDefault(step =>
            step.Call.Method.DeclaringType == typeof(PowerCmd)
            && step.Call.Method.Name == nameof(PowerCmd.Apply)
            && step.Call.Method.IsGenericMethod);
        if (apply is null)
            return (label, true);

        var powerType = apply.Call.Method.GetGenericArguments()[0];
        referencedTypes.Add(powerType);
        var powerLabel = NativeRuleText.ModelLabel(powerType);
        decimal? stacks = null;
        if (ModelDb.GetByIdOrNull<CardModel>(ModelDb.GetId(cardType)) is { } canonicalCard
            && canonicalCard.DynamicVars.TryGetValue(powerType.Name, out var powerVar))
        {
            stacks = powerVar.BaseValue;
        }
        var (summary, pPartial) = SummarizePowerRule(powerType, language);
        var stacksText = stacks is { } s ? $"{FormatNum(s)} " : "";
        var text = summary is not null
            ? $"{label} (applies {stacksText}{powerLabel}: {summary})"
            : $"{label} (applies {stacksText}{powerLabel})";
        return (text, pPartial);
    }

    private static (string Line, bool Partial) FormatPowerApplication(
        Type powerType,
        decimal amount,
        string targetDesc,
        string language,
        HashSet<Type> explainedPowers)
    {
        var powerLabel = NativeRuleText.ModelLabel(powerType);
        var baseLine = $"Applies {FormatNum(amount)} {powerLabel} to {targetDesc}.";
        var (extra, partial) = BuildPowerDetail(powerType, language, explainedPowers);
        return (extra is null ? baseLine : $"{baseLine} {extra}", partial);
    }

    private static bool AppendPowerDetail(
        List<string> clauses,
        Type powerType,
        string language,
        HashSet<Type> explainedPowers)
    {
        var (extra, partial) = BuildPowerDetail(powerType, language, explainedPowers);
        if (extra is not null)
            clauses.Add(extra);
        return partial;
    }

    private static (string? Text, bool Partial) BuildPowerDetail(
        Type powerType,
        string language,
        HashSet<Type> explainedPowers)
    {
        if (!explainedPowers.Add(powerType))
            return (null, false);

        if (powerType == typeof(StrengthPower)
            || powerType == typeof(WeakPower)
            || powerType == typeof(FrailPower)
            || powerType == typeof(VulnerablePower)
            || powerType == typeof(DexterityPower))
        {
            return (null, false);
        }

        var (summary, partial) = SummarizePowerRule(powerType, language);
        if (string.IsNullOrWhiteSpace(summary))
            return (null, partial);

        return ($"{NativeRuleText.ModelLabel(powerType)}: {summary}", partial);
    }

    private static (string? Text, bool Partial) SummarizePowerRule(Type powerType, string language)
    {
        if (powerType == typeof(InsatiableDominionPower))
        {
            var baseDamage = VerifyInsatiableDominionFormula();
            if (baseDamage is not null)
            {
                return (
                    string.Create(
                        CultureInfo.InvariantCulture,
                        $"At the end of each player turn (late), deals ({baseDamage.Value} + turn number) blockable unpowered damage to owner ({baseDamage.Value + 1} on turn 1, +1 each turn)."),
                    false);
            }
        }

        // Read base power mechanism without baking external Harmony patch notes into the Dominion cache;
        // ReadWithCompleteness appends live Harmony patch notes for all referencedTypes on every read.
        var (text, gaps) = PowerMechanismReader.Describe(powerType, includeMultiplayerScale: false);
        if (string.IsNullOrWhiteSpace(text))
            return (null, true);

        var lines = text.Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .Where(line => !line.StartsWith("Type:", StringComparison.Ordinal))
            .ToArray();
        return (lines.Length == 0 ? null : string.Join("; ", lines), gaps.Count > 0);
    }

    private static int? VerifyInsatiableDominionFormula()
    {
        var powerType = typeof(InsatiableDominionPower);
        var displayGetter = powerType.GetProperty("DisplayAmount", AnyInstance)?.GetGetMethod();
        var turnEnd = powerType.GetMethod("AfterSideTurnEndLate", AnyInstance);
        if (displayGetter is null || turnEnd is null)
            return null;

        var displayBody = NativeRuleBody.Read(displayGetter);
        var turnEndBody = NativeRuleBody.Read(turnEnd);
        if (displayBody.Incomplete || turnEndBody.Incomplete || displayBody.Returns.Count == 0)
            return null;

        decimal? baseConst = null;
        foreach (var ret in displayBody.Returns)
        {
            if (ret.Value is Operation { Operator: "add", Left: var left, Right: var right })
            {
                if (TryReadDecimal(left) is { } l && ContainsCall(right, "get_TurnNumber"))
                    baseConst = l;
                else if (TryReadDecimal(right) is { } r && ContainsCall(left, "get_TurnNumber"))
                    baseConst = r;
            }
        }
        if (baseConst is null)
            return null;

        var dealsDamage = turnEndBody.Calls.Any(s =>
            s.Call.Method.DeclaringType == typeof(CreatureCmd)
            && s.Call.Method.Name == nameof(CreatureCmd.Damage));
        return dealsDamage ? (int)baseConst.Value : null;
    }

    private static (string? Text, bool Partial) DescribeStatusCard(Type cardType, string language)
    {
        var label = NativeRuleText.ModelLabel(cardType);
        if (ModelDb.GetByIdOrNull<CardModel>(ModelDb.GetId(cardType)) is { } card)
        {
            var (text, completeness) = ItemMechanismReader.ReadCardWithCompleteness(card, language);
            if (!string.IsNullOrWhiteSpace(text))
            {
                var compact = string.Join("; ", text.Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)).TrimEnd('.');
                if (card.DynamicVars.TryGetValue("HpLoss", out var hpLoss)
                    && !compact.Contains(hpLoss.IntValue.ToString(CultureInfo.InvariantCulture), StringComparison.Ordinal))
                {
                    compact = compact.Replace(
                        "unblockable unpowered damage",
                        $"{hpLoss.IntValue} unblockable unpowered damage",
                        StringComparison.Ordinal);
                }
                return ($"{label}: {compact}.", completeness != MechanismCompleteness.Complete);
            }
            var desc = card.Description.GetFormattedText();
            if (!string.IsNullOrWhiteSpace(desc))
                return ($"{label}: {desc}", true);
        }
        return (null, true);
    }

    private static string? DescribeEncounterAmountHelper(MethodInfo helper)
    {
        var body = NativeRuleBody.Read(helper);
        if (body.Incomplete || body.Returns.Count == 0)
            return null;

        decimal? multi = null, weak = null, elite = null, strong = null;
        foreach (var ret in body.Returns)
        {
            if (TryReadDecimal(ret.Value) is not { } val)
                return null;

            var isMulti = ret.Conditions.Any(c => IsGreaterThan(c, "get_MonstersWithSlots", 1));
            var isSingle = ret.Conditions.Any(c => IsLessThanOrEqual(c, "get_MonstersWithSlots", 1));
            var isWeak = ret.Conditions.Any(c => c.Expected && c.Value is Call { Method.Name: "get_IsWeak" });
            var isNotWeak = ret.Conditions.Any(c => !c.Expected && c.Value is Call { Method.Name: "get_IsWeak" });
            var isElite = ret.Conditions.Any(c => IsEqualToConstant(c, "get_RoomType", (int)RoomType.Elite));
            var isNotElite = ret.Conditions.Any(c => IsNotEqualToConstant(c, "get_RoomType", (int)RoomType.Elite));

            if (isMulti)
                multi = val;
            else if (isSingle && isWeak)
                weak = val;
            else if (isSingle && isNotWeak && isElite)
                elite = val;
            else if (isSingle && isNotWeak && isNotElite)
                strong = val;
            else
                return null;
        }

        if (multi is null || weak is null || elite is null || strong is null)
            return null;

        return string.Create(
            CultureInfo.InvariantCulture,
            $"{FormatNum(multi.Value)} in multi-enemy fights (including multi-enemy Elites), {FormatNum(weak.Value)} in weak single-enemy fights, {FormatNum(strong.Value)} in other strong single-enemy fights, {FormatNum(elite.Value)} in single-enemy Elite fights");
    }

    private static (decimal Normal, decimal Elite)? TryReadNormalVsEliteAmount(Step[] matching)
    {
        if (matching.Length < 2)
            return null;

        decimal? normal = null, elite = null;
        foreach (var candidate in matching)
        {
            if (candidate.Call.Arguments.Length < 3 || TryReadDecimal(candidate.Call.Arguments[2]) is not { } val)
                return null;
            var isElite = candidate.Conditions.Any(c => IsEqualToConstant(c, "get_RoomType", (int)RoomType.Elite));
            var isNotElite = candidate.Conditions.Any(c => IsNotEqualToConstant(c, "get_RoomType", (int)RoomType.Elite));
            if (isElite)
                elite = val;
            else if (isNotElite)
                normal = val;
            else
                return null;
        }
        return normal is { } n && elite is { } e ? (n, e) : null;
    }

    private static decimal? TryReadSoleSingleApplyAmount(MethodInfo method, Type expectedPowerType)
    {
        var body = NativeRuleBody.Read(method);
        if (body.Incomplete || HasUnhandledCommandCalls(body, allowPowerApply: true))
            return null;
        var applySteps = body.Calls
            .Where(s => s.Call.Method.DeclaringType == typeof(PowerCmd)
                        && s.Call.Method.Name == nameof(PowerCmd.Apply)
                        && s.Call.Method.IsGenericMethod)
            .DistinctBy(s => s.Index)
            .ToArray();
        if (applySteps.Length != 1)
            return null;
        var step = applySteps[0];
        if (step.Call.Method.GetGenericArguments()[0] != expectedPowerType || step.Call.Arguments.Length < 3)
            return null;
        return TryReadDecimal(step.Call.Arguments[2]);
    }

    private static bool VerifyNegatedMinionWhereFilter(NativeRuleBody body)
    {
        var whereStep = body.Calls.FirstOrDefault(s =>
            s.Call.Method.DeclaringType == typeof(Enumerable)
            && s.Call.Method.Name == nameof(Enumerable.Where));
        if (whereStep is null || whereStep.Call.Arguments.Length < 2)
            return false;

        var predicate = FindDelegateMethod(whereStep.Call.Arguments[1]);
        if (predicate is null)
            return false;

        var predBody = NativeRuleBody.Read(predicate);
        if (predBody.Incomplete || predBody.Returns.Count != 1)
            return false;

        // !c.HasPower<MinionPower>() compiles to ceq(HasPower<MinionPower>(c), 0).
        var retVal = predBody.Returns[0].Value;
        return retVal is Operation { Operator: "ceq", Left: Call { Method: { Name: "HasPower", IsGenericMethod: true } m }, Right: Constant { Data: 0 } }
               && m.GetGenericArguments()[0] == typeof(MinionPower);
    }

    private static MethodInfo? FindDelegateMethod(Value? value) => value switch
    {
        null => null,
        Call { Method.Name: ".ctor", Arguments: [_, Constant { Data: MethodInfo mi }] } => mi,
        Field { Member: FieldInfo fi } => FindDelegateMethodFromField(fi),
        Call call => call.Arguments.Select(FindDelegateMethod).FirstOrDefault(m => m is not null)
                     ?? FindDelegateMethod(call.Receiver),
        _ => null,
    };

    private static MethodInfo? FindDelegateMethodFromField(FieldInfo fi)
    {
        // Compiler caches stateless lambdas in <>c.<>9__X_Y; inspect the declaring nested class for the matching predicate.
        var decl = fi.DeclaringType;
        if (decl is null)
            return null;
        var suffix = fi.Name.Replace("<>9", "", StringComparison.Ordinal);
        return decl.GetMethods(BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic)
            .FirstOrDefault(m => m.Name.Contains(suffix, StringComparison.Ordinal) && m.ReturnType == typeof(bool));
    }

    private static bool HasUnhandledCommandCalls(
        NativeRuleBody body,
        bool allowPowerApply = false,
        bool allowCardPileAdd = false,
        bool allowChooseCard = false)
    {
        foreach (var step in body.Calls)
        {
            var decl = step.Call.Method.DeclaringType;
            var name = step.Call.Method.Name;
            if (decl == typeof(PowerCmd))
            {
                if (!allowPowerApply || name != nameof(PowerCmd.Apply))
                    return true;
            }
            else if (decl == typeof(CardPileCmd))
            {
                if (!allowCardPileAdd || name != nameof(CardPileCmd.AddToCombatAndPreview))
                    return true;
            }
            else if (decl == typeof(CardSelectCmd))
            {
                if (!allowChooseCard || name != nameof(CardSelectCmd.FromChooseACardScreen))
                    return true;
            }
            else if (decl == typeof(CreatureCmd) || decl == typeof(PlayerCmd) || decl == typeof(RelicCmd))
            {
                return true;
            }
        }
        return false;
    }

    private static string? ClassifyRoomTarget(Value? targetsArg, NativeRuleBody body)
    {
        if (targetsArg is null)
            return null;
        if (ContainsCall(targetsArg, "get_Players"))
            return "the player at combat start";
        if (ContainsCall(targetsArg, "get_Enemies"))
            return "all enemies at combat start";
        // Handle local variable holding CombatState.Players.Select(...).ToArray() (e.g. QueenDominion).
        var hasPlayers = body.Calls.Any(s => s.Call.Method.Name == "get_Players");
        var hasEnemies = body.Calls.Any(s => s.Call.Method.Name == "get_Enemies");
        if (hasPlayers && !hasEnemies)
            return "the player at combat start";
        if (hasEnemies && !hasPlayers)
            return "all enemies at combat start";
        return null;
    }

    private static bool IsEqualToConstant(Test test, string methodName, int expectedValue)
    {
        if (test.Value is not Operation op || !ContainsCall(op.Left, methodName) || TryReadDecimal(op.Right) != expectedValue)
            return false;
        return op.Operator switch
        {
            "beq" or "ceq" => test.Expected,
            "bne.un" or "bne" => !test.Expected,
            _ => false,
        };
    }

    private static bool IsNotEqualToConstant(Test test, string methodName, int expectedValue)
    {
        if (test.Value is not Operation op || !ContainsCall(op.Left, methodName) || TryReadDecimal(op.Right) != expectedValue)
            return false;
        return op.Operator switch
        {
            "beq" or "ceq" => !test.Expected,
            "bne.un" or "bne" => test.Expected,
            _ => false,
        };
    }

    private static bool IsGreaterThan(Test test, string methodName, int threshold)
    {
        if (test.Value is not Operation op || !ContainsCall(op.Left, methodName) || TryReadDecimal(op.Right) != threshold)
            return false;
        return op.Operator switch
        {
            "bgt" or "bgt.un" or "cgt" or "cgt.un" => test.Expected,
            "ble" or "ble.un" => !test.Expected,
            _ => false,
        };
    }

    private static bool IsLessThanOrEqual(Test test, string methodName, int threshold)
    {
        if (test.Value is not Operation op || !ContainsCall(op.Left, methodName) || TryReadDecimal(op.Right) != threshold)
            return false;
        return op.Operator switch
        {
            "ble" or "ble.un" => test.Expected,
            "bgt" or "bgt.un" or "cgt" or "cgt.un" => !test.Expected,
            _ => false,
        };
    }

    private static bool ContainsCall(Value? value, string methodName) => value switch
    {
        null => false,
        Call call => call.Method.Name == methodName
                     || ContainsCall(call.Receiver, methodName)
                     || call.Arguments.Any(arg => ContainsCall(arg, methodName)),
        Operation op => ContainsCall(op.Left, methodName) || ContainsCall(op.Right, methodName),
        Field field => ContainsCall(field.Receiver, methodName),
        _ => false,
    };

    private static Value? UnwrapImplicit(Value? value) => value switch
    {
        Call { Method.Name: "op_Implicit", Arguments: [var inner] } => UnwrapImplicit(inner),
        _ => value,
    };

    private static decimal? TryReadDecimal(Value? value) => value switch
    {
        Constant { Data: int i } => i,
        Constant { Data: long l } => l,
        Constant { Data: decimal d } => d,
        Constant { Data: float f } => (decimal)f,
        Constant { Data: double db } => (decimal)db,
        Field { Member.DeclaringType: var dt, Member.Name: "One" } when dt == typeof(decimal) => 1m,
        Field { Member.DeclaringType: var dt, Member.Name: "Zero" } when dt == typeof(decimal) => 0m,
        Field { Member.DeclaringType: var dt, Member.Name: "MinusOne" } when dt == typeof(decimal) => -1m,
        Call { Method.Name: "op_Implicit", Arguments: [var inner] } => TryReadDecimal(inner),
        Call { Method.DeclaringType: var t, Method.Name: ".ctor", Arguments: [var inner] } when t == typeof(decimal) => TryReadDecimal(inner),
        _ => null,
    };

    private static decimal ScaleForMultiplayer(Type powerType, int playerCount, decimal amount)
    {
        if (playerCount <= 1)
            return amount;
        if (powerType == typeof(PlatingPower))
            return PlatingPower.GetScaledAmountForMultiplayer(playerCount, amount);
        if (powerType == typeof(SlipperyPower))
            return SlipperyPower.GetScaledAmountForMultiplayer(playerCount, amount);
        return amount;
    }

    private static string FormatNum(decimal value) =>
        value == decimal.Truncate(value)
            ? decimal.Truncate(value).ToString(CultureInfo.InvariantCulture)
            : value.ToString("0.########", CultureInfo.InvariantCulture);
}
