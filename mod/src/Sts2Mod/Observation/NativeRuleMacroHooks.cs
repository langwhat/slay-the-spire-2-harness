using System.Collections;
using System.Reflection;
using System.Reflection.Emit;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Context;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Merchant;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Entities.Relics;
using MegaCrit.Sts2.Core.Helpers.Models;
using MegaCrit.Sts2.Core.Localization;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.CardPools;
using MegaCrit.Sts2.Core.Rewards;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;
using static Sts2Mod.Observation.NativeRuleBody;

namespace Sts2Mod.Observation;

internal sealed partial class NativeRuleText
{
    // Read macro/run-level hooks (pricing, gold multipliers, reward-list additions,
    // card-reward/shop/deck-add upgrades and enchantments, and card-pool modifiers)
    // strictly from native IL with fail-closed purity and guard verification.
    private void ReadMacroHooks(Type type, string powerPrefix, HashSet<string> handled, List<string> lines)
    {
        // Pure presentation-only UI text hooks on rest-site heals.
        if (FindOverride(type, "ModifyExtraRestSiteHealText") is { } extraRestTextHook
            && IsPureLocStringUiHook(extraRestTextHook))
        {
            handled.Add(extraRestTextHook.Name);
        }

        // Pure no-op post-hooks (e.g. AbstractModel.Flash() only after modifying gold/rewards/options).
        foreach (var noOpHookName in new[] { "AfterModifyingGoldGained", "AfterModifyingRewards", "AfterModifyingCardRewardOptions" })
        {
            if (handled.Contains(noOpHookName) || FindOverride(type, noOpHookName) is not { } postHook)
                continue;
            if (IsPureNoOpPostHook(postHook))
                handled.Add(postHook.Name);
        }

        // Merchant price multiplier/modifier.
        if (!handled.Contains("ModifyMerchantPrice") && FindOverride(type, "ModifyMerchantPrice") is { } priceHook)
        {
            if (ReadNumericModifierHook(priceHook, "originalPrice", "Shop prices", isPrice: true) is { } priceLine)
            {
                handled.Add(priceHook.Name);
                lines.Add($"{powerPrefix}{priceLine}");
            }
        }

        // Gold gain multiplier/modifier.
        if (!handled.Contains("ModifyGoldGained") && FindOverride(type, "ModifyGoldGained") is { } goldHook)
        {
            if (ReadNumericModifierHook(goldHook, "amount", "Gold gained", isPrice: false) is { } goldLine)
            {
                handled.Add(goldHook.Name);
                lines.Add($"{powerPrefix}{goldLine}");
            }
        }

        // Post-combat reward list additions.
        if (!handled.Contains("TryModifyRewards") && FindOverride(type, "TryModifyRewards") is { } rewardsHook)
        {
            if (ReadRewardListHook(rewardsHook, "Combat rewards") is { } rewardsLine)
            {
                handled.Add(rewardsHook.Name);
                lines.Add($"{powerPrefix}{rewardsLine}");
            }
        }

        // Rest-site heal reward additions.
        if (!handled.Contains("TryModifyRestSiteHealRewards") && FindOverride(type, "TryModifyRestSiteHealRewards") is { } healRewardsHook)
        {
            if (ReadRewardListHook(healRewardsHook, "Rest site Heal rewards") is { } healRewardsLine)
            {
                handled.Add(healRewardsHook.Name);
                lines.Add($"{powerPrefix}{healRewardsLine}");
            }
        }

        // Card reward pool modifications (strict Union proof + guard checks).
        if (!handled.Contains("ModifyCardRewardCreationOptions") && FindOverride(type, "ModifyCardRewardCreationOptions") is { } poolHook)
        {
            if (ReadCardRewardPoolHook(poolHook) is { } poolLine)
            {
                handled.Add(poolHook.Name);
                lines.Add($"{powerPrefix}{poolLine}");
            }
        }

        // Card-reward / shop / deck-add upgrades and enchantments (strict per-scope verification).
        ReadCardModificationMacroHooks(type, powerPrefix, handled, lines);
    }

    private bool IsPureReadCall(MethodBase method)
    {
        var dt = method.DeclaringType;
        var name = method.Name;
        if (method is ConstructorInfo)
            return dt == typeof(decimal)
                || (dt?.IsGenericType == true && dt.GetGenericTypeDefinition() == typeof(Nullable<>));
        if (dt == typeof(decimal) && (name.StartsWith("op_", StringComparison.Ordinal) || name is nameof(decimal.Truncate) or nameof(decimal.Floor) or nameof(decimal.Ceiling) or nameof(decimal.Round)))
            return true;
        if (dt == typeof(Math) && name is nameof(Math.Max) or nameof(Math.Min) or nameof(Math.Abs) or nameof(Math.Floor) or nameof(Math.Ceiling))
            return true;
        if (dt == typeof(Enum) && name == nameof(Enum.HasFlag))
            return true;
        if (dt == typeof(Enumerable) && name == nameof(Enumerable.Contains))
            return true;
        if (dt == typeof(CardCreationOptions) && name == "get_Flags")
            return true;
        if (dt?.Namespace is "System.Collections" or "System.Collections.Generic" && name is "get_Count" or "Contains")
            return true;
        if (dt?.IsGenericType == true && dt.GetGenericTypeDefinition() == typeof(Nullable<>)
            && name is "get_HasValue" or "get_Value" or "GetValueOrDefault")
            return true;
        if (dt is not null && dt.Namespace is "MegaCrit.Sts2.Core.Localization.DynamicVars"
            && name is "get_BaseValue" or "get_IntValue" or "get_Item" or "get_Energy" or "get_Damage" or "get_Block" or "get_Gold" or "get_Heal" or "get_MaxHp" or "get_Cards")
            return true;
        if (dt == typeof(AbstractModel) || dt == typeof(RelicModel) || dt == typeof(PowerModel) || dt == typeof(CardModel))
        {
            return name is "get_Owner" or "get_DynamicVars" or "get_Creature" or "get_Amount" or "get_Type"
                or "get_Keywords" or "get_Tags" or "get_Affliction" or "get_Pile" or "get_EnergyCost"
                or "get_IsUpgradable" or "get_IsUpgraded" or "get_CurrentUpgradeLevel" or "get_Rarity";
        }
        if (dt == typeof(Player) || dt == typeof(MegaCrit.Sts2.Core.Entities.Creatures.Creature)
            || dt == typeof(MegaCrit.Sts2.Core.Entities.Players.PlayerCombatState) || dt == typeof(MegaCrit.Sts2.Core.Combat.CombatState)
            || dt == typeof(MegaCrit.Sts2.Core.Combat.ICombatState) || dt == typeof(CardEnergyCost)
            || dt == typeof(CardPile) || dt == typeof(MerchantEntry))
        {
            return name.StartsWith("get_", StringComparison.Ordinal) || name is "Contains" or "GetWithModifiers" or "HasPower" or "GetPower";
        }
        if (dt is not null && (typeof(IRunState).IsAssignableFrom(dt) || typeof(AbstractRoom).IsAssignableFrom(dt)))
            return name.StartsWith("get_", StringComparison.Ordinal);
        return false;
    }

