using System.Reflection;
using MegaCrit.Sts2.Core.CardSelection;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Events;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Cards;
using MegaCrit.Sts2.Core.Models.Enchantments;
using MegaCrit.Sts2.Core.Models.Events;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Models.Relics;
using MegaCrit.Sts2.Core.Rewards;
using Sts2Mod.Core.Observation;
using Sts2Mod.Observation;
using Xunit;

namespace Sts2Mod.Native.Tests;

public sealed class HighFrequencyExtractorTests
{
    private const BindingFlags NonPublicInstance = BindingFlags.Instance | BindingFlags.NonPublic;

    public HighFrequencyExtractorTests()
    {
        NativeTestBootstrap.EnsureModelDb();
    }

    private static EventOption MakeOption(EventModel ev, Func<Task> onChosen)
        => new(ev, onChosen, "ABYSSAL_BATHS.pages.ALL.options.LINGER");

    [Theory]
    [InlineData("FIELD_OF_MAN_SIZED_HOLES", "EnterYourHole", "ENCHANTMENT.PERFECT_FIT", "non-initial shuffles")]
    [InlineData("SPIRALING_WHIRLPOOL", "ObserveTheSpiral", "ENCHANTMENT.SPIRAL", "Strike")]
    public void EnchantOptionPublishesTheOfferedModifierBeforeADeckCardIsSelected(
        string eventEntry, string methodName, string expectedId, string expectedRule)
    {
        var activeEvent = ModelDb.GetByIdOrNull<EventModel>(new ModelId("EVENT", eventEntry))!.ToMutable();
        var choose = activeEvent.GetType().GetMethod(methodName, NonPublicInstance)!.CreateDelegate<Func<Task>>(activeEvent);
        var option = MakeOption(activeEvent, choose);
        var offered = new List<(EventOption Option, EnchantmentModel Enchantment)>();
        var (summary, completeness) = EventMechanismReader.ReadEventWithCompleteness(
            activeEvent, [("Choose", option)], false, (owner, enchantment) => offered.Add((owner, enchantment)));

        Assert.Equal(MechanismCompleteness.Complete, completeness);
        Assert.Contains(expectedId, summary);
        var modifier = Assert.Single(offered);
        Assert.Same(option, modifier.Option);
        Assert.Equal(expectedId, modifier.Enchantment.Id.ToString());
        Assert.Contains(expectedRule, ModifierMechanismReader.ReadEnchantment(modifier.Enchantment, "eng"));
    }

    private sealed class UnknownEnchantEvent(EnchantmentModel other) : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions() => [];

