using System.Reflection;
using System.Text;
using HarmonyLib;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Entities.Powers;
using MegaCrit.Sts2.Core.Entities.Relics;
using MegaCrit.Sts2.Core.Events;
using MegaCrit.Sts2.Core.GameActions.Multiplayer;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Models.Relics;
using MegaCrit.Sts2.Core.MonsterMoves.Intents;
using MegaCrit.Sts2.Core.MonsterMoves.MonsterMoveStateMachine;
using MegaCrit.Sts2.Core.ValueProps;
using Sts2Mod.Core.Observation;
using Sts2Mod.Observation;
using Xunit;

namespace Sts2Mod.Native.Tests;

public sealed class MechanismCompatibilityTests : IDisposable
{
    private readonly IDisposable _compatScope;

    public MechanismCompatibilityTests()
    {
        NativeTestBootstrap.EnsureModelDb();
        _compatScope = MechanismCompatibility.OverrideForTesting(true);
    }

    public void Dispose() => _compatScope.Dispose();

    [Fact]
    public void VanillaSnapshot_CapturesAllCanonicalModelsWhenRequested()
    {
        var dumpPath = Environment.GetEnvironmentVariable("STS2_DUMP_MECHANISM_SNAPSHOT");
        if (string.IsNullOrWhiteSpace(dumpPath))
            return;

        var lines = new List<string>();
        static string Esc(string? s) => s is null ? "<null>" : s.Replace("\\", "\\\\").Replace("\r", "").Replace("\n", "\\n").Replace("\t", "\\t");

        foreach (var power in ModelDb.All.OfType<PowerModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            var (text, gaps) = PowerMechanismReader.Describe(power.GetType(), includeMultiplayerScale: true);
            var read = PowerMechanismReader.Read(power.GetType(), "eng", includeMultiplayerScale: true);
            lines.Add($"POWER\t{power.Id}\t{Esc(read)}\t{Esc(text)}\t{string.Join(",", gaps.Order(StringComparer.Ordinal))}");
        }

        foreach (var relic in ModelDb.All.OfType<RelicModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            var read = RelicMechanismReader.Read(relic, "eng");
            var (text, gaps) = RelicMechanismReader.Describe(relic.GetType());
            lines.Add($"RELIC\t{relic.Id}\t{Esc(read)}\t{Esc(text)}\t{string.Join(",", gaps.Order(StringComparer.Ordinal))}");
        }

        foreach (var card in ModelDb.All.OfType<CardModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            var read = ItemMechanismReader.ReadCard(card, "eng");
            lines.Add($"CARD\t{card.Id}\t{Esc(read)}\t\t");
        }

        foreach (var potion in ModelDb.All.OfType<PotionModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            var read = ItemMechanismReader.ReadPotion(potion, "eng");
            lines.Add($"POTION\t{potion.Id}\t{Esc(read)}\t\t");
        }

        foreach (var enchantment in ModelDb.All.OfType<EnchantmentModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            var read = ModifierMechanismReader.ReadEnchantment(enchantment, "eng");
            var (text, gaps) = ModifierMechanismReader.DescribeEnchantmentWithGaps(enchantment.GetType());
            lines.Add($"ENCHANTMENT\t{enchantment.Id}\t{Esc(read)}\t{Esc(text)}\t{string.Join(",", gaps.Order(StringComparer.Ordinal))}");
        }

        foreach (var affliction in ModelDb.All.OfType<AfflictionModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            var read = ModifierMechanismReader.ReadAffliction(affliction, "eng");
            var (text, gaps) = ModifierMechanismReader.DescribeAfflictionWithGaps(affliction.GetType());
            lines.Add($"AFFLICTION\t{affliction.Id}\t{Esc(read)}\t{Esc(text)}\t{string.Join(",", gaps.Order(StringComparer.Ordinal))}");
        }

        foreach (var orb in ModelDb.All.OfType<OrbModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            var read = ModifierMechanismReader.ReadOrb(orb, "eng");
            var (text, gaps) = ModifierMechanismReader.DescribeOrbWithGaps(orb.GetType());
            lines.Add($"ORB\t{orb.Id}\t{Esc(read)}\t{Esc(text)}\t{string.Join(",", gaps.Order(StringComparer.Ordinal))}");
        }

        foreach (var monster in ModelDb.All.OfType<MonsterModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            try
            {
                var mutable = (MonsterModel)monster.ToMutable();
                mutable.SetUpForCombat();
                var (text, gaps) = EnemyMechanismReader.Describe(mutable);
                lines.Add($"MONSTER\t{monster.Id}\t{Esc(text)}\t\t{string.Join(",", gaps.Order(StringComparer.Ordinal))}");
            }
            catch (Exception ex)
            {
                lines.Add($"MONSTER\t{monster.Id}\t<err:{Esc(ex.GetType().Name)}>\t\t");
            }
        }

        foreach (var ev in ModelDb.All.OfType<EventModel>().Where(m => !m.IsMock).OrderBy(m => m.Id.ToString(), StringComparer.Ordinal))
        {
            try
            {
                var (text, gaps) = EventMechanismReader.DescribeEventTypeForProbe(ev.GetType());
                lines.Add($"EVENT\t{ev.Id}\t{Esc(text)}\t\t{string.Join(",", gaps.Order(StringComparer.Ordinal))}");
            }
            catch (Exception ex)
            {
                lines.Add($"EVENT\t{ev.Id}\t<err:{Esc(ex.GetType().Name)}>\t\t");
            }
        }

        Directory.CreateDirectory(Path.GetDirectoryName(dumpPath)!);
        File.WriteAllLines(dumpPath, lines, Encoding.UTF8);
    }