    private bool IsPureLocStringUiHook(MethodInfo method)
    {
        if (method.ReturnType != typeof(IReadOnlyList<LocString>) || method.GetMethodBody() is null)
            return false;
        var sawNewLocStringArray = false;
        foreach (var inst in ReadOriginalInstructions(method))
        {
            var op = inst.opcode;
            // Reject all field reads/writes and indirect memory/element stores except stelem.ref into a freshly created LocString[].
            if (op == OpCodes.Stfld || op == OpCodes.Stsfld || op == OpCodes.Ldfld || op == OpCodes.Ldsfld
                || op == OpCodes.Stobj || op == OpCodes.Stind_I || op == OpCodes.Stind_I1 || op == OpCodes.Stind_I2
                || op == OpCodes.Stind_I4 || op == OpCodes.Stind_I8 || op == OpCodes.Stind_R4 || op == OpCodes.Stind_R8
                || op == OpCodes.Stind_Ref || op == OpCodes.Stelem || op == OpCodes.Stelem_I || op == OpCodes.Stelem_I1
                || op == OpCodes.Stelem_I2 || op == OpCodes.Stelem_I4 || op == OpCodes.Stelem_I8 || op == OpCodes.Stelem_R4
                || op == OpCodes.Stelem_R8)
            {
                return false;
            }
            if (op == OpCodes.Newarr)
            {
                if (inst.operand is Type elemType && elemType == typeof(LocString))
                {
                    sawNewLocStringArray = true;
                    continue;
                }
                return false;
            }
            if (op == OpCodes.Stelem_Ref)
            {
                if (!sawNewLocStringArray)
                    return false;
                continue;
            }
            if (inst.operand is MethodBase called)
            {
                var dt = called.DeclaringType;
                var name = called.Name;
                if (dt == typeof(LocalContext) && name == nameof(LocalContext.IsMe))
                    continue;
                if (dt == typeof(RelicModel) && name is "get_Owner" or "get_AdditionalRestSiteHealText")
                    continue;
                if (dt == typeof(LocString) && (called is ConstructorInfo || name.StartsWith("get_", StringComparison.Ordinal)))
                    continue;
                if (dt == typeof(IReadOnlyCollection<LocString>) && name == "get_Count")
                    continue;
                if (dt == typeof(IEnumerable<LocString>) && name == nameof(IEnumerable<LocString>.GetEnumerator))
                    continue;
                if (dt == typeof(IEnumerator<LocString>) && name == "get_Current")
                    continue;
                if (dt == typeof(IEnumerator) && name == nameof(IEnumerator.MoveNext))
                    continue;
                if (dt == typeof(IDisposable) && name == nameof(IDisposable.Dispose))
                    continue;
                // Allow only compiler-generated read-only array wrapper constructors for LocString[].
                if (called is ConstructorInfo && dt is not null && dt.Name.Contains("ReadOnlyArray", StringComparison.Ordinal)
                    && dt.IsGenericType && dt.GetGenericArguments() is [var elem] && elem == typeof(LocString))
                    continue;
                return false;
            }
        }
        return true;
    }

    private bool IsPureNoOpPostHook(MethodInfo method)
    {
        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return false;
        return body.Calls.All(s =>
        {
            var m = s.Call.Method;
            if (m.DeclaringType == typeof(Task) && m.Name == "get_CompletedTask")
                return true;
            // Only accept the non-virtual base AbstractModel/RelicModel/PowerModel Flash() presentation method.
            if (m is MethodInfo mi && mi.Name == "Flash" && !mi.IsVirtual
                && mi.DeclaringType is { } fdt
                && (fdt == typeof(RelicModel) || fdt == typeof(PowerModel) || fdt == typeof(AbstractModel)))
                return true;
            if (m is MethodInfo pi && IsPurePresentationMember(pi))
                return true;
            return false;
        });
    }

    private string? ReadNumericModifierHook(MethodInfo hook, string inputParamName, string label, bool isPrice)
    {
        var body = Body(hook);
        if (body.Incomplete || body.Returns.Count == 0 || body.Writes.Count > 0 || body.FieldSteps.Count > 0 || body.OutStores.Count > 0)
            return null;
        if (body.Calls.Any(s => !IsPureReadCall(s.Call.Method)))
            return null;

        var outcomes = new List<(string Text, Test[] Conditions)>();
        foreach (var result in body.Returns)
        {
            if (result.Value is Input input && input.Name == inputParamName)
            {
                outcomes.Add(("", result.Conditions));
                continue;
            }
            if (Numeric(result.Value) is { } constVal)
            {
                outcomes.Add((constVal == 0m ? "set to 0 (disabled)" : $"set to {Number(constVal)}", result.Conditions));
                continue;
            }
            if (result.Value is Call { Method.DeclaringType: var dt, Method.Name: "op_Multiply", Arguments: [var left, var right] }
                && dt == typeof(decimal))
            {
                Value? factorExpr = left is Input lIn && lIn.Name == inputParamName
                    ? right
                    : right is Input rIn && rIn.Name == inputParamName
                        ? left
                        : null;
                if (factorExpr is not null && TryEvalDecimalExpr(factorExpr) is { } factor)
                {
                    outcomes.Add((DescribeMultiplier(factor, isPrice), result.Conditions));
                    continue;
                }
            }
            return null;
        }
        var rendered = RenderOutcomes(outcomes, body.Terminals.Where(t => !t.Returned).Select(t => t.Conditions));
        return rendered is { Count: > 0 } ? $"{label}: {string.Join("; ", rendered)}" : null;
    }

    private decimal? TryEvalDecimalExpr(Value value)
    {
        if (Numeric(value) is { } direct)
            return direct;
        if (value is Call { Method.DeclaringType: var dt, Method.Name: var opName, Arguments: var args }
            && dt == typeof(decimal))
        {
            if (opName == "op_Implicit" && args.Length == 1)
                return TryEvalDecimalExpr(args[0]);
            if (args.Length == 2
                && TryEvalDecimalExpr(args[0]) is { } left
                && TryEvalDecimalExpr(args[1]) is { } right)
            {
                return opName switch
                {
                    "op_Addition" => left + right,
                    "op_Subtraction" => left - right,
                    "op_Multiply" => left * right,
                    "op_Division" when right != 0m => left / right,
                    _ => null,
                };
            }
        }
        return null;
    }

    private static string DescribeMultiplier(decimal factor, bool isPrice)
    {
        var pct = decimal.Round((factor - 1m) * 100m, 2);
        if (pct < 0m)
            return isPrice
                ? $"multiplied by {Number(factor)} ({Number(-pct)}% discount)"
                : $"multiplied by {Number(factor)} (-{Number(-pct)}%)";
        if (pct > 0m)
            return $"multiplied by {Number(factor)} (+{Number(pct)}%)";
        return $"multiplied by {Number(factor)}";
    }

