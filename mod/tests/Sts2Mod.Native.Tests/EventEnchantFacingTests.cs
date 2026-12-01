using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text.Json;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Events;
using MegaCrit.Sts2.Core.HoverTips;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Enchantments;
using MegaCrit.Sts2.Core.Models.Events;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Models.Relics;
using MegaCrit.Sts2.Core.Runs;
using Sts2Mod.Core.Identity;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;
using Sts2Mod.Observation;
using Xunit;

namespace Sts2Mod.Native.Tests;

public sealed class EventEnchantFacingTests
{
    private const BindingFlags NonPublicInstance = BindingFlags.Instance | BindingFlags.NonPublic;

    public EventEnchantFacingTests()
    {
        NativeTestBootstrap.EnsureModelDb();
    }

    [Fact]
    public void GoldCommands_TruncateFractionalAmountsToIntegersAndRespectNonPositiveGuard()
    {
        // Live JungleMazeAdventure with fractional rolled gold values must truncate (int)amount with no decimals.
        var jungle = (JungleMazeAdventure)ModelDb.Event<JungleMazeAdventure>().ToMutable();
        jungle.DynamicVars["JoinForcesGold"].BaseValue = 47.029246m;
        jungle.DynamicVars["SoloGold"].BaseValue = 158.9999m;

        var safetyMethod = typeof(JungleMazeAdventure).GetMethod("SafetyInNumbers", NonPublicInstance)!;
        var soloMethod = typeof(JungleMazeAdventure).GetMethod("DontNeedHelp", NonPublicInstance)!;

        var (safetySummary, safetyGap) = EventMechanismReader.DescribeOptionMethod(jungle, null, safetyMethod);
        Assert.Null(safetyGap);
        Assert.NotNull(safetySummary);
        Assert.Contains("gain 47 Gold", safetySummary!, StringComparison.Ordinal);
        Assert.DoesNotContain("47.029246", safetySummary!, StringComparison.Ordinal);

        var (soloSummary, soloGap) = EventMechanismReader.DescribeOptionMethod(jungle, null, soloMethod);
        Assert.Null(soloGap);
        Assert.NotNull(soloSummary);
        Assert.Contains("deal 18 unblockable damage to owner", soloSummary!, StringComparison.Ordinal);
        Assert.Contains("gain 158 Gold", soloSummary!, StringComparison.Ordinal);
        Assert.DoesNotContain("158.9999", soloSummary!, StringComparison.Ordinal);

        // Synthetic checks for GainGold and LoseGold truncation and zero/non-positive guard.
        var synth = new SyntheticGoldEvent();
        var (fracGain, fracGainGap) = EventMechanismReader.DescribeOptionMethod(
            synth, null, typeof(SyntheticGoldEvent).GetMethod(nameof(SyntheticGoldEvent.FractionalGain))!);
        Assert.Null(fracGainGap);
        Assert.Equal("gain 47 Gold", fracGain);

        var (fracLose, fracLoseGap) = EventMechanismReader.DescribeOptionMethod(
            synth, null, typeof(SyntheticGoldEvent).GetMethod(nameof(SyntheticGoldEvent.FractionalLose))!);
        Assert.Null(fracLoseGap);
        Assert.Equal("lose 19 Gold", fracLose);

        var (subOneGain, subOneGap) = EventMechanismReader.DescribeOptionMethod(
            synth, null, typeof(SyntheticGoldEvent).GetMethod(nameof(SyntheticGoldEvent.SubOneGain))!);
        Assert.Null(subOneGap);
        Assert.Equal("gain 0 Gold", subOneGain);

        var (negGain, negGap) = EventMechanismReader.DescribeOptionMethod(
            synth, null, typeof(SyntheticGoldEvent).GetMethod(nameof(SyntheticGoldEvent.NonPositiveGain))!);
        Assert.Null(negGap);
        Assert.Equal("gain 0 Gold", negGain);
    }