    [Fact]
    public void SoftModelTypeResolution_SkipsMissingTypesWithoutThrowingAndResolvesExistingOnes()
    {
        var resolved = MechanismCompatibility.ResolveModelTypeSet(
            [
                "MegaCrit.Sts2.Core.Models.Relics.Orichalcum",
                "MegaCrit.Sts2.Core.Models.Powers.ThornsPower",
                "MegaCrit.Sts2.Core.Models.Relics.NonExistentFutureRelic",
                "MegaCrit.Sts2.Core.Models.Achievements.RemovedAchievement",
            ],
            out var unresolved);

        Assert.Contains(typeof(Orichalcum), resolved);
        Assert.Contains(typeof(ThornsPower), resolved);
        Assert.Equal(2, resolved.Count);
        Assert.Equal<string>(
            [
                "MegaCrit.Sts2.Core.Models.Relics.NonExistentFutureRelic",
                "MegaCrit.Sts2.Core.Models.Achievements.RemovedAchievement",
            ],
            unresolved);
    }

    [Fact]
    public void HumanizeHookTiming_FormatsUnlistedHookNamesCleanly()
    {
        Assert.Equal("After gold gained", MechanismCompatibility.HumanizeHookTiming("AfterGoldGained"));
        Assert.Equal("Before card exhausted", MechanismCompatibility.HumanizeHookTiming("BeforeCardExhausted"));
        Assert.Equal("Modify rewards", MechanismCompatibility.HumanizeHookTiming("TryModifyRewards"));
        Assert.Equal("Modify gold gained", MechanismCompatibility.HumanizeHookTiming("ModifyGoldGained"));
        Assert.Equal("Whether force potion reward", MechanismCompatibility.HumanizeHookTiming("ShouldForcePotionReward"));
        Assert.Equal("On turn end in hand", MechanismCompatibility.HumanizeHookTiming("OnTurnEndInHand"));
    }

    [Fact]
    public void VanillaCompleteModels_ProduceIdenticalTextInCompatAndStrictModes()
    {
        var (compatThorns, compatCompleteness) = PowerMechanismReader.ReadWithCompleteness(typeof(ThornsPower), "eng");
        Assert.Equal(MechanismCompleteness.Complete, compatCompleteness);
        Assert.NotNull(compatThorns);

        var (compatOrichalcum, compatRelicComp) = RelicMechanismReader.ReadWithCompleteness(ModelDb.Relic<Orichalcum>(), "eng");
        Assert.Equal(MechanismCompleteness.Complete, compatRelicComp);
        Assert.NotNull(compatOrichalcum);

        using var _ = MechanismCompatibility.OverrideForTesting(false);
        var (strictThorns, strictCompleteness) = PowerMechanismReader.ReadWithCompleteness(typeof(ThornsPower), "eng");
        var (strictOrichalcum, strictRelicComp) = RelicMechanismReader.ReadWithCompleteness(ModelDb.Relic<Orichalcum>(), "eng");

        Assert.Equal(strictThorns, compatThorns);
        Assert.Equal(strictCompleteness, compatCompleteness);
        Assert.Equal(strictOrichalcum, compatOrichalcum);
        Assert.Equal(strictRelicComp, compatRelicComp);
    }

    [Fact]
    public void VanillaGappedRelicAndPower_ExtractPartialFallbackInCompatAndNullInStrict()
    {
        // MawBank has unresolved conditions/hooks (AfterRoomEntered/condition, AfterItemPurchased);
        // compat produces a Partial fallback while strict mode withholds it.
        var mawBank = ModelDb.Relic<MawBank>();
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (compatRelic, compatRelicComp) = RelicMechanismReader.ReadWithCompleteness(mawBank, "eng");
            Assert.Equal(MechanismCompleteness.Partial, compatRelicComp);
            Assert.NotNull(compatRelic);
            Assert.Contains("[approx]", compatRelic!, StringComparison.Ordinal);
            Assert.Contains("GainGold", compatRelic!, StringComparison.Ordinal);

            // CoveredPower has gaps on InterceptPower registration helpers; compat produces a Partial fallback
            // naming the unresolved calls so GameObserver preserves the native hover-tip alongside it.
            var (compatPower, compatPowerComp) = PowerMechanismReader.ReadWithCompleteness(typeof(CoveredPower), "eng");
            Assert.Equal(MechanismCompleteness.Partial, compatPowerComp);
            Assert.NotNull(compatPower);
            Assert.Contains("[approx]", compatPower!, StringComparison.Ordinal);
            Assert.Contains("AddCoveredCreature", compatPower!, StringComparison.Ordinal);

            // Synthetic gapped power calling CreatureCmd.Damage(..., ValueProp.Unpowered) preserves enum formatting
            // in the [approx] fallback while strict mode withholds it.
            var (compatUnpowered, compatUnpoweredComp) = PowerMechanismReader.ReadWithCompleteness(typeof(SyntheticGappedUnpoweredDamagePower), "eng");
            Assert.Equal(MechanismCompleteness.Partial, compatUnpoweredComp);
            Assert.NotNull(compatUnpowered);
            Assert.Contains("[approx]", compatUnpowered!, StringComparison.Ordinal);
            Assert.Contains("Unpowered", compatUnpowered!, StringComparison.Ordinal);
        }