        public async Task Choose()
        {
            var prefs = new CardSelectorPrefs(CardSelectorPrefs.EnchantSelectionPrompt, 1);
            await CardSelectCmd.FromDeckForEnchantment(Owner!, ModelDb.Enchantment<PerfectFit>(), 1, prefs);
            await CardSelectCmd.FromDeckForEnchantment(Owner!, other, 1, prefs);
        }
    }

    [Fact]
    public void UnresolvedEnchantOptionWithholdsItsPartialModifierPreview()
    {
        var activeEvent = new UnknownEnchantEvent(ModelDb.Enchantment<Spiral>());
        var option = MakeOption(activeEvent, activeEvent.Choose);
        var offered = new List<EnchantmentModel>();

        // Compatibility mode emits a partial fallback summary while still withholding unverified modifier previews.
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (compatSummary, compatCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
                activeEvent, [("Choose", option)], false, (_, enchantment) => offered.Add(enchantment));

            Assert.NotNull(compatSummary);
            Assert.Contains("[approx]", compatSummary!, StringComparison.Ordinal);
            Assert.Equal(MechanismCompleteness.Partial, compatCompleteness);
            Assert.Empty(offered);
        }

        // Strict mode omits the unresolved option entirely.
        using var _ = MechanismCompatibility.OverrideForTesting(false);
        var (strictSummary, strictCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
            activeEvent, [("Choose", option)], false, (_, enchantment) => offered.Add(enchantment));

        Assert.Null(strictSummary);
        Assert.Equal(MechanismCompleteness.Unavailable, strictCompleteness);
        Assert.Empty(offered);
    }

    [Fact]
    public void RelicFactoryPullAndRepeatCurseEvents_ExtractCleanlyWithoutGaps()
    {
        var (ranwidText, ranwidGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(RanwidTheElder));
        Assert.Empty(ranwidGaps);
        Assert.NotNull(ranwidText);
        Assert.Contains("GiveGold: lose 100 Gold, then obtain a random relic directly", ranwidText!, StringComparison.Ordinal);
        Assert.Contains("GivePotion: discard the chosen potion without triggering its on-use effect, then obtain a random relic directly", ranwidText!, StringComparison.Ordinal);
        Assert.Contains("GiveRelic: lose/remove a relic, then obtain 2 random relics directly", ranwidText!, StringComparison.Ordinal);
        Assert.DoesNotContain("random outcome:", ranwidText!, StringComparison.OrdinalIgnoreCase);

        var (thisOrThatText, thisOrThatGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(ThisOrThat));
        Assert.Empty(thisOrThatGaps);
        Assert.NotNull(thisOrThatText);
        Assert.Contains("Plain: deal unblockable damage to owner, then gain Gold", thisOrThatText!, StringComparison.Ordinal);
        Assert.Contains("Ornate: obtain a random relic directly, then add 1", thisOrThatText!, StringComparison.Ordinal);
        Assert.Contains("CARD.CLUMSY", thisOrThatText!, StringComparison.Ordinal);
        Assert.DoesNotContain("random outcome:", thisOrThatText!, StringComparison.OrdinalIgnoreCase);

        var (waterfallText, waterfallGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(WaterfallOfObviousSecrets));
        Assert.Empty(waterfallGaps);
        Assert.NotNull(waterfallText);
        Assert.Contains("BeNice: add Dingy Dagger (CARD.DINGY_DAGGER) directly to deck", waterfallText!, StringComparison.Ordinal);
        Assert.Contains("BeatUp: obtain a random relic directly, then add 2", waterfallText!, StringComparison.Ordinal);
        Assert.Contains("CARD.GUILTY", waterfallText!, StringComparison.Ordinal);
        Assert.Contains("Negotiate: lose 70 Gold, then add card(s) directly to deck", waterfallText!, StringComparison.Ordinal);

        // Verify live completeness on WaterfallOfObviousSecrets page 1 (zero-side-effect staging) and page 2.
        var waterfall = (WaterfallOfObviousSecrets)ModelDb.Event<WaterfallOfObviousSecrets>().ToMutable();
        var enterDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            waterfall,
            typeof(WaterfallOfObviousSecrets).GetMethod("EnterWaterfall", NonPublicInstance)!);
        var (enterText, enterCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
            waterfall,
            [("Enter", MakeOption(waterfall, enterDel))],
            isFakeMerchant: false);
        Assert.Null(enterText);
        Assert.Equal(MechanismCompleteness.Complete, enterCompleteness);

        var beatUpDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            waterfall,
            typeof(WaterfallOfObviousSecrets).GetMethod("BeatUp", NonPublicInstance)!);
        var negotiateDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            waterfall,
            typeof(WaterfallOfObviousSecrets).GetMethod("Negotiate", NonPublicInstance)!);
        var (page2Text, page2Completeness) = EventMechanismReader.ReadEventWithCompleteness(
            waterfall,
            [("Beat Up", MakeOption(waterfall, beatUpDel)), ("Negotiate", MakeOption(waterfall, negotiateDel))],
            isFakeMerchant: false);
        Assert.Equal(MechanismCompleteness.Complete, page2Completeness);
        Assert.NotNull(page2Text);
        Assert.Contains("Option [Beat Up]: obtain a random relic directly, then add 2", page2Text!, StringComparison.Ordinal);
        Assert.Contains("Option [Negotiate]: lose 70 Gold, then add card(s) directly to deck", page2Text!, StringComparison.Ordinal);
    }

    [Fact]
    public void BenignGuardsAndSelectorPrefsEvents_ExtractCleanlyWithoutGaps()
    {
        var (leechText, leechGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(BrainLeech));
        Assert.Empty(leechGaps);
        Assert.NotNull(leechText);
        Assert.Contains("Rip: deal 5 unblockable damage to owner, then open an optional reward screen (card reward)", leechText!, StringComparison.Ordinal);
        Assert.Contains("ShareKnowledge: select card(s) from offered grid to add directly to deck", leechText!, StringComparison.Ordinal);

        var (automatonText, automatonGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(InfestedAutomaton));
        Assert.Empty(automatonGaps);
        Assert.NotNull(automatonText);
        Assert.Contains("Study: add card(s) directly to deck", automatonText!, StringComparison.Ordinal);
        Assert.Contains("TouchCore: add card(s) directly to deck", automatonText!, StringComparison.Ordinal);

        var leech = (BrainLeech)ModelDb.Event<BrainLeech>().ToMutable();
        var shareDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            leech,
            typeof(BrainLeech).GetMethod("ShareKnowledge", NonPublicInstance)!);
        var (liveLeechText, liveLeechCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
            leech,
            [("Share Knowledge", MakeOption(leech, shareDel))],
            isFakeMerchant: false);
        Assert.Equal(MechanismCompleteness.Complete, liveLeechCompleteness);
        Assert.Equal("Option [Share Knowledge]: select card(s) from offered grid to add directly to deck", liveLeechText);
    }

    [Fact]
    public void GenericAsyncHelpersAndCardTypeFilterEvents_ExtractCleanlyWithoutGaps()
    {
        var (bugslayerText, bugslayerGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(Bugslayer));
        Assert.Empty(bugslayerGaps);
        Assert.NotNull(bugslayerText);
        Assert.Contains("Extermination: add", bugslayerText!, StringComparison.Ordinal);
        Assert.Contains("CARD.EXTERMINATE", bugslayerText!, StringComparison.Ordinal);
        Assert.Contains("Squash: add", bugslayerText!, StringComparison.Ordinal);
        Assert.Contains("CARD.SQUASH", bugslayerText!, StringComparison.Ordinal);

        var (bookText, bookGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(SelfHelpBook));
        Assert.Empty(bookGaps);
        Assert.NotNull(bookText);
        Assert.Contains("ReadTheBack: select 1 Attack deck card(s) to enchant with", bookText!, StringComparison.Ordinal);
        Assert.Contains("ENCHANTMENT.SHARP (2)", bookText!, StringComparison.Ordinal);
        Assert.Contains("ReadPassage: select 1 Skill deck card(s) to enchant with", bookText!, StringComparison.Ordinal);
        Assert.Contains("ENCHANTMENT.NIMBLE (2)", bookText!, StringComparison.Ordinal);
        Assert.Contains("ReadEntireBook: select 1 Power deck card(s) to enchant with", bookText!, StringComparison.Ordinal);
        Assert.Contains("ENCHANTMENT.SWIFT (2)", bookText!, StringComparison.Ordinal);
        Assert.DoesNotContain("then enchant card(s)", bookText!, StringComparison.Ordinal);

        var book = ModelDb.Event<SelfHelpBook>();
        var readBackDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            book,
            typeof(SelfHelpBook).GetMethod("ReadTheBack", NonPublicInstance)!);
        var readPassageDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            book,
            typeof(SelfHelpBook).GetMethod("ReadPassage", NonPublicInstance)!);
        var readEntireDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            book,
            typeof(SelfHelpBook).GetMethod("ReadEntireBook", NonPublicInstance)!);
        var (liveBookText, liveBookCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
            book,
            [
                ("Read the Back", MakeOption(book, readBackDel)),
                ("Read Passage", MakeOption(book, readPassageDel)),
                ("Read Entire Book", MakeOption(book, readEntireDel)),
            ],
            isFakeMerchant: false);
        Assert.Equal(MechanismCompleteness.Complete, liveBookCompleteness);
        Assert.NotNull(liveBookText);
        Assert.Contains("Option [Read the Back]: select 1 Attack deck card(s)", liveBookText!, StringComparison.Ordinal);
        Assert.Contains("Option [Read Passage]: select 1 Skill deck card(s)", liveBookText!, StringComparison.Ordinal);
        Assert.Contains("Option [Read Entire Book]: select 1 Power deck card(s)", liveBookText!, StringComparison.Ordinal);
    }

    [Fact]
    public void FutureOfPotions_InspectsAfterGeneratedUpgradeHandlerAndFailsClosedOnOtherHandlers()
    {
        var (fopText, fopGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(TheFutureOfPotions));
        Assert.Empty(fopGaps);
        Assert.NotNull(fopText);
        Assert.Contains(
            "Trade: discard the chosen potion without triggering its on-use effect, then open an optional reward screen (upgraded card reward)",
            fopText!,
            StringComparison.Ordinal);

        // Synthetic non-upgrade AfterGenerated handler must fail closed.
        var synthetic = new SyntheticUnexpectedAfterGeneratedEvent();
        var method = typeof(SyntheticUnexpectedAfterGeneratedEvent).GetMethod(
            nameof(SyntheticUnexpectedAfterGeneratedEvent.OfferWithSideEffect),
            BindingFlags.Instance | BindingFlags.Public)!;
        var (summary, gap) = EventMechanismReader.DescribeOptionMethod(synthetic, null, method);
        Assert.Null(summary);
        Assert.Equal("unresolved-call:CardReward.add_AfterGenerated", gap);

        // Synthetic conditional AfterGenerated upgrade handler must also fail closed.
        var conditionalMethod = typeof(SyntheticUnexpectedAfterGeneratedEvent).GetMethod(
            nameof(SyntheticUnexpectedAfterGeneratedEvent.OfferWithConditionalUpgrade),
            BindingFlags.Instance | BindingFlags.Public)!;
        var (condSummary, condGap) = EventMechanismReader.DescribeOptionMethod(synthetic, null, conditionalMethod);
        Assert.Null(condSummary);
        Assert.Equal("unresolved-call:CardReward.add_AfterGenerated", condGap);
    }

    [Fact]
    public void AbyssalBaths_AllowsChainedSelfLoopContinuationWhileColossalFlowerRemainsFailClosed()
    {
        var (bathsText, bathsGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(AbyssalBaths));
        Assert.Empty(bathsGaps);
        Assert.NotNull(bathsText);
        Assert.Contains("Immerse: gain 2 Max HP, then deal 3 unblockable damage to owner", bathsText!, StringComparison.Ordinal);
        Assert.Contains("Abstain: heal 10 HP", bathsText!, StringComparison.Ordinal);
        Assert.Contains("Linger: gain 2 Max HP, then deal 3 unblockable damage to owner", bathsText!, StringComparison.Ordinal);

        var baths = (AbyssalBaths)ModelDb.Event<AbyssalBaths>().ToMutable();
        var immerseDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            baths,
            typeof(AbyssalBaths).GetMethod("Immerse", NonPublicInstance)!);
        var abstainDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            baths,
            typeof(AbyssalBaths).GetMethod("Abstain", NonPublicInstance)!);
        var (liveBathsText, liveBathsCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
            baths,
            [("Immerse", MakeOption(baths, immerseDel)), ("Abstain", MakeOption(baths, abstainDel))],
            isFakeMerchant: false);
        Assert.Equal(MechanismCompleteness.Complete, liveBathsCompleteness);
        Assert.NotNull(liveBathsText);
        Assert.Contains("Option [Immerse]: gain 2 Max HP, then deal 3 unblockable damage to owner", liveBathsText!, StringComparison.Ordinal);
        Assert.Contains("Option [Abstain]: heal 10 HP", liveBathsText!, StringComparison.Ordinal);

        // ColossalFlower.ReachDeeper must remain fail-closed with multi-stage-event-state.
        var flower = ModelDb.Event<ColossalFlower>();
        var reachDeeper = typeof(ColossalFlower).GetMethod("ReachDeeper", NonPublicInstance)!;
        var (reachSummary, reachGap) = EventMechanismReader.DescribeOptionMethod(flower, null, reachDeeper);
        Assert.Null(reachSummary);
        Assert.Equal("multi-stage-event-state", reachGap);
    }

    [Fact]
    public void Reflections_ExtractsCompoundCountedAndDeckCloneLoopsWithoutGaps()
    {
        var (reflectionsText, reflectionsGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(Reflections));
        Assert.Empty(reflectionsGaps);
        Assert.NotNull(reflectionsText);
        Assert.Contains(
            "TouchAMirror: downgrade up to 2 random upgraded card(s) in deck, then upgrade up to 4 random upgradable card(s) in deck",
            reflectionsText!,
            StringComparison.Ordinal);
        Assert.Contains(
            "Shatter: duplicate all deck cards directly into deck, then add 1",
            reflectionsText!,
            StringComparison.Ordinal);
        Assert.Contains("CARD.BAD_LUCK", reflectionsText!, StringComparison.Ordinal);

        var reflections = (Reflections)ModelDb.Event<Reflections>().ToMutable();
        var touchDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            reflections,
            typeof(Reflections).GetMethod("TouchAMirror", NonPublicInstance)!);
        var shatterDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            reflections,
            typeof(Reflections).GetMethod("Shatter", NonPublicInstance)!);
        var (liveText, liveCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
            reflections,
            [("Touch a Mirror", MakeOption(reflections, touchDel)), ("Shatter", MakeOption(reflections, shatterDel))],
            isFakeMerchant: false);
        Assert.Equal(MechanismCompleteness.Complete, liveCompleteness);
        Assert.NotNull(liveText);
        Assert.Contains(
            "Option [Touch a Mirror]: downgrade up to 2 random upgraded card(s) in deck, then upgrade up to 4 random upgradable card(s) in deck",
            liveText!,
            StringComparison.Ordinal);
        Assert.Contains("Option [Shatter]: duplicate all deck cards directly into deck, then add 1", liveText!, StringComparison.Ordinal);
    }

    [Fact]
    public void MuseumOfTortureAndTinkerTimeStage3_ExtractCleanlyWhileFailClosedControlsHold()
    {
        // MuseumOfTorture pages 1-2 (EnterMuseum, ViewDisplay) are presentation-only + zero-side-effect staging.
        var (museumText, museumGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(MuseumOfTorture));
        Assert.Empty(museumGaps);
        Assert.NotNull(museumText);
        Assert.Contains("TakeRelic: random outcome: obtain a relic directly, then add card(s) directly to deck", museumText!, StringComparison.Ordinal);
        Assert.Contains("BreakOut: lose 10 Max HP", museumText!, StringComparison.Ordinal);

        var museum = (MuseumOfTorture)ModelDb.Event<MuseumOfTorture>().ToMutable();
        var enterDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            museum,
            typeof(MuseumOfTorture).GetMethod("EnterMuseum", NonPublicInstance)!);
        var (p1Text, p1Completeness) = EventMechanismReader.ReadEventWithCompleteness(
            museum,
            [("Enter", MakeOption(museum, enterDel))],
            isFakeMerchant: false);
        Assert.Null(p1Text);
        Assert.Equal(MechanismCompleteness.Complete, p1Completeness);

        var viewDel = (Func<Task>)Delegate.CreateDelegate(
            typeof(Func<Task>),
            museum,
            typeof(MuseumOfTorture).GetMethod("ViewDisplay", NonPublicInstance)!);
        var (p2Text, p2Completeness) = EventMechanismReader.ReadEventWithCompleteness(
            museum,
            [("Continue", MakeOption(museum, viewDel))],
            isFakeMerchant: false);
        Assert.Null(p2Text);
        Assert.Equal(MechanismCompleteness.Complete, p2Completeness);

        // TinkerTime Stage 3 (RiderChosen and its closure wrapper) extracts MadScience cleanly.
        var tinker = (TinkerTime)ModelDb.Event<TinkerTime>().ToMutable();
        var riderChosen = typeof(TinkerTime).GetMethod("RiderChosen", NonPublicInstance)!;
        var (riderSummary, riderGap) = EventMechanismReader.DescribeOptionMethod(tinker, null, riderChosen);
        Assert.Null(riderGap);
        Assert.NotNull(riderSummary);
        Assert.Contains("add", riderSummary!, StringComparison.Ordinal);
        Assert.Contains("CARD.MAD_SCIENCE", riderSummary!, StringComparison.Ordinal);
        Assert.Contains("directly to deck", riderSummary!, StringComparison.Ordinal);

        var closureType = typeof(TinkerTime).GetNestedType("<>c__DisplayClass13_0", BindingFlags.NonPublic)!;
        var closureInstance = Activator.CreateInstance(closureType, nonPublic: true)!;
        var closureMethod = closureType.GetMethod("<ChooseRiderEffect>b__0", NonPublicInstance)!;
        var closureDelegate = (Func<Task>)Delegate.CreateDelegate(typeof(Func<Task>), closureInstance, closureMethod);
        var (stage3Text, stage3Completeness) = EventMechanismReader.ReadEventWithCompleteness(
            tinker,
            [("Rider Option", MakeOption(tinker, closureDelegate))],
            isFakeMerchant: false);
        Assert.Equal(MechanismCompleteness.Complete, stage3Completeness);
        Assert.NotNull(stage3Text);
        Assert.Contains("Option [Rider Option]: add", stage3Text!, StringComparison.Ordinal);
        Assert.Contains("CARD.MAD_SCIENCE", stage3Text!, StringComparison.Ordinal);

        // Fail-closed controls: CrystalSphere, ColossalFlower.ReachDeeper, SlipperyBridge.HoldOn.
        var (_, sphereGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(CrystalSphere));
        Assert.Contains("UncoverFuture/unresolved-call:CrystalSphereMinigame.PlayMinigame", sphereGaps);
        Assert.Contains("PaymentPlan/unresolved-call:CrystalSphereMinigame.PlayMinigame", sphereGaps);

        var (_, flowerGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(ColossalFlower));
        Assert.Contains("ReachDeeper/multi-stage-event-state", flowerGaps);

        var (_, bridgeGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(SlipperyBridge));
        Assert.Contains("HoldOn/unresolved-helper:GetNewRandomCard", bridgeGaps);
    }

    [Fact]
    public void HighImpactCombatAndRunExtractors_ResolveCleanly()
    {
        var seekerRule = ItemMechanismReader.ReadCard(ModelDb.Card<SeekerStrike>(), "eng");
        Assert.NotNull(seekerRule);
        Assert.Contains("randomly offered", seekerRule!, StringComparison.Ordinal);

        Assert.Contains("20 per turn", ItemMechanismReader.DescribeRelic(ModelDb.Relic<BeatingRemnant>()) ?? "", StringComparison.Ordinal);
        Assert.Contains("2-turn cooldown", ItemMechanismReader.DescribeRelic(ModelDb.Relic<PaelsLegion>()) ?? "", StringComparison.Ordinal);
        Assert.Contains("unspent Energy", ItemMechanismReader.DescribeRelic(ModelDb.Relic<PaelsTears>()) ?? "", StringComparison.Ordinal);
        Assert.Contains("Ethereal", ItemMechanismReader.DescribeRelic(ModelDb.Relic<GhostSeed>()) ?? "", StringComparison.Ordinal);
        Assert.Contains("open potion slots", ItemMechanismReader.DescribeRelic(ModelDb.Relic<DelicateFrond>()) ?? "", StringComparison.Ordinal);
        Assert.Contains("unblockable self-damage does not break it", ItemMechanismReader.DescribeRelic(ModelDb.Relic<LavaLamp>()) ?? "", StringComparison.Ordinal);
        Assert.Contains("5 HP", ItemMechanismReader.DescribeRelic(ModelDb.Relic<Planisphere>()) ?? "", StringComparison.Ordinal);
        Assert.Contains("2 random upgradable", ItemMechanismReader.DescribeRelic(ModelDb.Relic<StoneCracker>()) ?? "", StringComparison.Ordinal);

        var (confusedText, confusedGaps) = PowerMechanismReader.Describe(typeof(ConfusedPower));
        Assert.Empty(confusedGaps);
        Assert.NotNull(confusedText);
        Assert.Contains("0–3", confusedText!, StringComparison.Ordinal);
    }

    [Fact]
    public void ReusableNativeRelicExtractors_ResolveTargetRelicsWithoutGaps()
    {
        var bigMushroom = AssertRelicClean(typeof(BigMushroom));
        Assert.Contains("Turn-start card draw", bigMushroom, StringComparison.Ordinal);
        Assert.Contains("reduce by", bigMushroom, StringComparison.Ordinal);

        var gamblingChip = AssertRelicClean(typeof(GamblingChip));
        Assert.Contains("discard", gamblingChip, StringComparison.Ordinal);
        Assert.Contains("chosen cards from hand", gamblingChip, StringComparison.Ordinal);
        Assert.Contains("draw that many cards", gamblingChip, StringComparison.Ordinal);

        var rainbowRing = AssertRelicClean(typeof(RainbowRing));
        Assert.Contains("POWER.STRENGTH_POWER", rainbowRing, StringComparison.Ordinal);
        Assert.Contains("POWER.DEXTERITY_POWER", rainbowRing, StringComparison.Ordinal);
        Assert.Contains("increment", rainbowRing, StringComparison.Ordinal);

        var razorTooth = AssertRelicClean(typeof(RazorTooth));
        Assert.Contains("Attack or a Skill", razorTooth, StringComparison.Ordinal);
        Assert.Contains("upgrade", razorTooth, StringComparison.Ordinal);

        var vexingPuzzlebox = AssertRelicClean(typeof(VexingPuzzlebox));
        Assert.Contains("0 for this turn", vexingPuzzlebox, StringComparison.Ordinal);
        Assert.Contains("generate", vexingPuzzlebox, StringComparison.Ordinal);
        Assert.DoesNotContain("random random", vexingPuzzlebox, StringComparison.OrdinalIgnoreCase);

        var musicBox = AssertRelicClean(typeof(MusicBox));
        Assert.Contains("Ethereal", musicBox, StringComparison.Ordinal);
        Assert.Contains("clone of played card", musicBox, StringComparison.Ordinal);

        var swordOfStone = AssertRelicClean(typeof(SwordOfStone));
        Assert.Contains("RELIC.SWORD_OF_JADE", swordOfStone, StringComparison.Ordinal);
        Assert.Contains("replace", swordOfStone, StringComparison.Ordinal);

        var girya = AssertRelicClean(typeof(Girya));
        Assert.Contains("Lift", girya, StringComparison.Ordinal);
        Assert.Contains("POWER.STRENGTH_POWER", girya, StringComparison.Ordinal);

        var wingedBoots = AssertRelicClean(typeof(WingedBoots));
        Assert.Contains("Allows free map travel", wingedBoots, StringComparison.Ordinal);
        Assert.Contains("times used", wingedBoots, StringComparison.Ordinal);

        // Verify RestSite option extractor also works for other rest-site relics.
        Assert.Contains("Dig", AssertRelicClean(typeof(Shovel)), StringComparison.Ordinal);
        Assert.Contains("Cook", AssertRelicClean(typeof(MeatCleaver)), StringComparison.Ordinal);
    }

    [Fact]
    public void FakeMerchant_ExtractsUnconditionalCombatClosedInventoryAndRewards()
    {
        var encounter = ModelDb.Encounter<MegaCrit.Sts2.Core.Models.Encounters.FakeMerchantEventEncounter>();
        Assert.Equal(300, encounter.MinGoldReward);
        Assert.Equal(300, encounter.MaxGoldReward);

        var expected =
            $"Using {NativeRuleText.ModelLabel(typeof(MegaCrit.Sts2.Core.Models.Potions.FoulPotion))} "
            + "from the event screen (while the shop inventory is closed) immediately starts event combat "
            + $"({NativeRuleText.ModelLabel(typeof(MegaCrit.Sts2.Core.Models.Encounters.FakeMerchantEventEncounter))}). "
            + $"Victory normally awards {encounter.MinGoldReward} Gold, a card reward, a chance of a potion, "
            + $"{NativeRuleText.ModelLabel(typeof(FakeMerchantsRug))}, and any remaining stocked shop relics.";

        var (directText, directGap) = EventMechanismReader.DescribeFakeMerchant(typeof(FakeMerchant));
        Assert.True(directGap is null, $"Unexpected FakeMerchant gap: {directGap} | text: {directText}");
        var fakeMerchant = (FakeMerchant)ModelDb.Event<FakeMerchant>().ToMutable();
        var (liveText, liveCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
            fakeMerchant,
            [],
            isFakeMerchant: true);
        Assert.Equal(MechanismCompleteness.Complete, liveCompleteness);
        Assert.Equal(expected, liveText);

        var (probeText, probeGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(FakeMerchant));
        Assert.Empty(probeGaps);
        Assert.Equal(expected, probeText);
        Assert.Equal(liveText, probeText);
    }

    [Fact]
    public void FakeMerchant_DegradesToNonCompleteOnUnresolvedOrStructuralMismatches()
    {
        // 1. Potion parameter without GetFoulPotionMerchantTarget -> unresolved inventory check.
        var (missingTargetText, missingTargetGap) =
            EventMechanismReader.DescribeFakeMerchant(typeof(SyntheticFakeMerchantMissingTargetMethod));
        Assert.NotNull(missingTargetGap);
        Assert.Contains("unresolved-inventory-check", missingTargetGap!, StringComparison.Ordinal);
        Assert.NotNull(missingTargetText);
        Assert.DoesNotContain("while the shop inventory is closed", missingTargetText!, StringComparison.Ordinal);

        var missingTargetEvent = new SyntheticFakeMerchantMissingTargetMethod();
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (compatText, compatCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
                missingTargetEvent,
                [],
                isFakeMerchant: true);
            Assert.Equal(MechanismCompleteness.Partial, compatCompleteness);
            Assert.NotNull(compatText);
        }

        using (MechanismCompatibility.OverrideForTesting(false))
        {
            var (strictText, strictCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
                missingTargetEvent,
                [],
                isFakeMerchant: true);
            Assert.Equal(MechanismCompleteness.Unavailable, strictCompleteness);
            Assert.Null(strictText);
        }

        // 2. Conditional combat entry -> rejected with gap and never Complete.
        var (conditionalText, conditionalGap) =
            EventMechanismReader.DescribeFakeMerchant(typeof(SyntheticFakeMerchantConditionalCombat));
        Assert.Null(conditionalText);
        Assert.Equal("conditional-or-missing-combat-entry", conditionalGap);
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (_, conditionalCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
                new SyntheticFakeMerchantConditionalCombat(),
                [],
                isFakeMerchant: true);
            Assert.NotEqual(MechanismCompleteness.Complete, conditionalCompleteness);
        }

        // 3. Unrecognized reward Add on the combat reward list -> flagged with gap and degraded to Partial.
        var (extraAddText, extraAddGap) =
            EventMechanismReader.DescribeFakeMerchant(typeof(SyntheticFakeMerchantUnrecognizedRewardAdd));
        Assert.NotNull(extraAddGap);
        Assert.Contains("unrecognized-reward-add", extraAddGap!, StringComparison.Ordinal);
        Assert.NotNull(extraAddText);
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (_, extraAddCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
                new SyntheticFakeMerchantUnrecognizedRewardAdd(),
                [],
                isFakeMerchant: true);
            Assert.Equal(MechanismCompleteness.Partial, extraAddCompleteness);
        }
    }

    private sealed class SyntheticFakeMerchantMissingTargetMethod : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions() => [];

        public Task FoulPotionThrown(MegaCrit.Sts2.Core.Models.Potions.FirePotion potion)
        {
            var rewards = new List<Reward>
            {
                new RelicReward(ModelDb.Relic<FakeMerchantsRug>().ToMutable(), Owner!)
            };
            EnterCombatWithoutExitingEvent<MegaCrit.Sts2.Core.Models.Encounters.FakeMerchantEventEncounter>(rewards, false);
            return Task.CompletedTask;
        }
    }

    private sealed class SyntheticFakeMerchantConditionalCombat : EventModel
    {
        public bool Flag { get; set; }
        protected override IReadOnlyList<EventOption> GenerateInitialOptions() => [];

        public Task FoulPotionThrown(MegaCrit.Sts2.Core.Models.Potions.FoulPotion potion)
        {
            if (Flag)
                EnterCombatWithoutExitingEvent<MegaCrit.Sts2.Core.Models.Encounters.FakeMerchantEventEncounter>([], false);
            return Task.CompletedTask;
        }
    }

    private sealed class SyntheticFakeMerchantUnrecognizedRewardAdd : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions() => [];

        public Task FoulPotionThrown(MegaCrit.Sts2.Core.Models.Potions.FoulPotion potion)
        {
            var rewards = new List<Reward>
            {
                new RelicReward(ModelDb.Relic<FakeMerchantsRug>().ToMutable(), Owner!),
                new GoldReward(50, Owner!)
            };
            EnterCombatWithoutExitingEvent<MegaCrit.Sts2.Core.Models.Encounters.FakeMerchantEventEncounter>(rewards, false);
            return Task.CompletedTask;
        }
    }

    private static string AssertRelicClean(Type relicType)
    {
        var (text, gaps) = RelicMechanismReader.Describe(relicType);
        Assert.True(gaps.Count == 0, $"{relicType.Name} had unresolved gaps: {string.Join(", ", gaps)}");
        Assert.False(string.IsNullOrWhiteSpace(text), $"{relicType.Name} produced empty rule text");
        return text!;
    }

    [Fact]
    public void Tier1AndTier2MacroRelics_ExtractCleanlyInBothCompatAndStrictMode()
    {
        var cases = new (Type RelicType, string[] ExpectedSnippets)[]
        {
            (typeof(SpikedGauntlets), ["Maximum Energy", "increase by 1", "owned Power cards cost +1 Energy"]),
            (typeof(MeatOnTheBone), ["After combat victory, early", "0.5", "heals 12 HP"]),
            (typeof(PetrifiedToad), ["Before combat starts, late", "POTION.POTION_SHAPED_ROCK"]),
            (typeof(PaelsFlesh), ["Maximum Energy", "turn number≥3", "increase by 1"]),
            (typeof(WhiteBeastStatue), ["Should force potion reward", "combat room"]),
            (typeof(MembershipCard), ["Shop prices", "0.5", "50% discount"]),
            (typeof(TheCourier), ["Shop prices", "0.8", "20% discount", "Should refill merchant entry"]),
            (typeof(BowlerHat), ["Gold gained", "1.25", "+25%"]),
            (typeof(Ectoplasm), ["Maximum Energy", "Gold gained", "set to 0 (disabled)"]),
            (typeof(AmethystAubergine), ["Combat rewards", "not a Boss room", "not in the final Act", "15 Gold reward"]),
            (typeof(BlackStar), ["Combat rewards", "Elite room", "1 Relic reward"]),
            (typeof(LavaRock), ["Combat rewards", "Boss room", "in Act 1", "2 Relic rewards", "once per run"]),
            (typeof(PrayerWheel), ["Combat rewards", "Monster room", "normal combat Card reward"]),
            (typeof(WhiteStar), ["Combat rewards", "Elite room", "Boss-rarity Card reward"]),
            (typeof(DreamCatcher), ["Rest site Heal rewards", "normal combat Card reward"]),
            (typeof(TinyMailbox), ["Rest site Heal rewards", "2 Potion rewards"]),
            (typeof(StoneHumidifier), ["After healing at a rest site", "5 maximum HP"]),
            (typeof(FrozenEgg), ["Card upgrades", "Power cards", "card rewards", "shop cards"]),
            (typeof(ToxicEgg), ["Card upgrades", "Skill cards", "card rewards", "shop cards"]),
            (typeof(MoltenEgg), ["Card upgrades", "Attack cards", "card rewards", "unless hook upgrades are disabled", "shop cards", "unupgraded (upgrade level < 1)"]),
            (typeof(FresnelLens), ["Card enchantments", "ENCHANTMENT.NIMBLE (2)", "shop cards"]),
            (typeof(Glitter), ["Card enchantments", "all eligible cards", "ENCHANTMENT.GLAM"]),
            (typeof(WingCharm), ["Card enchantments", "1 random eligible card", "ENCHANTMENT.SWIFT (1)"]),
            (typeof(SilkenTress), ["On obtaining this relic", "owner loses all of owner's Gold", "Card enchantments", "ENCHANTMENT.GLAM", "next card reward only; consumed after that reward is offered"]),
            (typeof(DingyRug), ["Card reward pools", "CARD_POOL.COLORLESS_CARD_POOL", "unless card pool modifications are disabled"]),
            (typeof(PrismaticGem), ["Maximum Energy", "all unlocked character card pools"]),
            (typeof(DarkstonePeriapt), ["After a card changes piles", "Curse", "6 maximum HP"]),
            (typeof(LuckyFysh), ["After a card changes piles", "15 Gold"]),
            (typeof(DragonFruit), ["After gold is gained", "1 maximum HP"]),
            (typeof(BiiigHug), ["On obtaining this relic", "remove 4 chosen card(s)", "After shuffling draw pile", "CARD.SOOT"]),
            (typeof(BloodSoakedRose), ["On obtaining this relic", "CARD.ENTHRALLED", "Maximum Energy"]),
            (typeof(BeltBuckle), ["On obtaining this relic: if combat is in progress", "POWER.DEXTERITY_POWER"]),
        };

        foreach (var (relicType, snippets) in cases)
        {
            var text = AssertRelicClean(relicType);
            foreach (var snippet in snippets)
                Assert.Contains(snippet, text, StringComparison.Ordinal);

            var canonical = ModelDb.GetByIdOrNull<RelicModel>(ModelDb.GetId(relicType))!;
            string? compatText;
            using (MechanismCompatibility.OverrideForTesting(true))
            {
                var (cText, compatComp) = RelicMechanismReader.ReadWithCompleteness(canonical, "eng");
                Assert.Equal(MechanismCompleteness.Complete, compatComp);
                Assert.NotNull(cText);
                Assert.DoesNotContain("[approx]", cText!, StringComparison.Ordinal);
                compatText = cText;
            }

            using (MechanismCompatibility.OverrideForTesting(false))
            {
                var (strictText, strictComp) = RelicMechanismReader.ReadWithCompleteness(canonical, "eng");
                Assert.Equal(MechanismCompleteness.Complete, strictComp);
                Assert.Equal(compatText, strictText);
            }
        }
    }

    [Fact]
    public void Tier3CombatRelicsAndPowers_ExtractCleanlyInBothCompatAndStrictMode()
    {
        var relicCases = new (Type RelicType, string[] ExpectedSnippets)[]
        {
            (typeof(BlessedAntler), ["Maximum Energy", "3 CARD.DAZED", "draw pile"]),
            (typeof(RadiantPearl), ["1 CARD.LUMINESCE", "hand pile"]),
            (typeof(SturdyClamp), ["this relic prevented block clear", "Block>10", "loses"]),
            (typeof(Toolbox), ["choose 1 of up to 3 distinct", "CARD_POOL.COLORLESS_CARD_POOL", "hand pile"]),
            (typeof(JeweledMask), ["Power card(s)", "non-Innate", "local Energy and Star cost to 0 for the rest of combat", "global cost modifiers still apply", "move that selected card into hand"]),
            (typeof(WarHammer), ["Elite room", "up to 4 random upgradable card(s)"]),
            (typeof(FishingRod), ["Monster room", "mod 3", "upgradable card(s)"]),
        };

        foreach (var (relicType, snippets) in relicCases)
        {
            var text = AssertRelicClean(relicType);
            foreach (var snippet in snippets)
                Assert.Contains(snippet, text, StringComparison.Ordinal);

            var canonical = ModelDb.GetByIdOrNull<RelicModel>(ModelDb.GetId(relicType))!;
            string? compatText;
            using (MechanismCompatibility.OverrideForTesting(true))
            {
                var (cText, compatComp) = RelicMechanismReader.ReadWithCompleteness(canonical, "eng");
                Assert.Equal(MechanismCompleteness.Complete, compatComp);
                Assert.NotNull(cText);
                Assert.DoesNotContain("[approx]", cText!, StringComparison.Ordinal);
                compatText = cText;
            }

            using (MechanismCompatibility.OverrideForTesting(false))
            {
                var (strictText, strictComp) = RelicMechanismReader.ReadWithCompleteness(canonical, "eng");
                Assert.Equal(MechanismCompleteness.Complete, strictComp);
                Assert.Equal(compatText, strictText);
            }
        }

        var powerCases = new (Type PowerType, string[] ExpectedSnippets)[]
        {
            (typeof(ToricToughnessPower), ["stored unpowered Block", "POWER.TORIC_TOUGHNESS_POWER"]),
            (typeof(AeonglassDominionPower), ["CARD.WITHER", "top position"]),
            (typeof(SlumberPower), ["ROLL_OUT_MOVE", "on stun: if has POWER.PLATING_POWER: remove POWER.PLATING_POWER"]),
            (typeof(AsleepPower), ["SLASH_MOVE", "POWER.PLATING_POWER"]),
            (typeof(ShriekPower), ["TERROR_MOVE", "stun owner"]),
            (typeof(ExplosivePower), ["all living players", "unpowered damage"]),
            (typeof(ExtraTurnPower), ["After taking an extra turn", "Takes an extra turn"]),
            (typeof(ImprovementPower), ["upgradable card(s) in owner's deck pile (without replacement)"]),
            (typeof(YouAreMinePower), ["turn number≥2", "POWER.WEAK_POWER", "POWER.VULNERABLE_POWER", "POWER.FRAIL_POWER"]),
        };

        foreach (var (powerType, snippets) in powerCases)
        {
            var (descText, gaps) = PowerMechanismReader.Describe(powerType, includeMultiplayerScale: true);
            Assert.True(gaps.Count == 0, $"{powerType.Name} had unresolved gaps: {string.Join(", ", gaps)}");
            Assert.NotNull(descText);
            foreach (var snippet in snippets)
                Assert.Contains(snippet, descText!, StringComparison.Ordinal);

            string? compatText;
            using (MechanismCompatibility.OverrideForTesting(true))
            {
                var (cText, compatComp) = PowerMechanismReader.ReadWithCompleteness(powerType, "eng");
                Assert.Equal(MechanismCompleteness.Complete, compatComp);
                Assert.NotNull(cText);
                Assert.DoesNotContain("[approx]", cText!, StringComparison.Ordinal);
                compatText = cText;
            }

            using (MechanismCompatibility.OverrideForTesting(false))
            {
                var (strictText, strictComp) = PowerMechanismReader.ReadWithCompleteness(powerType, "eng");
                Assert.Equal(MechanismCompleteness.Complete, strictComp);
                Assert.Equal(compatText, strictText);
            }
        }

        // Explicit fail-closed controls that must remain Partial in compat and withheld in strict mode.
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (crossbowCompat, crossbowComp) = RelicMechanismReader.ReadWithCompleteness(ModelDb.Relic<Crossbow>(), "eng");
            Assert.Equal(MechanismCompleteness.Partial, crossbowComp);
            Assert.NotNull(crossbowCompat);
            foreach (var partialPower in new[] { typeof(InsatiableDominionPower), typeof(PlowPower) })
            {
                var (pCompat, pComp) = PowerMechanismReader.ReadWithCompleteness(partialPower, "eng");
                Assert.Equal(MechanismCompleteness.Partial, pComp);
                Assert.NotNull(pCompat);
            }
        }
        using (MechanismCompatibility.OverrideForTesting(false))
        {
            Assert.Null(RelicMechanismReader.ReadWithCompleteness(ModelDb.Relic<Crossbow>(), "eng").Text);
            Assert.Null(PowerMechanismReader.ReadWithCompleteness(typeof(InsatiableDominionPower), "eng").Text);
            Assert.Null(PowerMechanismReader.ReadWithCompleteness(typeof(PlowPower), "eng").Text);
        }
    }

    [Fact]
    public void Tier4Events_WuppyPunchOffAndLanternKey_ExtractCleanlyInStrictAndCompatMode()
    {
        var wuppy = ModelDb.Event<WuppyInTrouble>();
        var (wuppyText, wuppyGaps) = EventMechanismReader.DescribeEventTypeForProbe(wuppy.GetType());
        Assert.Empty(wuppyGaps);
        Assert.NotNull(wuppyText);
        var wuppyLines = wuppyText!.Split('\n');
        var helpLine = Assert.Single(wuppyLines, l => l.StartsWith("HelpImmediately:", StringComparison.Ordinal));
        Assert.Contains("CARD.INJURY", helpLine, StringComparison.Ordinal);
        Assert.Contains("RELIC.WUPPY (MaxHp=60)", helpLine, StringComparison.Ordinal);
        Assert.DoesNotContain("MaxHp=30", helpLine, StringComparison.Ordinal);
        var cautiousLine = Assert.Single(wuppyLines, l => l.StartsWith("BeCautious:", StringComparison.Ordinal));
        Assert.Contains("RELIC.WUPPY (MaxHp=30)", cautiousLine, StringComparison.Ordinal);
        Assert.DoesNotContain("MaxHp=60", cautiousLine, StringComparison.Ordinal);
        Assert.DoesNotContain("CARD.INJURY", cautiousLine, StringComparison.Ordinal);
        var ignoreLine = Assert.Single(wuppyLines, l => l.StartsWith("Ignore:", StringComparison.Ordinal));
        Assert.Contains("potion reward", ignoreLine, StringComparison.Ordinal);

        // Public ReadEventWithCompleteness verification in both explicit compat and explicit strict modes.
        var wuppyMut = wuppy.ToMutable();
        var wuppyOpts = new (string Title, EventOption Option)[]
        {
            ("Help", MakeOption(wuppyMut, wuppyMut.GetType().GetMethod("HelpImmediately", NonPublicInstance)!.CreateDelegate<Func<Task>>(wuppyMut))),
            ("Cautious", MakeOption(wuppyMut, wuppyMut.GetType().GetMethod("BeCautious", NonPublicInstance)!.CreateDelegate<Func<Task>>(wuppyMut))),
            ("Ignore", MakeOption(wuppyMut, wuppyMut.GetType().GetMethod("Ignore", NonPublicInstance)!.CreateDelegate<Func<Task>>(wuppyMut))),
        };
        var punchOff = ModelDb.Event<PunchOff>();
        var punchMut = punchOff.ToMutable();
        var punchOpts = new (string Title, EventOption Option)[]
        {
            ("Nab", MakeOption(punchMut, punchMut.GetType().GetMethod("Nab", NonPublicInstance)!.CreateDelegate<Func<Task>>(punchMut))),
            ("TakeThem", MakeOption(punchMut, punchMut.GetType().GetMethod("TakeThem", NonPublicInstance)!.CreateDelegate<Func<Task>>(punchMut))),
        };
        var lanternKey = ModelDb.Event<TheLanternKey>();
        var lanternMut = lanternKey.ToMutable();
        var lanternOpts = new (string Title, EventOption Option)[]
        {
            ("Return", MakeOption(lanternMut, lanternMut.GetType().GetMethod("ReturnTheKey", NonPublicInstance)!.CreateDelegate<Func<Task>>(lanternMut))),
            ("Keep", MakeOption(lanternMut, lanternMut.GetType().GetMethod("KeepTheKey", NonPublicInstance)!.CreateDelegate<Func<Task>>(lanternMut))),
        };

        string? wuppyPubCompat;
        string? punchPubCompat;
        string? lanternPubCompat;
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (wText, wComp) = EventMechanismReader.ReadEventWithCompleteness(wuppyMut, wuppyOpts, false);
            Assert.Equal(MechanismCompleteness.Complete, wComp);
            Assert.NotNull(wText);
            Assert.Contains("CARD.INJURY", wText!, StringComparison.Ordinal);
            Assert.Contains("RELIC.WUPPY (MaxHp=60)", wText!, StringComparison.Ordinal);
            Assert.Contains("RELIC.WUPPY (MaxHp=30)", wText!, StringComparison.Ordinal);
            wuppyPubCompat = wText;

            var (pText, pComp) = EventMechanismReader.ReadEventWithCompleteness(punchMut, punchOpts, false);
            Assert.Equal(MechanismCompleteness.Complete, pComp);
            Assert.Contains("ENCOUNTER.PUNCH_OFF_EVENT_ENCOUNTER", pText!, StringComparison.Ordinal);
            Assert.Contains("relic reward", pText!, StringComparison.Ordinal);
            Assert.Contains("potion reward", pText!, StringComparison.Ordinal);
            punchPubCompat = pText;

            var (lText, lComp) = EventMechanismReader.ReadEventWithCompleteness(lanternMut, lanternOpts, false);
            Assert.Equal(MechanismCompleteness.Complete, lComp);
            Assert.Contains("ENCOUNTER.MYSTERIOUS_KNIGHT_EVENT_ENCOUNTER", lText!, StringComparison.Ordinal);
            Assert.Contains("CARD.LANTERN_KEY", lText!, StringComparison.Ordinal);
            lanternPubCompat = lText;
        }

        using (MechanismCompatibility.OverrideForTesting(false))
        {
            var (wuppyPubStrict, wuppyPubStrictComp) = EventMechanismReader.ReadEventWithCompleteness(wuppyMut, wuppyOpts, false);
            Assert.Equal(MechanismCompleteness.Complete, wuppyPubStrictComp);
            Assert.Equal(wuppyPubCompat, wuppyPubStrict);
            var (punchPubStrict, punchPubStrictComp) = EventMechanismReader.ReadEventWithCompleteness(punchMut, punchOpts, false);
            Assert.Equal(MechanismCompleteness.Complete, punchPubStrictComp);
            Assert.Equal(punchPubCompat, punchPubStrict);
            var (lanternPubStrict, lanternPubStrictComp) = EventMechanismReader.ReadEventWithCompleteness(lanternMut, lanternOpts, false);
            Assert.Equal(MechanismCompleteness.Complete, lanternPubStrictComp);
            Assert.Equal(lanternPubCompat, lanternPubStrict);
        }
    }

    [Fact]
    public void SyntheticFailClosedCounterexamples_RejectSideEffectsInvertedLogicAndMisboundValues()
    {
        // 0. B1: AfterObtained preserves real out-of-combat branch AND still emits alongside unresolved later macro hooks.
        var outOfCombatRelic = new SyntheticOutOfCombatAfterObtainedRelic();
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (cText, cComp) = RelicMechanismReader.ReadWithCompleteness(outOfCombatRelic, "eng");
            Assert.Equal(MechanismCompleteness.Complete, cComp);
            Assert.Contains("if outside combat", cText!, StringComparison.Ordinal);
            Assert.Contains("42 Gold", cText!, StringComparison.Ordinal);
        }
        using (MechanismCompatibility.OverrideForTesting(false))
        {
            var (sText, sComp) = RelicMechanismReader.ReadWithCompleteness(outOfCombatRelic, "eng");
            Assert.Equal(MechanismCompleteness.Complete, sComp);
            Assert.Contains("if outside combat", sText!, StringComparison.Ordinal);
            Assert.Contains("42 Gold", sText!, StringComparison.Ordinal);
        }
        var unresolvedPlusObtained = new SyntheticUnresolvedPricePlusAfterObtainedRelic();
        using (MechanismCompatibility.OverrideForTesting(true))
        {
            var (cText, cComp) = RelicMechanismReader.ReadWithCompleteness(unresolvedPlusObtained, "eng");
            Assert.Equal(MechanismCompleteness.Partial, cComp);
            Assert.Contains("42 Gold", cText!, StringComparison.Ordinal);
            Assert.Contains("[approx]", cText!, StringComparison.Ordinal);
        }
        using (MechanismCompatibility.OverrideForTesting(false))
        {
            Assert.Null(RelicMechanismReader.ReadWithCompleteness(unresolvedPlusObtained, "eng").Text);
        }

        // 1. All fail-closed synthetic relics (I2–I7, I14) MUST record gaps, stay non-Complete in compat, and return null in strict.
        var failClosedRelics = new RelicModel[]
        {
            new SyntheticUnsupportedPriceRelic(),
            new SyntheticSideEffectingPriceRelic(),
            new SyntheticSideEffectingEnergyCostRelic(),
            new SyntheticSideEffectingZeroCostRelic(),
            new SyntheticMutatingRestTextRelic(),
            new SyntheticIndirectArrayWriteRestTextRelic(),
            new SyntheticCustomFlashPostHookRelic(),
            new SyntheticExceptColorlessPoolRelic(),
            new SyntheticSideEffectingColorlessAllPredRelic(),
            new SyntheticPartialOncePerRunRewardsRelic(),
            new SyntheticCustomIsCombatRoomRelic(),
            new SyntheticEggReturnsOriginalCardRelic(),
            new SyntheticEnchantReturnsOriginalRelic(),
            new SyntheticEnchantEarlyBreakRelic(),
            new SyntheticEnchantReturnsFalseRelic(),
            new SyntheticConditionalMultiAddLoopRelic(),
        };
        foreach (var relic in failClosedRelics)
        {
            var (descText, gaps) = RelicMechanismReader.Describe(relic.GetType());
            Assert.True(gaps.Count > 0, $"{relic.GetType().Name} should have failed closed with a gap, got text: {descText}");
            using (MechanismCompatibility.OverrideForTesting(true))
            {
                var (_, compatComp) = RelicMechanismReader.ReadWithCompleteness(relic, "eng");
                Assert.NotEqual(MechanismCompleteness.Complete, compatComp);
            }
            using (MechanismCompatibility.OverrideForTesting(false))
            {
                var (strictText, _) = RelicMechanismReader.ReadWithCompleteness(relic, "eng");
                Assert.Null(strictText);
            }
        }

        // 2. Multi-branch TryModifyRewards MUST preserve distinct per-site guards; stolen-back GoldReward distinguishes 3rd param.
        var (multiRewardText, multiRewardGaps) = RelicMechanismReader.Describe(typeof(SyntheticMultiBranchRewardsRelic));
        Assert.Empty(multiRewardGaps);
        Assert.Contains("15 Gold reward", multiRewardText!, StringComparison.Ordinal);
        Assert.Contains("1 Relic reward", multiRewardText!, StringComparison.Ordinal);
        Assert.Contains("Elite room", multiRewardText!, StringComparison.Ordinal);

        var (stolenText, stolenGaps) = RelicMechanismReader.Describe(typeof(SyntheticStolenBackGoldRewardRelic));
        Assert.Empty(stolenGaps);
        Assert.Contains("stolen-back Gold reward", stolenText!, StringComparison.Ordinal);

        // 3. Multi-Add unconditional loop (3 × 2 = 6 CARD.DAZED) emits 6; two independent NextItem calls MUST NOT say "that selected card".
        var (multiAddText, multiAddGaps) = RelicMechanismReader.Describe(typeof(SyntheticMultiAddLoopRelic));
        Assert.Empty(multiAddGaps);
        Assert.Contains("6 CARD.DAZED", multiAddText!, StringComparison.Ordinal);
        Assert.DoesNotContain("3 CARD.DAZED", multiAddText!, StringComparison.Ordinal);

        var (twoPickText, twoPickGaps) = RelicMechanismReader.Describe(typeof(SyntheticTwoIndependentNextItemRelic));
        Assert.Empty(twoPickGaps);
        Assert.DoesNotContain("that selected card", twoPickText!, StringComparison.Ordinal);

        // 4. Conditional DisplayAmount, non-zero null-fallback DisplayAmount (I15), and ConditionalBranchState stun ID (I11) MUST fail closed.
        foreach (var badPower in new[]
        {
            typeof(SyntheticConditionalDisplayAmountPower),
            typeof(SyntheticNonZeroNullFallbackDisplayAmountPower),
            typeof(SyntheticBranchStateStunPower),
        })
        {
            var (pText, pGaps) = PowerMechanismReader.Describe(badPower, includeMultiplayerScale: true);
            Assert.True(pGaps.Count > 0, $"{badPower.Name} should have failed closed, got: {pText}");
            Assert.Null(pText);
            using (MechanismCompatibility.OverrideForTesting(false))
            {
                Assert.Null(PowerMechanismReader.ReadWithCompleteness(badPower, "eng").Text);
            }
        }

        // 5. Event fail-closed controls (I1, I8, I9, I10) verified via BOTH Probe and public ReadEventWithCompleteness.
        var failClosedEvents = new (EventModel Ev, string MethodName)[]
        {
            (new SyntheticConditionalWuppySetterEvent(), "ConditionalSet"),
            (new SyntheticBenignGuardWuppySetterEvent(), "BenignGuardSet"),
            (new SyntheticTwoWuppyInstancesEvent(), "TwoInstances"),
            (new SyntheticConditionalTwoWuppyObtainEvent(), "ConditionalObtain"),
            (new SyntheticUnrecognizedCombatExtraRewardEvent(), "EnterWithUnsupportedReward"),
            (new SyntheticClearedExtraRewardsEvent(), "EnterClearedRewards"),
            (new SyntheticMixedExtraRewardsEvent(), "EnterMixedRewards"),
            (new SyntheticCtsRegisterCallbackEvent(), "CancelAndFight"),
            (new SyntheticFakeCreateCardEvent(), "AddFakeCard"),
            (new SyntheticUnknownCreateCardArrayEvent(), "AddUnknownArray"),
        };
        foreach (var (ev, methodName) in failClosedEvents)
        {
            var (evText, evGaps) = EventMechanismReader.DescribeEventTypeForProbe(ev.GetType());
            Assert.True(evGaps.Count > 0, $"{ev.GetType().Name} should have failed closed, got: {evText}");
            var opt = MakeOption(ev, ev.GetType().GetMethod(methodName, NonPublicInstance)!.CreateDelegate<Func<Task>>(ev));
            using (MechanismCompatibility.OverrideForTesting(true))
            {
                var (_, pubComp) = EventMechanismReader.ReadEventWithCompleteness(ev, [("Opt", opt)], false);
                Assert.NotEqual(MechanismCompleteness.Complete, pubComp);
            }
            using (MechanismCompatibility.OverrideForTesting(false))
            {
                var (pubStrictText, _) = EventMechanismReader.ReadEventWithCompleteness(ev, [("Opt", opt)], false);
                Assert.Null(pubStrictText);
            }
        }
    }

    private sealed class SyntheticOutOfCombatAfterObtainedRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;

        public override decimal ModifyMaxEnergy(MegaCrit.Sts2.Core.Entities.Players.Player player, decimal amount)
            => player == Owner ? amount + 1m : amount;

        public override async Task AfterObtained()
        {
            if (!MegaCrit.Sts2.Core.Combat.CombatManager.Instance.IsInProgress)
                await PlayerCmd.GainGold(42m, Owner);
        }
    }

    private sealed class SyntheticUnresolvedPricePlusAfterObtainedRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Shop;

        public override decimal ModifyMerchantPrice(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            MegaCrit.Sts2.Core.Entities.Merchant.MerchantEntry entry,
            decimal originalPrice)
            => originalPrice + player.Gold;

        public override async Task AfterObtained()
            => await PlayerCmd.GainGold(42m, Owner);
    }

    private sealed class SyntheticSideEffectingZeroCostRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Shop;

        public override bool TryModifyEnergyCostInCombat(CardModel card, decimal originalCost, out decimal modifiedCost)
        {
            modifiedCost = originalCost;
            if (card.Owner != Owner || card.Type != CardType.Power)
                return false;
            _ = PlayerCmd.GainGold(42m, Owner);
            modifiedCost = 0m;
            return true;
        }
    }

    private sealed class SyntheticIndirectArrayWriteRestTextRelic : RelicModel
    {
        private readonly int[] _log = new int[1];
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;

        public override decimal ModifyMaxEnergy(MegaCrit.Sts2.Core.Entities.Players.Player player, decimal amount)
            => player == Owner ? amount + 1m : amount;

        public override IReadOnlyList<MegaCrit.Sts2.Core.Localization.LocString> ModifyExtraRestSiteHealText(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            IReadOnlyList<MegaCrit.Sts2.Core.Localization.LocString> currentExtraText)
        {
            _log[0]++;
            return currentExtraText;
        }
    }

    private sealed class SyntheticSideEffectingColorlessAllPredRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Shop;

        public override MegaCrit.Sts2.Core.Runs.CardCreationOptions ModifyCardRewardCreationOptions(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            MegaCrit.Sts2.Core.Runs.CardCreationOptions options)
        {
            if (player != Owner)
                return options;
            if (options.Flags.HasFlag(MegaCrit.Sts2.Core.Runs.CardCreationFlags.NoCardPoolModifications))
                return options;
            if (options.CardPools.All(p => { _ = PlayerCmd.GainGold(42m, player); return p.IsColorless; }))
                return options;
            return options.WithCardPools(options.CardPools.Union(player.UnlockState.CharacterCardPools));
        }
    }

    private sealed class SyntheticPartialOncePerRunRewardsRelic : RelicModel
    {
        private bool _hasTriggered;
        private bool HasTriggered { get => _hasTriggered; set { AssertMutable(); _hasTriggered = value; } }
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;

        public override bool TryModifyRewards(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            List<Reward> rewards,
            MegaCrit.Sts2.Core.Rooms.AbstractRoom? room)
        {
            if (player != Owner || room == null)
                return false;
            rewards.Add(new GoldReward(15, player));
            if (room.RoomType == MegaCrit.Sts2.Core.Rooms.RoomType.Elite && !HasTriggered)
                HasTriggered = true;
            return true;
        }
    }

    private sealed class SyntheticCustomIsCombatRoomRelic : RelicModel
    {
        private int _checks;
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;

        private bool IsCombatRoom(MegaCrit.Sts2.Core.Rooms.RoomType roomType)
        {
            _checks++;
            return roomType == MegaCrit.Sts2.Core.Rooms.RoomType.Shop;
        }

        public override bool TryModifyRewards(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            List<Reward> rewards,
            MegaCrit.Sts2.Core.Rooms.AbstractRoom? room)
        {
            if (player != Owner || room == null || !IsCombatRoom(room.RoomType))
                return false;
            rewards.Add(new GoldReward(15, player));
            return true;
        }
    }

    private sealed class SyntheticStolenBackGoldRewardRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;

        public override bool TryModifyRewards(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            List<Reward> rewards,
            MegaCrit.Sts2.Core.Rooms.AbstractRoom? room)
        {
            if (player != Owner || room == null)
                return false;
            rewards.Add(new GoldReward(15, player, wasGoldStolenBack: true));
            return true;
        }
    }

    private sealed class SyntheticEggReturnsOriginalCardRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Rare;

        public override bool TryModifyCardRewardOptionsLate(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            List<MegaCrit.Sts2.Core.Entities.Cards.CardCreationResult> cardRewards,
            MegaCrit.Sts2.Core.Runs.CardCreationOptions options)
        {
            if (player != Owner || options.Flags.HasFlag(MegaCrit.Sts2.Core.Runs.CardCreationFlags.NoHookUpgrades))
                return false;
            MegaCrit.Sts2.Core.Helpers.Models.EggRelicHelper.UpgradeValidCards(cardRewards, CardType.Attack, this);
            return true;
        }

        public override bool TryModifyCardBeingAddedToDeck(CardModel card, out CardModel? newCard)
        {
            newCard = null;
            if (card.Owner != Owner || card.Type != CardType.Attack || !card.IsUpgradable)
                return false;
            newCard = card;
            var discarded = Owner.RunState.CloneCard(card);
            CardCmd.Upgrade(discarded);
            return true;
        }
    }

    private sealed class SyntheticEnchantReturnsOriginalRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Ancient;

        public override bool TryModifyCardRewardOptionsLate(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            List<MegaCrit.Sts2.Core.Entities.Cards.CardCreationResult> cardRewards,
            MegaCrit.Sts2.Core.Runs.CardCreationOptions options)
        {
            if (player != Owner)
                return false;
            var glam = ModelDb.Enchantment<Glam>();
            foreach (var r in cardRewards)
            {
                if (glam.CanEnchant(r.Card))
                {
                    var clone = Owner.RunState.CloneCard(r.Card);
                    CardCmd.Enchant<Glam>(clone, 1m);
                    r.ModifyCard(r.Card, this);
                }
            }
            return true;
        }
    }

    private sealed class SyntheticEnchantEarlyBreakRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Ancient;

        public override bool TryModifyCardRewardOptionsLate(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            List<MegaCrit.Sts2.Core.Entities.Cards.CardCreationResult> cardRewards,
            MegaCrit.Sts2.Core.Runs.CardCreationOptions options)
        {
            if (player != Owner)
                return false;
            var glam = ModelDb.Enchantment<Glam>();
            foreach (var r in cardRewards)
            {
                if (glam.CanEnchant(r.Card))
                {
                    var clone = Owner.RunState.CloneCard(r.Card);
                    CardCmd.Enchant<Glam>(clone, 1m);
                    r.ModifyCard(clone, this);
                    break;
                }
            }
            return true;
        }
    }

    private sealed class SyntheticEnchantReturnsFalseRelic : RelicModel
    {
        private bool _isUsed;
        private bool IsUsed { get => _isUsed; set { AssertMutable(); _isUsed = value; } }
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Ancient;

        public override bool TryModifyCardRewardOptionsLate(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            List<MegaCrit.Sts2.Core.Entities.Cards.CardCreationResult> cardRewards,
            MegaCrit.Sts2.Core.Runs.CardCreationOptions options)
        {
            if (player != Owner || !options.Flags.HasFlag(MegaCrit.Sts2.Core.Runs.CardCreationFlags.IsCardReward) || IsUsed)
                return false;
            var glam = ModelDb.Enchantment<Glam>();
            foreach (var r in cardRewards)
            {
                if (glam.CanEnchant(r.Card))
                {
                    var clone = Owner.RunState.CloneCard(r.Card);
                    CardCmd.Enchant<Glam>(clone, 1m);
                    r.ModifyCard(clone, this);
                }
            }
            return false;
        }

        public override Task AfterModifyingCardRewardOptions()
        {
            if (!IsUsed)
                IsUsed = true;
            return Task.CompletedTask;
        }
    }

    private sealed class SyntheticConditionalMultiAddLoopRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Ancient;

        public override async Task BeforeHandDraw(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext choiceContext,
            MegaCrit.Sts2.Core.Combat.ICombatState combatState)
        {
            if (player == Owner && Owner.PlayerCombatState!.TurnNumber == 1)
            {
                var list = new List<CardModel>();
                for (var i = 0; i < 3; i++)
                {
                    if (player.Gold > 0)
                        list.Add(combatState.CreateCard<Dazed>(Owner));
                    list.Add(combatState.CreateCard<Dazed>(Owner));
                }
                await CardPileCmd.AddGeneratedCardsToCombat(list, PileType.Draw, Owner, CardPilePosition.Random);
            }
        }
    }

    private sealed class SyntheticTwoIndependentNextItemRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Ancient;

        public override async Task BeforeHandDraw(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext choiceContext,
            MegaCrit.Sts2.Core.Combat.ICombatState combatState)
        {
            if (player == Owner && Owner.PlayerCombatState!.TurnNumber == 1)
            {
                var cards = MegaCrit.Sts2.Core.Entities.Cards.PileType.Draw.GetPile(player).Cards.Where(c => c.Type == CardType.Power).ToList();
                if (cards.Count > 0)
                {
                    var a = Owner.RunState.Rng.CombatCardSelection.NextItem(cards)!;
                    a.SetToFreeThisCombat();
                    var b = Owner.RunState.Rng.CombatCardSelection.NextItem(cards)!;
                    await CardPileCmd.Add(b, PileType.Hand);
                }
            }
        }
    }

    private sealed class SyntheticNonZeroNullFallbackDisplayAmountPower : PowerModel
    {
        public override MegaCrit.Sts2.Core.Entities.Powers.PowerType Type => MegaCrit.Sts2.Core.Entities.Powers.PowerType.Buff;
        public override MegaCrit.Sts2.Core.Entities.Powers.PowerStackType StackType => MegaCrit.Sts2.Core.Entities.Powers.PowerStackType.Counter;
        public override int DisplayAmount => Owner.Player == null ? 7 : 2;

        public override async Task AfterPlayerTurnStart(
            MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext choiceContext,
            MegaCrit.Sts2.Core.Entities.Players.Player player)
        {
            if (player == Owner.Player)
                await CreatureCmd.GainBlock(Owner, DisplayAmount, MegaCrit.Sts2.Core.ValueProps.ValueProp.Unpowered, null);
        }
    }

    private sealed class SyntheticBranchStateStunPower : PowerModel
    {
        public override MegaCrit.Sts2.Core.Entities.Powers.PowerType Type => MegaCrit.Sts2.Core.Entities.Powers.PowerType.Buff;
        public override MegaCrit.Sts2.Core.Entities.Powers.PowerStackType StackType => MegaCrit.Sts2.Core.Entities.Powers.PowerStackType.Counter;

        public override async Task AfterDamageReceived(
            MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext choiceContext,
            MegaCrit.Sts2.Core.Entities.Creatures.Creature target,
            MegaCrit.Sts2.Core.Entities.Creatures.DamageResult result,
            MegaCrit.Sts2.Core.ValueProps.ValueProp props,
            MegaCrit.Sts2.Core.Entities.Creatures.Creature? dealer,
            CardModel? cardSource)
        {
            if (target == Owner && result.UnblockedDamage > 0)
            {
                var beetle = (MegaCrit.Sts2.Core.Models.Monsters.SlumberingBeetle)Owner.Monster!;
                await CreatureCmd.Stun(Owner, beetle.WakeUpMove, "SNORE_NEXT");
            }
        }
    }

    private sealed class SyntheticBenignGuardWuppySetterEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, BenignGuardSet)];

        private async Task BenignGuardSet()
        {
            var wuppy = (Wuppy)ModelDb.Relic<Wuppy>().ToMutable();
            if (Owner!.Potions.Any())
                wuppy.MaxHp = 60;
            await RelicCmd.Obtain(wuppy, Owner);
        }
    }

    private sealed class SyntheticConditionalTwoWuppyObtainEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, ConditionalObtain)];

        private async Task ConditionalObtain()
        {
            var w1 = (Wuppy)ModelDb.Relic<Wuppy>().ToMutable();
            w1.MaxHp = 60;
            var w2 = (Wuppy)ModelDb.Relic<Wuppy>().ToMutable();
            await RelicCmd.Obtain(Owner!.Gold > 50 ? w1 : w2, Owner);
        }
    }

    private sealed class SyntheticClearedExtraRewardsEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, EnterClearedRewards)];

        private Task EnterClearedRewards()
        {
            var rewards = new List<Reward> { new GoldReward(50, Owner!) };
            rewards.Clear();
            EnterCombatWithoutExitingEvent<MegaCrit.Sts2.Core.Models.Encounters.PunchOffEventEncounter>(rewards, false);
            return Task.CompletedTask;
        }
    }

    private sealed class SyntheticMixedExtraRewardsEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, EnterMixedRewards)];

        private Task EnterMixedRewards()
        {
            List<Reward> rewards = [new RelicReward(Owner!)];
            rewards.Add(new GoldReward(15, Owner!));
            EnterCombatWithoutExitingEvent<MegaCrit.Sts2.Core.Models.Encounters.PunchOffEventEncounter>(rewards, false);
            return Task.CompletedTask;
        }
    }

    private sealed class SyntheticCtsRegisterCallbackEvent : EventModel
    {
        private System.Threading.CancellationTokenSource? _cts;

        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, CancelAndFight)];

        public override Task AfterEventStarted()
        {
            _cts = new System.Threading.CancellationTokenSource();
            _cts.Token.Register(() => _ = PlayerCmd.GainGold(42m, Owner!));
            return Task.CompletedTask;
        }

        private Task CancelAndFight()
        {
            _cts?.Cancel();
            EnterCombatWithoutExitingEvent<MegaCrit.Sts2.Core.Models.Encounters.PunchOffEventEncounter>([], false);
            return Task.CompletedTask;
        }
    }

    private sealed class SyntheticFakeCreateCardEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, AddFakeCard)];

        private CardModel CreateCard<T>(MegaCrit.Sts2.Core.Entities.Players.Player owner) where T : CardModel
            => owner.RunState.CreateCard<Dazed>(owner);

        private async Task AddFakeCard()
        {
            var card = CreateCard<Injury>(Owner!);
            await CardPileCmd.Add(card, PileType.Deck);
        }
    }

    private sealed class SyntheticUnknownCreateCardArrayEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, AddUnknownArray)];

        private async Task AddUnknownArray()
        {
            var unknown = Owner!.Deck.Cards[0];
            var cards = new[] { Owner.RunState.CreateCard(unknown, Owner) };
            await CardPileCmd.Add(cards, PileType.Deck);
        }
    }

    private sealed class SyntheticUnsupportedPriceRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Shop;

        public override decimal ModifyMerchantPrice(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            MegaCrit.Sts2.Core.Entities.Merchant.MerchantEntry entry,
            decimal originalPrice)
        {
            return originalPrice + player.Gold;
        }
    }

    private sealed class SyntheticSideEffectingPriceRelic : RelicModel
    {
        private int _calls;
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Shop;

        public override decimal ModifyMerchantPrice(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            MegaCrit.Sts2.Core.Entities.Merchant.MerchantEntry entry,
            decimal originalPrice)
        {
            _calls++;
            return player == Owner ? originalPrice * 0.5m : originalPrice;
        }
    }

    private sealed class SyntheticSideEffectingEnergyCostRelic : RelicModel
    {
        private int _calls;
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Shop;

        public override bool TryModifyEnergyCostInCombat(CardModel card, decimal originalCost, out decimal modifiedCost)
        {
            _calls++;
            modifiedCost = originalCost;
            if (card.Owner != Owner || card.Type != CardType.Power)
                return false;
            modifiedCost = originalCost + 1m;
            return true;
        }
    }

    private sealed class SyntheticMutatingRestTextRelic : RelicModel
    {
        private readonly List<string> _log = [];
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;

        public override IReadOnlyList<MegaCrit.Sts2.Core.Localization.LocString> ModifyExtraRestSiteHealText(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            IReadOnlyList<MegaCrit.Sts2.Core.Localization.LocString> currentExtraText)
        {
            _log.Clear();
            return currentExtraText;
        }
    }

    private sealed class SyntheticCustomFlashPostHookRelic : RelicModel
    {
        private int _flashes;
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;

        private new void Flash()
        {
            _flashes++;
        }

        public override Task AfterModifyingRewards()
        {
            Flash();
            return Task.CompletedTask;
        }
    }

    private sealed class SyntheticExceptColorlessPoolRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Shop;

        public override MegaCrit.Sts2.Core.Runs.CardCreationOptions ModifyCardRewardCreationOptions(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            MegaCrit.Sts2.Core.Runs.CardCreationOptions options)
        {
            if (player != Owner)
                return options;
            return options.WithCardPools(options.CardPools.Except([ModelDb.CardPool<MegaCrit.Sts2.Core.Models.CardPools.ColorlessCardPool>()]));
        }
    }

    private sealed class SyntheticMultiBranchRewardsRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;

        public override bool TryModifyRewards(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            List<Reward> rewards,
            MegaCrit.Sts2.Core.Rooms.AbstractRoom? room)
        {
            if (player != Owner || room == null)
                return false;
            rewards.Add(new GoldReward(15, player));
            if (room.RoomType == MegaCrit.Sts2.Core.Rooms.RoomType.Elite)
                rewards.Add(new RelicReward(player));
            return true;
        }
    }

    private sealed class SyntheticMultiAddLoopRelic : RelicModel
    {
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Ancient;

        public override async Task BeforeHandDraw(
            MegaCrit.Sts2.Core.Entities.Players.Player player,
            MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext choiceContext,
            MegaCrit.Sts2.Core.Combat.ICombatState combatState)
        {
            if (player == Owner && Owner.PlayerCombatState!.TurnNumber == 1)
            {
                var list = new List<CardModel>();
                for (var i = 0; i < 3; i++)
                {
                    list.Add(combatState.CreateCard<Dazed>(Owner));
                    list.Add(combatState.CreateCard<Dazed>(Owner));
                }
                await CardPileCmd.AddGeneratedCardsToCombat(list, PileType.Draw, Owner, CardPilePosition.Random);
            }
        }
    }

    private sealed class SyntheticConditionalDisplayAmountPower : PowerModel
    {
        public override MegaCrit.Sts2.Core.Entities.Powers.PowerType Type => MegaCrit.Sts2.Core.Entities.Powers.PowerType.Buff;
        public override MegaCrit.Sts2.Core.Entities.Powers.PowerStackType StackType => MegaCrit.Sts2.Core.Entities.Powers.PowerStackType.Counter;
        public override int DisplayAmount => Amount > 1 ? 7 : 2;

        public override async Task AfterPlayerTurnStart(
            MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext choiceContext,
            MegaCrit.Sts2.Core.Entities.Players.Player player)
        {
            if (player == Owner.Player)
                await CreatureCmd.GainBlock(Owner, DisplayAmount, MegaCrit.Sts2.Core.ValueProps.ValueProp.Unpowered, null);
        }
    }

    private sealed class SyntheticConditionalWuppySetterEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, ConditionalSet)];

        private async Task ConditionalSet()
        {
            var wuppy = (Wuppy)ModelDb.Relic<Wuppy>().ToMutable();
            if (Owner!.Gold > 50)
                wuppy.MaxHp = 30;
            await RelicCmd.Obtain(wuppy, Owner);
        }
    }

    private sealed class SyntheticTwoWuppyInstancesEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, TwoInstances)];

        private async Task TwoInstances()
        {
            var unused = (Wuppy)ModelDb.Relic<Wuppy>().ToMutable();
            unused.MaxHp = 30;
            var obtained = (Wuppy)ModelDb.Relic<Wuppy>().ToMutable();
            await RelicCmd.Obtain(obtained, Owner!);
        }
    }

    private sealed class SyntheticUnrecognizedCombatExtraRewardEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions()
            => [MakeOption(this, EnterWithUnsupportedReward)];

        private Task EnterWithUnsupportedReward()
        {
            var rewards = new List<Reward> { new CardRemovalReward(Owner!) };
            EnterCombatWithoutExitingEvent<MegaCrit.Sts2.Core.Models.Encounters.PunchOffEventEncounter>(rewards, false);
            return Task.CompletedTask;
        }
    }

    private sealed class SyntheticUnexpectedAfterGeneratedEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions() => [];

        public async Task OfferWithSideEffect()
        {
            var reward = new CardReward(default!, 3, Owner!);
            reward.AfterGenerated += () =>
            {
                _ = PlayerCmd.GainGold(50m, Owner!);
            };
            await RewardsCmd.OfferCustom(Owner!, [reward]);
        }

        public async Task OfferWithConditionalUpgrade()
        {
            var reward = new CardReward(default!, 3, Owner!);
            reward.AfterGenerated += () =>
            {
                foreach (var card in reward.Cards)
                {
                    if (card.Type == CardType.Attack)
                        CardCmd.Upgrade(card);
                }
            };
            await RewardsCmd.OfferCustom(Owner!, [reward]);
        }
    }
}