    [Fact]
    public void TargetEvents_ExtractConfirmedStagesCleanlyWhilePreservingFailClosedSafety()
    {
        // Fail-closed controls remain strictly fail-closed.
        var (_, sphereGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(CrystalSphere));
        Assert.Contains("UncoverFuture/unresolved-call:CrystalSphereMinigame.PlayMinigame", sphereGaps);
        Assert.Contains("PaymentPlan/unresolved-call:CrystalSphereMinigame.PlayMinigame", sphereGaps);

        var (_, bridgeGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(SlipperyBridge));
        Assert.Contains("HoldOn/unresolved-helper:GetNewRandomCard", bridgeGaps);

        var (_, flowerGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(ColossalFlower));
        Assert.Contains("ReachDeeper/multi-stage-event-state", flowerGaps);

        // 1. RoundTeaParty (live mutable with loc entry for RoyalPoison so CanonicalVars resolves Damage=11)
        var locTablesField = typeof(MegaCrit.Sts2.Core.Localization.LocManager).GetField("_tables", NonPublicInstance)!;
        var locTables = (Dictionary<string, MegaCrit.Sts2.Core.Localization.LocTable>)locTablesField.GetValue(MegaCrit.Sts2.Core.Localization.LocManager.Instance)!;
        var origRelicsTable = locTables["relics"];
        try
        {
            locTables["relics"] = new MegaCrit.Sts2.Core.Localization.LocTable("relics", new Dictionary<string, string>
            {
                ["ROYAL_POISON.title"] = "Royal Poison",
            });
            var tea = (RoundTeaParty)ModelDb.Event<RoundTeaParty>().ToMutable();
            var (enjoyText, enjoyGap) = EventMechanismReader.DescribeOptionMethod(tea, null, typeof(RoundTeaParty).GetMethod("EnjoyTea", NonPublicInstance)!);
            Assert.Null(enjoyGap);
            Assert.Contains("RELIC.ROYAL_POISON", enjoyText!, StringComparison.Ordinal);
            Assert.Contains("heal to full HP", enjoyText!, StringComparison.Ordinal);

            var (pickFightText, pickFightGap) = EventMechanismReader.DescribeOptionMethod(tea, null, typeof(RoundTeaParty).GetMethod("PickFight", NonPublicInstance)!);
            Assert.Null(pickFightGap);
            Assert.Contains("deal 11 unblockable damage", pickFightText!, StringComparison.Ordinal);
            Assert.Contains("obtain a random relic directly", pickFightText!, StringComparison.Ordinal);

            var (continueFightText, continueFightGap) = EventMechanismReader.DescribeOptionMethod(tea, null, typeof(RoundTeaParty).GetMethod("ContinueFight", NonPublicInstance)!);
            Assert.Null(continueFightGap);
            Assert.Contains("deal 11 unblockable damage", continueFightText!, StringComparison.Ordinal);
            Assert.Contains("obtain a random relic directly", continueFightText!, StringComparison.Ordinal);
        }
        finally
        {
            locTables["relics"] = origRelicsTable;
        }

        // 2. DenseVegetation
        var dense = (DenseVegetation)ModelDb.Event<DenseVegetation>().ToMutable();
        dense.DynamicVars.Gold.BaseValue = 77m;
        dense.DynamicVars.Heal.BaseValue = 24m;

        var (trudgeText, trudgeGap) = EventMechanismReader.DescribeOptionMethod(dense, null, typeof(DenseVegetation).GetMethod("TrudgeOn", NonPublicInstance)!);
        Assert.Null(trudgeGap);
        Assert.Contains("deal 8 unblockable damage", trudgeText!, StringComparison.Ordinal);
        Assert.Contains("gain 77 Gold", trudgeText!, StringComparison.Ordinal);

        var (restText, restGap) = EventMechanismReader.DescribeOptionMethod(dense, null, typeof(DenseVegetation).GetMethod("Rest", NonPublicInstance)!);
        Assert.Null(restGap);
        Assert.Contains("heal 24 HP (Rest Site heal)", restText!, StringComparison.Ordinal);
        Assert.Contains("ENCOUNTER.DENSE_VEGETATION_EVENT_ENCOUNTER", restText!, StringComparison.Ordinal);

        var (fightText, fightGap) = EventMechanismReader.DescribeOptionMethod(dense, null, typeof(DenseVegetation).GetMethod("Fight", NonPublicInstance)!);
        Assert.Null(fightGap);
        Assert.Contains("ENCOUNTER.DENSE_VEGETATION_EVENT_ENCOUNTER", fightText!, StringComparison.Ordinal);

        // 3. WelcomeToWongos (null-safe save/badge handling without live SaveManager)
        var wongos = (WelcomeToWongos)ModelDb.Event<WelcomeToWongos>().ToMutable();
        typeof(WelcomeToWongos).GetField("_featuredItem", NonPublicInstance)!.SetValue(wongos, ModelDb.Relic<LizardTail>());

        var (bargainText, bargainGap) = EventMechanismReader.DescribeOptionMethod(wongos, null, typeof(WelcomeToWongos).GetMethod("BuyBargainBin", NonPublicInstance)!);
        Assert.Null(bargainGap);
        Assert.Contains("lose 100 Gold", bargainText!, StringComparison.Ordinal);
        Assert.Contains("32 progress points", bargainText!, StringComparison.Ordinal);
        Assert.Contains("RELIC.WONGO_CUSTOMER_APPRECIATION_BADGE", bargainText!, StringComparison.Ordinal);
        Assert.Contains("2000", bargainText!, StringComparison.Ordinal);

        var (featuredText, featuredGap) = EventMechanismReader.DescribeOptionMethod(wongos, null, typeof(WelcomeToWongos).GetMethod("BuyFeaturedItem", NonPublicInstance)!);
        Assert.Null(featuredGap);
        Assert.Contains("lose 200 Gold", featuredText!, StringComparison.Ordinal);
        Assert.Contains("RELIC.LIZARD_TAIL", featuredText!, StringComparison.Ordinal);
        Assert.Contains("16 progress points", featuredText!, StringComparison.Ordinal);

        var (mysteryText, mysteryGap) = EventMechanismReader.DescribeOptionMethod(wongos, null, typeof(WelcomeToWongos).GetMethod("BuyMysteryBox", NonPublicInstance)!);
        Assert.Null(mysteryGap);
        Assert.Contains("lose 300 Gold", mysteryText!, StringComparison.Ordinal);
        Assert.Contains("RELIC.WONGOS_MYSTERY_TICKET", mysteryText!, StringComparison.Ordinal);
        Assert.Contains("8 progress points", mysteryText!, StringComparison.Ordinal);

        var (leaveWongosText, leaveWongosGap) = EventMechanismReader.DescribeOptionMethod(wongos, null, typeof(WelcomeToWongos).GetMethod("Leave", NonPublicInstance)!);
        Assert.Null(leaveWongosGap);
        Assert.Contains("downgrade random upgraded card(s) in deck", leaveWongosText!, StringComparison.Ordinal);

        // Canonical WelcomeToWongos probe is also null-safe without live SaveManager or live FeaturedItem.
        var (canonicalWongosText, canonicalWongosGaps) = EventMechanismReader.DescribeEventTypeForProbe(typeof(WelcomeToWongos));
        Assert.Empty(canonicalWongosGaps);
        Assert.NotNull(canonicalWongosText);
        Assert.Contains("BuyBargainBin:", canonicalWongosText!, StringComparison.Ordinal);
        Assert.Contains("BuyFeaturedItem:", canonicalWongosText!, StringComparison.Ordinal);
        Assert.Contains("BuyMysteryBox:", canonicalWongosText!, StringComparison.Ordinal);

        // 4. DollRoom (static _dolls relic pool + HP costs + Stage 2 closure)
        var dollRoom = (DollRoom)ModelDb.Event<DollRoom>().ToMutable();
        var (randDollText, randDollGap) = EventMechanismReader.DescribeOptionMethod(dollRoom, null, typeof(DollRoom).GetMethod("ChooseRandom", NonPublicInstance)!);
        Assert.Null(randDollGap);
        Assert.Contains("RELIC.DAUGHTER_OF_THE_WIND", randDollText!, StringComparison.Ordinal);
        Assert.Contains("RELIC.MR_STRUGGLES", randDollText!, StringComparison.Ordinal);
        Assert.Contains("RELIC.BING_BONG", randDollText!, StringComparison.Ordinal);

        var (takeTimeText, takeTimeGap) = EventMechanismReader.DescribeOptionMethod(dollRoom, null, typeof(DollRoom).GetMethod("TakeSomeTime", NonPublicInstance)!);
        Assert.Null(takeTimeGap);
        Assert.Contains("deal 5 unblockable damage", takeTimeText!, StringComparison.Ordinal);
        Assert.Contains("choose 1 of 2 random relics", takeTimeText!, StringComparison.Ordinal);
        Assert.Contains("RELIC.BING_BONG", takeTimeText!, StringComparison.Ordinal);

        var (examineText, examineGap) = EventMechanismReader.DescribeOptionMethod(dollRoom, null, typeof(DollRoom).GetMethod("Examine", NonPublicInstance)!);
        Assert.Null(examineGap);
        Assert.Contains("deal 15 unblockable damage", examineText!, StringComparison.Ordinal);
        Assert.Contains("choose 1 of 3 relics", examineText!, StringComparison.Ordinal);
        Assert.Contains("RELIC.DAUGHTER_OF_THE_WIND", examineText!, StringComparison.Ordinal);

        // Live DollRoom Stage 2 closure resolves the specific captured doll relic.
        var dollsField = typeof(DollRoom).GetField("_dolls", BindingFlags.Static | BindingFlags.NonPublic)!;
        var dollsArray = (Array)dollsField.GetValue(null)!;
        var bingBongChoice = dollsArray.GetValue(2)!;
        var dollClosureType = typeof(DollRoom).GetNestedTypes(BindingFlags.NonPublic)
            .Single(t => t.Name.StartsWith("<>c__DisplayClass", StringComparison.Ordinal)
                && t.GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic).Any(f => f.FieldType == bingBongChoice.GetType()));
        var dollClosure = Activator.CreateInstance(dollClosureType, nonPublic: true)!;
        dollClosureType.GetField("<>4__this")!.SetValue(dollClosure, dollRoom);
        dollClosureType.GetField("choice")!.SetValue(dollClosure, bingBongChoice);
        var dollFunc = dollClosureType.GetMethods(NonPublicInstance).Single(m => m.ReturnType == typeof(Task));
        var dollDel = (Func<Task>)Delegate.CreateDelegate(typeof(Func<Task>), dollClosure, dollFunc);
        var stage2Option = new EventOption(
            dollRoom,
            dollDel,
            new MegaCrit.Sts2.Core.Localization.LocString("events", "ABYSSAL_BATHS.pages.ALL.options.LINGER.title"),
            new MegaCrit.Sts2.Core.Localization.LocString("events", "ABYSSAL_BATHS.pages.ALL.options.LINGER.description"),
            "DOLL_ROOM.stage2",
            Array.Empty<IHoverTip>());
        var (stage2DollText, stage2DollCompleteness) = EventMechanismReader.ReadEventWithCompleteness(
            dollRoom,
            [("Bing Bong", stage2Option)],
            isFakeMerchant: false);
        Assert.Equal(MechanismCompleteness.Complete, stage2DollCompleteness);
        Assert.NotNull(stage2DollText);
        Assert.Contains("RELIC.BING_BONG", stage2DollText!, StringComparison.Ordinal);