    private string? ReadRewardListHook(MethodInfo hook, string label)
    {
        var body = Body(hook);
        if (body.Incomplete || body.Returns.Count == 0 || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return null;

        // Collect every rewards.Add(...) call; fail closed on unrecognized mutations, setters, or calls.
        var addSteps = new List<Step>();
        var oneTimeFlagConditions = new List<Test[]>();
        foreach (var step in body.Calls)
        {
            var m = step.Call.Method;
            var dt = m.DeclaringType;
            var name = m.Name;
            if (IsPureReadCall(m))
                continue;
            if (m is MethodInfo mi && mi.Name == "Flash" && !mi.IsVirtual
                && (dt == typeof(RelicModel) || dt == typeof(AbstractModel)))
                continue;
            if (dt == typeof(RelicModel) && name is "set_Status" or "InvokeDisplayAmountChanged" or "AssertMutable")
                continue;
            if (dt == typeof(CardCreationOptions) && name == nameof(CardCreationOptions.ForRoom))
                continue;
            if (name == "IsCombatRoom"
                && dt?.Name == "RoomTypeExtensions" && dt.Namespace == "MegaCrit.Sts2.Core.Rooms"
                && m.GetParameters() is [{ ParameterType: var rtParam }] && rtParam == typeof(RoomType))
                continue;
            if (m is ConstructorInfo ctor && typeof(Reward).IsAssignableFrom(ctor.DeclaringType))
                continue;
            if (dt == hook.DeclaringType && name.StartsWith("get_", StringComparison.Ordinal)
                && IsPureSelfGetter(hook.DeclaringType, m))
                continue;
            if (dt == hook.DeclaringType && name is "set_HasTriggered" or "set_IsUsed"
                && step.Call.Arguments is [Constant { Data: 1 or true }]
                && IsSimpleBoolFlagSetter(hook.DeclaringType, m))
            {
                oneTimeFlagConditions.Add(step.Conditions);
                continue;
            }
            if (dt is { IsGenericType: true } && dt.GetGenericTypeDefinition() == typeof(List<>)
                && dt.GetGenericArguments()[0] == typeof(Reward)
                && name == nameof(List<Reward>.Add)
                && step.Call.Receiver is Input { Name: "rewards" }
                && step.Call.Arguments.Length == 1)
            {
                addSteps.Add(step);
                continue;
            }
            return null;
        }
        if (addSteps.Count == 0)
            return null;

        var loopByIndex = new Dictionary<int, Loop>();
        foreach (var loop in body.Loops)
        {
            for (var idx = loop.Start; idx <= loop.End; idx++)
                loopByIndex[idx] = loop;
        }

        // Verify EVERY add step individually (per site, per argument, per path) so distinct branches
        // or divergent arguments at the same Add site are NEVER merged or dropped.
        var siteClauses = new List<(string Guard, string RewardItem, int Count)>();
        foreach (var byIndex in addSteps.GroupBy(s => s.Index).OrderBy(g => g.Key))
        {
            loopByIndex.TryGetValue(byIndex.Key, out var siteLoop);
            int? loopMultiplier = null;
            if (siteLoop is not null)
            {
                if (Numeric(siteLoop.Count) is not { } loopNum || loopNum <= 0m || loopNum != decimal.Truncate(loopNum))
                    return null;
                loopMultiplier = (int)loopNum;
            }

            // Group steps at this IL index by their exact described reward item (handles divergent args across branches).
            var stepsWithDesc = new List<(Step Step, string Desc)>();
            foreach (var st in byIndex)
            {
                if (DescribeRewardCtor(st.Call.Arguments[0]) is not { } desc)
                    return null;
                stepsWithDesc.Add((st, desc));
            }

            foreach (var descGroup in stepsWithDesc.GroupBy(x => x.Desc, StringComparer.Ordinal))
            {
                var distinctEpochs = descGroup.Select(x => x.Step.Epoch).Distinct().ToArray();
                var count = loopMultiplier ?? (distinctEpochs.Length > 1 ? distinctEpochs.Length : 1);
                var firstEpoch = distinctEpochs.Min();
                var pathGuardStrings = new List<string>();
                foreach (var entry in descGroup.Where(x => x.Step.Epoch == firstEpoch))
                {
                    if (FormatRewardPathGuard(entry.Step.Conditions, siteLoop, hook.DeclaringType) is not { } pathGuard)
                        return null;
                    if (!pathGuardStrings.Contains(pathGuard, StringComparer.Ordinal))
                        pathGuardStrings.Add(pathGuard);
                }

                var combinedGuard = pathGuardStrings.Count == 0 || pathGuardStrings.All(s => s.Length == 0)
                    ? ""
                    : pathGuardStrings.Count == 1
                        ? pathGuardStrings[0]
                        : string.Join(" or ", pathGuardStrings.Select(p => $"({p})"));
                siteClauses.Add((combinedGuard, descGroup.Key, count));
            }
        }

        // Only emit "(once per run)" when EVERY reward add path is both gated by !HasTriggered/!IsUsed
        // AND sets the one-time flag under identical conditions; fail closed on partial/mismatched flag sets.
        if (oneTimeFlagConditions.Count > 0)
        {
            foreach (var addStep in addSteps)
            {
                loopByIndex.TryGetValue(addStep.Index, out var addLoop);
                var addBaseConds = addStep.Conditions.Where(c => !IsLoopBoundTest(c, addLoop)).ToArray();
                var gatedByFlag = addBaseConds.Any(c =>
                    DescribeRewardCondition(c, hook.DeclaringType) is "not yet triggered");
                var setsFlagOnSamePath = oneTimeFlagConditions.Any(flagConds =>
                    ConditionsImply(addBaseConds, flagConds) && ConditionsImply(flagConds, addBaseConds));
                if (!gatedByFlag || !setsFlagOnSamePath)
                    return null;
            }
        }
        var onceSuffix = oneTimeFlagConditions.Count > 0 ? " (once per run)" : "";
        var renderedClauses = new List<string>();
        foreach (var guardGroup in siteClauses.GroupBy(x => x.Guard, StringComparer.Ordinal))
        {
            var items = new List<string>();
            foreach (var itemGroup in guardGroup.GroupBy(x => x.RewardItem, StringComparer.Ordinal))
            {
                var total = itemGroup.Sum(x => x.Count);
                items.Add(total > 1 ? FormatPluralReward(itemGroup.Key, total) : itemGroup.Key);
            }
            var action = $"add {string.Join(", ", items)}{onceSuffix}";
            renderedClauses.Add(guardGroup.Key.Length > 0 ? $"if {guardGroup.Key}: {action}" : action);
        }

        return $"{label}: {string.Join("; ", renderedClauses)}";
    }

    private string? FormatRewardPathGuard(Test[] conditions, Loop? activeLoop, Type? declaringType)
    {
        var clauses = new List<string>();
        foreach (var test in conditions)
        {
            if (IsTrivialRoomNonNullCheck(test) || IsLoopBoundTest(test, activeLoop))
                continue;
            if (DescribeRewardCondition(test, declaringType) is not { } clause)
                return null;
            if (clause.Length > 0 && !clauses.Contains(clause, StringComparer.Ordinal))
                clauses.Add(clause);
        }
        return string.Join(" and ", clauses);
    }

    private bool IsPureSelfGetter(Type? ownerType, MethodBase method)
    {
        if (ownerType is null || method is not MethodInfo getter || getter.IsVirtual || getter.GetParameters().Length != 0)
            return false;
        var b = Body(getter);
        return !b.Incomplete && b.Writes.Count == 0 && b.FieldSteps.Count == 0 && b.Calls.All(s => IsPureReadCall(s.Call.Method));
    }

    private bool IsSimpleBoolFlagSetter(Type? ownerType, MethodBase method)
    {
        if (ownerType is null || method is not MethodInfo setter || setter.IsVirtual)
            return false;
        var b = Body(setter);
        if (b.Incomplete || b.Writes.Count > 0)
            return false;
        return b.FieldSteps.All(fs => fs.Assignment.Target.Member.DeclaringType == ownerType && fs.Assignment.Target.Member.FieldType == typeof(bool))
            && b.Calls.All(s => s.Call.Method.DeclaringType == typeof(RelicModel) || s.Call.Method.DeclaringType == typeof(AbstractModel)
                || (s.Call.Method.DeclaringType == ownerType && s.Call.Method.Name is "get_IsUsedUp" or "get_IsUsed" or "get_HasTriggered"));
    }

    private static bool IsLoopInductionCounter(Value lhs) => lhs switch
    {
        Constant { Data: 0 or 1 } => true,
        Operation { Operator: "add", Left: Constant { Data: 0 }, Right: Constant { Data: 1 } } => true,
        Operation { Operator: "conv.i4" or "conv.i8", Left: var inner } => IsLoopInductionCounter(inner),
        _ => false,
    };

    private bool IsLoopBoundTest(Test test, Loop? loop)
    {
        if (loop is null)
            return false;
        if (test.Offset >= 0 && test.Offset > loop.End)
            return false;
        var expr = test.Value;
        while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
            expr = inner;
        if (expr is Operation { Operator: "clt" or "blt" or "bge" or "cgt", Left: var lhs, Right: var rhs }
            && IsLoopInductionCounter(lhs)
            && Numeric(rhs) is { } rhsVal && Numeric(loop.Count) is { } loopVal && rhsVal == loopVal)
            return true;
        return false;
    }

    private static string FormatPluralReward(string singular, int count)
    {
        if (singular.StartsWith("1 ", StringComparison.Ordinal) && singular.EndsWith(" reward", StringComparison.Ordinal))
            return $"{count} {singular[2..]}s";
        return $"{count}× {singular}";
    }

    private string? DescribeRewardCtor(Value rewardValue)
    {
        if (rewardValue is not Call { Method: ConstructorInfo { DeclaringType: var rType } ctor, Arguments: var args })
            return null;
        var paramTypes = ctor.GetParameters().Select(p => p.ParameterType).ToArray();
        if (rType == typeof(GoldReward) && paramTypes.Length >= 2 && paramTypes[0] == typeof(int) && paramTypes[1] == typeof(Player)
            && ValueText(args[0]) is { } goldAmt)
        {
            if (paramTypes.Length == 2)
                return $"{goldAmt} Gold reward";
            if (paramTypes.Length == 3 && paramTypes[2] == typeof(bool) && TryTruth(args[2], out var stolenBack))
                return stolenBack ? $"{goldAmt} stolen-back Gold reward" : $"{goldAmt} Gold reward";
            return null;
        }
        if (rType == typeof(RelicReward) && paramTypes is [var rp] && rp == typeof(Player))
            return "1 Relic reward";
        if (rType == typeof(PotionReward) && paramTypes is [var pp] && pp == typeof(Player))
            return "1 Potion reward";
        if (rType == typeof(CardReward) && paramTypes.Length >= 3 && paramTypes[0] == typeof(CardCreationOptions)
            && paramTypes[1] == typeof(int) && paramTypes[2] == typeof(Player)
            && ValueText(args[1]) is { } cardCount)
        {
            if (args[0] is Call { Method.DeclaringType: var optType, Method.Name: "ForRoom", Arguments: [_, var roomArg, ..] }
                && optType == typeof(CardCreationOptions)
                && Numeric(roomArg) is { } rawRt && Enum.IsDefined(typeof(RoomType), (int)rawRt))
            {
                var rt = (RoomType)(int)rawRt;
                var poolLabel = rt switch
                {
                    RoomType.Boss => "Boss-rarity",
                    RoomType.Elite => "Elite-rarity",
                    RoomType.Monster => "normal combat",
                    _ => rt.ToString(),
                };
                return $"1 {poolLabel} Card reward ({cardCount} choices)";
            }
            return $"1 Card reward ({cardCount} choices)";
        }
        return null;
    }

    private static bool IsTrivialRoomNonNullCheck(Test test)
        => (test is { Expected: true, Value: Input { Name: "room" } })
            || (test is { Expected: false, Value: Operation { Operator: "ceq", Left: Input { Name: "room" }, Right: Constant { Data: null } } })
            || (test is { Expected: true, Value: Operation { Operator: "bne.un" or "cgt.un", Left: Input { Name: "room" }, Right: Constant { Data: null } } });

    private string? DescribeRewardCondition(Test test, Type? declaringType)
    {
        var expr = test.Value;
        var expected = test.Expected;
        while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
        {
            expr = inner;
            expected = !expected;
        }

        // Strict CurrentActIndex vs Acts.Count - 1 comparison (only clt/blt/bge; fail closed on cgt).
        if (expr is Operation { Operator: "clt" or "blt" or "bge" } actOp
            && actOp.Left is Call { Method.Name: "get_CurrentActIndex" }
            && actOp.Right is Operation { Operator: "sub", Left: Call { Method.Name: "get_Count", Receiver: Call { Method.Name: "get_Acts" } }, Right: Constant { Data: 1 } })
        {
            var isBeforeFinal = (actOp.Operator is "clt" or "blt" && expected)
                || (actOp.Operator == "bge" && !expected);
            return isBeforeFinal ? "not in the final Act" : "in the final Act";
        }
        if (expr is Operation { Operator: "ceq" or "beq" or "bne.un" } actEq
            && actEq.Left is Call { Method.Name: "get_CurrentActIndex" }
            && Numeric(actEq.Right) is { } actIdx)
        {
            var isEq = (actEq.Operator != "bne.un") == expected;
            var actNum = (int)actIdx + 1;
            return isEq ? $"in Act {actNum}" : $"not in Act {actNum}";
        }
        if (expr is Call { Method.Name: "get_CurrentActIndex" })
            return expected ? "not in Act 1" : "in Act 1";
        if (expr is Call { Method.DeclaringType: var flagDecl, Method.Name: "get_HasTriggered" or "get_IsUsed" }
            && flagDecl == declaringType)
        {
            return expected ? "already triggered" : "not yet triggered";
        }
        if (expr is Operation { Operator: "clt" or "blt", Left: var lbLeft, Right: var lbRight }
            && Numeric(lbLeft) is not null && Numeric(lbRight) is not null)
            return "";

        return Condition(test);
    }

    private string? ReadCardRewardPoolHook(MethodInfo hook)
    {
        var body = Body(hook);
        if (body.Incomplete || body.Returns.Count == 0 || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return null;

        // Verify every call in the hook is a pure card-pool inspection/Union call.
        if (body.Calls.Any(s => !IsPureCardPoolCall(s.Call.Method)))
            return null;

        var modifiedReturns = body.Returns
            .Where(r => r.Value is not Input { Name: "options" })
            .ToArray();
        if (modifiedReturns.Length != 1)
            return null;

        var modRet = modifiedReturns[0];
        if (modRet.Value is not Call
            {
                Method.DeclaringType: var optDecl,
                Method.Name: nameof(CardCreationOptions.WithCardPools),
                Receiver: Input { Name: "options" },
                Arguments: [Call { Method.DeclaringType: var enumDecl, Method.Name: nameof(Enumerable.Union), Arguments: [var uLeft, var uRight] }]
            }
            || optDecl != typeof(CardCreationOptions)
            || enumDecl != typeof(Enumerable))
            return null;

        // Exactly one Union operand must be options.CardPools; the other must be the added pool source.
        static bool IsOptionsCardPools(Value v)
            => v is Call { Method.DeclaringType: var d, Method.Name: "get_CardPools", Receiver: Input { Name: "options" } }
                && d == typeof(CardCreationOptions);

        Value addedSource;
        if (IsOptionsCardPools(uLeft))
            addedSource = uRight;
        else if (IsOptionsCardPools(uRight))
            addedSource = uLeft;
        else
            return null;

        string? addedPoolDesc = null;
        if (IsSingleColorlessPoolList(addedSource))
            addedPoolDesc = ModelLabel(typeof(ColorlessCardPool));
        else if (addedSource is Call { Method.Name: "get_CharacterCardPools", Receiver: Call { Method.Name: "get_UnlockState", Receiver: Input { Name: "player" } } })
            addedPoolDesc = "all unlocked character card pools";
        if (addedPoolDesc is null)
            return null;

        // Strictly verify EVERY condition on modRet (owner check, NoCardPoolModifications, IsCardReward, optional !All(p => p.IsColorless)).
        var hasOwnerCheck = false;
        var checksNoPoolMods = false;
        var checksIsCardReward = false;
        var excludesColorlessOnly = false;
        foreach (var raw in modRet.Conditions)
        {
            var expr = raw.Value;
            var expected = raw.Expected;
            while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
            {
                expr = inner;
                expected = !expected;
            }

            if (IsOwnerEqualityCheck(new Test(expr, expected), "player"))
            {
                hasOwnerCheck = true;
                continue;
            }
            if (TryMatchCreationFlagCheck(expr, expected, out var flag, out var flagExpected))
            {
                if (flag == CardCreationFlags.NoCardPoolModifications && !flagExpected)
                {
                    checksNoPoolMods = true;
                    continue;
                }
                if (flag == CardCreationFlags.IsCardReward && flagExpected)
                {
                    checksIsCardReward = true;
                    continue;
                }
                return null;
            }
            if (!expected
                && expr is Call
                {
                    Method.DeclaringType: var allDecl,
                    Method.Name: nameof(Enumerable.All),
                    Arguments: [var allSrc, Call { Method: ConstructorInfo, Arguments: [_, Constant { Data: MethodInfo allPred }] }]
                }
                && allDecl == typeof(Enumerable)
                && IsOptionsCardPools(allSrc)
                && IsColorlessPoolPredicate(allPred))
            {
                excludesColorlessOnly = true;
                continue;
            }
            // Fail closed on any unrecognized condition.
            return null;
        }

        if (!hasOwnerCheck || !checksNoPoolMods || !checksIsCardReward)
            return null;

        var scope = excludesColorlessOnly ? "non-Colorless card rewards" : "card rewards";
        return $"Card reward pools: if player=owner: adds {addedPoolDesc} to {scope} (unless card pool modifications are disabled)";
    }

    private bool IsPureCardPoolCall(MethodBase method)
    {
        if (IsPureReadCall(method))
            return true;
        var dt = method.DeclaringType;
        var name = method.Name;
        if (dt == typeof(CardCreationOptions) && name is "get_CardPools" or "get_Flags" or nameof(CardCreationOptions.WithCardPools))
            return true;
        if (dt == typeof(Enumerable) && name is nameof(Enumerable.Union) or nameof(Enumerable.All))
            return true;
        if (dt == typeof(ModelDb) && name == nameof(ModelDb.CardPool))
            return true;
        if (dt?.Name == "UnlockState" && name == "get_CharacterCardPools")
            return true;
        if (method is ConstructorInfo && dt is not null
            && (dt.Name.Contains("ReadOnlySingleElementList", StringComparison.Ordinal) || typeof(Delegate).IsAssignableFrom(dt)))
            return true;
        return false;
    }

    private static bool IsSingleColorlessPoolList(Value value)
    {
        if (value is Call { Method: ConstructorInfo { DeclaringType: var dt }, Arguments: [var single] }
            && dt is not null && dt.Name.Contains("ReadOnlySingleElementList", StringComparison.Ordinal))
        {
            return single is Call { Method: { Name: "CardPool", IsGenericMethod: true } cp }
                && cp.DeclaringType == typeof(ModelDb)
                && cp.GetGenericArguments() is [var poolType]
                && poolType == typeof(ColorlessCardPool);
        }
        return false;
    }

    private bool IsColorlessPoolPredicate(MethodInfo pred)
    {
        if (pred.GetParameters() is not [{ Name: var pName }])
            return false;
        var pb = Body(pred);
        return !pb.Incomplete && pb.Writes.Count == 0 && pb.FieldSteps.Count == 0
            && pb.Calls.All(s => s.Call.Method.DeclaringType == typeof(CardPoolModel) && s.Call.Method.Name == "get_IsColorless")
            && pb.Returns is [{ Conditions.Length: 0, Value: Call { Method.DeclaringType: var dt, Method.Name: "get_IsColorless", Receiver: Input { Name: var inName } } }]
            && dt == typeof(CardPoolModel)
            && inName == pName;
    }

    private bool IsOwnerEqualityCheck(Test test, string paramName)
        => IsEquality(test, true, out var l, out var r)
            && ((l is Input li && li.Name == paramName && IsOwner(r))
                || (r is Input ri && ri.Name == paramName && IsOwner(l)));

    private static bool TryMatchCreationFlagCheck(Value expr, bool expected, out CardCreationFlags flag, out bool flagExpected)
    {
        flag = default;
        flagExpected = expected;
        if (expr is Call { Method.DeclaringType: var ed, Method.Name: nameof(Enum.HasFlag),
                Receiver: Call { Method.DeclaringType: var od, Method.Name: "get_Flags", Receiver: Input { Name: "options" } },
                Arguments: [Constant { Data: int rawFlag }] }
            && ed == typeof(Enum) && od == typeof(CardCreationOptions))
        {
            flag = (CardCreationFlags)rawFlag;
            return true;
        }
        // Compiler may lower HasFlag into bitwise `(options.Flags & flag) != 0`.
        if (expr is Operation { Operator: "and",
                Left: Call { Method.DeclaringType: var od2, Method.Name: "get_Flags", Receiver: Input { Name: "options" } },
                Right: Constant { Data: int rawMask } }
            && od2 == typeof(CardCreationOptions))
        {
            flag = (CardCreationFlags)rawMask;
            return true;
        }
        return false;
    }

    private void ReadCardModificationMacroHooks(Type type, string powerPrefix, HashSet<string> handled, List<string> lines)
    {
        var rewardLateHook = !handled.Contains("TryModifyCardRewardOptionsLate")
            ? FindOverride(type, "TryModifyCardRewardOptionsLate")
            : null;
        var merchantCardsHook = !handled.Contains("ModifyMerchantCardCreationResults")
            ? FindOverride(type, "ModifyMerchantCardCreationResults")
            : null;
        var addDeckHook = !handled.Contains("TryModifyCardBeingAddedToDeck")
            ? FindOverride(type, "TryModifyCardBeingAddedToDeck")
            : null;

        if (rewardLateHook is null && merchantCardsHook is null && addDeckHook is null)
            return;

        // 1. Egg pattern: strictly verify each scope's exact guards (NoHookUpgrades on rewards,
        //    owner checks, IsUpgradable, and CurrentUpgradeLevel < 1 when present on MoltenEgg).
        if (rewardLateHook is not null
            && TryReadEggRewardHook(rewardLateHook, out var eggCardType, out var respectsNoHookUpgrades))
        {
            var shopOk = merchantCardsHook is null
                || (TryReadEggMerchantHook(merchantCardsHook, out var shopEggType) && shopEggType == eggCardType);
            var deckOk = addDeckHook is null
                || (TryReadEggDeckAddHook(addDeckHook, out var deckEggType, out var requiresUnupgraded) && deckEggType == eggCardType);

            if (shopOk && deckOk)
            {
                handled.Add(rewardLateHook.Name);
                if (merchantCardsHook is not null) handled.Add(merchantCardsHook.Name);
                if (addDeckHook is not null) handled.Add(addDeckHook.Name);

                var scopeClauses = new List<string>
                {
                    respectsNoHookUpgrades
                        ? $"upgradable {eggCardType} cards in card rewards (unless hook upgrades are disabled)"
                        : $"upgradable {eggCardType} cards in card rewards",
                };
                if (merchantCardsHook is not null)
                    scopeClauses.Add($"upgradable {eggCardType} shop cards");
                if (addDeckHook is not null)
                {
                    var deckOkInner = TryReadEggDeckAddHook(addDeckHook, out _, out var deckReqLevel);
                    if (deckOkInner)
                    {
                        scopeClauses.Add(deckReqLevel
                            ? $"unupgraded (upgrade level < 1) upgradable {eggCardType} cards added to owner's deck"
                            : $"upgradable {eggCardType} cards added to owner's deck");
                    }
                }
                lines.Add($"{powerPrefix}Card upgrades: if player=owner: automatically upgrades {string.Join("; ", scopeClauses)}");
                return;
            }
        }

        // 2. Enchantment pattern (FresnelLens, Glitter, WingCharm, SilkenTress) with full control-flow proof.
        if (rewardLateHook is not null
            && TryReadEnchantRewardHook(type, rewardLateHook, out var enchType, out var enchAmount,
                out var randomSingle, out var requiresCardRewardFlag, out var checksIsUsed))
        {
            var shopOk = merchantCardsHook is null
                || (TryReadEnchantMerchantHook(type, merchantCardsHook, out var shopEnch, out var shopAmt)
                    && shopEnch == enchType && shopAmt == enchAmount);
            var deckOk = addDeckHook is null
                || (TryReadEnchantDeckAddHook(type, addDeckHook, out var deckEnch, out var deckAmt)
                    && deckEnch == enchType && deckAmt == enchAmount);

            var afterMod = !handled.Contains("AfterModifyingCardRewardOptions")
                ? FindOverride(type, "AfterModifyingCardRewardOptions")
                : null;
            var consumesOnce = false;
            if (checksIsUsed)
            {
                if (afterMod is null || !SetsOneTimeUsedFlag(type, afterMod))
                    return;
                consumesOnce = true;
            }
            else if (afterMod is not null)
            {
                return;
            }

            if (shopOk && deckOk)
            {
                handled.Add(rewardLateHook.Name);
                if (merchantCardsHook is not null) handled.Add(merchantCardsHook.Name);
                if (addDeckHook is not null) handled.Add(addDeckHook.Name);
                if (consumesOnce && afterMod is not null) handled.Add(afterMod.Name);

                var scopes = new List<string>
                {
                    randomSingle
                        ? "1 random eligible card in each card reward"
                        : requiresCardRewardFlag
                            ? "all eligible cards in card rewards"
                            : "all eligible cards in card reward options",
                };
                if (merchantCardsHook is not null) scopes.Add("eligible shop cards");
                if (addDeckHook is not null) scopes.Add("eligible cards added to owner's deck");

                var canonicalEnch = ModelDb.GetByIdOrNull<EnchantmentModel>(ModelDb.GetId(enchType!));
                var showAmt = canonicalEnch?.ShowAmount == true || (enchAmount is not null && enchAmount != "1");
                var amtSuffix = showAmt && enchAmount is not null ? $" ({enchAmount})" : "";
                var onceSuffix = consumesOnce ? " (next card reward only; consumed after that reward is offered)" : "";
                lines.Add($"{powerPrefix}Card enchantments: if player=owner: enchants {string.Join(", ", scopes)} with {ModelLabel(enchType!)}{amtSuffix}{onceSuffix}");
            }
        }
    }

    private bool TryReadEggRewardHook(MethodInfo method, out CardType cardType, out bool respectsNoHookUpgrades)
    {
        cardType = default;
        respectsNoHookUpgrades = false;
        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0 || body.OutStores.Count > 0)
            return false;
        var eggCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == typeof(EggRelicHelper) && s.Call.Method.Name == nameof(EggRelicHelper.UpgradeValidCards))
            .ToArray();
        if (eggCalls.Length != 1)
            return false;
        if (body.Calls.Any(s => s != eggCalls[0] && !IsPureReadCall(s.Call.Method)
            && !(s.Call.Method.DeclaringType == typeof(CardCreationOptions) && s.Call.Method.Name == "get_Flags")))
            return false;

        var eggCall = eggCalls[0];
        if (eggCall.Call.Arguments is not [Input { Name: "cardRewards" }, var typeArg, Input { Name: "this" }]
            || Numeric(typeArg) is not { } rawCt || !Enum.IsDefined(typeof(CardType), (int)rawCt))
            return false;

        var hasOwner = false;
        foreach (var raw in eggCall.Conditions)
        {
            var expr = raw.Value;
            var expected = raw.Expected;
            while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
            {
                expr = inner;
                expected = !expected;
            }
            if (IsOwnerEqualityCheck(new Test(expr, expected), "player"))
            {
                hasOwner = true;
                continue;
            }
            if (TryMatchCreationFlagCheck(expr, expected, out var flag, out var flagExp)
                && flag == CardCreationFlags.NoHookUpgrades && !flagExp)
            {
                respectsNoHookUpgrades = true;
                continue;
            }
            return false;
        }
        if (!hasOwner)
            return false;
        cardType = (CardType)(int)rawCt;
        return true;
    }

