using System.Reflection;
using System.Runtime.CompilerServices;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Combat.History;
using MegaCrit.Sts2.Core.Combat.History.Entries;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Map;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Acts;
using MegaCrit.Sts2.Core.Models.Cards;
using MegaCrit.Sts2.Core.Models.Characters;
using MegaCrit.Sts2.Core.Models.Modifiers;
using MegaCrit.Sts2.Core.Models.Monsters;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Models.Relics;
using MegaCrit.Sts2.Core.MonsterMoves.Intents;
using MegaCrit.Sts2.Core.MonsterMoves.MonsterMoveStateMachine;
using MegaCrit.Sts2.Core.Odds;
using MegaCrit.Sts2.Core.Random;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;
using MegaCrit.Sts2.Core.Runs.History;
using Sts2Mod.Core.Observation;
using Sts2Mod.Observation;
using Xunit;

namespace Sts2Mod.Native.Tests;

public sealed class TrackAFixesTests
{
    private const BindingFlags Hidden = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;

    public TrackAFixesTests()
    {
        NativeTestBootstrap.EnsureModelDb();
    }

    private static (RunState Run, Player Player) CreateOfflineRun(
        int ascensionLevel = 0,
        GameMode gameMode = GameMode.Standard,
        ActModel? act = null)
    {
        var ironclad = (CharacterModel)ModelDb.GetById<CharacterModel>(ModelDb.GetId(typeof(Ironclad)));
        var player = (Player)RuntimeHelpers.GetUninitializedObject(typeof(Player));
        typeof(Player).GetField("<Character>k__BackingField", Hidden)!.SetValue(player, ironclad);
        typeof(Player).GetField("_relics", Hidden)!.SetValue(player, new List<RelicModel>());
        typeof(Player).GetField("_potionSlots", Hidden)!.SetValue(player, new List<PotionModel?>());
        typeof(Player).GetField("_runPiles", Hidden)!.SetValue(player, Array.Empty<CardPile>());
        typeof(Player).GetField("<Deck>k__BackingField", Hidden)!.SetValue(player, new CardPile(PileType.Deck));
        typeof(Player).GetField("<IsActiveForHooks>k__BackingField", Hidden)!.SetValue(player, true);
        typeof(Player).GetField("<ExtraFields>k__BackingField", Hidden)!.SetValue(player, new ExtraPlayerFields());
        typeof(Player).GetField("<NetId>k__BackingField", Hidden)!.SetValue(player, 1UL);
        var pcs = new PlayerCombatState(player);
        typeof(Player).GetField("<PlayerCombatState>k__BackingField", Hidden)!.SetValue(player, pcs);

        var run = (RunState)RuntimeHelpers.GetUninitializedObject(typeof(RunState));
        typeof(RunState).GetField("_players", Hidden)!.SetValue(run, new List<Player> { player });
        typeof(RunState).GetField("<Modifiers>k__BackingField", Hidden)!.SetValue(run, Array.Empty<ModifierModel>());
        typeof(RunState).GetField("<BadgeModels>k__BackingField", Hidden)!.SetValue(run, Array.Empty<BadgeModel>());
        typeof(RunState).GetField("<RunModels>k__BackingField", Hidden)!.SetValue(run, Array.Empty<RunModel>());
        typeof(RunState).GetField("_currentRooms", Hidden)!.SetValue(run, new List<AbstractRoom>());
        typeof(RunState).GetField("_allCards", Hidden)!.SetValue(run, new List<CardModel>());
        typeof(RunState).GetField("_mapPointHistory", Hidden)!.SetValue(run, new List<List<MapPointHistoryEntry>>());
        typeof(RunState).GetField("_currentActIndex", Hidden)!.SetValue(run, 0);
        typeof(RunState).GetProperty("AscensionLevel")!.SetValue(run, ascensionLevel);
        typeof(RunState).GetProperty("GameMode")!.SetValue(run, gameMode);
        typeof(RunState).GetField("<Odds>k__BackingField", Hidden)!.SetValue(run, new RunOddsSet(new Rng(1)));
        if (act is not null)
        {
            typeof(RunState).GetField("<Acts>k__BackingField", Hidden)!.SetValue(run, (IReadOnlyList<ActModel>)[act]);
        }
        typeof(Player).GetField("_runState", Hidden)!.SetValue(player, run);

        return (run, player);
    }