        // 5. Trial (Stage 1 Accept/Reject, Stage 2 Guilty/Innocent, and DoubleDown abandon-run popup!)
        var trial = ModelDb.Event<Trial>();
        var (doubleDownText, doubleDownGap) = EventMechanismReader.DescribeOptionMethod(trial, null, typeof(Trial).GetMethod("DoubleDown", NonPublicInstance)!);
        Assert.Null(doubleDownGap);
        Assert.NotNull(doubleDownText);
        Assert.Contains("abandon-run confirmation popup", doubleDownText!, StringComparison.Ordinal);
        Assert.Contains("abandons and ends the run immediately", doubleDownText!, StringComparison.Ordinal);

        var (acceptText, acceptGap) = EventMechanismReader.DescribeOptionMethod(trial, null, typeof(Trial).GetMethod("Accept", NonPublicInstance)!);
        Assert.Null(acceptGap);
        Assert.NotNull(acceptText);
        Assert.Contains("random outcome (3 cases)", acceptText!, StringComparison.Ordinal);
        Assert.Contains("CARD.REGRET", acceptText!, StringComparison.Ordinal);
        Assert.Contains("CARD.SHAME", acceptText!, StringComparison.Ordinal);
        Assert.Contains("CARD.DOUBT", acceptText!, StringComparison.Ordinal);
        Assert.Contains("gain 300 Gold", acceptText!, StringComparison.Ordinal);
        Assert.Contains("obtain 2 random relics directly", acceptText!, StringComparison.Ordinal);
        Assert.Contains("2 card rewards", acceptText!, StringComparison.Ordinal);