        using (MechanismCompatibility.OverrideForTesting(false))
        {
            var (strictRelic, strictRelicComp) = RelicMechanismReader.ReadWithCompleteness(mawBank, "eng");
            var (strictPower, strictPowerComp) = PowerMechanismReader.ReadWithCompleteness(typeof(CoveredPower), "eng");
            var (strictUnpowered, strictUnpoweredComp) = PowerMechanismReader.ReadWithCompleteness(typeof(SyntheticGappedUnpoweredDamagePower), "eng");
            Assert.Null(strictRelic);
            Assert.Equal(MechanismCompleteness.Complete, strictRelicComp);
            Assert.Null(strictPower);
            Assert.Equal(MechanismCompleteness.Complete, strictPowerComp);
            Assert.Null(strictUnpowered);
            Assert.Equal(MechanismCompleteness.Complete, strictUnpoweredComp);
        }
    }

    private sealed class SyntheticGappedUnpoweredDamagePower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override async Task AfterDeath(
            PlayerChoiceContext choiceContext,
            Creature creature,
            CardModel? source,
            bool wasRemovalPrevented,
            float deathAnimLength)
        {
            if (creature == Owner && !wasRemovalPrevented)
            {
                var target = CombatState.PlayerCreatures.First(c => c.CurrentHp % 2 == 1);
                await CreatureCmd.Damage(choiceContext, target, Amount, ValueProp.Unpowered, null, null);
            }
        }
    }

    [Fact]
    public void ThirdPartyModDeclarations_SupportDuckTypedAttributePropertyAndLanguageMethod()
    {
        var (attrText, attrComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModAttributeDeclaredPower), "eng");
        Assert.Equal("Custom mod power rule via attribute.", attrText);
        Assert.Equal(MechanismCompleteness.Complete, attrComp);
        Assert.True(PowerMechanismReader.IsStandaloneReadable(typeof(ModAttributeDeclaredPower)));

        var (enText, enComp) = RelicMechanismReader.ReadWithCompleteness(new ModLanguageDeclaredRelic(), "eng");
        var (zhText, zhComp) = RelicMechanismReader.ReadWithCompleteness(new ModLanguageDeclaredRelic(), "zhs");
        Assert.Equal("English mod relic rule.", enText);
        Assert.Equal("Localized mod relic rule (zhs).", zhText);
        Assert.Equal(MechanismCompleteness.Complete, enComp);
        Assert.Equal(MechanismCompleteness.Complete, zhComp);

        var (propText, propComp) = ItemMechanismReader.ReadCardWithCompleteness(new ModPropertyDeclaredCard(), "eng");
        Assert.Equal("Custom card mechanism from property.", propText);
        Assert.Equal(MechanismCompleteness.Complete, propComp);

        // Throwing method falls back to attribute instead of crashing.
        var (safeText, _) = PowerMechanismReader.ReadWithCompleteness(typeof(ModThrowingMethodDeclaredPower), "eng");
        Assert.Equal("Fallback attribute text.", safeText);

        using var _ = MechanismCompatibility.OverrideForTesting(false);
        Assert.Null(PowerMechanismReader.Read(typeof(ModAttributeDeclaredPower), "eng"));
    }

    [Fact]
    public void ThirdPartyModHelpersAndPresentation_InlineCleanlyAndTerminateOnCycles()
    {
        // Static utility helper + third-party VFX call + Console logging extract cleanly with 0 gaps.
        var (text, gaps) = PowerMechanismReader.Describe(typeof(ModHelperInlinedPower));
        Assert.Empty(gaps);
        Assert.NotNull(text);
        Assert.Contains("Block", text!, StringComparison.Ordinal);

        // Mutually recursive static helpers must terminate safely AND record a gap (never silently drop).
        var (cycleText, cycleGaps) = PowerMechanismReader.Describe(typeof(ModCyclicHelperPower));
        Assert.Null(cycleText);
        Assert.NotEmpty(cycleGaps);

        // Inherited non-virtual helper on a custom third-party base PowerModel inlines cleanly.
        var (inheritedText, inheritedGaps) = PowerMechanismReader.Describe(typeof(ModChildHelperPower));
        Assert.Empty(inheritedGaps);
        Assert.NotNull(inheritedText);
        Assert.Contains("Block", inheritedText!, StringComparison.Ordinal);

        // Un-inlinable third-party helper combined with a vanilla command must stay Partial (preserving hover tips),
        // never silently dropping the custom effect as Complete.
        var (mixedText, mixedComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModMixedUninlinablePower), "eng");
        Assert.Equal(MechanismCompleteness.Partial, mixedComp);
        Assert.NotNull(mixedText);
        Assert.Contains("Block", mixedText!, StringComparison.Ordinal);
        Assert.Contains("[approx", mixedText!, StringComparison.Ordinal);
        Assert.Contains("AnimalCompanionHelper.TriggerCompanionAttack", mixedText!, StringComparison.Ordinal);

        // Type whose name contains "Animation" but performs real gameplay mutation MUST NOT be skipped as presentation.
        var (animText, animComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModMisleadingAnimationNamePower), "eng");
        Assert.Equal(MechanismCompleteness.Partial, animComp);
        Assert.NotNull(animText);
        Assert.Contains("CombatAnimation.ApplyBonus", animText!, StringComparison.Ordinal);
    }

    [Fact]
    public void FallbackOutput_PreservesBranchGuardsDivergentMergeArgsAndCallReceivers()
    {
        // CoveredPower's fallback call is guarded (must NOT appear as unconditional).
        var (coveredText, coveredComp) = PowerMechanismReader.ReadWithCompleteness(typeof(CoveredPower), "eng");
        Assert.Equal(MechanismCompleteness.Partial, coveredComp);
        Assert.NotNull(coveredText);
        Assert.True(
            coveredText!.Contains("if ", StringComparison.Ordinal)
            || coveredText.Contains("conditional:", StringComparison.Ordinal),
            $"Expected branch guard or conditional marker in: {coveredText}");

        // Non-static fallback calls must retain their receiver (e.g. owner.LoseBlockInternal) and guard.
        var (branchText, branchComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModGuardedReceiverPower), "eng");
        Assert.Equal(MechanismCompleteness.Partial, branchComp);
        Assert.NotNull(branchText);
        Assert.Contains("if ", branchText!, StringComparison.Ordinal);
        Assert.Contains("owner.LoseBlockInternal", branchText!, StringComparison.Ordinal);

        // Two branches merging into the same IL call with divergent arguments (1 vs 9) must NOT be rendered unconditional.
        var (mergeText, mergeComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModDivergentMergeArgPower), "eng");
        Assert.Equal(MechanismCompleteness.Partial, mergeComp);
        Assert.NotNull(mergeText);
        var approxIdx = mergeText!.IndexOf("[approx", StringComparison.Ordinal);
        Assert.True(approxIdx >= 0, $"Expected [approx] in: {mergeText}");
        var approxPart = mergeText[approxIdx..];
        Assert.Contains("if ", approxPart, StringComparison.Ordinal);
        Assert.Contains("LoseBlockInternal(1)", approxPart, StringComparison.Ordinal);
        Assert.Contains("LoseBlockInternal(9)", approxPart, StringComparison.Ordinal);
        Assert.DoesNotContain("[approx] owner.LoseBlockInternal(", approxPart, StringComparison.Ordinal);

        // Input collection mutation (e.g. PaelsWing.TryModifyCardRewardAlternatives calling alternatives.Add) is surfaced in compat mode.
        var (wingText, wingComp) = RelicMechanismReader.ReadWithCompleteness(ModelDb.Relic<PaelsWing>(), "eng");
        Assert.Equal(MechanismCompleteness.Partial, wingComp);
        Assert.NotNull(wingText);
        Assert.Contains("alternatives.Add", wingText!, StringComparison.Ordinal);
    }

    [Fact]
    public void InstanceDeclarations_EvaluateLivePerInstanceWithoutCacheLeakage()
    {
        var relicA = new ModStatefulDeclaredRelic("State-A");
        var relicB = new ModStatefulDeclaredRelic("State-B");
        var (textA, _) = RelicMechanismReader.ReadWithCompleteness(relicA, "eng");
        var (textB, _) = RelicMechanismReader.ReadWithCompleteness(relicB, "eng");
        Assert.Equal("Stateful relic: State-A", textA);
        Assert.Equal("Stateful relic: State-B", textB);

        var cardA = new ModStatefulDeclaredCard("Card-1");
        var cardB = new ModStatefulDeclaredCard("Card-2");
        var (cTextA, _) = ItemMechanismReader.ReadCardWithCompleteness(cardA, "eng");
        var (cTextB, _) = ItemMechanismReader.ReadCardWithCompleteness(cardB, "eng");
        Assert.Equal("Stateful card: Card-1", cTextA);
        Assert.Equal("Stateful card: Card-2", cTextB);
    }

    [Fact]
    public void ExternalHarmonyPatches_DetectPrefixSkipResultOverrideEndTurnInvalidationAndHideHiddenEnemyMoves()
    {
        // 1. Bool Prefix + ref __result Postfix semantics.
        var patchHarmony = new Harmony("thirdparty.semantics.mod");
        var target = typeof(ModBoolPrefixTargetPower).GetMethod(
            nameof(ModBoolPrefixTargetPower.ModifyDamageAdditive),
            BindingFlags.Instance | BindingFlags.Public)!;
        var prefix = typeof(ExternalModPatchFixture).GetMethod(
            nameof(ExternalModPatchFixture.BoolSkipPrefix),
            BindingFlags.Static | BindingFlags.Public)!;
        var postfix = typeof(ExternalModPatchFixture).GetMethod(
            nameof(ExternalModPatchFixture.ResultOverridePostfix),
            BindingFlags.Static | BindingFlags.Public)!;
        lock (NativeRuleBody.IlReadGate)
            patchHarmony.Patch(target, prefix: new HarmonyMethod(prefix), postfix: new HarmonyMethod(postfix));
        try
        {
            var (text, comp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModBoolPrefixTargetPower), "eng");
            Assert.Equal(MechanismCompleteness.Partial, comp);
            Assert.NotNull(text);
            Assert.Contains("may skip original", text!, StringComparison.Ordinal);
            Assert.Contains("may modify result", text!, StringComparison.Ordinal);
        }
        finally
        {
            lock (NativeRuleBody.IlReadGate)
                patchHarmony.UnpatchAll("thirdparty.semantics.mod");
        }

        // 2. External Harmony patch on an audited end-turn hook is detected (without mutating vanilla Orichalcum)
        // and ExternalPatchInvalidatesBaseline prevents false deterministic lethal/survival in calculator.
        var auditedRelicHook = typeof(ModEndTurnAuditedRelic).GetMethod(
            nameof(ModEndTurnAuditedRelic.AfterSideTurnEnd),
            BindingFlags.Instance | BindingFlags.Public)!;
        var endTurnHarmony = new Harmony("thirdparty.endturn.mod");
        lock (NativeRuleBody.IlReadGate)
            endTurnHarmony.Patch(auditedRelicHook, prefix: new HarmonyMethod(prefix));
        try
        {
            var owners = MechanismCompatibility.FindExternalHarmonyPatchOwners(EndTurnHookRegistry.GetAuditedHookMethods(typeof(ModEndTurnAuditedRelic)));
            Assert.Contains("thirdparty.endturn.mod", owners);

            var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(
                PlayerHp: 5,
                PlayerMaxHp: 50,
                PlayerBlock: 0)
            {
                EnemyAttacks = [new EnemyAttackHit(10, 1)],
                UncertainFactors = ["external mod patch (thirdparty.endturn.mod) on end-of-turn hook: ModEndTurnAuditedRelic"],
                ExternalPatchInvalidatesBaseline = true,
            });
            Assert.Equal(EndTurnCertainty.Partial, preview.Certainty);
            Assert.Null(preview.Lethal);
        }
        finally
        {
            lock (NativeRuleBody.IlReadGate)
                endTurnHarmony.UnpatchAll("thirdparty.endturn.mod");
        }

        // 3. Hidden enemy move handler patched by external Harmony MUST NOT be leaked.
        var hiddenMonster = (ModHiddenMoveMonster)new ModHiddenMoveMonster().ToMutable();
        hiddenMonster.SetUpForCombat();
        var hiddenHandler = typeof(ModHiddenMoveMonster).GetMethod("SecretHiddenMove", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var hiddenHarmony = new Harmony("thirdparty.hiddenmove.mod");
        lock (NativeRuleBody.IlReadGate)
            hiddenHarmony.Patch(hiddenHandler, prefix: new HarmonyMethod(prefix));
        try
        {
            var inspectable = EnemyMechanismReader.CollectEnemyInspectableMethods(hiddenMonster, hiddenMonster.MoveStateMachine);
            Assert.DoesNotContain(hiddenHandler, inspectable);
            var (patchLines, hasPatches) = MechanismCompatibility.ReadExternalHarmonyPatches(inspectable);
            Assert.False(hasPatches);
            Assert.Empty(patchLines);
        }
        finally
        {
            lock (NativeRuleBody.IlReadGate)
                hiddenHarmony.UnpatchAll("thirdparty.hiddenmove.mod");
        }
    }

    [Fact]
    public void ThirdPartyModDeclarations_SupportInheritedAttributesPropertyHidingAndPowerInstance()
    {
        // Inherited [Sts2AgentMechanism] from a custom base class + `new` property hiding without AmbiguousMatchException.
        var (childAttrText, childAttrComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModInheritedDeclaredChildPower), "eng");
        Assert.Equal("Inherited base mod power rule.", childAttrText);
        Assert.Equal(MechanismCompleteness.Complete, childAttrComp);

        var (hiddenPropText, _) = RelicMechanismReader.ReadWithCompleteness(new ModHidingPropChildRelic(), "eng");
        Assert.Equal("Child hidden property rule.", hiddenPropText);

        // Live PowerModel instance enables instance GetAgentMechanismText(language).
        var livePower = new ModInstanceLanguagePower();
        var (instEn, instComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModInstanceLanguagePower), "eng", instance: livePower);
        var (instZh, _) = PowerMechanismReader.ReadWithCompleteness(typeof(ModInstanceLanguagePower), "zhs", instance: livePower);
        Assert.Equal("Instance power rule (eng).", instEn);
        Assert.Equal("Instance power rule (zhs).", instZh);
        Assert.Equal(MechanismCompleteness.Complete, instComp);
    }

    [Fact]
    public void LazyExternalHarmonyPatch_IsDetectedEvenAfterCacheWarmup()
    {
        // Warm cache BEFORE patching.
        var (beforeText, beforeComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModLazyPatchedPower), "eng");
        Assert.Equal(MechanismCompleteness.Complete, beforeComp);
        Assert.DoesNotContain("Mod patch", beforeText!, StringComparison.Ordinal);

        var externalHarmony = new Harmony("thirdparty.lazy.mod");
        var target = typeof(ModLazyPatchedPower).GetMethod(
            nameof(ModLazyPatchedPower.AfterPlayerTurnStart),
            BindingFlags.Instance | BindingFlags.Public)!;
        var postfix = typeof(ExternalModPatchFixture).GetMethod(
            nameof(ExternalModPatchFixture.GrantExtraStrengthPostfix),
            BindingFlags.Static | BindingFlags.Public)!;
        lock (NativeRuleBody.IlReadGate)
            externalHarmony.Patch(target, postfix: new HarmonyMethod(postfix));
        try
        {
            var (afterText, afterComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModLazyPatchedPower), "eng");
            Assert.Equal(MechanismCompleteness.Partial, afterComp);
            Assert.Contains("Mod patch (thirdparty.lazy.mod, after AfterPlayerTurnStart)", afterText!, StringComparison.Ordinal);
        }
        finally
        {
            lock (NativeRuleBody.IlReadGate)
                externalHarmony.UnpatchAll("thirdparty.lazy.mod");
        }
    }

    [Fact]
    public void ExternalHarmonyPatches_AreDetectedAndIgnoredForSelfOwner()
    {
        var externalHarmony = new Harmony("thirdparty.example.mod");
        var selfHarmony = new Harmony("sts2-harness.sts2agent");
        var extTarget = typeof(ModPatchedTargetPower).GetMethod(
            nameof(ModPatchedTargetPower.AfterPlayerTurnStart),
            BindingFlags.Instance | BindingFlags.Public)!;
        var selfTarget = typeof(ModSelfPatchedTargetPower).GetMethod(
            nameof(ModSelfPatchedTargetPower.AfterPlayerTurnStart),
            BindingFlags.Instance | BindingFlags.Public)!;
        var postfix = typeof(ExternalModPatchFixture).GetMethod(
            nameof(ExternalModPatchFixture.GrantExtraStrengthPostfix),
            BindingFlags.Static | BindingFlags.Public)!;

        lock (NativeRuleBody.IlReadGate)
        {
            externalHarmony.Patch(extTarget, postfix: new HarmonyMethod(postfix));
            selfHarmony.Patch(selfTarget, postfix: new HarmonyMethod(postfix));
        }
        try
        {
            var (extText, extComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModPatchedTargetPower), "eng");
            Assert.NotNull(extText);
            Assert.Equal(MechanismCompleteness.Partial, extComp);
            Assert.Contains("Mod patch (thirdparty.example.mod, after AfterPlayerTurnStart)", extText!, StringComparison.Ordinal);
            Assert.Contains("POWER.STRENGTH_POWER", extText!, StringComparison.Ordinal);

            var (selfText, selfComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModSelfPatchedTargetPower), "eng");
            Assert.NotNull(selfText);
            Assert.Equal(MechanismCompleteness.Complete, selfComp);
            Assert.DoesNotContain("Mod patch", selfText!, StringComparison.Ordinal);
        }
        finally
        {
            lock (NativeRuleBody.IlReadGate)
            {
                externalHarmony.UnpatchAll("thirdparty.example.mod");
                selfHarmony.Unpatch(selfTarget, HarmonyPatchType.Postfix, "sts2-harness.sts2agent");
            }
        }
    }

    [Fact]
    public void EnemyFallbackMove_SurfacesApproxMoveInCompatAndOmitsInStrict()
    {
        var monster = (ModPartialMoveMonster)new ModPartialMoveMonster().ToMutable();
        monster.SetUpForCombat();

        var (compatText, compatGaps, _, _, _) = EnemyMechanismReader.DescribeWithDetails(monster, allowCompatFallback: true);
        Assert.NotEmpty(compatGaps);
        Assert.NotNull(compatText);
        Assert.Contains("KNOWN_MOVE", compatText!, StringComparison.Ordinal);
        Assert.Contains("CUSTOM_MOVE", compatText!, StringComparison.Ordinal);
        Assert.Contains("[approx]", compatText!, StringComparison.Ordinal);
        Assert.Contains("CustomUnmodeledAction", compatText!, StringComparison.Ordinal);
        Assert.Equal(MechanismCompleteness.Partial, EnemyMechanismReader.ClassifyCompleteness(compatText, compatGaps.Count));

        var (strictText, strictGaps) = EnemyMechanismReader.Describe(monster);
        Assert.NotEmpty(strictGaps);
        Assert.NotNull(strictText);
        Assert.Contains("KNOWN_MOVE", strictText!, StringComparison.Ordinal);
        Assert.DoesNotContain("CUSTOM_MOVE:", strictText!, StringComparison.Ordinal);
    }

    // Duck-typed attribute in an arbitrary namespace (zero dependency on Sts2Mod).
    [AttributeUsage(AttributeTargets.Class)]
    private sealed class Sts2AgentMechanismAttribute(string text) : Attribute
    {
        public string Text { get; } = text;
    }

    [Sts2AgentMechanism("Custom mod power rule via attribute.")]
    private sealed class ModAttributeDeclaredPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;
    }

    [Sts2AgentMechanism("Fallback attribute text.")]
    private sealed class ModThrowingMethodDeclaredPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;
        public static string GetAgentMechanismText() => throw new InvalidOperationException("boom");
    }

    private sealed class ModLanguageDeclaredRelic : RelicModel
    {
        public override RelicRarity Rarity => RelicRarity.Common;
        public string GetAgentMechanismText(string language)
            => language == "eng" ? "English mod relic rule." : $"Localized mod relic rule ({language}).";
    }

    private sealed class ModPropertyDeclaredCard : CardModel
    {
        public ModPropertyDeclaredCard() : base(1, CardType.Skill, CardRarity.Common, TargetType.Self) { }
        public string AgentMechanismText => "Custom card mechanism from property.";
    }

    private static class CustomVfxHelper
    {
        public static void PlaySparkle() { }
    }

    private static class AnimalCompanionHelper
    {
        // Name deliberately contains "Anim" to ensure gameplay helpers are NOT falsely skipped as presentation.
        public static int SummonCompanion(Creature owner, int power) => owner.CurrentHp + power;
        public static void TriggerCompanionAttack(Creature owner, int damage)
        {
            // Uses an unmodeled native mutation to remain un-inlinable.
            owner.LoseBlockInternal(damage);
        }
    }

    private abstract class ModBaseHelperPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        protected Task GrantBaseBlock(Creature target, decimal amount)
            => CreatureCmd.GainBlock(target, amount, ValueProp.Unpowered, null);
    }

    private sealed class ModChildHelperPower : ModBaseHelperPower
    {
        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player != Owner.Player)
                return Task.CompletedTask;
            return GrantBaseBlock(Owner, Amount);
        }
    }

    private sealed class ModMixedUninlinablePower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override async Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player != Owner.Player)
                return;
            await CreatureCmd.GainBlock(Owner, Amount, ValueProp.Unpowered, null);
            AnimalCompanionHelper.SummonCompanion(Owner, Amount);
            AnimalCompanionHelper.TriggerCompanionAttack(Owner, 2);
        }
    }

    private sealed class ModGuardedReceiverPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player == Owner.Player)
                Owner.LoseBlockInternal(2);
            return Task.CompletedTask;
        }
    }

    [Sts2AgentMechanism("Inherited base mod power rule.")]
    private abstract class ModInheritedDeclaredBasePower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;
    }

    private sealed class ModInheritedDeclaredChildPower : ModInheritedDeclaredBasePower { }

    private abstract class ModHidingPropBaseRelic : RelicModel
    {
        public override RelicRarity Rarity => RelicRarity.Common;
        public string AgentMechanismText => "Base property rule.";
    }

    private sealed class ModHidingPropChildRelic : ModHidingPropBaseRelic
    {
        public new string AgentMechanismText => "Child hidden property rule.";
    }

    private sealed class ModInstanceLanguagePower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;
        public string GetAgentMechanismText(string language) => $"Instance power rule ({language}).";
    }

    private sealed class ModLazyPatchedPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player != Owner.Player)
                return Task.CompletedTask;
            return CreatureCmd.GainBlock(Owner, Amount, ValueProp.Unpowered, null);
        }
    }

    private static class ThirdPartyModHelpers
    {
        public static Task ApplyBonusBlock(Creature target, decimal amount)
        {
            CustomVfxHelper.PlaySparkle();
            Console.WriteLine("mod debug");
            return CreatureCmd.GainBlock(target, amount, ValueProp.Unpowered, null);
        }

        public static void CycleA() => CycleB();
        public static void CycleB() => CycleA();
    }

    private sealed class ModHelperInlinedPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player != Owner.Player)
                return Task.CompletedTask;
            return ThirdPartyModHelpers.ApplyBonusBlock(Owner, Amount);
        }
    }

    private sealed class ModCyclicHelperPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            ThirdPartyModHelpers.CycleA();
            return Task.CompletedTask;
        }
    }

    private sealed class ModPatchedTargetPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player != Owner.Player)
                return Task.CompletedTask;
            return CreatureCmd.GainBlock(Owner, Amount, ValueProp.Unpowered, null);
        }
    }

    private sealed class ModSelfPatchedTargetPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player != Owner.Player)
                return Task.CompletedTask;
            return CreatureCmd.GainBlock(Owner, Amount, ValueProp.Unpowered, null);
        }
    }

    private static class CombatAnimation
    {
        // Deliberately named *Animation* while performing a real gameplay mutation to verify IL-proven presentation filtering.
        public static void ApplyBonus(Creature target) => target.LoseBlockInternal(3);
    }

    private sealed class ModMisleadingAnimationNamePower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override async Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player != Owner.Player)
                return;
            await CreatureCmd.GainBlock(Owner, Amount, ValueProp.Unpowered, null);
            CombatAnimation.ApplyBonus(Owner);
        }
    }

    private sealed class ModDivergentMergeArgPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            var amount = player == Owner.Player ? 1 : 9;
            Owner.LoseBlockInternal(amount);
            return Task.CompletedTask;
        }
    }

    private sealed class ModStatefulDeclaredRelic(string state) : RelicModel
    {
        public override RelicRarity Rarity => RelicRarity.Common;
        public string AgentMechanismText => $"Stateful relic: {state}";
    }

    private sealed class ModStatefulDeclaredCard(string state) : CardModel(1, CardType.Skill, CardRarity.Common, TargetType.Self)
    {
        public string AgentMechanismText => $"Stateful card: {state}";
    }

    private sealed class ModBoolPrefixTargetPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override decimal ModifyDamageAdditive(
            Creature? target,
            decimal amount,
            ValueProp props,
            Creature? dealer,
            CardModel? cardSource,
            CardPlay? cardPlay)
            => dealer == Owner ? Amount : 0m;
    }

    private sealed class ModHiddenMoveMonster : MonsterModel
    {
        public override int MinInitialHp => 20;
        public override int MaxInitialHp => 20;

        protected override MonsterMoveStateMachine GenerateMoveStateMachine()
        {
            var pub = new MoveState("PUBLIC_MOVE", PublicMove, new DefendIntent());
            var hidden = new MoveState("SECRET_MOVE", SecretHiddenMove, new HiddenIntent());
            pub.FollowUpState = hidden;
            hidden.FollowUpState = pub;
            return new MonsterMoveStateMachine([pub, hidden], pub);
        }

        private Task PublicMove(IReadOnlyList<Creature> targets)
            => CreatureCmd.GainBlock(Creature, 5, ValueProp.Move, null);

        private Task SecretHiddenMove(IReadOnlyList<Creature> targets)
            => CreatureCmd.GainBlock(Creature, 99, ValueProp.Move, null);
    }

    private static class ExternalModPatchFixture
    {
        public static void GrantExtraStrengthPostfix(PowerModel __instance)
        {
            _ = PowerCmd.Apply<StrengthPower>(new BlockingPlayerChoiceContext(), __instance.Owner, 1m, __instance.Owner, null);
        }

        public static bool BoolSkipPrefix() => false;

        public static void ResultOverridePostfix(ref decimal __result)
        {
            __result += 5m;
        }
    }

    private sealed class ModPartialMoveMonster : MonsterModel
    {
        public override int MinInitialHp => 20;
        public override int MaxInitialHp => 20;

        protected override MonsterMoveStateMachine GenerateMoveStateMachine()
        {
            var known = new MoveState("KNOWN_MOVE", KnownMove, new DefendIntent());
            var custom = new MoveState("CUSTOM_MOVE", CustomMove, new BuffIntent());
            known.FollowUpState = custom;
            custom.FollowUpState = known;
            return new MonsterMoveStateMachine([known, custom], known);
        }

        private Task KnownMove(IReadOnlyList<Creature> targets)
            => CreatureCmd.GainBlock(Creature, 5, ValueProp.Move, null);

        private Task CustomMove(IReadOnlyList<Creature> targets)
        {
            CustomUnmodeledAction(Creature);
            return Task.CompletedTask;
        }

        private void CustomUnmodeledAction(Creature target)
        {
            // Uses an unsupported direct native mutation to simulate an unmodeled move effect.
            target.LoseBlockInternal(1);
        }
    }

    [Fact]
    public void PurePresentationCheck_RejectsSideEffectingThirdPartyGetterAndPreservesMultipleFallbackSites()
    {
        // A third-party helper reading a side-effecting getter must NOT be classified as pure presentation.
        var helperMethod = typeof(SideEffectGetterHelper).GetMethod(
            nameof(SideEffectGetterHelper.ReadMutatingGetter),
            BindingFlags.Static | BindingFlags.Public)!;
        Assert.False(MechanismCompatibility.IsThirdPartyPresentationCall(helperMethod));

        var (getterText, getterComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModSideEffectGetterPower), "eng");
        Assert.Equal(MechanismCompleteness.Partial, getterComp);
        Assert.NotNull(getterText);
        Assert.Contains("[approx", getterText!, StringComparison.Ordinal);

        // Two distinct IL call sites with identical call text must NOT be collapsed into one.
        var (multiText, multiComp) = PowerMechanismReader.ReadWithCompleteness(typeof(ModRepeatedFallbackCallsPower), "eng");
        Assert.Equal(MechanismCompleteness.Partial, multiComp);
        Assert.NotNull(multiText);
        var count = multiText!.Split("LoseBlockInternal(5)", StringSplitOptions.None).Length - 1;
        Assert.Equal(2, count);
    }

    private static class SideEffectGetterHelper
    {
        private static int _counter;
        public static int MutatingProp
        {
            get
            {
                _counter++;
                return _counter;
            }
        }

        public static void ReadMutatingGetter()
        {
            _ = MutatingProp;
        }
    }

    private sealed class ModSideEffectGetterPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override async Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            if (player != Owner.Player)
                return;
            await CreatureCmd.GainBlock(Owner, 3, ValueProp.Unpowered, null);
            SideEffectGetterHelper.ReadMutatingGetter();
        }
    }

    private sealed class ModEndTurnAuditedRelic : RelicModel
    {
        public override RelicRarity Rarity => RelicRarity.Common;

        public override Task AfterSideTurnEnd(PlayerChoiceContext choiceContext, CombatSide side, IEnumerable<Creature> participants)
            => Task.CompletedTask;
    }

    private sealed class ModRepeatedFallbackCallsPower : PowerModel
    {
        public override PowerType Type => PowerType.Buff;
        public override PowerStackType StackType => PowerStackType.Counter;

        public override Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)
        {
            Owner.LoseBlockInternal(5);
            Owner.LoseBlockInternal(5);
            return Task.CompletedTask;
        }
    }
}
