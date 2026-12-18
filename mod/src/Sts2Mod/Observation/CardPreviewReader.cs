using System.Collections.Immutable;
using System.Reflection;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Entities.Enchantments;
using MegaCrit.Sts2.Core.Hooks;
using MegaCrit.Sts2.Core.Localization;
using MegaCrit.Sts2.Core.Localization.DynamicVars;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.TextEffects;
using Sts2Mod.Core.Observation;

namespace Sts2Mod.Observation;

/// <summary>
/// Renders native card facts, target-specific descriptions, and upgrade previews on the game thread
/// while isolating temporary dynamic-variable preview mutations from the live card instance.
/// </summary>
internal static class CardPreviewReader
{
    private static readonly FieldInfo CardVarsField =
        typeof(CardModel).GetField("_dynamicVars", BindingFlags.Instance | BindingFlags.NonPublic)
        ?? throw new MissingFieldException(nameof(CardModel), "_dynamicVars");

    private static readonly FieldInfo EnchantmentVarsField =
        typeof(EnchantmentModel).GetField("_dynamicVars", BindingFlags.Instance | BindingFlags.NonPublic)
        ?? throw new MissingFieldException(nameof(EnchantmentModel), "_dynamicVars");

    internal sealed record RenderedCard(
        CardEntry Entry,
        string? Text,
        CardModifierDescriptions ModifierDescriptions);

    public static RenderedCard ReadLiveCard(
        CardModel card,
        PileType pile,
        bool? playable = null,
        Creature? target = null,
        bool? needsTarget = null,
        bool? blockedByNoRetrievedArrow = null) =>
        ReadCore(
            card,
            pile,
            unpowered: false,
            previewMode: CardPreviewMode.Normal,
            target: target,
            definition: false,
            playable: playable,
            needsTarget: needsTarget,
            blockedByNoRetrievedArrow: blockedByNoRetrievedArrow);

    public static RenderedCard WithTargetPreviews(
        RenderedCard rendered,
        IEnumerable<(Creature Target, RenderedCard Render)> targets,
        Func<Creature, string> getRef,
        bool differential)
    {
        var common = rendered.Entry.EnchantmentPreview;
        var global = rendered.Entry.GlobalPreview;
        var builder = ImmutableArray.CreateBuilder<TargetTextPreview>();
        foreach (var (target, targetRender) in targets)
        {
            // Equal text may still have different sources. Check before suppressing duplicates.
            if (targetRender.Entry.EnchantmentPreview != common)
                common = null;
            if (targetRender.Entry.GlobalPreview != global)
                global = null;
            var text = targetRender.Text ?? "";
            if (!differential || !string.Equals(text, rendered.Text ?? "", StringComparison.Ordinal))
                builder.Add(new TargetTextPreview(getRef(target), text));
        }
        return rendered with
        {
            Entry = rendered.Entry with
            {
                Previews = differential && builder.Count == 0 ? null : builder.ToImmutable(),
                EnchantmentPreview = common,
                GlobalPreview = global,
            },
        };
    }