        var (rejectText, rejectGap) = EventMechanismReader.DescribeOptionMethod(trial, null, typeof(Trial).GetMethod("Reject", NonPublicInstance)!);
        Assert.Null(rejectGap);
        Assert.NotNull(rejectText);
        Assert.Contains("DoubleDown", rejectText!, StringComparison.Ordinal);
        Assert.Contains("abandon-run confirmation popup", rejectText!, StringComparison.Ordinal);

        foreach (var stage2Name in new[] { "MerchantGuilty", "MerchantInnocent", "NobleGuilty", "NobleInnocent", "NondescriptGuilty", "NondescriptInnocent" })
        {
            var (s2Text, s2Gap) = EventMechanismReader.DescribeOptionMethod(trial, null, typeof(Trial).GetMethod(stage2Name, NonPublicInstance)!);
            Assert.Null(s2Gap);
            Assert.False(string.IsNullOrWhiteSpace(s2Text), $"Expected summary for Trial.{stage2Name}");
        }

        // 6. TinkerTime (Stage 1 + Stage 2 + Stage 3)
        var tinker = (TinkerTime)ModelDb.Event<TinkerTime>().ToMutable();
        var (atkText, atkGap) = EventMechanismReader.DescribeOptionMethod(tinker, null, typeof(TinkerTime).GetMethod("Attack", NonPublicInstance)!);
        Assert.Null(atkGap);
        Assert.NotNull(atkText);
        Assert.Contains("Sapping", atkText!, StringComparison.Ordinal);
        Assert.Contains("Violence", atkText!, StringComparison.Ordinal);
        Assert.Contains("Choking", atkText!, StringComparison.Ordinal);
        Assert.Contains("CARD.MAD_SCIENCE", atkText!, StringComparison.Ordinal);