    private bool TryReadEggMerchantHook(MethodInfo method, out CardType cardType)
    {
        cardType = default;
        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return false;
        var eggCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == typeof(EggRelicHelper) && s.Call.Method.Name == nameof(EggRelicHelper.UpgradeValidCards))
            .ToArray();
        if (eggCalls.Length != 1 || body.Calls.Any(s => s != eggCalls[0] && !IsPureReadCall(s.Call.Method)))
            return false;
        var eggCall = eggCalls[0];
        if (eggCall.Call.Arguments is not [Input { Name: "cards" }, var typeArg, Input { Name: "this" }]
            || Numeric(typeArg) is not { } rawCt || !Enum.IsDefined(typeof(CardType), (int)rawCt))
            return false;
        if (eggCall.Conditions.Length != 1 || !IsOwnerEqualityCheck(eggCall.Conditions[0], "player"))
            return false;
        cardType = (CardType)(int)rawCt;
        return true;
    }

    private bool TryReadEggDeckAddHook(MethodInfo method, out CardType cardType, out bool requiresCurrentUpgradeLevelBelowOne)
    {
        cardType = default;
        requiresCurrentUpgradeLevelBelowOne = false;
        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return false;

        var upgradeCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == typeof(CardCmd) && s.Call.Method.Name == nameof(CardCmd.Upgrade))
            .ToArray();
        if (upgradeCalls.Length != 1)
            return false;
        if (body.Calls.Any(s => s != upgradeCalls[0] && !IsPureReadCall(s.Call.Method)
            && !(s.Call.Method.Name == "CloneCard" && s.Call.Method.DeclaringType is { } cd && typeof(ICardScope).IsAssignableFrom(cd))))
            return false;

        // Verify exact object identity: CloneCard(card) -> CardCmd.Upgrade(clone) -> newCard = clone on true return path.
        if (body.OutStores.Any(s => s.Parameter.Name != "newCard"))
            return false;
        var trueReturns = body.Returns.Where(r => TryTruth(r.Value, out var b) && b).ToArray();
        if (trueReturns.Length != 1)
            return false;
        var cloneCalls = body.Calls
            .Where(s => s.Call.Method.Name == "CloneCard"
                && s.Call.Method.DeclaringType is { } cd && typeof(ICardScope).IsAssignableFrom(cd)
                && s.Call.Arguments is [Input { Name: "card" }])
            .ToArray();
        if (cloneCalls.Length != 1)
            return false;
        var cloneVal = cloneCalls[0].Call;
        var upStep = upgradeCalls[0];
        if (upStep.Call.Arguments.Length < 1 || !ReferenceEquals(upStep.Call.Arguments[0], cloneVal))
            return false;
        if (!ConditionsImply(trueReturns[0].Conditions, upStep.Conditions)
            || !ConditionsImply(upStep.Conditions, trueReturns[0].Conditions))
            return false;
        var finalNewCardStore = body.OutStores
            .LastOrDefault(s => s.Parameter.Name == "newCard" && ConditionsImply(trueReturns[0].Conditions, s.Conditions));
        if (finalNewCardStore is null || !ReferenceEquals(finalNewCardStore.Assigned, cloneVal))
            return false;

        var hasOwner = false;
        var hasUpgradable = false;
        CardType? matchedType = null;
        foreach (var raw in trueReturns[0].Conditions)
        {
            var expr = raw.Value;
            var expected = raw.Expected;
            while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
            {
                expr = inner;
                expected = !expected;
            }
            if (IsEquality(new Test(expr, expected), true, out var oL, out var oR)
                && ((oL is Call { Method.Name: "get_Owner", Receiver: Input { Name: "card" } } && IsOwner(oR))
                    || (oR is Call { Method.Name: "get_Owner", Receiver: Input { Name: "card" } } && IsOwner(oL))))
            {
                hasOwner = true;
                continue;
            }
            if (expr is Operation { Operator: "ceq" or "beq" or "bne.un", Left: Call { Method.Name: "get_Type", Receiver: Input { Name: "card" } }, Right: Constant { Data: int rawCt } } op
                && Enum.IsDefined(typeof(CardType), rawCt)
                && (op.Operator != "bne.un") == expected)
            {
                matchedType = (CardType)rawCt;
                continue;
            }
            if (expected && expr is Call { Method.Name: "get_IsUpgradable", Receiver: Input { Name: "card" } })
            {
                hasUpgradable = true;
                continue;
            }
            if (expr is Operation { Operator: "clt" or "blt" or "bge", Left: Call { Method.Name: "get_CurrentUpgradeLevel", Receiver: Input { Name: "card" } }, Right: Constant { Data: 1 } } lvlOp
                && ((lvlOp.Operator is "clt" or "blt" && expected) || (lvlOp.Operator == "bge" && !expected)))
            {
                requiresCurrentUpgradeLevelBelowOne = true;
                continue;
            }
            return false;
        }
        if (!hasOwner || !hasUpgradable || matchedType is null)
            return false;
        cardType = matchedType.Value;
        return true;
    }

    private bool TryReadEnchantRewardHook(
        Type relicType,
        MethodInfo method,
        out Type? enchantmentType,
        out string? amount,
        out bool randomSingle,
        out bool requiresCardRewardFlag,
        out bool checksIsUsed)
    {
        enchantmentType = null;
        amount = null;
        randomSingle = false;
        requiresCardRewardFlag = false;
        checksIsUsed = false;

        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Any(fs => !IsCompilerGeneratedClosureField(fs.Assignment.Target.Member)) || body.OutStores.Count > 0)
            return false;

        // Pattern A: delegates to a single private helper (e.g. FresnelLens.EnchantValidCards(cardRewards)).
        var helperCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == relicType && s.Call.Method is MethodInfo mi && !mi.IsSpecialName)
            .ToArray();
        if (helperCalls.Length == 1 && helperCalls[0].Call.Method is MethodInfo helperMethod
            && helperCalls[0].Call.Arguments is [Input { Name: "cardRewards" }])
        {
            if (body.Calls.Any(s => s != helperCalls[0] && !IsPureReadCall(s.Call.Method)))
                return false;
            if (!VerifyEnchantRewardGuards(relicType, helperCalls[0].Conditions, out requiresCardRewardFlag, out checksIsUsed))
                return false;
            if (!AllModifiedPathsReturnTrue(body, helperCalls[0].Conditions))
                return false;
            return TryVerifyEnchantListHelper(relicType, helperMethod, out enchantmentType, out amount);
        }

        // Pattern B: inline enchantment over cardRewards (Glitter, WingCharm, SilkenTress).
        if (!TryVerifyEnchantHookBody(relicType, method, "cardRewards", out enchantmentType, out amount, out randomSingle, out var entryConds))
            return false;
        if (!VerifyEnchantRewardGuards(relicType, entryConds, out requiresCardRewardFlag, out checksIsUsed))
            return false;
        return AllModifiedPathsReturnTrue(body, entryConds);
    }

    private static bool AllModifiedPathsReturnTrue(NativeRuleBody body, Test[] modifiedConditions)
    {
        // Strip loop/enumerator/CanEnchant/empty-list internal guards when matching outer return paths.
        var outerConds = modifiedConditions.Where(c => !IsEnchantLoopInternalGuard(c.Value, c.Expected)).ToArray();
        var matchingReturns = body.Returns
            .Where(r => ConditionsImply(r.Conditions, outerConds)
                && !r.Conditions.Any(c => !c.Expected && c.Value is Call { Method.Name: "NextItem" or "get_Count" })
                && !r.Conditions.Any(c => c.Expected && c.Value is Operation { Operator: "ceq", Left: Call { Method.Name: "get_Count" }, Right: Constant { Data: 0 } }))
            .ToArray();
        return matchingReturns.Length > 0 && matchingReturns.All(r => TryTruth(r.Value, out var b) && b);
    }

    private bool TryReadEnchantMerchantHook(Type relicType, MethodInfo method, out Type? enchantmentType, out string? amount)
    {
        enchantmentType = null;
        amount = null;
        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return false;
        var helperCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == relicType && s.Call.Method is MethodInfo mi && !mi.IsSpecialName)
            .ToArray();
        if (helperCalls.Length == 1 && helperCalls[0].Call.Method is MethodInfo helperMethod
            && helperCalls[0].Call.Arguments is [Input { Name: "cards" }]
            && body.Calls.All(s => s == helperCalls[0] || IsPureReadCall(s.Call.Method))
            && helperCalls[0].Conditions.Length == 1
            && IsOwnerEqualityCheck(helperCalls[0].Conditions[0], "player"))
        {
            return TryVerifyEnchantListHelper(relicType, helperMethod, out enchantmentType, out amount);
        }
        return false;
    }

    private bool TryReadEnchantDeckAddHook(Type relicType, MethodInfo method, out Type? enchantmentType, out string? amount)
    {
        enchantmentType = null;
        amount = null;
        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0 || body.OutStores.Any(s => s.Parameter.Name != "newCard"))
            return false;
        var trueReturns = body.Returns.Where(r => TryTruth(r.Value, out var b) && b).ToArray();
        if (trueReturns.Length != 1)
            return false;

        var helperCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == relicType && s.Call.Method is MethodInfo mi && !mi.IsSpecialName)
            .ToArray();
        if (helperCalls.Length != 1 || helperCalls[0].Call.Method is not MethodInfo enchantCardHelper
            || helperCalls[0].Call.Arguments is not [Input { Name: "card" }])
            return false;
        if (!TryVerifySingleCardEnchantHelper(relicType, enchantCardHelper, out enchantmentType, out amount))
            return false;

        if (body.Calls.Any(s => s != helperCalls[0] && !IsPureEnchantCall(relicType, s.Call.Method)))
            return false;

        // Verify exact object identity: helper(card) -> newCard = result on the true return path.
        var helperStep = helperCalls[0];
        if (!ConditionsImply(trueReturns[0].Conditions, helperStep.Conditions)
            || !ConditionsImply(helperStep.Conditions, trueReturns[0].Conditions))
            return false;
        var finalNewCardStore = body.OutStores
            .LastOrDefault(s => s.Parameter.Name == "newCard" && ConditionsImply(trueReturns[0].Conditions, s.Conditions));
        if (finalNewCardStore is null || !ReferenceEquals(finalNewCardStore.Assigned, helperStep.Call))
            return false;

        var hasOwner = false;
        var hasCanEnchant = false;
        foreach (var raw in trueReturns[0].Conditions)
        {
            var expr = raw.Value;
            var expected = raw.Expected;
            while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
            {
                expr = inner;
                expected = !expected;
            }
            if (IsEquality(new Test(expr, expected), true, out var oL, out var oR)
                && ((oL is Call { Method.Name: "get_Owner", Receiver: Input { Name: "card" } } && IsOwner(oR))
                    || (oR is Call { Method.Name: "get_Owner", Receiver: Input { Name: "card" } } && IsOwner(oL))))
            {
                hasOwner = true;
                continue;
            }
            if (expected && IsCanEnchantCheckForType(expr, enchantmentType!))
            {
                hasCanEnchant = true;
                continue;
            }
            return false;
        }
        return hasOwner && hasCanEnchant;
    }

    private bool VerifyEnchantRewardGuards(Type relicType, Test[] conditions, out bool requiresCardRewardFlag, out bool checksIsUsed)
    {
        requiresCardRewardFlag = false;
        checksIsUsed = false;
        var hasOwner = false;
        foreach (var raw in conditions)
        {
            var expr = raw.Value;
            var expected = raw.Expected;
            while (expr is Operation { Operator: "ceq", Left: var inner, Right: Constant { Data: 0 or null } })
            {
                expr = inner;
                expected = !expected;
            }
            if (IsOwnerEqualityCheck(new Test(expr, expected), "player"))
            {
                hasOwner = true;
                continue;
            }
            if (TryMatchCreationFlagCheck(expr, expected, out var flag, out var flagExp)
                && flag == CardCreationFlags.IsCardReward && flagExp)
            {
                requiresCardRewardFlag = true;
                continue;
            }
            if (!expected && expr is Call { Method.DeclaringType: var fd, Method.Name: "get_IsUsed" or "get_IsUsedUp" }
                && fd == relicType)
            {
                checksIsUsed = true;
                continue;
            }
            // Ignore loop/enumerator/CanEnchant/non-empty list guards checked inside the loop body itself.
            if (IsEnchantLoopInternalGuard(expr, expected))
                continue;
            return false;
        }
        return hasOwner;
    }

    private static bool IsEnchantLoopInternalGuard(Value expr, bool expected)
    {
        if (expected && expr is Call { Method.Name: nameof(EnchantmentModel.CanEnchant) })
            return true;
        if (expected && expr is Call { Method.Name: nameof(IEnumerator.MoveNext) })
            return true;
        if (expected && expr is Call { Method.Name: "NextItem", Method.DeclaringType.Name: "Rng" })
            return true;
        if (expected && expr is Call { Method.Name: "get_Count" })
            return true;
        if (expr is Operation { Operator: "ceq" or "beq" or "bne.un" or "cgt", Left: Call { Method.Name: "get_Count" }, Right: Constant { Data: 0 } })
            return true;
        if (expr is Operation { Operator: "ceq" or "bne.un" or "cgt.un", Left: Call { Method.Name: "NextItem" }, Right: Constant { Data: null } })
            return true;
        return false;
    }

    private bool TryVerifyEnchantListHelper(Type relicType, MethodInfo helper, out Type? enchantmentType, out string? amount)
        => TryVerifyEnchantHookBody(relicType, helper, null, out enchantmentType, out amount, out var randomSingle, out _)
            && !randomSingle;

    private bool TryVerifyEnchantHookBody(
        Type relicType,
        MethodInfo method,
        string? listParamName,
        out Type? enchantmentType,
        out string? amount,
        out bool randomSingle,
        out Test[] guardConditions)
    {
        enchantmentType = null;
        amount = null;
        randomSingle = false;
        guardConditions = [];

        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Any(fs => !IsCompilerGeneratedClosureField(fs.Assignment.Target.Member)) || body.OutStores.Count > 0)
            return false;

        // Every call must be a verified enchantment helper/plumbing call.
        var modifyCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == typeof(CardCreationResult) && s.Call.Method.Name == nameof(CardCreationResult.ModifyCard))
            .ToArray();
        if (modifyCalls.Length != 1)
            return false;

        var modCall = modifyCalls[0];
        if (modCall.Call.Arguments is not [var modifiedCardArg, Input { Name: "this" }])
            return false;

        // Check receiver: either foreach enumerator over list (all eligible) or Rng.NextItem over filtered list (random single).
        if (modCall.Call.Receiver is Call { Method.Name: "NextItem", Method.DeclaringType.Name: "Rng", Arguments: [var nextArg] })
        {
            randomSingle = true;
            // Verify filtered list uses Where(..., r => canonical.CanEnchant(r.Card)).
            if (!MentionsCanEnchantFilter(nextArg, body))
                return false;
        }
        else if (modCall.Call.Receiver is Call { Method.Name: "get_Current", Receiver: Call { Method.Name: "GetEnumerator", Receiver: var enumSrc } })
        {
            if (listParamName is not null && (enumSrc is not Input i || i.Name != listParamName))
                return false;
            if (!modCall.Conditions.Any(c => c.Expected && c.Value is Call { Method.Name: nameof(EnchantmentModel.CanEnchant) }))
                return false;
            // Reject early `break` out of the foreach loop after ModifyCard (which would only enchant the first card).
            if (HasEarlyLoopExitAfterCall(method, modCall.Index))
                return false;
        }
        else
        {
            return false;
        }

        // Resolve the enchantment call and prove exact object identity:
        // card = cardReward.Card -> clone = CloneCard(card) -> CardCmd.Enchant<T>(clone, amt) -> cardReward.ModifyCard(clone, this).
        var directEnchCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == typeof(CardCmd) && s.Call.Method.Name == nameof(CardCmd.Enchant) && s.Call.Method.IsGenericMethod)
            .ToArray();
        if (directEnchCalls.Length == 1)
        {
            var ec = directEnchCalls[0].Call;
            var et = ec.Method.GetGenericArguments()[0];
            if (!typeof(EnchantmentModel).IsAssignableFrom(et) || ec.Arguments.Length < 2 || ValueText(ec.Arguments[1]) is not { } amt)
                return false;
            if (body.Calls.Any(s => !IsPureEnchantCall(relicType, s.Call.Method)))
                return false;
            if (modifiedCardArg is not Call { Method.Name: "CloneCard", Arguments: [Call { Method.Name: "get_Card", Receiver: var srcResult }] } cloneVal
                || cloneVal.Method.DeclaringType is not { } cloneDecl || !typeof(ICardScope).IsAssignableFrom(cloneDecl)
                || !ReferenceEquals(srcResult, modCall.Call.Receiver)
                || !ReferenceEquals(ec.Arguments[0], cloneVal))
                return false;
            enchantmentType = et;
            amount = amt;
            guardConditions = modCall.Conditions;
            return true;
        }

        if (modifiedCardArg is Call { Method: MethodInfo cardHelper, Arguments: [Call { Method.Name: "get_Card", Receiver: var helperSrcResult }] }
            && ReferenceEquals(helperSrcResult, modCall.Call.Receiver)
            && cardHelper.DeclaringType == relicType
            && TryVerifySingleCardEnchantHelper(relicType, cardHelper, out enchantmentType, out amount))
        {
            if (body.Calls.Any(s => !IsPureEnchantCall(relicType, s.Call.Method) && s.Call.Method != cardHelper))
                return false;
            guardConditions = modCall.Conditions;
            return true;
        }

        return false;
    }

    private static bool HasEarlyLoopExitAfterCall(MethodInfo method, int callIndex)
    {
        var insts = ReadOriginalInstructions(method);
        if (callIndex < 0 || callIndex >= insts.Count)
            return true;
        var labelToIndex = new Dictionary<Label, int>();
        for (var i = 0; i < insts.Count; i++)
        {
            foreach (var lbl in insts[i].labels)
                labelToIndex[lbl] = i;
        }
        // Find the loop's MoveNext call after callIndex.
        var moveNextIdx = -1;
        for (var i = callIndex + 1; i < insts.Count; i++)
        {
            if (insts[i].operand is MethodBase mb && mb.Name == nameof(IEnumerator.MoveNext))
            {
                moveNextIdx = i;
                break;
            }
        }
        if (moveNextIdx < 0)
            return true;
        // Any unconditional branch or leave between ModifyCard and MoveNext jumping past MoveNext is an early `break`/`return`.
        for (var i = callIndex + 1; i < moveNextIdx; i++)
        {
            var op = insts[i].opcode;
            if ((op == OpCodes.Br || op == OpCodes.Br_S || op == OpCodes.Leave || op == OpCodes.Leave_S)
                && insts[i].operand is Label target
                && labelToIndex.TryGetValue(target, out var targetIdx)
                && targetIdx > moveNextIdx)
            {
                return true;
            }
        }
        return false;
    }

    private bool TryVerifySingleCardEnchantHelper(Type relicType, MethodInfo helper, out Type? enchantmentType, out string? amount)
    {
        enchantmentType = null;
        amount = null;
        if (helper.GetParameters() is not [{ Name: var paramName }])
            return false;
        var body = Body(helper);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return false;
        var enchCalls = body.Calls
            .Where(s => s.Call.Method.DeclaringType == typeof(CardCmd) && s.Call.Method.Name == nameof(CardCmd.Enchant) && s.Call.Method.IsGenericMethod)
            .ToArray();
        if (enchCalls.Length != 1)
            return false;
        if (body.Calls.Any(s => !IsPureEnchantCall(relicType, s.Call.Method)))
            return false;
        var ec = enchCalls[0].Call;
        var et = ec.Method.GetGenericArguments()[0];
        if (!typeof(EnchantmentModel).IsAssignableFrom(et) || ec.Arguments.Length < 2)
            return false;
        if (ValueText(ec.Arguments[1]) is not { } amt)
            return false;
        if (body.Returns is not [{ Conditions.Length: 0, Value: Call { Method.Name: "CloneCard", Arguments: [Input { Name: var clonedParam }] } retClone }]
            || clonedParam != paramName
            || retClone.Method.DeclaringType is not { } cloneDecl || !typeof(ICardScope).IsAssignableFrom(cloneDecl)
            || !ReferenceEquals(ec.Arguments[0], retClone))
            return false;
        enchantmentType = et;
        amount = amt;
        return true;
    }

    private bool MentionsCanEnchantFilter(Value expr, NativeRuleBody body)
    {
        if (expr is Call { Method.Name: "ToList", Arguments: [var inner] })
            expr = inner;
        if (expr is Call { Method.Name: nameof(Enumerable.Where), Arguments: [_, Call { Method: ConstructorInfo, Arguments: [_, Constant { Data: MethodInfo pred }] }] })
        {
            var pb = Body(pred);
            return !pb.Incomplete && pb.Calls.Any(s => s.Call.Method.Name == nameof(EnchantmentModel.CanEnchant));
        }
        return false;
    }

    private static bool IsCanEnchantCheckForType(Value expr, Type enchantmentType)
        => expr is Call { Method.Name: nameof(EnchantmentModel.CanEnchant), Receiver: Call { Method: { Name: "Enchantment", IsGenericMethod: true } em } }
            && em.DeclaringType == typeof(ModelDb)
            && em.GetGenericArguments() is [var et]
            && et == enchantmentType;

    private static bool IsCompilerGeneratedClosureField(FieldInfo field)
        => field.DeclaringType is { } dt
            && dt.IsDefined(typeof(System.Runtime.CompilerServices.CompilerGeneratedAttribute), inherit: false)
            && dt.Name.Contains("DisplayClass", StringComparison.Ordinal);

    private bool IsPureEnchantCall(Type relicType, MethodBase method)
    {
        if (IsPureReadCall(method))
            return true;
        var dt = method.DeclaringType;
        var name = method.Name;
        if (dt == typeof(CardCmd) && name == nameof(CardCmd.Enchant))
            return true;
        if (dt == typeof(CardCreationResult) && name is nameof(CardCreationResult.ModifyCard) or "get_Card")
            return true;
        if (dt == typeof(CardCreationOptions) && name == "get_Flags")
            return true;
        if (dt == typeof(ModelDb) && name == nameof(ModelDb.Enchantment))
            return true;
        if (dt is not null && typeof(EnchantmentModel).IsAssignableFrom(dt) && name == nameof(EnchantmentModel.CanEnchant))
            return true;
        if (dt is not null && typeof(ICardScope).IsAssignableFrom(dt) && name == nameof(ICardScope.CloneCard))
            return true;
        if (dt == typeof(Enumerable) && name is nameof(Enumerable.Where) or nameof(Enumerable.ToList))
            return true;
        if (dt?.Name == "Rng" && name == "NextItem")
            return true;
        if (dt?.Name == "PlayerRngSet" && name == "get_Rewards")
            return true;
        if (dt == relicType && name is "get_IsUsed" or "get_IsUsedUp")
            return true;
        if (dt?.Namespace is "System.Collections" or "System.Collections.Generic"
            && name is "GetEnumerator" or "MoveNext" or "get_Current" or "get_Count" or "Dispose")
            return true;
        if (dt == typeof(IDisposable) && name == nameof(IDisposable.Dispose))
            return true;
        if (method is ConstructorInfo && dt is not null
            && (typeof(Delegate).IsAssignableFrom(dt) || dt.DeclaringType == relicType))
            return true;
        return false;
    }

    private bool SetsOneTimeUsedFlag(Type relicType, MethodInfo method)
    {
        var body = Body(method);
        if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0)
            return false;
        var sawFlagSet = false;
        foreach (var step in body.Calls)
        {
            var m = step.Call.Method;
            if (m.DeclaringType == typeof(Task) && m.Name == "get_CompletedTask")
                continue;
            if (m is MethodInfo mi && mi.Name == "Flash" && !mi.IsVirtual
                && (mi.DeclaringType == typeof(RelicModel) || mi.DeclaringType == typeof(AbstractModel)))
                continue;
            if (m.DeclaringType == relicType && m.Name is "get_IsUsed" or "get_IsUsedUp" && IsPureSelfGetter(relicType, m))
                continue;
            if (m.DeclaringType == relicType && m.Name == "set_IsUsed"
                && step.Call.Arguments is [Constant { Data: 1 or true }]
                && IsSimpleBoolFlagSetter(relicType, m))
            {
                sawFlagSet = true;
                continue;
            }
            return false;
        }
        return sawFlagSet;
    }
}
