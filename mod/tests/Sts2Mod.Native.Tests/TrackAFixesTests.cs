using System.Reflection;
using System.Runtime.CompilerServices;
using MegaCrit.Sts2.Core.CardSelection;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Combat.History;
using MegaCrit.Sts2.Core.Combat.History.Entries;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Entities.Enchantments;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Entities.Relics;
using MegaCrit.Sts2.Core.GameActions.Multiplayer;
using MegaCrit.Sts2.Core.Hooks;
using MegaCrit.Sts2.Core.Localization;
using MegaCrit.Sts2.Core.Localization.DynamicVars;
using MegaCrit.Sts2.Core.Map;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Acts;
using MegaCrit.Sts2.Core.Models.Cards;
using MegaCrit.Sts2.Core.Models.Characters;
using MegaCrit.Sts2.Core.Models.Enchantments;
using MegaCrit.Sts2.Core.Models.Events;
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
using MegaCrit.Sts2.Core.Timeline;
using MegaCrit.Sts2.Core.Timeline.Epochs;
using MegaCrit.Sts2.Core.Unlocks;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;
using Sts2Mod.Observation;
using Xunit;

namespace Sts2Mod.Native.Tests;

[Collection(HarmonyPatchCollection.Name)]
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

    // Other native tests depend on missing enchantment titles to exercise ID-only output.
    private sealed class PreviewLocalization : IDisposable
    {
        private readonly Dictionary<string, LocTable> _tables =
            (Dictionary<string, LocTable>)typeof(LocManager).GetField("_tables", Hidden)!.GetValue(LocManager.Instance)!;
        private readonly LocTable _cards;
        private readonly LocTable _enchantments;

        public PreviewLocalization()
        {
            _cards = _tables["cards"];
            _enchantments = _tables["enchantments"];
            _tables["cards"] = new LocTable("cards", new Dictionary<string, string>
            {
                ["UNLEASH.title"] = "UNLEASH",
                ["UNLEASH.description"] = "Deal {CalculatedDamage:diff()} damage.",
                ["PROTECTOR.title"] = "PROTECTOR",
                ["PROTECTOR.description"] = "Deal {CalculatedDamage:diff()} damage.",
                ["SQUEEZE.title"] = "SQUEEZE",
                ["SQUEEZE.description"] = "Deal {CalculatedDamage:diff()} damage.",
                ["TWIN_SHOT.title"] = "Twin Shot",
                ["TWIN_SHOT.description"] = "Deal {Damage:diff()} damage twice.",
                ["HAZE.title"] = "Haze",
                ["HAZE.description"] = "Apply {PoisonPower:diff()} poison and {WeakPower:diff()} weak.",
                ["BORROWED_TIME.title"] = "Borrowed Time",
                ["BORROWED_TIME.description"] = "Gain {Energy:diff()} energy.",
            }, _cards);
            _tables["enchantments"] = new LocTable("enchantments", new Dictionary<string, string>
            {
                ["SHARP.title"] = "Sharp",
                ["SHARP.description"] = "Deal {Amount} additional damage.",
                ["SOWN.title"] = "Sown",
                ["SOWN.extraCardText"] = "Gain {Amount} energy.",
                ["SOWN.description"] = "The first time, gain {Amount} energy.",
                ["VIGOROUS.title"] = "Vigorous",
                ["VIGOROUS.description"] = "The first time, deal {Amount} extra damage.",
            }, _enchantments);
        }

        public void Dispose()
        {
            _tables["cards"] = _cards;
            _tables["enchantments"] = _enchantments;
        }
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void EnchantmentPreview_IsLocalToTheActiveHandRender(bool damage)
    {
        using var localization = new PreviewLocalization();
        var (run, player) = CreateOfflineRun();
        var combat = CreateOfflineCombat(run, player, out _);
        var enemy = AddOfflineEnemy(combat, ModelDb.Monster<BowlbugEgg>().ToMutable(), hp: 40);
        var card = (CardModel)(damage ? ModelDb.Card<DaggerSpray>().ToMutable() : ModelDb.Card<BorrowedTime>().ToMutable());
        typeof(CardModel).GetField("_owner", Hidden)!.SetValue(card, player);
        player.PlayerCombatState!.Hand.AddInternal(card);
        var enchantment = (EnchantmentModel)(damage
            ? ModelDb.Enchantment<Vigorous>().ToMutable()
            : ModelDb.Enchantment<Sown>().ToMutable());
        card.EnchantInternal(enchantment, damage ? 8 : 1);
        enchantment.ModifyCard();
        var original = card.DynamicVars;
        var originalEnchantment = enchantment.DynamicVars;

        var rendered = CardPreviewReader.ReadLiveCard(card, PileType.Hand);
        Assert.Equal(new EnchantmentPreview(!damage, damage), rendered.Entry.EnchantmentPreview);
        Assert.Contains(damage ? "12 damage" : "Gain 4 energy.\n[purple]Gain 1 energy.", rendered.Text);
        Assert.Same(original, card.DynamicVars);
        Assert.Same(originalEnchantment, enchantment.DynamicVars);
        Assert.Null(CardPreviewReader.ReadLiveCard(card, PileType.Draw).Entry.EnchantmentPreview);

        var target = CardPreviewReader.ReadLiveCard(card, PileType.Hand, target: enemy);
        var combined = CardPreviewReader.WithTargetPreviews(rendered, [(enemy, target)], _ => "e1", differential: false);
        Assert.Equal(rendered.Entry.EnchantmentPreview, combined.Entry.EnchantmentPreview);
        Assert.Equal(target.Text, Assert.Single(combined.Entry.Previews!.Value).Text);
        var unknown = rendered with { Entry = rendered.Entry with { EnchantmentPreview = null } };
        var differential = CardPreviewReader.WithTargetPreviews(rendered, [(enemy, unknown)], _ => "e1", differential: true);
        Assert.Null(differential.Entry.Previews);
        Assert.Null(differential.Entry.EnchantmentPreview);

        enchantment.Status = EnchantmentStatus.Disabled;
        var disabled = CardPreviewReader.ReadLiveCard(card, PileType.Hand);
        Assert.Null(disabled.Entry.EnchantmentPreview);
        Assert.Equal("disabled", disabled.Entry.Enchantment!.Status);
        Assert.Equal(rendered.ModifierDescriptions, disabled.ModifierDescriptions);
        Assert.Contains(damage ? "4 damage" : "Gain 4 energy.", disabled.Text);
        Assert.DoesNotContain("[purple]", disabled.Text);
    }

    [Fact]
    public void EnchantmentPreview_OmitsFragmentsThatCoincideAfterStylingIsRemoved()
    {
        using var localization = new PreviewLocalization();
        var (run, player) = CreateOfflineRun();
        CreateOfflineCombat(run, player, out _);
        var card = (CardModel)ModelDb.Card<BorrowedTime>().ToMutable();
        typeof(CardModel).GetField("_owner", Hidden)!.SetValue(card, player);
        player.PlayerCombatState!.Hand.AddInternal(card);
        card.DynamicVars.Energy.UpgradeValueBy(-3);
        card.EnchantInternal((EnchantmentModel)ModelDb.Enchantment<Sown>().ToMutable(), 1);

        var rendered = CardPreviewReader.ReadLiveCard(card, PileType.Hand);
        Assert.Contains("[green]", rendered.Text);
        Assert.Equal("Gain 1 energy.\nGain 1 energy.", SemanticText.Plain(rendered.Text!, "eng"));
        Assert.Null(rendered.Entry.EnchantmentPreview);
    }

    private static void DamagePreviewPostfix(ref decimal __result) => __result = 1;

    private static int _formatCalls;
    private static void CountFormatting() => _formatCalls++;

    [Theory]
    [InlineData(typeof(LocString), nameof(LocString.GetRawText))]
    [InlineData(typeof(DynamicVar), nameof(DynamicVar.ToHighlightedString))]
    public void PreviewAttribution_DoesNotInvokePatchedFormattersAgain(Type type, string name)
    {
        using var localization = new PreviewLocalization();
        var (run, player) = CreateOfflineRun();
        CreateOfflineCombat(run, player, out _);
        var card = (CardModel)ModelDb.Card<DaggerSpray>().ToMutable();
        typeof(CardModel).GetField("_owner", Hidden)!.SetValue(card, player);
        player.PlayerCombatState!.Hand.AddInternal(card);
        card.EnchantInternal((EnchantmentModel)ModelDb.Enchantment<Vigorous>().ToMutable(), 8);

        var harmony = new HarmonyLib.Harmony("thirdparty.test.format.preview");
        var method = type.GetMethod(name)!;
        try
        {
            harmony.Patch(method, postfix: new HarmonyLib.HarmonyMethod(typeof(TrackAFixesTests), nameof(CountFormatting)));
            _formatCalls = 0;
            CardPreviewReader.ReadLiveCard(card, PileType.Draw);
            var nativeCalls = _formatCalls;
            _formatCalls = 0;
            var hand = CardPreviewReader.ReadLiveCard(card, PileType.Hand);
            Assert.Equal(nativeCalls, _formatCalls);
            Assert.Null(hand.Entry.EnchantmentPreview);
        }
        finally
        {
            harmony.Unpatch(method, HarmonyLib.HarmonyPatchType.Postfix, harmony.Id);
        }
    }

    [Fact]
    public void EnchantmentPreview_OmitsDamageWhenGlobalCalculationIsPatched()
    {
        using var localization = new PreviewLocalization();
        var (run, player) = CreateOfflineRun();
        CreateOfflineCombat(run, player, out _);
        var card = (CardModel)ModelDb.Card<DaggerSpray>().ToMutable();
        typeof(CardModel).GetField("_owner", Hidden)!.SetValue(card, player);
        player.PlayerCombatState!.Hand.AddInternal(card);
        card.EnchantInternal((EnchantmentModel)ModelDb.Enchantment<Vigorous>().ToMutable(), 8);

        var harmony = new HarmonyLib.Harmony("thirdparty.test.damage.preview");
        var method = typeof(Hook).GetMethod(nameof(Hook.ModifyDamage))!;
        var postfix = typeof(TrackAFixesTests).GetMethod(nameof(DamagePreviewPostfix), BindingFlags.Static | BindingFlags.NonPublic)!;
        try
        {
            harmony.Patch(method, postfix: new HarmonyLib.HarmonyMethod(postfix));
            var patched = CardPreviewReader.ReadLiveCard(card, PileType.Hand);
            Assert.Null(patched.Entry.EnchantmentPreview);
        }
        finally
        {
            harmony.Unpatch(method, HarmonyLib.HarmonyPatchType.Postfix, harmony.Id);
        }
        Assert.True(CardPreviewReader.ReadLiveCard(card, PileType.Hand).Entry.EnchantmentPreview?.Damage);
    }

    [Fact]
    public void DamageHp_TracksTheNativeMultiplierAcrossHpChangesAndTargets()
    {
        using var localization = new PreviewLocalization();
        var (run, player) = CreateOfflineRun();
        var combat = CreateOfflineCombat(run, player, out var owner);
        var enemy = AddOfflineEnemy(combat, ModelDb.Monster<BowlbugEgg>().ToMutable());
        var osty = new Creature(ModelDb.Monster<Osty>().ToMutable(), owner.Side, null);
        typeof(Creature).GetField("<CombatState>k__BackingField", Hidden)!.SetValue(osty, combat);
        osty.SetMaxHpInternal(6);
        osty.SetCurrentHpInternal(1);
        player.PlayerCombatState!.AddPetInternal(osty);

        CardModel HandCard(CardModel model)
        {
            var card = (CardModel)model.ToMutable();
            typeof(CardModel).GetField("_owner", Hidden)!.SetValue(card, player);
            player.PlayerCombatState.Hand.AddInternal(card);
            return card;
        }
        var unleash = HandCard(ModelDb.Card<Unleash>());
        var protector = HandCard(ModelDb.Card<Protector>());
        var squeeze = HandCard(ModelDb.Card<Squeeze>());
        var field = typeof(CombatManager).GetField("_turnState", Hidden)!;
        var prior = field.GetValue(CombatManager.Instance);
        var turn = Activator.CreateInstance(field.FieldType, Hidden, null, [combat], null)!;
        var harmony = new HarmonyLib.Harmony("sts2-harness.sts2agent");
        try
        {
            field.SetValue(CombatManager.Instance, turn);
            field.FieldType.GetField("<IsInProgress>k__BackingField", Hidden)!.SetValue(turn, true);
            var original = CardPreviewReader.ReadLiveCard(unleash, PileType.Hand);
            harmony.CreateClassProcessor(typeof(PreviewModifierCapture)).Patch();
            var hand = CardPreviewReader.ReadLiveCard(unleash, PileType.Hand);
            Assert.Equal(original.Text, hand.Text);
            Assert.Equal("Deal 7 damage.", SemanticText.Plain(hand.Text!, "eng"));
            Assert.Equal(new DamageHpSource("MONSTER.OSTY", DamageHpStat.CurrentHp, 1), hand.Entry.GlobalPreview?.DamageHp);
            Assert.Equal("\"current_hp\"", JsonContract.Serialize(hand.Entry.GlobalPreview!.DamageHp!.Stat));
            var vulnerable = (PowerModel)ModelDb.Power<VulnerablePower>().ToMutable();
            typeof(PowerModel).GetField("_owner", Hidden)!.SetValue(vulnerable, enemy);
            typeof(PowerModel).GetField("_amount", Hidden)!.SetValue(vulnerable, 2);
            ((List<PowerModel>)typeof(Creature).GetField("_powers", Hidden)!.GetValue(enemy)!).Add(vulnerable);
            var target = CardPreviewReader.ReadLiveCard(unleash, PileType.Hand, target: enemy);
            Assert.Equal("Deal 10 damage.", SemanticText.Plain(target.Text!, "eng"));
            var combined = CardPreviewReader.WithTargetPreviews(hand, [(enemy, target)], _ => "e1", differential: false);
            Assert.Equal(hand.Entry.GlobalPreview, combined.Entry.GlobalPreview);
            Assert.Null(CardPreviewReader.ReadLiveCard(unleash, PileType.Draw).Entry.GlobalPreview);
            Assert.Null(CardPreviewReader.ReadLiveCard(squeeze, PileType.Hand).Entry.GlobalPreview);
            var max = CardPreviewReader.ReadLiveCard(protector, PileType.Hand);
            Assert.Equal("Deal 16 damage.", SemanticText.Plain(max.Text!, "eng"));
            Assert.Equal(new DamageHpSource("MONSTER.OSTY", DamageHpStat.MaxHp, 6), max.Entry.GlobalPreview?.DamageHp);
            Assert.Equal("\"max_hp\"", JsonContract.Serialize(max.Entry.GlobalPreview!.DamageHp!.Stat));

            osty.SetCurrentHpInternal(6);
            var healed = CardPreviewReader.ReadLiveCard(unleash, PileType.Hand);
            Assert.Equal("Deal 12 damage.", SemanticText.Plain(healed.Text!, "eng"));
            Assert.Equal(new DamageHpSource("MONSTER.OSTY", DamageHpStat.CurrentHp, 6), healed.Entry.GlobalPreview?.DamageHp);
            Assert.Equal(max.Entry.GlobalPreview, CardPreviewReader.ReadLiveCard(protector, PileType.Hand).Entry.GlobalPreview);
            var mixed = CardPreviewReader.WithTargetPreviews(healed, [(enemy, target)], _ => "e1", differential: false);
            Assert.Null(mixed.Entry.GlobalPreview);

            unleash.UpgradeInternal();
            Assert.Equal(healed.Entry.GlobalPreview, CardPreviewReader.ReadLiveCard(unleash, PileType.Hand).Entry.GlobalPreview);
            var external = new HarmonyLib.Harmony("thirdparty.test.hp.preview");
            MethodInfo[] methods =
            [
                typeof(CalculatedVar).GetMethod(nameof(CalculatedVar.Calculate))!,
                typeof(CalculatedDamageVar).GetProperty(nameof(CalculatedDamageVar.IsFromOsty))!.GetMethod!,
                typeof(DynamicVar).GetProperty(nameof(DynamicVar.BaseValue))!.GetMethod!,
            ];
            foreach (var method in methods)
            {
                try
                {
                    external.Patch(method, postfix: new HarmonyLib.HarmonyMethod(typeof(TrackAFixesTests), nameof(CountFormatting)));
                    // The blocked hand render runs the same native preview with source capture disabled.
                    _formatCalls = 0;
                    CardPreviewReader.ReadLiveCard(unleash, PileType.Hand, blockedByNoRetrievedArrow: true);
                    var nativeCalls = _formatCalls;
                    _formatCalls = 0;
                    Assert.Null(CardPreviewReader.ReadLiveCard(unleash, PileType.Hand).Entry.GlobalPreview);
                    Assert.Equal(nativeCalls, _formatCalls);
                }
                finally
                {
                    external.Unpatch(method, HarmonyLib.HarmonyPatchType.Postfix, external.Id);
                }
                Assert.Equal(healed.Entry.GlobalPreview, CardPreviewReader.ReadLiveCard(unleash, PileType.Hand).Entry.GlobalPreview);
            }
            osty.SetCurrentHpInternal(0);
            Assert.Null(CardPreviewReader.ReadLiveCard(unleash, PileType.Hand).Entry.GlobalPreview);
            Assert.Null(CardPreviewReader.ReadLiveCard(protector, PileType.Hand).Entry.GlobalPreview);
        }
        finally
        {
            field.SetValue(CombatManager.Instance, prior);
            foreach (var name in new[] { nameof(Hook.ModifyDamage), nameof(Hook.ModifyPowerAmountGiven) })
                harmony.Unpatch(typeof(Hook).GetMethod(name)!, HarmonyLib.HarmonyPatchType.Postfix, harmony.Id);
        }
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void GlobalPreview_TracksOnlyAppliedHandModifiersAcrossTargets(bool arrow)
    {
        using var localization = new PreviewLocalization();
        var (run, player) = CreateOfflineRun();
        var combat = CreateOfflineCombat(run, player, out var owner);
        var left = AddOfflineEnemy(combat, ModelDb.Monster<BowlbugEgg>().ToMutable());
        var right = AddOfflineEnemy(combat, ModelDb.Monster<BowlbugEgg>().ToMutable());
        var card = (CardModel)(arrow ? (CardModel)ModelDb.Card<TwinShot>() : ModelDb.Card<Haze>()).ToMutable();
        typeof(CardModel).GetField("_owner", Hidden)!.SetValue(card, player);
        player.PlayerCombatState!.Hand.AddInternal(card);
        var aim = (PowerModel)ModelDb.Power<AimPower>().ToMutable();
        typeof(PowerModel).GetField("_owner", Hidden)!.SetValue(aim, owner);
        typeof(PowerModel).GetField("_amount", Hidden)!.SetValue(aim, 6);
        var powers = (List<PowerModel>)typeof(Creature).GetField("_powers", Hidden)!.GetValue(owner)!;
        var skull = (RelicModel)ModelDb.Relic<SneckoSkull>().ToMutable();
        skull.Owner = player;
        var relics = (List<RelicModel>)typeof(Player).GetField("_relics", Hidden)!.GetValue(player)!;
        powers.Add(aim);
        relics.Add(skull);
        if (arrow)
        {
            card.UpgradeInternal();
            var sharp = (EnchantmentModel)ModelDb.Enchantment<Sharp>().ToMutable();
            card.EnchantInternal(sharp, 3);
            sharp.ModifyCard();
        }

        var field = typeof(CombatManager).GetField("_turnState", Hidden)!;
        var prior = field.GetValue(CombatManager.Instance);
        var turn = Activator.CreateInstance(field.FieldType, Hidden, null, [combat], null)!;
        var running = field.FieldType.GetField("<IsInProgress>k__BackingField", Hidden)!;
        var harmony = new HarmonyLib.Harmony("sts2-harness.sts2agent");
        try
        {
            field.SetValue(CombatManager.Instance, turn);
            running.SetValue(turn, true);
            var original = CardPreviewReader.ReadLiveCard(card, PileType.Hand);
            harmony.CreateClassProcessor(typeof(PreviewModifierCapture)).Patch();
            var hand = CardPreviewReader.ReadLiveCard(card, PileType.Hand);
            Assert.Equal(original.Text, hand.Text);
            Assert.Equal(arrow ? "Deal 20 damage twice." : "Apply 5 poison and 1 weak.",
                SemanticText.Plain(hand.Text!, "eng"));
            var expected = arrow ? new GlobalPreview(aim.Id.ToString(), null) : new GlobalPreview(null, skull.Id.ToString());
            Assert.Equal(expected, hand.Entry.GlobalPreview);
            if (arrow)
            {
                Assert.True(hand.Entry.EnchantmentPreview?.Damage);
                Assert.Null(CardPreviewReader.ReadLiveCard(card, PileType.Hand, blockedByNoRetrievedArrow: true).Entry.GlobalPreview);
            }
            Assert.Null(CardPreviewReader.ReadLiveCard(card, PileType.Draw).Entry.GlobalPreview);
            var a = CardPreviewReader.ReadLiveCard(card, PileType.Hand, target: left);
            var b = CardPreviewReader.ReadLiveCard(card, PileType.Hand, target: right);
            var combined = CardPreviewReader.WithTargetPreviews(hand, [(left, a), (right, b)], _ => "enemy", differential: true);
            Assert.Equal(expected, combined.Entry.GlobalPreview);
            var unknown = b with { Entry = b.Entry with { GlobalPreview = null } };
            var mixed = CardPreviewReader.WithTargetPreviews(hand, [(left, a), (right, unknown)], _ => "enemy", differential: true);
            Assert.Null(mixed.Entry.GlobalPreview);
            Assert.Null(mixed.Entry.Previews);
            Assert.Equal(hand.Entry.EnchantmentPreview, mixed.Entry.EnchantmentPreview);

            if (!arrow)
            {
                // A starting combat can still accept effects before IsInProgress is true.
                field.SetValue(CombatManager.Instance, null);
                var outsideCombat = CardPreviewReader.ReadLiveCard(card, PileType.Hand);
                Assert.Equal("Apply 4 poison and 1 weak.", SemanticText.Plain(outsideCombat.Text!, "eng"));
                Assert.Null(outsideCombat.Entry.GlobalPreview);
                field.SetValue(CombatManager.Instance, turn);
            }
            powers.Remove(aim);
            relics.Remove(skull);
            Assert.Null(CardPreviewReader.ReadLiveCard(card, PileType.Hand).Entry.GlobalPreview);
        }
        finally
        {
            field.SetValue(CombatManager.Instance, prior);
            foreach (var name in new[] { nameof(Hook.ModifyDamage), nameof(Hook.ModifyPowerAmountGiven) })
                harmony.Unpatch(typeof(Hook).GetMethod(name)!, HarmonyLib.HarmonyPatchType.Postfix, harmony.Id);
        }
    }

    private sealed class ConditionalAutoPlay : CardModel
    {
        public ConditionalAutoPlay() : base(1, CardType.Skill, CardRarity.Token, TargetType.Self) { }

        protected override async Task OnPlay(PlayerChoiceContext choiceContext, CardPlay cardPlay)
        {
            var prefs = new CardSelectorPrefs(SelectionScreenPrompt, 1);
            var card = (await CardSelectCmd.FromHand(choiceContext, Owner, prefs, null, this)).FirstOrDefault();
            if (card is null || !IsUpgraded)
                return;
            for (var i = 0; i < DynamicVars.Repeat.IntValue; i++)
                await CardCmd.AutoPlay(choiceContext, card, null);
        }
    }

    private sealed class ReselectingAutoPlay : CardModel
    {
        public ReselectingAutoPlay() : base(1, CardType.Skill, CardRarity.Token, TargetType.Self) { }

        protected override async Task OnPlay(PlayerChoiceContext choiceContext, CardPlay cardPlay)
        {
            var prefs = new CardSelectorPrefs(SelectionScreenPrompt, 1);
            for (var i = 0; i < DynamicVars.Repeat.IntValue; i++)
            {
                var card = (await CardSelectCmd.FromHand(choiceContext, Owner, prefs, null, this)).FirstOrDefault();
                if (card is null)
                    return;
                await CardCmd.AutoPlay(choiceContext, card, null);
            }
        }
    }

    [Fact]
    public void RepeatedAutoPlay_DoesNotGeneralizeConditionalOrRepeatedSelections()
    {
        Assert.Null(ItemMechanismReader.DescribeCard(new ConditionalAutoPlay(), out var conditionalGap));
        Assert.NotNull(conditionalGap);
        Assert.Null(ItemMechanismReader.DescribeCard(new ReselectingAutoPlay(), out var reselectGap));
        Assert.NotNull(reselectGap);
    }

    [Fact]
    public async Task RepeatedAutoPlay_ChecksPlayLimitsAgainEvenForTheSameCard()
    {
        var (run, player) = CreateOfflineRun();
        CreateOfflineCombat(run, player, out var owner);
        var card = (CardModel)ModelDb.Card<Alignment>().ToMutable();
        typeof(CardModel).GetField("_owner", Hidden)!.SetValue(card, player);
        player.PlayerCombatState!.Hand.AddInternal(card);
        card.UpgradeInternal();
        card.AfflictInternal((AfflictionModel)ModelDb.Affliction<MegaCrit.Sts2.Core.Models.Afflictions.Bound>().ToMutable(), 3);
        var chains = (PowerModel)ModelDb.Power<ChainsOfBindingPower>().ToMutable();
        typeof(PowerModel).GetField("_owner", Hidden)!.SetValue(chains, owner);
        typeof(PowerModel).GetField("_amount", Hidden)!.SetValue(chains, 3);

        Assert.True(chains.ShouldPlay(card, AutoPlayType.Default));
        await chains.BeforeCardPlayed(new CardPlay
        {
            Card = card, Player = player, Target = null, IsAutoPlay = true,
            Resources = default, ResultPile = PileType.Discard, PlayIndex = 0, PlayCount = 1,
        });
        Assert.False(chains.ShouldPlay(card, AutoPlayType.Default));
        Assert.False(chains.ShouldPlay(card, AutoPlayType.None));
        card.ClearAfflictionInternal();
        Assert.True(chains.ShouldPlay(card, AutoPlayType.Default));

        var rule = ItemMechanismReader.DescribeCard(ModelDb.Card<DecisionsDecisions>());
        Assert.Contains("separate automatic play attempts", rule);
        Assert.Contains("same card", rule);
        Assert.DoesNotContain("separate automatic play attempts",
            ItemMechanismReader.DescribeCard(ModelDb.Card<BouncingFlask>()) ?? "");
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
        CardEntry Preview() => CardPreviewReader.WithTargetPreviews(
            baseRendered,
            new[] { e1, e2 }.Select(c => (c, CardPreviewReader.ReadLiveCard(aoeCard, PileType.Hand, target: c))),
            c => ReferenceEquals(c, e1) ? "enemy_0" : "enemy_1",
            differential: true).Entry;
        var unmodified = Preview().Previews;
        Assert.Null(unmodified);

        // Apply VulnerablePower to e2 only: only e2 should appear in differential previews with higher damage.
        var vuln = (PowerModel)ModelDb.Power<VulnerablePower>().ToMutable();
        typeof(PowerModel).GetField("_owner", Hidden)!.SetValue(vuln, e2);
        typeof(PowerModel).GetField("_amount", Hidden)!.SetValue(vuln, 2);
        ((List<PowerModel>)typeof(Creature).GetField("_powers", Hidden)!.GetValue(e2)!).Add(vuln);

        var modified = Preview().Previews;
        Assert.NotNull(modified);
        var single = Assert.Single(modified!.Value);
        Assert.Equal("enemy_1", single.Target);
        Assert.NotEqual(baseRendered.Text, single.Text);
        Assert.Contains("6", single.Text, StringComparison.Ordinal); // 4 * 1.5 = 6
    }

    [Fact]
    public void MapObserver_CaptureUnknownEventPool_PreservesStateFiltersVisitedEpochsAndDetectsForcedOverride()
    {
        var act1Overgrowth = (ActModel)RuntimeHelpers.GetUninitializedObject(typeof(Overgrowth));
        var act1Underdocks = (ActModel)RuntimeHelpers.GetUninitializedObject(typeof(Underdocks));
        var act2Hive = (ActModel)RuntimeHelpers.GetUninitializedObject(typeof(Hive));
        var act3Glory = (ActModel)RuntimeHelpers.GetUninitializedObject(typeof(Glory));
        var (run, player) = CreateOfflineRun(act: act1Overgrowth);

        static UnlockState CreateUnlockState(int numberOfRuns = 10, params string[] epochIds)
        {
            var state = (UnlockState)RuntimeHelpers.GetUninitializedObject(typeof(UnlockState));
            typeof(UnlockState).GetField("_unlockedEpochIds", Hidden)!.SetValue(state, new HashSet<string>(epochIds));
            typeof(UnlockState).GetField("_encountersSeen", Hidden)!.SetValue(state, new HashSet<ModelId>());
            typeof(UnlockState).GetField("<NumberOfRuns>k__BackingField", Hidden)!.SetValue(state, numberOfRuns);
            return state;
        }

        var allEventEpochs = CreateUnlockState(10, EpochModel.AllEpochIds.ToArray());
        var noEventEpochs = CreateUnlockState(
            10,
            EpochModel.AllEpochIds
                .Where(id => id != EpochModel.GetId<Event1Epoch>()
                             && id != EpochModel.GetId<Event2Epoch>()
                             && id != EpochModel.GetId<Event3Epoch>())
                .ToArray());

        typeof(RunState).GetField("<Acts>k__BackingField", Hidden)!.SetValue(run, (IReadOnlyList<ActModel>)[act1Overgrowth, act2Hive, act3Glory]);
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, allEventEpochs);
        typeof(Player).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(player, allEventEpochs);
        typeof(RunState).GetField("_visitedEventIds", Hidden)!.SetValue(run, new HashSet<ModelId>());
        typeof(RunState).GetField("<SharedRelicGrabBag>k__BackingField", Hidden)!.SetValue(run, new RelicGrabBag(refreshAllowed: false));

        var playerCreature = new Creature(player, 80, 80);
        typeof(Player).GetField("<Creature>k__BackingField", Hidden)!.SetValue(player, playerCreature);
        typeof(Player).GetField("_gold", Hidden)!.SetValue(player, 200);

        var dequesField = typeof(RelicGrabBag).GetField("_deques", BindingFlags.Instance | BindingFlags.NonPublic)!;

        // Disallowed single-player MassiveScroll: snapshot returns false while preserving the deque entry (native HasAvailableRelics removes it).
        var disallowedOnlyBag = new RelicGrabBag(refreshAllowed: false);
        disallowedOnlyBag.Populate([ModelDb.Relic<MassiveScroll>()], new Rng(5));
        typeof(Player).GetField("<RelicGrabBag>k__BackingField", Hidden)!.SetValue(player, disallowedOnlyBag);
        var disallowedBefore = ((Dictionary<RelicRarity, List<RelicModel>>)dequesField.GetValue(disallowedOnlyBag)!)
            .Values.Sum(list => list.Count);
        Assert.Equal(1, disallowedBefore);
        Assert.False(MapObserver.HasAvailableRelicsReadOnly(disallowedOnlyBag, run));
        var poolWithoutAllowedRelics = MapObserver.ObserveUnknownEventPoolCached(run);
        Assert.NotNull(poolWithoutAllowedRelics);
        Assert.DoesNotContain(poolWithoutAllowedRelics!.EligibleEvents, ev => ev.DefinitionId == "EVENT.LUMINOUS_CHOIR");
        var disallowedAfter = ((Dictionary<RelicRarity, List<RelicModel>>)dequesField.GetValue(disallowedOnlyBag)!)
            .Values.Sum(list => list.Count);
        Assert.Equal(1, disallowedAfter);

        // Adding an allowed relic to RelicGrabBag must invalidate the cached pool immediately.
        var cachedBeforeGrabBagChange = MapObserver.ObserveUnknownEventPoolCached(run);
        Assert.Same(poolWithoutAllowedRelics, cachedBeforeGrabBagChange);
        var disallowedDeques = (Dictionary<RelicRarity, List<RelicModel>>)dequesField.GetValue(disallowedOnlyBag)!;
        if (!disallowedDeques.TryGetValue(RelicRarity.Common, out var commonList))
        {
            commonList = [];
            disallowedDeques[RelicRarity.Common] = commonList;
        }
        commonList.Add(ModelDb.Relic<Vajra>());
        var poolAfterGrabBagAdd = MapObserver.ObserveUnknownEventPoolCached(run);
        Assert.NotSame(poolWithoutAllowedRelics, poolAfterGrabBagAdd);
        Assert.Contains(poolAfterGrabBagAdd!.EligibleEvents, ev => ev.DefinitionId == "EVENT.LUMINOUS_CHOIR");

        // Mixed bag with disallowed MassiveScroll + allowed Vajra: LuminousChoir is eligible and _deques stays untouched.
        var grabBag = new RelicGrabBag(refreshAllowed: false);
        grabBag.Populate([ModelDb.Relic<MassiveScroll>(), ModelDb.Relic<Vajra>()], new Rng(7));
        typeof(Player).GetField("<RelicGrabBag>k__BackingField", Hidden)!.SetValue(player, grabBag);
        var rawDeques = (Dictionary<RelicRarity, List<RelicModel>>)dequesField.GetValue(grabBag)!;
        var dequesBefore = rawDeques.ToDictionary(kvp => kvp.Key, kvp => kvp.Value.ToList());

        var pool = MapObserver.CaptureUnknownEventPool(run);
        Assert.NotNull(pool);
        Assert.Null(pool!.ForcedOverride);
        Assert.NotEmpty(pool.EligibleEvents);

        // Deterministic ASCII sort order by DefinitionId and exact localized Name (not ID fallback).
        var ids = pool.EligibleEvents.Select(ev => ev.DefinitionId).ToArray();
        var sortedIds = ids.OrderBy(id => id, StringComparer.Ordinal).ToArray();
        Assert.Equal(sortedIds, ids);
        var choir = Assert.Single(pool.EligibleEvents, ev => ev.DefinitionId == "EVENT.LUMINOUS_CHOIR");
        Assert.Equal("Luminous Choir", choir.Name);

        var dequesAfter = (Dictionary<RelicRarity, List<RelicModel>>)dequesField.GetValue(grabBag)!;
        Assert.Equal(dequesBefore.Count, dequesAfter.Count);
        foreach (var (rarityKey, listBefore) in dequesBefore)
            Assert.Equal(listBefore, dequesAfter[rarityKey]);

        // Gold gating: with 0 gold, LuminousChoir must be excluded.
        typeof(Player).GetField("_gold", Hidden)!.SetValue(player, 0);
        var lowGoldPool = MapObserver.CaptureUnknownEventPool(run);
        Assert.NotNull(lowGoldPool);
        Assert.DoesNotContain(lowGoldPool!.EligibleEvents, ev => ev.DefinitionId == "EVENT.LUMINOUS_CHOIR");
        typeof(Player).GetField("_gold", Hidden)!.SetValue(player, 200);

        // Visited exclusion + exhaustion omits the ordinary pool (matching native RoomSet non-rescan semantics).
        var visitedSet = (HashSet<ModelId>)typeof(RunState).GetField("_visitedEventIds", Hidden)!.GetValue(run)!;
        var firstId = pool.EligibleEvents[0].DefinitionId;
        visitedSet.Add(ModelId.Deserialize(firstId));
        var afterOneVisited = MapObserver.CaptureUnknownEventPool(run);
        Assert.NotNull(afterOneVisited);
        Assert.DoesNotContain(afterOneVisited!.EligibleEvents, ev => ev.DefinitionId == firstId);

        foreach (var ev in pool.EligibleEvents)
            visitedSet.Add(ModelId.Deserialize(ev.DefinitionId));
        Assert.Null(MapObserver.CaptureUnknownEventPool(run));
        visitedSet.Clear();

        // Real epoch gating across acts that actually carry Event1/Event2/Event3Epoch events.
        // Event1Epoch -> EVENT.TRASH_HEAP (Underdocks, requires player Gold >= 100).
        typeof(RunState).GetField("<Acts>k__BackingField", Hidden)!.SetValue(run, (IReadOnlyList<ActModel>)[act1Underdocks, act2Hive, act3Glory]);
        typeof(RunState).GetField("_currentActIndex", Hidden)!.SetValue(run, 0);
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, allEventEpochs);
        Assert.Contains(MapObserver.CaptureUnknownEventPool(run)!.EligibleEvents, ev => ev.DefinitionId == "EVENT.TRASH_HEAP");
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, noEventEpochs);
        Assert.DoesNotContain(MapObserver.CaptureUnknownEventPool(run)!.EligibleEvents, ev => ev.DefinitionId == "EVENT.TRASH_HEAP");

        // Event3Epoch -> EVENT.COLORFUL_PHILOSOPHERS (Hive).
        typeof(RunState).GetField("_currentActIndex", Hidden)!.SetValue(run, 1);
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, allEventEpochs);
        Assert.Contains(MapObserver.CaptureUnknownEventPool(run)!.EligibleEvents, ev => ev.DefinitionId == "EVENT.COLORFUL_PHILOSOPHERS");
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, noEventEpochs);
        Assert.DoesNotContain(MapObserver.CaptureUnknownEventPool(run)!.EligibleEvents, ev => ev.DefinitionId == "EVENT.COLORFUL_PHILOSOPHERS");

        // Event2Epoch -> EVENT.REFLECTIONS (Glory).
        typeof(RunState).GetField("_currentActIndex", Hidden)!.SetValue(run, 2);
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, allEventEpochs);
        Assert.Contains(MapObserver.CaptureUnknownEventPool(run)!.EligibleEvents, ev => ev.DefinitionId == "EVENT.REFLECTIONS");
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, noEventEpochs);
        Assert.DoesNotContain(MapObserver.CaptureUnknownEventPool(run)!.EligibleEvents, ev => ev.DefinitionId == "EVENT.REFLECTIONS");
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, allEventEpochs);

        // Generic ForcedOverride via LanternKey: null in Act 1, localized EVENT.WAR_HISTORIAN_REPY in Act 3,
        // and still retained with empty EligibleEvents if ordinary Act 3 events are exhausted.
        var lanternKey = (CardModel)ModelDb.Card<LanternKey>().ToMutable();
        typeof(CardModel).GetField("_owner", Hidden)!.SetValue(lanternKey, player);
        player.Deck.AddInternal(lanternKey);
        typeof(Player).GetField("_runPiles", Hidden)!.SetValue(player, new[] { player.Deck });

        typeof(RunState).GetField("_currentActIndex", Hidden)!.SetValue(run, 0);
        var act1WithKey = MapObserver.CaptureUnknownEventPool(run);
        Assert.NotNull(act1WithKey);
        Assert.Null(act1WithKey!.ForcedOverride);

        typeof(RunState).GetField("_currentActIndex", Hidden)!.SetValue(run, 2);
        var act3WithKey = MapObserver.CaptureUnknownEventPool(run);
        Assert.NotNull(act3WithKey);
        Assert.NotNull(act3WithKey!.ForcedOverride);
        Assert.Equal("EVENT.WAR_HISTORIAN_REPY", act3WithKey.ForcedOverride!.DefinitionId);
        Assert.Equal("War Historian Repy", act3WithKey.ForcedOverride.Name);
        Assert.NotEmpty(act3WithKey.EligibleEvents);

        foreach (var ev in act3WithKey.EligibleEvents)
            visitedSet.Add(ModelId.Deserialize(ev.DefinitionId));
        var act3ExhaustedWithKey = MapObserver.CaptureUnknownEventPool(run);
        Assert.NotNull(act3ExhaustedWithKey);
        Assert.Empty(act3ExhaustedWithKey!.EligibleEvents);
        Assert.Equal("EVENT.WAR_HISTORIAN_REPY", act3ExhaustedWithKey.ForcedOverride!.DefinitionId);

        // Cached observation reuses the exact instance on unchanged state and invalidates when state changes.
        var cachedA = MapObserver.ObserveUnknownEventPoolCached(run);
        var cachedB = MapObserver.ObserveUnknownEventPoolCached(run);
        Assert.Same(cachedA, cachedB);
        visitedSet.Clear();
        var cachedAfterReset = MapObserver.ObserveUnknownEventPoolCached(run);
        Assert.NotSame(cachedA, cachedAfterReset);
        Assert.NotEmpty(cachedAfterReset!.EligibleEvents);

        // 1. Dynamic ModifyNextEvent toggle with unchanged RunState must NOT return a stale cached ForcedOverride.
        // 2. When eligible == 0 and only 2 unvisited/ineligible events remain, a selective hook targeting those exact 2
        //    unvisited events must still probe the full act/shared universe and return ForcedOverride == null.
        var selectiveHarmony = new HarmonyLib.Harmony("thirdparty.test.selective.modifynextevent");
        var modifyMethod = typeof(LanternKey).GetMethod(
            nameof(LanternKey.ModifyNextEvent),
            BindingFlags.Instance | BindingFlags.Public | BindingFlags.DeclaredOnly)!;
        var prefix = typeof(TrackAFixesTests).GetMethod(
            nameof(SelectiveModifyNextEventPrefix),
            BindingFlags.Static | BindingFlags.NonPublic)!;
        try
        {
            _selectiveHookActive = true;
            _selectiveHookTargetEntries = null; // override ALL events when active
            selectiveHarmony.Patch(modifyMethod, prefix: new HarmonyLib.HarmonyMethod(prefix));

            var cachedWhenActive = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(cachedWhenActive?.ForcedOverride);
            Assert.Equal("EVENT.WAR_HISTORIAN_REPY", cachedWhenActive!.ForcedOverride!.DefinitionId);

            // Toggle listener off without mutating any RunState field: cached observation must clear ForcedOverride.
            _selectiveHookActive = false;
            var cachedWhenDisabled = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(cachedWhenDisabled);
            Assert.Null(cachedWhenDisabled!.ForcedOverride);

            // Mark every event visited EXCEPT exactly 2 unvisited ineligible events so eligible == 0 and
            // unvisitedCandidates.Count == 2; the hook overrides those exact 2 events and must still return null.
            var allActAndShared = run.Act.AllEvents.Concat(ModelDb.AllSharedEvents)
                .Where(ev => ev is not null)
                .DistinctBy(ev => ev.Id)
                .ToList();
            foreach (var ev in act3WithKey.EligibleEvents)
                visitedSet.Add(ModelId.Deserialize(ev.DefinitionId));
            var unvisitedIneligibleModels = allActAndShared
                .Where(ev => !visitedSet.Contains(ev.Id))
                .ToList();
            Assert.True(unvisitedIneligibleModels.Count >= 2, "Expected at least 2 unvisited ineligible events.");
            var keptTwo = unvisitedIneligibleModels.Take(2).ToList();
            foreach (var extra in unvisitedIneligibleModels.Skip(2))
                visitedSet.Add(extra.Id);
            _selectiveHookActive = true;
            _selectiveHookTargetEntries = keptTwo.Select(ev => ev.Id.Entry).ToHashSet(StringComparer.Ordinal);
            var selectivePool = MapObserver.CaptureUnknownEventPool(run);
            Assert.Null(selectivePool);
        }
        finally
        {
            _selectiveHookActive = false;
            _selectiveHookTargetEntries = null;
            selectiveHarmony.Unpatch(modifyMethod, HarmonyLib.HarmonyPatchType.Prefix, selectiveHarmony.Id);
        }

        // 3. External Harmony patch on an EventModel subclass's IsAllowed(IRunState) that toggles availability
        //    without mutating RunState must bypass the eligibility cache rather than serving stale eligible events.
        visitedSet.Clear();
        var eligibleIds = MapObserver.ObserveUnknownEventPoolCached(run)!.EligibleEvents
            .Select(e => e.DefinitionId)
            .ToHashSet(StringComparer.Ordinal);
        var toggledEvent = run.Act.AllEvents.Concat(ModelDb.AllSharedEvents)
            .First(ev => eligibleIds.Contains(ev.Id.ToString())
                && ev.GetType().GetMethod(
                    nameof(EventModel.IsAllowed),
                    BindingFlags.Instance | BindingFlags.Public | BindingFlags.DeclaredOnly,
                    binder: null,
                    types: [typeof(IRunState)],
                    modifiers: null) is not null);
        var isAllowedMethod = toggledEvent.GetType().GetMethod(
            nameof(EventModel.IsAllowed),
            BindingFlags.Instance | BindingFlags.Public | BindingFlags.DeclaredOnly,
            binder: null,
            types: [typeof(IRunState)],
            modifiers: null)!;
        var toggleHarmony = new HarmonyLib.Harmony("thirdparty.test.dynamic.isallowed");
        var togglePrefix = typeof(TrackAFixesTests).GetMethod(
            nameof(ToggleIsAllowedPrefix),
            BindingFlags.Static | BindingFlags.NonPublic)!;
        try
        {
            _toggleIsAllowedTargetId = toggledEvent.Id.ToString();
            _toggleIsAllowedResult = true;
            toggleHarmony.Patch(isAllowedMethod, prefix: new HarmonyLib.HarmonyMethod(togglePrefix));
            var poolWhenAllowed = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(poolWhenAllowed);
            Assert.Contains(poolWhenAllowed!.EligibleEvents, ev => ev.DefinitionId == toggledEvent.Id.ToString());

            _toggleIsAllowedResult = false;
            var poolWhenDisallowed = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(poolWhenDisallowed);
            Assert.DoesNotContain(poolWhenDisallowed!.EligibleEvents, ev => ev.DefinitionId == toggledEvent.Id.ToString());
        }
        finally
        {
            _toggleIsAllowedResult = true;
            _toggleIsAllowedTargetId = null;
            toggleHarmony.Unpatch(isAllowedMethod, HarmonyLib.HarmonyPatchType.Prefix, toggleHarmony.Id);
        }

        // 4. Third-party RelicModel in RelicGrabBag._mpFallbackDequeue toggling IsAllowedInternal without
        //    mutating RunState must bypass the eligibility cache so LuminousChoir does not go stale.
        typeof(RunState).GetField("<Acts>k__BackingField", Hidden)!.SetValue(run, (IReadOnlyList<ActModel>)[act1Overgrowth, act2Hive, act3Glory]);
        typeof(RunState).GetField("_currentActIndex", Hidden)!.SetValue(run, 0);
        visitedSet.Clear();
        typeof(Player).GetField("_gold", Hidden)!.SetValue(player, 200);
        var bag = player.RelicGrabBag;
        var deques = (System.Collections.IDictionary)typeof(RelicGrabBag).GetField("_deques", Hidden)!.GetValue(bag)!;
        foreach (System.Collections.DictionaryEntry entry in deques)
        {
            if (entry.Value is System.Collections.IList list)
                list.Clear();
        }
        typeof(RelicGrabBag).GetField("_refreshAllowed", Hidden)!.SetValue(bag, false);
        var fallbackField = typeof(RelicGrabBag).GetField("_mpFallbackDequeue", Hidden)!;
        var toggleRelic = (SyntheticToggleRelic)RuntimeHelpers.GetUninitializedObject(typeof(SyntheticToggleRelic));
        typeof(AbstractModel).GetField("<Id>k__BackingField", Hidden)!.SetValue(toggleRelic, ModelDb.Relic<Vajra>().Id);
        fallbackField.SetValue(bag, new List<RelicModel> { toggleRelic });
        try
        {
            SyntheticToggleRelic.Allowed = true;
            var poolWithRelic = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(poolWithRelic);
            Assert.Contains(poolWithRelic!.EligibleEvents, ev => ev.DefinitionId == "EVENT.LUMINOUS_CHOIR");

            SyntheticToggleRelic.Allowed = false;
            var poolWithoutRelic = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(poolWithoutRelic);
            Assert.DoesNotContain(poolWithoutRelic!.EligibleEvents, ev => ev.DefinitionId == "EVENT.LUMINOUS_CHOIR");
        }
        finally
        {
            SyntheticToggleRelic.Allowed = true;
            fallbackField.SetValue(bag, new List<RelicModel>());
        }

        // 5. Mutating LuminousChoir's DynamicVars.Gold.BaseValue must invalidate the cached pool immediately.
        var choirEvent = ModelDb.Event<LuminousChoir>();
        var originalThreshold = choirEvent.DynamicVars.Gold.BaseValue;
        var choirBag = new RelicGrabBag(refreshAllowed: false);
        choirBag.Populate([ModelDb.Relic<Vajra>()], new Rng(11));
        typeof(Player).GetField("<RelicGrabBag>k__BackingField", Hidden)!.SetValue(player, choirBag);
        try
        {
            choirEvent.DynamicVars.Gold.BaseValue = 149m;
            var poolAt149 = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(poolAt149);
            Assert.Contains(poolAt149!.EligibleEvents, ev => ev.DefinitionId == "EVENT.LUMINOUS_CHOIR");

            choirEvent.DynamicVars.Gold.BaseValue = 201m;
            var poolAt201 = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(poolAt201);
            Assert.DoesNotContain(poolAt201!.EligibleEvents, ev => ev.DefinitionId == "EVENT.LUMINOUS_CHOIR");
        }
        finally
        {
            choirEvent.DynamicVars.Gold.BaseValue = originalThreshold;
        }

        // 6. A mutating Harmony patch on ModifyNextEvent must NOT be invoked during read-only map observation.
        typeof(RunState).GetField("_currentActIndex", Hidden)!.SetValue(run, 2);
        var mutatingHarmony = new HarmonyLib.Harmony("thirdparty.test.mutating.modifynextevent");
        var mutatingPrefix = typeof(TrackAFixesTests).GetMethod(
            nameof(MutatingModifyNextEventPrefix),
            BindingFlags.Static | BindingFlags.NonPublic)!;
        _mutatingModifyNextEventCalls = 0;
        try
        {
            mutatingHarmony.Patch(modifyMethod, prefix: new HarmonyLib.HarmonyMethod(mutatingPrefix));
            var poolWithMutatingHook = MapObserver.ObserveUnknownEventPoolCached(run);
            Assert.NotNull(poolWithMutatingHook);
            Assert.Null(poolWithMutatingHook!.ForcedOverride);
            Assert.Equal(0, _mutatingModifyNextEventCalls);
        }
        finally
        {
            mutatingHarmony.Unpatch(modifyMethod, HarmonyLib.HarmonyPatchType.Prefix, mutatingHarmony.Id);
            _mutatingModifyNextEventCalls = 0;
        }
    }

    private static int _mutatingModifyNextEventCalls;

    private static bool MutatingModifyNextEventPrefix(EventModel currentEvent, ref EventModel __result)
    {
        _mutatingModifyNextEventCalls++;
        __result = currentEvent;
        return false;
    }

    private sealed class SyntheticToggleRelic : RelicModel
    {
        public static bool Allowed { get; set; } = true;
        public override MegaCrit.Sts2.Core.Entities.Relics.RelicRarity Rarity => MegaCrit.Sts2.Core.Entities.Relics.RelicRarity.Common;
        protected override bool IsAllowedInternal(IRunState runState) => Allowed;
    }

    private static bool _selectiveHookActive;
    private static HashSet<string>? _selectiveHookTargetEntries;
    private static bool _toggleIsAllowedResult = true;
    private static string? _toggleIsAllowedTargetId;

    private static bool ToggleIsAllowedPrefix(EventModel __instance, ref bool __result)
    {
        if (!_toggleIsAllowedResult
            && string.Equals(__instance.Id.ToString(), _toggleIsAllowedTargetId, StringComparison.Ordinal))
        {
            __result = false;
            return false;
        }
        return true;
    }

    private static bool SelectiveModifyNextEventPrefix(EventModel currentEvent, ref EventModel __result)
    {
        if (!_selectiveHookActive)
        {
            __result = currentEvent;
            return false;
        }
        if (_selectiveHookTargetEntries is null || _selectiveHookTargetEntries.Contains(currentEvent.Id.Entry))
            return true;
        __result = currentEvent;
        return false;
    }

    [Fact]
    public void MapObserver_CaptureUnknownRoomOdds_MirrorsFirstRunOverridesAndDeadlyEventsTreasureIncrement()
    {
        var (run, _) = CreateOfflineRun();
        var firstRunUnlock = (UnlockState)RuntimeHelpers.GetUninitializedObject(typeof(UnlockState));
        typeof(UnlockState).GetField("_unlockedEpochIds", Hidden)!.SetValue(firstRunUnlock, new HashSet<string>());
        typeof(UnlockState).GetField("_encountersSeen", Hidden)!.SetValue(firstRunUnlock, new HashSet<ModelId>());
        typeof(UnlockState).GetField("<NumberOfRuns>k__BackingField", Hidden)!.SetValue(firstRunUnlock, 0);
        typeof(RunState).GetField("<UnlockState>k__BackingField", Hidden)!.SetValue(run, firstRunUnlock);

        var unknownNode = new MapPoint(0, 1) { PointType = MapPointType.Unknown };
        unknownNode.AddChildPoint(new MapPoint(0, 2) { PointType = MapPointType.Monster });

        // First two '?' rooms on NumberOfRuns == 0 force Event; third forces Monster; fourth falls back to normal odds.
        var firstOdds = MapObserver.CaptureUnknownRoomOdds(run, unknownNode, isImmediateDestination: true);
        Assert.Equal(1m, firstOdds.Event);
        Assert.Equal(0m, firstOdds.Monster);

        run.AppendToMapPointHistory(MapPointType.Unknown, RoomType.Event, null);
        var secondOdds = MapObserver.CaptureUnknownRoomOdds(run, unknownNode, isImmediateDestination: true);
        Assert.Equal(1m, secondOdds.Event);

        run.AppendToMapPointHistory(MapPointType.Unknown, RoomType.Event, null);
        var thirdOdds = MapObserver.CaptureUnknownRoomOdds(run, unknownNode, isImmediateDestination: true);
        Assert.Equal(1m, thirdOdds.Monster);
        Assert.Equal(0m, thirdOdds.Event);

        run.AppendToMapPointHistory(MapPointType.Unknown, RoomType.Monster, null);
        var fourthOdds = MapObserver.CaptureUnknownRoomOdds(run, unknownNode, isImmediateDestination: true);
        Assert.True(fourthOdds.Event > 0m && fourthOdds.Event < 1m);
        Assert.True(fourthOdds.Monster > 0m && fourthOdds.Monster < 1m);

        // Verify DeadlyEvents doubles unrolled Treasure increment (+4 percentage points vs 2% base).
        typeof(RunState).GetField("<Modifiers>k__BackingField", Hidden)!.SetValue(run, new ModifierModel[] { new DeadlyEvents() });
        var treasureIncrement = Hook.ModifyOddsIncreaseForUnrolledRoomType(run, RoomType.Treasure, 0.02f);
        Assert.Equal(0.04f, treasureIncrement, precision: 5);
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