    private static CombatState CreateOfflineCombat(RunState run, Player player, out Creature playerCreature)
    {
        var encounter = (EncounterModel)ModelDb.GetById<EncounterModel>(
            ModelDb.GetId(typeof(MegaCrit.Sts2.Core.Models.Encounters.NibbitsNormal))).ToMutable();
        var combat = new CombatState(encounter, run, [], [], [], null);
        playerCreature = new Creature(player, 80, 80);
        typeof(Creature).GetField("<CombatState>k__BackingField", Hidden)!.SetValue(playerCreature, combat);
        typeof(Player).GetField("<Creature>k__BackingField", Hidden)!.SetValue(player, playerCreature);
        ((List<Creature>)typeof(CombatState).GetField("_allies", Hidden)!.GetValue(combat)!).Add(playerCreature);
        return combat;
    }

    private static Creature AddOfflineEnemy(CombatState combat, MonsterModel monster, int hp = 40)
    {
        var enemy = new Creature(monster, CombatSide.Enemy, null);
        enemy.SetMaxHpInternal(hp);
        enemy.SetCurrentHpInternal(hp);
        typeof(Creature).GetField("<CombatState>k__BackingField", Hidden)!.SetValue(enemy, combat);
        ((List<Creature>)typeof(CombatState).GetField("_enemies", Hidden)!.GetValue(combat)!).Add(enemy);
        return enemy;
    }

    [Fact]
    public void EndTurnHookRegistry_ClassifiesDemiseMagicBombAndWuppysLoyaltyAsModeled()
    {
        Assert.Contains(typeof(DemisePower), EndTurnHookRegistry.ModeledModels);
        Assert.Contains(typeof(MagicBombPower), EndTurnHookRegistry.ModeledModels);
        Assert.Contains(typeof(WuppysLoyaltyPower), EndTurnHookRegistry.ModeledModels);

        Assert.DoesNotContain(typeof(DemisePower), EndTurnHookRegistry.UncertainModels);
        Assert.DoesNotContain(typeof(MagicBombPower), EndTurnHookRegistry.UncertainModels);
        Assert.DoesNotContain(typeof(WuppysLoyaltyPower), EndTurnHookRegistry.UncertainModels);
    }