        var (skillText, skillGap) = EventMechanismReader.DescribeOptionMethod(tinker, null, typeof(TinkerTime).GetMethod("Skill", NonPublicInstance)!);
        Assert.Null(skillGap);
        Assert.Contains("Energized", skillText!, StringComparison.Ordinal);
        Assert.Contains("Wisdom", skillText!, StringComparison.Ordinal);
        Assert.Contains("Chaos", skillText!, StringComparison.Ordinal);

        var (powerText, powerGap) = EventMechanismReader.DescribeOptionMethod(tinker, null, typeof(TinkerTime).GetMethod("Power", NonPublicInstance)!);
        Assert.Null(powerGap);
        Assert.Contains("Expertise", powerText!, StringComparison.Ordinal);
        Assert.Contains("Curious", powerText!, StringComparison.Ordinal);
        Assert.Contains("Improvement", powerText!, StringComparison.Ordinal);

        var (chooseTypeText, chooseTypeGap) = EventMechanismReader.DescribeOptionMethod(tinker, null, typeof(TinkerTime).GetMethod("ChooseCardType", NonPublicInstance)!);
        Assert.Null(chooseTypeGap);
        Assert.NotNull(chooseTypeText);
        Assert.Contains("choose 1 of 2 random options", chooseTypeText!, StringComparison.Ordinal);
        Assert.Contains("Attack", chooseTypeText!, StringComparison.Ordinal);
        Assert.Contains("Skill", chooseTypeText!, StringComparison.Ordinal);
        Assert.Contains("Power", chooseTypeText!, StringComparison.Ordinal);
    }

    [Fact]
    public void EndlessConveyor_CanonicalFailsClosedWhileLiveInstanceReadsCurrentDishOnly()
    {
        var grabMethod = typeof(EndlessConveyor).GetMethod("GrabSomethingOffTheBelt", NonPublicInstance)!;

        // Canonical probe MUST fail closed.
        var canonical = ModelDb.Event<EndlessConveyor>();
        var (canonicalSummary, canonicalGap) = EventMechanismReader.DescribeOptionMethod(canonical, null, grabMethod);
        Assert.Null(canonicalSummary);
        Assert.NotNull(canonicalGap);

        // Live mutable instance with uninitialized _currentDish MUST also fail closed.
        var live = (EndlessConveyor)canonical.ToMutable();
        var (uninitSummary, uninitGap) = EventMechanismReader.DescribeOptionMethod(live, null, grabMethod);
        Assert.Null(uninitSummary);
        Assert.NotNull(uninitGap);

        var dishType = typeof(EndlessConveyor).GetNestedType("Dish", BindingFlags.NonPublic)!;
        var dishCtor = dishType.GetConstructor([typeof(string), typeof(Func<Task>), typeof(IEnumerable<IHoverTip>), typeof(float)])!;
        var currentDishField = typeof(EndlessConveyor).GetField("_currentDish", NonPublicInstance)!;

        void SetLiveDish(string id, string methodName)
        {
            var m = typeof(EndlessConveyor).GetMethod(methodName, NonPublicInstance)!;
            var del = (Func<Task>)Delegate.CreateDelegate(typeof(Func<Task>), live, m);
            var dish = dishCtor.Invoke([id, del, Array.Empty<IHoverTip>(), 1f]);
            currentDishField.SetValue(live, dish);
        }

        // Paid dish: ClamRoll (40 Gold -> heal 10 HP, next dish unknown).
        SetLiveDish("CLAM_ROLL", "ClamRoll");
        var (clamText, clamGap) = EventMechanismReader.DescribeOptionMethod(live, null, grabMethod);
        Assert.Null(clamGap);
        Assert.NotNull(clamText);
        Assert.Contains("lose 40 Gold", clamText!, StringComparison.Ordinal);
        Assert.Contains("heal 10 HP", clamText!, StringComparison.Ordinal);
        Assert.Contains("unknown offering", clamText!, StringComparison.Ordinal);

        // Free dish exception: GOLDEN_FYSH skips 40 Gold cost and gains 75 Gold.
        SetLiveDish("GOLDEN_FYSH", "GoldenFysh");
        var (fyshText, fyshGap) = EventMechanismReader.DescribeOptionMethod(live, null, grabMethod);
        Assert.Null(fyshGap);
        Assert.NotNull(fyshText);
        Assert.Contains("free (GOLDEN_FYSH skips the 40 Gold cost)", fyshText!, StringComparison.Ordinal);
        Assert.Contains("gain 75 Gold", fyshText!, StringComparison.Ordinal);
        Assert.Contains("unknown offering", fyshText!, StringComparison.Ordinal);

        // Remaining dishes all resolve cleanly on live instances.
        foreach (var (id, methodName, expected) in new[]
        {
            ("CAVIAR", "Caviar", "gain 4 Max HP"),
            ("JELLY_LIVER", "JellyLiver", "transform"),
            ("SEAPUNK_SALAD", "SeapunkSalad", "CARD.FEEDING_FRENZY"),
            ("FRIED_EEL", "FriedEel", "add card(s) directly to deck"),
            ("SUSPICIOUS_CONDIMENT", "SuspiciousCondiment", "potion reward"),
            ("SPICY_SNAPPY", "SpicySnappy", "upgrade random upgradable card(s)"),
        })
        {
            SetLiveDish(id, methodName);
            var (dishText, dishGap) = EventMechanismReader.DescribeOptionMethod(live, null, grabMethod);
            Assert.Null(dishGap);
            Assert.NotNull(dishText);
            Assert.Contains("lose 40 Gold", dishText!, StringComparison.Ordinal);
            Assert.Contains(expected, dishText!, StringComparison.Ordinal);
        }
    }

    [Fact]
    public void GenericEnchantmentSelectionPreview_DecoupledFromCurrentEventAndPreservesStrictOptionAttribution()
    {
        var observer = CreateOfflineObserver();
        var mechanismsField = typeof(GameObserver).GetField("_mechanisms", NonPublicInstance)!;
        var baseSelection = new SelectionView("Choose a card to enchant.", null, 1, 1, ["c1"], []);

        // 1. Non-event enchantment screen (e.g. RoyalStamp / GnarledHammer / Blitz merchant): owner = "selection".
        var sharp = ModelDb.Enchantment<Sharp>();
        var relicSelection = observer.ApplyEnchantmentSelectionPreview(
            sharp,
            enchantmentAmount: 3,
            renderedDescription: "Increases damage by 3.",
            owner: "selection",
            baseSelection);

        Assert.Equal("ENCHANTMENT.SHARP", relicSelection.Source?.DefinitionId);
        Assert.Contains("Increases damage by 3.", relicSelection.Prompt, StringComparison.Ordinal);
        var mechanisms = (List<MechanismView>)mechanismsField.GetValue(observer)!;
        var sharpMech = Assert.Single(mechanisms, m => m.DefinitionId == "ENCHANTMENT.SHARP");
        Assert.Equal("selection", sharpMech.Owner);

        // 2. Ancient relic enchantment screen (e.g. PaelsGrowth -> Clone with amount 1, no 1->4 special case): owner = currentEvent.Ref.
        var clone = ModelDb.Enchantment<Clone>();
        var ancientSelection = observer.ApplyEnchantmentSelectionPreview(
            clone,
            enchantmentAmount: 1,
            renderedDescription: "Adds Clone option at Rest Sites.",
            owner: "ev1",
            baseSelection);

        Assert.Equal("ENCHANTMENT.CLONE", ancientSelection.Source?.DefinitionId);
        Assert.Contains("Adds Clone option at Rest Sites.", ancientSelection.Prompt, StringComparison.Ordinal);
        var cloneMech = Assert.Single(mechanisms, m => m.DefinitionId == "ENCHANTMENT.CLONE");
        Assert.Equal("ev1", cloneMech.Owner);

        // 3. EventMechanismReader.ChosenOptionOffersEnchantment stays strict: relic options return false!
        var locTablesField = typeof(MegaCrit.Sts2.Core.Localization.LocManager).GetField("_tables", NonPublicInstance)!;
        var locTables = (Dictionary<string, MegaCrit.Sts2.Core.Localization.LocTable>)locTablesField.GetValue(MegaCrit.Sts2.Core.Localization.LocManager.Instance)!;
        var origEnchantments = locTables["enchantments"];
        try
        {
            locTables["enchantments"] = new MegaCrit.Sts2.Core.Localization.LocTable("enchantments", new Dictionary<string, string>
            {
                ["CLONE.title"] = "Clone",
                ["SLITHER.title"] = "Slither",
                ["PERFECT_FIT.title"] = "Perfect Fit",
                ["SPIRAL.title"] = "Spiral",
            });
            var fakeAncient = (SyntheticRelicEvent)new SyntheticRelicEvent().ToMutable();
            var relicOption = new EventOption(
                    fakeAncient,
                    () => Task.CompletedTask,
                    new MegaCrit.Sts2.Core.Localization.LocString("events", "ABYSSAL_BATHS.pages.ALL.options.LINGER.title"),
                    new MegaCrit.Sts2.Core.Localization.LocString("events", "ABYSSAL_BATHS.pages.ALL.options.LINGER.description"),
                    "PAEL.option",
                    Array.Empty<IHoverTip>())
                .WithRelic<PaelsGrowth>(null);
            typeof(EventOption).GetProperty("WasChosen")!.SetValue(relicOption, true);
            typeof(EventModel).GetField("_currentOptions", NonPublicInstance)!.SetValue(fakeAncient, new List<EventOption> { relicOption });
            Assert.False(EventMechanismReader.ChosenOptionOffersEnchantment(fakeAncient, clone));
        }
        finally
        {
            locTables["enchantments"] = origEnchantments;
        }
    }

    [Fact]
    public void SurroundedPowerFacing_MapsLiveFacingToCombatPlayerWireContract()
    {
        var actor = CreateOfflineCreature();
        Assert.Null(GameObserver.ObservePlayerFacing(actor));

        var surrounded = (SurroundedPower)ModelDb.Power<SurroundedPower>().ToMutable();
        typeof(SurroundedPower).GetField("_facing", NonPublicInstance)!.SetValue(surrounded, SurroundedPower.Direction.Left);
        var powersList = (List<PowerModel>)typeof(Creature).GetField("_powers", NonPublicInstance)!.GetValue(actor)!;
        powersList.Add(surrounded);

        Assert.Equal(PlayerFacing.Left, GameObserver.ObservePlayerFacing(actor));

        typeof(SurroundedPower).GetField("_facing", NonPublicInstance)!.SetValue(surrounded, SurroundedPower.Direction.Right);
        Assert.Equal(PlayerFacing.Right, GameObserver.ObservePlayerFacing(actor));

        // Verify CombatPlayer serialization with observed facing.
        var player = new CombatPlayer("Ironclad", "CHARACTER.IRONCLAD", 80, 80, 99, 3, 3, 0, new ResourceBalances(3, 3), [])
        {
            Facing = GameObserver.ObservePlayerFacing(actor),
        };
        using var doc = JsonDocument.Parse(JsonContract.Serialize(player));
        Assert.Equal("right", doc.RootElement.GetProperty("facing").GetString());
    }

    private static GameObserver CreateOfflineObserver()
    {
        var run = (RunState)RuntimeHelpers.GetUninitializedObject(typeof(RunState));
        typeof(RunState).GetField("_players", NonPublicInstance)!
            .SetValue(run, new List<MegaCrit.Sts2.Core.Entities.Players.Player>());
        return new GameObserver(new NodeObjectRegistry(), run, combat: null, runInstanceId: 1, gameLanguage: "eng");
    }

    private static Creature CreateOfflineCreature()
    {
        var creature = (Creature)RuntimeHelpers.GetUninitializedObject(typeof(Creature));
        typeof(Creature).GetField("_powers", NonPublicInstance)!.SetValue(creature, new List<PowerModel>());
        return creature;
    }

    private sealed class SyntheticGoldEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions() => [];

        public async Task FractionalGain()
        {
            await PlayerCmd.GainGold(47.9m, Owner!);
            SetEventFinished(L10NLookup("DONE"));
        }

        public async Task FractionalLose()
        {
            await PlayerCmd.LoseGold(19.8m, Owner!);
            SetEventFinished(L10NLookup("DONE"));
        }

        public async Task SubOneGain()
        {
            await PlayerCmd.GainGold(0.75m, Owner!);
            SetEventFinished(L10NLookup("DONE"));
        }

        public async Task NonPositiveGain()
        {
            await PlayerCmd.GainGold(-5m, Owner!);
            SetEventFinished(L10NLookup("DONE"));
        }
    }

    private sealed class SyntheticRelicEvent : EventModel
    {
        protected override IReadOnlyList<EventOption> GenerateInitialOptions() => [];
    }
}
