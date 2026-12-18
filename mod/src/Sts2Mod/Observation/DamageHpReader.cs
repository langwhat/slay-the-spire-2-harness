using System.Collections.Concurrent;
using System.Reflection;
using System.Reflection.Emit;
using HarmonyLib;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Localization.DynamicVars;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Monsters;
using Sts2Mod.Core.Observation;

namespace Sts2Mod.Observation;

/// <summary>Identify the HP input to a live calculated attack without invoking its multiplier again.</summary>
internal static class DamageHpReader
{
    private static readonly FieldInfo? Multiplier =
        typeof(CalculatedVar).GetField("_multiplierCalc", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly MethodInfo CurrentHp = typeof(Creature).GetProperty(nameof(Creature.CurrentHp))!.GetMethod!;
    private static readonly MethodInfo MaxHp = typeof(Creature).GetProperty(nameof(Creature.MaxHp))!.GetMethod!;
    private static readonly MethodInfo Alive = typeof(Creature).GetProperty(nameof(Creature.IsAlive))!.GetMethod!;
    private static readonly MethodInfo Owner = typeof(CardModel).GetProperty(nameof(CardModel.Owner))!.GetMethod!;
    private static readonly MethodInfo Pet = typeof(Player).GetProperty(nameof(Player.Osty))!.GetMethod!;

    // Only the original method body is immutable. Patches and combat values are checked on every read.
    private static readonly ConcurrentDictionary<MethodInfo, MethodInfo?> HpGetters = new();

    private static readonly MethodBase[] LookupMethods =
    [
        typeof(DynamicVarSet).GetMethod(nameof(DynamicVarSet.TryGetValue))!,
    ];

    private static readonly MethodBase[] CalculationMethods =
    [
        Owner, Pet, Alive, CurrentHp,
        typeof(Creature).GetProperty(nameof(Creature.Monster))!.GetMethod!,
        typeof(CalculatedVar).GetMethod(nameof(CalculatedVar.Calculate))!,
        typeof(CalculatedDamageVar).GetMethod(nameof(CalculatedDamageVar.UpdateCardPreview))!,
        typeof(CalculatedDamageVar).GetProperty(nameof(CalculatedDamageVar.IsFromOsty))!.GetMethod!,
        typeof(DynamicVar).GetProperty(nameof(DynamicVar.BaseValue))!.GetMethod!,
        typeof(DynamicVar).GetProperty(nameof(DynamicVar.PreviewValue))!.GetMethod!,
        typeof(DynamicVar).GetProperty(nameof(DynamicVar.Name))!.GetMethod!,
    ];

    internal static (CalculatedDamageVar Variable, DamageHpSource Source)? Read(
        DynamicVarSet vars, Creature dealer, decimal damage)
    {
        if (MechanismCompatibility.FindExternalHarmonyPatchOwners(LookupMethods).Count != 0
            || !vars.TryGetValue(CalculatedDamageVar.defaultName, out var value)
            || value.GetType() != typeof(CalculatedDamageVar)
            || Multiplier?.GetValue(value) is not Func<CardModel, Creature?, decimal> multiplier
            || multiplier.GetInvocationList().Length != 1
            || multiplier.Method.Module != typeof(CardModel).Module)
            return null;

        var getter = HpGetters.GetOrAdd(multiplier.Method, FindHpGetter);
        if (getter is null || MechanismCompatibility.FindExternalHarmonyPatchOwners(
                [.. CalculationMethods, multiplier.Method, getter]).Count != 0)
            return null;

        var variable = (CalculatedDamageVar)value;
        if (!variable.IsFromOsty || dealer.Monster is not Osty || !dealer.IsAlive
            || !vars.TryGetValue(CalculationBaseVar.defaultName, out var basis)
            || !vars.TryGetValue(ExtraDamageVar.defaultName, out var extra)
            || basis.GetType() != typeof(CalculationBaseVar) || extra.GetType() != typeof(ExtraDamageVar))
            return null;

        // Hook.ModifyDamage receives the calculated value before target modifiers and rounding.
        var (stat, hp) = getter == CurrentHp
            ? (DamageHpStat.CurrentHp, dealer.CurrentHp)
            : (DamageHpStat.MaxHp, dealer.MaxHp);
        if (hp <= 0 || extra.BaseValue != 1m || damage != basis.BaseValue + hp)
            return null;
        return (variable, new DamageHpSource("MONSTER.OSTY", stat, hp));
    }

    private static MethodInfo? FindHpGetter(MethodInfo method)
    {
        // Match the complete native multiplier: osty != null && osty.IsAlive ? osty.<hp> : 0.
        // Comparing numbers alone would misidentify the input whenever Osty is at full health.
        if (method.IsStatic || method.GetMethodBody()?.ExceptionHandlingClauses.Count != 0)
            return null;
        var il = NativeRuleBody.ReadOriginalInstructions(method);
        bool Jumps(int from, OpCode op, int to) =>
            il[from].opcode == op && il[from].operand is Label label && il[to].labels.Contains(label);

        if (il.Count != 15 || il[0].opcode != OpCodes.Ldarg_1 || !il[1].Calls(Owner) || !il[2].Calls(Pet)
            || il[3].opcode != OpCodes.Stloc_0 || il[4].opcode != OpCodes.Ldloc_0
            || !Jumps(5, OpCodes.Brfalse_S, 9) || il[6].opcode != OpCodes.Ldloc_0 || !il[7].Calls(Alive)
            || !Jumps(8, OpCodes.Brtrue_S, 11) || il[9].opcode != OpCodes.Ldc_I4_0
            || !Jumps(10, OpCodes.Br_S, 13) || il[11].opcode != OpCodes.Ldloc_0
            || !il[13].Calls(typeof(decimal).GetMethod("op_Implicit", [typeof(int)])!)
            || il[14].opcode != OpCodes.Ret)
            return null;
        return il[12].Calls(CurrentHp) ? CurrentHp : il[12].Calls(MaxHp) ? MaxHp : null;
    }
}
