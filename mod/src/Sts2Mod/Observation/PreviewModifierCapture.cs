using HarmonyLib;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Hooks;
using MegaCrit.Sts2.Core.Localization.DynamicVars;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Models.Relics;

namespace Sts2Mod.Observation;

/// <summary>Observe the modifier lists discarded by the native preview. Never rerun combat hooks.</summary>
[HarmonyPatch]
internal sealed class PreviewModifierCapture(CardModel card, Creature? target)
{
    // Rendering is synchronous. A nested render must not contribute to its caller.
    [ThreadStatic] private static PreviewModifierCapture? _active;

    private int _damageCalls;
    private int _poisonCalls;
    public string? DamageSource { get; private set; }
    public (Creature Dealer, decimal Damage)? DamageInput { get; private set; }
    public string? PoisonSource { get; private set; }

    public static PreviewModifierCapture? Update(
        CardModel card, Creature? target, CardPreviewMode mode, DynamicVarSet variables, bool capture)
    {
        var previous = _active;
        var current = capture ? new PreviewModifierCapture(card, target) : null;
        try
        {
            _active = current;
            card.UpdateDynamicVarPreview(mode, target, variables);
            return current;
        }
        finally
        {
            _active = previous;
        }
    }

    private bool Matches(CardModel? source, Creature? recipient) =>
        ReferenceEquals(card, source) && ReferenceEquals(target, recipient);

    // A second hook of the same kind makes the originating variable ambiguous.
    [HarmonyPostfix, HarmonyPatch(typeof(Hook), nameof(Hook.ModifyDamage))]
    private static void ObserveDamage(CardModel? cardSource, Creature? target, Creature? dealer, decimal damage,
        IEnumerable<AbstractModel> modifiers)
    {
        if (_active is not { } scope || !scope.Matches(cardSource, target))
            return;
        var unique = ++scope._damageCalls == 1;
        scope.DamageInput = unique && dealer is not null ? (dealer, damage) : null;
        scope.DamageSource = unique && modifiers is List<AbstractModel> list
            ? list.Find(model => model is AimPower)?.Id.ToString()
            : null;
    }

    [HarmonyPostfix, HarmonyPatch(typeof(Hook), nameof(Hook.ModifyPowerAmountGiven))]
    private static void ObservePower(PowerModel power, CardModel? cardSource, Creature? target, IEnumerable<AbstractModel> modifiers)
    {
        if (_active is not { } scope || power is not PoisonPower || !scope.Matches(cardSource, target))
            return;
        scope.PoisonSource = ++scope._poisonCalls == 1 && modifiers is List<AbstractModel> list
            ? list.Find(model => model is SneckoSkull)?.Id.ToString()
            : null;
    }
}