    private static readonly MethodBase[] PreviewMethods =
    [
        .. typeof(CardModel).GetMethods(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
            .Where(m => m.Name is nameof(CardModel.GetDescriptionForPile) or nameof(CardModel.UpdateDynamicVarPreview)),
        typeof(EnchantmentModel).GetProperty(nameof(EnchantmentModel.DynamicExtraCardText))!.GetMethod!,
    ];

    // Global previews recompute damage from BaseValue, applying the enchantment again internally.
    private static readonly MethodBase[] DamageMethods =
    [
        typeof(DamageVar).GetMethod(nameof(DamageVar.UpdateCardPreview))!,
        typeof(Hook).GetMethod(nameof(Hook.ModifyDamage))!,
        typeof(CreatureCmd).GetMethod(nameof(CreatureCmd.GetDamageResultsPreview))!,
    ];

    private static readonly MethodBase[] PoisonMethods =
    [
        typeof(PowerVar<PoisonPower>).GetMethod(nameof(PowerVar<PoisonPower>.UpdateCardPreview))!,
        typeof(Hook).GetMethod(nameof(Hook.ModifyPowerAmountGiven))!,
    ];

    private static readonly MethodBase[] FormattingMethods =
    [
        typeof(CardModel).GetProperty(nameof(CardModel.Description))!.GetMethod!,
        typeof(LocString).GetMethod(nameof(LocString.GetRawText))!,
        typeof(LocManager).GetMethod(nameof(LocManager.GetTable))!,
        typeof(LocTable).GetMethod(nameof(LocTable.GetRawText))!,
        typeof(DynamicVar).GetMethod(nameof(DynamicVar.ToHighlightedString))!,
        typeof(StsTextUtilities).GetMethod(nameof(StsTextUtilities.HighlightChangeText))!,
    ];

    private static (EnchantmentPreview? Enchantment, GlobalPreview? Global) ReadPreviewSources(
        PreviewModifierCapture? capture, CardModel card, EnchantmentModel? enchantment, DynamicVarSet preview, string text)
    {
        if (enchantment is not null && (enchantment.GetType().Assembly != typeof(EnchantmentModel).Assembly
            || enchantment.Status != EnchantmentStatus.Normal))
            enchantment = null;
        var hp = capture?.DamageInput is { } input
            ? DamageHpReader.Read(preview, input.Dealer, input.Damage)
            : null;
        if ((enchantment is null && capture?.DamageSource is null && capture?.PoisonSource is null && hp is null)
            || card.IsEnchantmentPreview || card.GetType().Assembly != typeof(CardModel).Assembly
            || MechanismCompatibility.FindExternalHarmonyPatchOwners(PreviewMethods).Count != 0)
            return default;

        // Native rendering wraps appended fragments before the observation strips markup.
        var extra = enchantment is not null && card.Affliction is null && HasUniqueExtraText(text)
            && MechanismCompatibility.FindExternalHarmonyPatchOwners(
                [enchantment.GetType().GetProperty(nameof(EnchantmentModel.HasExtraCardText))!.GetMethod!]).Count == 0
            && enchantment.HasExtraCardText;

        // Attribution must not invoke an external formatter a second time after native rendering.
        string? template = null;
        bool Visible(DynamicVar variable, MethodBase[] methods)
        {
            if (MechanismCompatibility.FindExternalHarmonyPatchOwners(methods).Count != 0
                || MechanismCompatibility.FindExternalHarmonyPatchOwners(FormattingMethods).Count != 0)
                return false;
            template ??= card.Description.GetRawText();
            return HasUnconditionalVariable(template, variable.Name)
                && text.Contains(variable.ToHighlightedString(false), StringComparison.Ordinal);
        }

        // ClearPreview resets EnchantedValue to BaseValue on the clone. PreviewValue also
        // includes global/target modifiers and cannot establish the enchantment's contribution.
        var damageVar = preview.TryGetValue("Damage", out var variable) && variable.GetType() == typeof(DamageVar)
            ? variable : null;
        var enchantedDamage = damageVar is not null && enchantment is not null && damageVar.EnchantedValue != damageVar.BaseValue
            && MechanismCompatibility.FindExternalHarmonyPatchOwners([
                enchantment.GetType().GetMethod(nameof(EnchantmentModel.EnchantDamageAdditive))!,
                enchantment.GetType().GetMethod(nameof(EnchantmentModel.EnchantDamageMultiplicative))!,
            ]).Count == 0;
        var visibleDamage = damageVar is not null && (enchantedDamage || capture?.DamageSource is not null)
            && Visible(damageVar, DamageMethods);
        enchantedDamage &= visibleDamage;
        var damage = visibleDamage ? capture?.DamageSource : null;
        var hpSource = hp is { } scaled && Visible(scaled.Variable, DamageMethods) ? scaled.Source : null;
        var poison = capture?.PoisonSource is not null && preview.TryGetValue(nameof(PoisonPower), out var power)
            && power.GetType() == typeof(PowerVar<PoisonPower>) && Visible(power, PoisonMethods)
            ? capture.PoisonSource : null;
        return (extra || enchantedDamage ? new EnchantmentPreview(extra, enchantedDamage) : null,
            damage is null && poison is null && hpSource is null ? null : new GlobalPreview(damage, poison, hpSource));
    }

    private static bool HasUniqueExtraText(string text)
    {
        const string open = "[purple]";
        const string close = "[/purple]";
        var start = text.IndexOf(open, StringComparison.Ordinal);
        var end = text.IndexOf(close, StringComparison.Ordinal);
        if (start <= 0 || text[start - 1] != '\n' || end <= start + open.Length
            || start != text.LastIndexOf(open, StringComparison.Ordinal)
            || end != text.LastIndexOf(close, StringComparison.Ordinal)
            || (end + close.Length < text.Length && text[end + close.Length] != '\n'))
            return false;

        var language = LocManager.Instance.Language;
        var fragment = SemanticText.Plain(text[(start + open.Length)..end], language);
        var plain = SemanticText.Plain(text, language);
        var index = plain.IndexOf(fragment, StringComparison.Ordinal);
        return !string.IsNullOrWhiteSpace(fragment) && index >= 0
            && index == plain.LastIndexOf(fragment, StringComparison.Ordinal);
    }

    private static bool HasUnconditionalVariable(string template, string name)
    {
        var index = template.IndexOf("{" + name + ":diff()}", StringComparison.Ordinal);
        if (index < 0)
            return false;
        var prefix = template.AsSpan(0, index);
        return prefix.Count('{') == prefix.Count('}');
    }

    public static CardDefinitionPreview ReadDefinitionPreview(CardModel card, bool definition = false)
    {
        var rendered = ReadCore(
            card,
            PileType.None,
            unpowered: definition,
            previewMode: CardPreviewMode.Normal,
            target: null,
            definition: definition);
        return new CardDefinitionPreview(rendered.Entry, rendered.Text);
    }

    public static CardDefinitionPreview ReadUpgradedPreview(CardModel card, bool definition = false)
    {
        var upgraded = (CardModel)card.MutableClone();
        upgraded.UpgradeInternal();
        upgraded.UpgradePreviewType = card.Pile?.IsCombatPile == true || card.CombatState is not null
            ? CardUpgradePreviewType.Combat
            : CardUpgradePreviewType.Deck;

        var rendered = ReadCore(
            upgraded,
            PileType.None,
            unpowered: definition,
            previewMode: CardPreviewMode.Upgrade,
            target: null,
            definition: definition);
        return new CardDefinitionPreview(rendered.Entry, rendered.Text);
    }

    private static RenderedCard ReadCore(
        CardModel card,
        PileType pile,
        bool unpowered,
        CardPreviewMode previewMode,
        Creature? target,
        bool definition,
        bool? playable = null,
        bool? needsTarget = null,
        bool? blockedByNoRetrievedArrow = null)
    {
        var originalVars = card.DynamicVars;
        var enchantment = card.Enchantment;
        var originalEnchantmentVars = enchantment?.DynamicVars;
        var preview = originalVars.Clone(card);
        var enchantmentPreview = originalEnchantmentVars?.Clone(enchantment!);
        preview.ClearPreview();
        enchantmentPreview?.ClearPreview();

        try
        {
            CardVarsField.SetValue(card, preview);
            if (enchantment is not null)
                EnchantmentVarsField.SetValue(enchantment, enchantmentPreview);

            PreviewModifierCapture? capture = null;
            if (!unpowered)
            {
                capture = PreviewModifierCapture.Update(card, target, previewMode, preview,
                    pile == PileType.Hand && blockedByNoRetrievedArrow != true && !card.IsEnchantmentPreview
                    && card.GetType().Assembly == typeof(CardModel).Assembly);
                if (enchantmentPreview is not null)
                    card.UpdateDynamicVarPreview(previewMode, target, enchantmentPreview);
            }

            var text = previewMode == CardPreviewMode.Upgrade
                ? card.GetDescriptionForUpgradePreview()
                : card.GetDescriptionForPile(pile, target);

            var displayEnergy = definition
                ? card.EnergyCost.GetWithModifiers(CostModifiers.Local)
                : card.EnergyCost.GetWithModifiers(CostModifiers.All);
            var localEnergy = card.EnergyCost.GetWithModifiers(CostModifiers.Local);
            var localStar = card.CurrentStarCost;
            var starCost = definition ? localStar : card.GetStarCostWithModifiers();
            var costsX = card.EnergyCost.CostsX;
            var starCostsX = card.HasStarCostX;

            var keywords = card.Keywords
                .Where(keyword => keyword != CardKeyword.None)
                .Select(keyword => keyword.ToString().ToLowerInvariant())
                .Order(StringComparer.Ordinal)
                .ToImmutableArray();

            var localKeywords = card.GetKeywordsWithSources(KeywordSources.Local)
                .Where(keyword => keyword != CardKeyword.None)
                .Select(keyword => keyword.ToString().ToLowerInvariant())
                .Order(StringComparer.Ordinal)
                .ToImmutableArray();

            var enchantmentModifier = enchantment is null
                ? null
                : new CardModifier(
                    enchantment.Id.ToString(),
                    enchantment.Title.GetFormattedText(),
                    enchantment.Amount)
                {
                    Status = enchantment.Status.ToString().ToLowerInvariant(),
                };

            var affliction = card.Affliction;
            var afflictionModifier = affliction is null
                ? null
                : new CardModifier(
                    affliction.Id.ToString(),
                    affliction.Title.GetFormattedText(),
                    affliction.Amount);

            var cost = new ResourceCosts(
                ResourceCost.FromNative(displayEnergy, costsX),
                ResourceCost.FromNative(starCost, starCostsX));

            var localCost = new ResourceCosts(
                ResourceCost.FromNative(localEnergy, costsX),
                ResourceCost.FromNative(localStar, starCostsX));

            var costWithoutGlobalEffects = localCost != cost
                ? localCost
                : null;

            var sources = pile == PileType.Hand
                ? ReadPreviewSources(capture, card, enchantment, preview, text)
                : default;
            var entry = new CardEntry(
                card.Id.ToString(),
                card.Title,
                card.CurrentUpgradeLevel,
                card.Type.ToString().ToLowerInvariant(),
                card.Pool.Id.ToString(),
                card.Rarity.ToString().ToLowerInvariant(),
                card.IsUpgradable,
                card.IsRemovable,
                keywords,
                card.ShouldRetainThisTurn,
                card.ExhaustOnNextPlay,
                card.HasTurnEndInHandEffect,
                enchantmentModifier,
                afflictionModifier,
                cost)
            {
                LocalKeywords = localKeywords,
                CostWithoutGlobalEffects = costWithoutGlobalEffects,
                IsSlyThisTurn = card.IsSlyThisTurn ? true : null,
                Playable = playable,
                NeedsTarget = needsTarget,
                BlockedByNoRetrievedArrow = blockedByNoRetrievedArrow,
                GlobalPreview = sources.Global,
                EnchantmentPreview = sources.Enchantment,
            };

            return new RenderedCard(
                entry,
                text,
                new CardModifierDescriptions(
                    enchantment?.DynamicDescription.GetFormattedText(),
                    affliction?.DynamicDescription.GetFormattedText()));
        }
        finally
        {
            CardVarsField.SetValue(card, originalVars);
            if (enchantment is not null)
                EnchantmentVarsField.SetValue(enchantment, originalEnchantmentVars);
        }
    }
}