    [Fact]
    public void CanRetaliationAffectEndTurnPreview_EliminatesFalsePartialsWhileCatchingRealMidTurnKills()
    {
        var singleHitSurvives = new EndTurnPreviewReader.EnemyRetaliationInfo(
            Hits: 1,
            TotalDamage: 15,
            DamageBeforeLastHit: 0,
            EffectiveHpBeforeRetaliation: 40,
            RetainedBlock: 0,
            IsPrimaryEnemy: true,
            HasDamageReaction: false,
            PoisonUncertain: false,
            UnpoweredDamageAmplified: false,
            DoomAmount: null);
        Assert.False(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [singleHitSurvives],
            fixedRetaliationPerHit: 4,
            hasReflect: true,
            maxBlockBeforeEnemies: 15,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Single-hit enemy that dies on its hit: solo with no block retention / next-turn self-damage / death reaction -> still Exact.
        var singleHitDies = singleHitSurvives with { EffectiveHpBeforeRetaliation = 3 };
        Assert.False(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [singleHitDies],
            fixedRetaliationPerHit: 4,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Sole/final attacker dying when a global death reaction (e.g. ExplosivePower) is active -> Partial.
        Assert.True(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [singleHitDies],
            fixedRetaliationPerHit: 4,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: true,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Single-hit enemy that dies when block retention or next-turn self-damage depends on combat ending -> Partial.
        Assert.True(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [singleHitDies],
            fixedRetaliationPerHit: 4,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: true));

        // Final-hit retaliation dropping a primary enemy to <= DoomAmount when combat-end affects preview -> Partial.
        var doomThresholdCrossed = singleHitSurvives with { EffectiveHpBeforeRetaliation = 12, DoomAmount = 10 };
        Assert.True(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [doomThresholdCrossed],
            fixedRetaliationPerHit: 3,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: true));

        // Single-hit primary enemy that dies BEFORE a later attacking minion -> Partial (minion swept when primary dies).
        var laterMinion = singleHitSurvives with { IsPrimaryEnemy = false };
        Assert.True(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [singleHitDies, laterMinion],
            fixedRetaliationPerHit: 4,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Multi-hit enemy with 3 HP and expiring Block (RetainedBlock = 0): Thorns 3 kills it on hit 1 before hit 2 -> Partial.
        var expiringBlockMultiHit = new EndTurnPreviewReader.EnemyRetaliationInfo(
            Hits: 2,
            TotalDamage: 22,
            DamageBeforeLastHit: 11,
            EffectiveHpBeforeRetaliation: 3,
            RetainedBlock: 0,
            IsPrimaryEnemy: true,
            HasDamageReaction: false,
            PoisonUncertain: false,
            UnpoweredDamageAmplified: false,
            DoomAmount: null);
        Assert.True(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [expiringBlockMultiHit],
            fixedRetaliationPerHit: 3,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Multi-hit enemy (e.g. Entomancer 3x8 at 165 HP vs Thorns 3: 7*3 = 21 < 165) -> provably survives all hits -> Exact.
        var multiHitSurvives = new EndTurnPreviewReader.EnemyRetaliationInfo(
            Hits: 8,
            TotalDamage: 24,
            DamageBeforeLastHit: 21,
            EffectiveHpBeforeRetaliation: 165,
            RetainedBlock: 0,
            IsPrimaryEnemy: true,
            HasDamageReaction: false,
            PoisonUncertain: false,
            UnpoweredDamageAmplified: false,
            DoomAmount: null);
        Assert.False(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [multiHitSurvives],
            fixedRetaliationPerHit: 3,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Multi-hit enemy at 12 HP hitting 4x4 vs Thorns 5 (3*5 = 15 >= 12) -> can die before hit 4 -> Partial.
        var multiHitCanDie = new EndTurnPreviewReader.EnemyRetaliationInfo(
            Hits: 4,
            TotalDamage: 16,
            DamageBeforeLastHit: 12,
            EffectiveHpBeforeRetaliation: 12,
            RetainedBlock: 0,
            IsPrimaryEnemy: true,
            HasDamageReaction: false,
            PoisonUncertain: false,
            UnpoweredDamageAmplified: false,
            DoomAmount: null);
        Assert.True(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [multiHitCanDie],
            fixedRetaliationPerHit: 5,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Reflect with 20 Block vs 6x3 attacker at 10 HP: reflect before last hit = min(20, 12) = 12 >= 10 -> Partial.
        var reflectMulti = new EndTurnPreviewReader.EnemyRetaliationInfo(
            Hits: 3,
            TotalDamage: 18,
            DamageBeforeLastHit: 12,
            EffectiveHpBeforeRetaliation: 10,
            RetainedBlock: 0,
            IsPrimaryEnemy: true,
            HasDamageReaction: false,
            PoisonUncertain: false,
            UnpoweredDamageAmplified: false,
            DoomAmount: null);
        Assert.True(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [reflectMulti],
            fixedRetaliationPerHit: 0,
            hasReflect: true,
            maxBlockBeforeEnemies: 20,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Reflect with 0 Block deals 0 damage -> Exact.
        Assert.False(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [reflectMulti with { EffectiveHpBeforeRetaliation = 15 }],
            fixedRetaliationPerHit: 0,
            hasReflect: true,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));

        // Combined Thorns (4) + FlameBarrier (4) = 8/hit vs 15 HP 3-hit attacker (2*8 = 16 >= 15) -> Partial.
        Assert.True(EndTurnPreviewReader.CanRetaliationAffectEndTurnPreview(
            [reflectMulti with { EffectiveHpBeforeRetaliation = 15 }],
            fixedRetaliationPerHit: 8,
            hasReflect: false,
            maxBlockBeforeEnemies: 0,
            hasUndyingSigil: false,
            hasGlobalDeathReaction: false,
            hasGlobalDamageGiven: false,
            combatEndAffectsPreview: false));
    }

    [Fact]
    public void DifferentialAoePreviews_OmitUnmodifiedEnemiesAndSurfaceVulnerableDifference()
    {
        var (run, player) = CreateOfflineRun();
        var combat = CreateOfflineCombat(run, player, out _);
        var e1 = AddOfflineEnemy(combat, ModelDb.Monster<BowlbugEgg>().ToMutable(), hp: 40);
        var e2 = AddOfflineEnemy(combat, ModelDb.Monster<BowlbugEgg>().ToMutable(), hp: 40);

        var aoeCard = (CardModel)ModelDb.Card<DaggerSpray>().ToMutable();
        typeof(CardModel).GetField("_owner", Hidden)!.SetValue(aoeCard, player);
        player.PlayerCombatState!.Hand.AddInternal(aoeCard);

        var baseRendered = CardPreviewReader.ReadLiveCard(aoeCard, PileType.Hand);

        // Neither enemy has modifiers: differential previews must be null (0 extra bytes).
        var unmodified = CardPreviewReader.BuildDifferentialTargetPreviews(
            aoeCard,
            PileType.Hand,
            baseRendered.Text,
            [e1, e2],
            c => ReferenceEquals(c, e1) ? "enemy_0" : "enemy_1");
        Assert.Null(unmodified);

        // Apply VulnerablePower to e2 only: only e2 should appear in differential previews with higher damage.
        var vuln = (PowerModel)ModelDb.Power<VulnerablePower>().ToMutable();
        typeof(PowerModel).GetField("_owner", Hidden)!.SetValue(vuln, e2);
        typeof(PowerModel).GetField("_amount", Hidden)!.SetValue(vuln, 2);
        ((List<PowerModel>)typeof(Creature).GetField("_powers", Hidden)!.GetValue(e2)!).Add(vuln);

        var modified = CardPreviewReader.BuildDifferentialTargetPreviews(
            aoeCard,
            PileType.Hand,
            baseRendered.Text,
            [e1, e2],
            c => ReferenceEquals(c, e1) ? "enemy_0" : "enemy_1");
        Assert.NotNull(modified);
        var single = Assert.Single(modified!.Value);
        Assert.Equal("enemy_1", single.Target);
        Assert.NotEqual(baseRendered.Text, single.Text);
        Assert.Contains("6", single.Text, StringComparison.Ordinal); // 4 * 1.5 = 6
    }

    [Fact]
    public void MapObserver_PerNodeUnknownRoomBlacklist_UsesNodeChildrenAndDoesNotLeakStaleShopPrevious()
    {
        var (run, _) = CreateOfflineRun();

        // nodeA's only child is a Shop -> Shop blacklisted (0% shop).
        // nodeB's children include a Monster -> Shop allowed (>0% shop).
        var nodeA = new MapPoint(0, 1) { PointType = MapPointType.Unknown };
        var shopChild = new MapPoint(0, 2) { PointType = MapPointType.Shop };
        nodeA.AddChildPoint(shopChild);

        var nodeB = new MapPoint(1, 1) { PointType = MapPointType.Unknown };
        var monsterChild = new MapPoint(1, 2) { PointType = MapPointType.Monster };
        nodeB.AddChildPoint(monsterChild);

        run.AppendToMapPointHistory(MapPointType.Monster, RoomType.Monster, null);

        var oddsA = MapObserver.CaptureUnknownRoomOdds(run, nodeA, isImmediateDestination: true);
        var oddsB = MapObserver.CaptureUnknownRoomOdds(run, nodeB, isImmediateDestination: true);

        Assert.Equal(0m, oddsA.Shop);
        Assert.True(oddsB.Shop > 0m);
        Assert.True(oddsA.Event > oddsB.Event);

        // Stand in a Shop: immediate '?' nodeB gets Shop blacklisted,
        // while a future-row '?' node (isImmediateDestination: false) does NOT inherit the stale Shop blacklist.
        run.AppendToMapPointHistory(MapPointType.Shop, RoomType.Shop, null);
        var immediateAfterShop = MapObserver.CaptureUnknownRoomOdds(run, nodeB, isImmediateDestination: true);
        var futureRowWhileInShop = MapObserver.CaptureUnknownRoomOdds(run, nodeB, isImmediateDestination: false);
        var futureRowBeforeShop = MapObserver.CaptureUnknownRoomOdds(run, nodeA, isImmediateDestination: false);

        Assert.Equal(0m, immediateAfterShop.Shop);
        Assert.True(futureRowWhileInShop.Shop > 0m);
        Assert.Equal(0m, futureRowBeforeShop.Shop);
    }

    [Fact]
    public void ComputeNextShopRemovalCost_MatchesAscensionInflationAndDiscountRelics()
    {
        // A5 (below Inflation=6): 75 + 25*k
        var (runA5, p5) = CreateOfflineRun(ascensionLevel: 5);
        Assert.Equal(75, GameObserver.ComputeNextShopRemovalCost(runA5, p5));
        p5.ExtraFields.CardShopRemovalsUsed = 2;
        Assert.Equal(125, GameObserver.ComputeNextShopRemovalCost(runA5, p5));

        // A6 (Inflation): 100 + 50*k
        var (runA6, p6) = CreateOfflineRun(ascensionLevel: 6);
        Assert.Equal(100, GameObserver.ComputeNextShopRemovalCost(runA6, p6));
        p6.ExtraFields.CardShopRemovalsUsed = 1;
        Assert.Equal(150, GameObserver.ComputeNextShopRemovalCost(runA6, p6));

        // Hook.ModifyMerchantPrice (e.g. MembershipCard 50% off) discounts the computed removal cost.
        typeof(RunState).GetField("<Modifiers>k__BackingField", Hidden)!.SetValue(runA6, new ModifierModel[] { new HalfPriceModifier() });
        Assert.Equal(75, GameObserver.ComputeNextShopRemovalCost(runA6, p6));

        // Blitz mode uses shop-choice removal (0 gold) -> omit gold quote.
        var (runBlitz, pBlitz) = CreateOfflineRun(ascensionLevel: 5, gameMode: GameMode.Blitz);
        Assert.Null(GameObserver.ComputeNextShopRemovalCost(runBlitz, pBlitz));

        // Hoarder modifier disables shop card removal -> omit gold quote.
        var (runHoarder, pHoarder) = CreateOfflineRun(ascensionLevel: 6);
        typeof(RunState).GetField("<Modifiers>k__BackingField", Hidden)!.SetValue(runHoarder, new ModifierModel[] { new Hoarder() });
        Assert.Null(GameObserver.ComputeNextShopRemovalCost(runHoarder, pHoarder));
    }

    private sealed class HalfPriceModifier : ModifierModel
    {
        public override decimal ModifyMerchantPrice(Player player, MegaCrit.Sts2.Core.Entities.Merchant.MerchantEntry entry, decimal cost)
            => cost * 0.5m;
    }

    [Fact]
    public void ReadActEncounterProgress_TracksElitesNormalCombatsAndWeakPoolIgnoringEventCombats()
    {
        var act1 = (ActModel)RuntimeHelpers.GetUninitializedObject(typeof(Overgrowth));
        var (run, _) = CreateOfflineRun(act: act1);

        run.AppendToMapPointHistory(MapPointType.Monster, RoomType.Monster, new ModelId("ENCOUNTER", "SLIMES_WEAK"));
        run.AppendToMapPointHistory(MapPointType.Unknown, RoomType.Monster, new ModelId("ENCOUNTER", "NIBBITS_WEAK"));
        run.AppendToMapPointHistory(MapPointType.Elite, RoomType.Elite, new ModelId("ENCOUNTER", "BYRDONIS_ELITE"));
        // Event room with a nested combat room in Rooms[1] must NOT count toward normal_combats_this_act.
        run.AppendToMapPointHistory(MapPointType.Unknown, RoomType.Event, new ModelId("EVENT", "DENSE_VEGETATION"));
        run.CurrentMapPointHistoryEntry!.Rooms.Add(new MapPointRoomHistoryEntry
        {
            RoomType = RoomType.Monster,
            ModelId = new ModelId("ENCOUNTER", "DENSE_VEGETATION_EVENT_ENCOUNTER"),
        });

        var (elites, normals, weakCount) = MapObserver.ReadActEncounterProgress(run);
        Assert.Equal<string>(["ENCOUNTER.BYRDONIS_ELITE"], elites);
        Assert.Equal(2, normals);
        Assert.Equal(3, weakCount); // Overgrowth has 3 weak encounters

        // Hive (Act 2) has 2 weak encounters.
        var hiveAct = (ActModel)RuntimeHelpers.GetUninitializedObject(typeof(Hive));
        var (hiveRun, _) = CreateOfflineRun(act: hiveAct);
        var (hiveElites, hiveNormals, hiveWeak) = MapObserver.ReadActEncounterProgress(hiveRun);
        Assert.Empty(hiveElites);
        Assert.Equal(0, hiveNormals);
        Assert.Equal(2, hiveWeak);

        // Blitz mode always uses 1 weak encounter.
        var (blitzRun, _) = CreateOfflineRun(gameMode: GameMode.Blitz, act: act1);
        var (_, _, blitzWeak) = MapObserver.ReadActEncounterProgress(blitzRun);
        Assert.Equal(1, blitzWeak);
    }

    [Fact]
    public void ReadRecentPerformedMoves_ExcludesQueuedNextMoveAndCapsToLastThree()
    {
        var monster = (MonsterModel)ModelDb.Monster<SoulNexus>().ToMutable();
        monster.SetUpForCombat();
        var machine = monster.MoveStateMachine!;
        var rng = new Rng(42);
        var (run, player) = CreateOfflineRun();
        var combat = CreateOfflineCombat(run, player, out var playerCreature);
        var creature = AddOfflineEnemy(combat, monster, hp: 254);

        // Turn 1: RollMove queues SOUL_BURN_MOVE, StateLog has [SOUL_BURN_MOVE], 0 performed yet.
        var move1 = machine.RollMove([playerCreature], creature, rng);
        Assert.Empty(GameObserver.ReadRecentPerformedMoves(monster, combat));

        // Perform Turn 1 move, then roll Turn 2 move -> recent_moves = [move1.StateId].
        machine.OnMovePerformed(move1);
        var move2 = machine.RollMove([playerCreature], creature, rng);
        Assert.Equal<string>([move1.StateId], GameObserver.ReadRecentPerformedMoves(monster, combat));

        // Perform Turn 2, 3, 4 moves and roll Turn 5 -> recent_moves = last 3 performed [move2, move3, move4].
        machine.OnMovePerformed(move2);
        var move3 = machine.RollMove([playerCreature], creature, rng);
        machine.OnMovePerformed(move3);
        var move4 = machine.RollMove([playerCreature], creature, rng);
        machine.OnMovePerformed(move4);
        var move5 = machine.RollMove([playerCreature], creature, rng);

        var recent = GameObserver.ReadRecentPerformedMoves(monster, combat);
        Assert.Equal<string>([move2.StateId, move3.StateId, move4.StateId], recent);
        Assert.NotEqual(move5.StateId, recent[^1]); // queued move5 is NOT appended as performed

        // Live history (MonsterPerformedMoveEntry) accurately records forced/stunned moves instead of canceled StateLog rolls.
        var forcedEnrage = new MoveState("ENRAGE_MOVE", _ => Task.CompletedTask, new BuffIntent());
        var history = new CombatHistory();
        var entries = new[]
        {
            new MonsterPerformedMoveEntry(monster, move1, [playerCreature], 1, CombatSide.Enemy, history, [player]),
            new MonsterPerformedMoveEntry(monster, forcedEnrage, [playerCreature], 2, CombatSide.Enemy, history, [player]),
        };
        var fromHistory = GameObserver.ReadRecentPerformedMoves(monster, combat, entries);
        Assert.Equal<string>([move1.StateId, "ENRAGE_MOVE"], fromHistory);
    }

    [Fact]
    public void Top5CombatCriticalExtractors_ResolveCleanlyWithZeroGaps()
    {
        // 1. POWER.GIGANTIFICATION_POWER
        var (gigText, gigGaps) = PowerMechanismReader.Describe(typeof(GigantificationPower));
        Assert.Empty(gigGaps);
        Assert.NotNull(gigText);
        Assert.Contains("×3", gigText!, StringComparison.Ordinal);
        Assert.Contains("Attack", gigText!, StringComparison.Ordinal);

        // 2. POWER.CURIOUS_POWER
        var (curiousText, curiousGaps) = PowerMechanismReader.Describe(typeof(CuriousPower));
        Assert.Empty(curiousGaps);
        Assert.NotNull(curiousText);
        Assert.Contains("Power", curiousText!, StringComparison.Ordinal);
        Assert.Contains("-stacks Energy", curiousText!, StringComparison.Ordinal);
        Assert.Contains("minimum 0", curiousText!, StringComparison.Ordinal);

        // 3. RELIC.BOOK_OF_FIVE_RINGS
        var ringsRule = RelicMechanismReader.Read(ModelDb.Relic<BookOfFiveRings>(), "eng");
        Assert.NotNull(ringsRule);
        Assert.Contains("5", ringsRule!, StringComparison.Ordinal);
        Assert.Contains("Deck", ringsRule!, StringComparison.Ordinal);
        Assert.Contains("20 HP", ringsRule!, StringComparison.Ordinal);

        // 4. RELIC.WUPPY (+ POWER.WUPPYS_LOYALTY_POWER)
        var wuppyRule = RelicMechanismReader.Read(ModelDb.Relic<MegaCrit.Sts2.Core.Models.Relics.Wuppy>(), "eng");
        Assert.NotNull(wuppyRule);
        Assert.Contains("MONSTER.WUPPY", wuppyRule!, StringComparison.Ordinal);
        Assert.Contains("POWER.WUPPYS_LOYALTY_POWER", wuppyRule!, StringComparison.Ordinal);
        Assert.Contains("Rest Site", wuppyRule!, StringComparison.Ordinal);
        var (loyaltyText, loyaltyGaps) = PowerMechanismReader.Describe(typeof(WuppysLoyaltyPower));
        Assert.Empty(loyaltyGaps);
        Assert.NotNull(loyaltyText);

        // 5. CARD.NEOWS_FURY
        var furyRule = ItemMechanismReader.ReadCard(ModelDb.Card<NeowsFury>(), "eng");
        Assert.NotNull(furyRule);
        Assert.Contains("discard pile", furyRule!, StringComparison.Ordinal);
        Assert.Contains("open hand slots", furyRule!, StringComparison.Ordinal);
        Assert.DoesNotContain("overflows", furyRule!, StringComparison.Ordinal);
    }
}
