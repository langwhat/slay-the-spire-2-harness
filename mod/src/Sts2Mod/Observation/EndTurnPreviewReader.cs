using System.Collections.Immutable;
using System.Reflection;
using Godot;
using HarmonyLib;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Hooks;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Achievements;
using MegaCrit.Sts2.Core.Models.Cards;
using MegaCrit.Sts2.Core.Models.Enchantments;
using MegaCrit.Sts2.Core.Models.Monsters;
using MegaCrit.Sts2.Core.Models.Orbs;
using MegaCrit.Sts2.Core.Models.Potions;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Models.Relics;
using MegaCrit.Sts2.Core.MonsterMoves.Intents;
using MegaCrit.Sts2.Core.Runs;
using MegaCrit.Sts2.Core.ValueProps;
using Sts2Mod.Core.Observation;

namespace Sts2Mod.Observation;

internal static class EndTurnHookRegistry
{
    internal static readonly ImmutableHashSet<string> AuditedHooks =
    [
        "AfterAutoPostPlayPhaseEntered",
        "AfterBlockGained",
        "AfterCardExhausted",
        "AfterCurrentHpChanged",
        "BeforeSideTurnEndVeryEarly",
        "BeforeSideTurnEndEarly",
        "BeforeSideTurnEnd",
        "AfterSideTurnEnd",
        "AfterSideTurnEndLate",
        "BeforeFlush",
        "BeforeFlushLate",
        "AfterFlush",
        "ShouldClearBlock",
        "AfterPreventingBlockClear",
        "ShouldTakeExtraTurn",
        "ShouldTakeExtraTurnEarly",
        "ModifyPreBlockDamageTarget",
        "ModifyUnblockedDamageTarget",
        "ModifyHpLostBeforeOsty",
        "ModifyHpLostBeforeOstyLate",
        "ModifyHpLostAfterOsty",
        "ModifyHpLostAfterOstyLate",
        "BeforeDamageReceived",
        "AfterDamageReceived",
        "AfterDamageReceivedLate",
        "ModifyOrbPassiveTriggerCounts",
        "OnTurnEndInHand",
        "BeforeTurnEndOrbTrigger",
        "ShouldDie",
        "ShouldDieLate",
    ];

    private const string RelicsNs = "MegaCrit.Sts2.Core.Models.Relics.";
    private const string PowersNs = "MegaCrit.Sts2.Core.Models.Powers.";
    private const string CardsNs = "MegaCrit.Sts2.Core.Models.Cards.";
    private const string OrbsNs = "MegaCrit.Sts2.Core.Models.Orbs.";
    private const string PotionsNs = "MegaCrit.Sts2.Core.Models.Potions.";
    private const string EnchantmentsNs = "MegaCrit.Sts2.Core.Models.Enchantments.";
    private const string MonstersNs = "MegaCrit.Sts2.Core.Models.Monsters.";
    private const string AchievementsNs = "MegaCrit.Sts2.Core.Models.Achievements.";

    private static readonly string[] ModeledModelNames =
    [
        // Relics
        RelicsNs + "Orichalcum",
        RelicsNs + "FakeOrichalcum",
        RelicsNs + "CloakClasp",
        RelicsNs + "RippleBasin",
        RelicsNs + "TungstenRod",
        RelicsNs + "BeatingRemnant",
        RelicsNs + "SturdyClamp",
        RelicsNs + "GoldPlatedCables",
        // Powers
        PowersNs + "PlatingPower",
        PowersNs + "RegenPower",
        PowersNs + "FeelNoPainPower",
        PowersNs + "ShadowmeldPower",
        PowersNs + "ConstrictPower",
        PowersNs + "DemisePower",
        PowersNs + "MagicBombPower",
        PowersNs + "DisintegrationPower",
        PowersNs + "DoomPower",
        PowersNs + "WuppysLoyaltyPower",
        PowersNs + "DieForYouPower",
        PowersNs + "IntangiblePower",
        PowersNs + "SlipperyPower",
        PowersNs + "BufferPower",
        PowersNs + "BarricadePower",
        PowersNs + "BlurPower",
        PowersNs + "BurrowedPower",
        PowersNs + "ExtraTurnPower",
        // Cards (OnTurnEndInHand & BeforeSideTurnEnd)
        CardsNs + "Burn",
        CardsNs + "Decay",
        CardsNs + "Infection",
        CardsNs + "Toxic",
        CardsNs + "Wither",
        CardsNs + "BadLuck",
        CardsNs + "Beckon",
        CardsNs + "Regret",
        CardsNs + "Debt",
        CardsNs + "Doubt",
        CardsNs + "Shame",
        // Orbs
        OrbsNs + "FrostOrb",
        OrbsNs + "DarkOrb",
        // Death prevention (checked conditionally when baseline reaches 0 HP)
        PotionsNs + "FairyInABottle",
        RelicsNs + "LizardTail",
    ];

    private static readonly string[] UncertainModelNames =
    [
        // Stage 1 auto post-play
        CardsNs + "HowlFromBeyond",
        CardsNs + "IAmInvincible",
        PowersNs + "SimpletonPower",
        PowersNs + "StampedePower",
        // End-of-turn extra turn / hand exhaust
        RelicsNs + "PaelsEye",
        // End-of-turn enemy/player damage, orb evoke, or power application before enemy turn
        PowersNs + "HailstormPower",
        PowersNs + "TheBombPower",
        RelicsNs + "StoneCalendar",
        RelicsNs + "ObsidianVice",
        RelicsNs + "ScreamingFlagon",
        PowersNs + "SandpitPower",
        PowersNs + "ConsumingShadowPower",
        RelicsNs + "ParryingShield",
        PowersNs + "InsatiableDominionPower",
        PowersNs + "LagavulinMatriarchDominionPower",
        PowersNs + "TenderPower",
        // End-of-turn ethereal exhaust triggers
        PowersNs + "DarkEmbracePower",
        RelicsNs + "JossPaper",
        RelicsNs + "CharonsAshes",
        RelicsNs + "ForgottenSoul",
        RelicsNs + "BurningSticks",
        // Random-target / AOE turn-end orbs
        OrbsNs + "LightningOrb",
        OrbsNs + "GlassOrb",
        // Damage-triggered counterattacks, instant death, draw, or player-turn healing
        PowersNs + "ThornsPower",
        PowersNs + "FlameBarrierPower",
        PowersNs + "ReflectPower",
        PowersNs + "InfernoPower",
        PowersNs + "TheGambitPower",
        RelicsNs + "CentennialPuzzle",
        RelicsNs + "DemonTongue",
        // End-of-turn block-gain / Osty HP-loss AOE damage
        PowersNs + "JuggernautPower",
        PowersNs + "NecroMasteryPower",
    ];

    // Models whose overrides on audited hooks do not change player HP, player block,
    // or incoming enemy attack damage between clicking End Turn and next player turn start.
    private static readonly string[] BenignModelNames =
    [
        // Relics & enchantments affecting next-turn setup or card costs only
        RelicsNs + "PaelsTears",
        RelicsNs + "Storyteller",
        RelicsNs + "ArtOfWar",
        RelicsNs + "Kusarigama",
        RelicsNs + "LunarPastry",
        RelicsNs + "Bookmark",
        EnchantmentsNs + "SlumberingEssence",
        RelicsNs + "EmotionChip",
        RelicsNs + "LavaLamp",
        RelicsNs + "SelfFormingClay",
        RelicsNs + "TheBoot",
        // Enemy-side HP-loss / damage-reaction hooks (only trigger if enemy takes damage,
        // which is already flagged uncertain whenever end-of-turn enemy damage is present)
        MonstersNs + "LagavulinMatriarch",
        PowersNs + "AsleepPower",
        PowersNs + "CurlUpPower",
        PowersNs + "FlutterPower",
        PowersNs + "HardenedShellPower",
        PowersNs + "HardToKillPower",
        PowersNs + "ImpaledPower",
        PowersNs + "PlowPower",
        PowersNs + "ShriekPower",
        PowersNs + "SlumberPower",
        PowersNs + "PersonalHivePower",
        PowersNs + "RupturePower",
        // Powers whose AfterSideTurnEnd only ticks down / cleans up after enemy turn
        // or affects player-turn card plays / next-turn resources
        PowersNs + "AmnesiaPower",
        PowersNs + "BattlewornDummyTimeLimitPower",
        PowersNs + "BorrowedTimePower",
        PowersNs + "BurstPower",
        PowersNs + "ChainsOfBindingPower",
        PowersNs + "ColossusPower",
        PowersNs + "ConcoctPower",
        PowersNs + "ConquerorPower",
        PowersNs + "CorrosiveWavePower",
        PowersNs + "CoveredPower",
        PowersNs + "DebilitatePower",
        PowersNs + "DislikeYouPower",
        PowersNs + "DoubleDamagePower",
        PowersNs + "DuplicationPower",
        PowersNs + "EncorePower",
        PowersNs + "EscapeArtistPower",
        PowersNs + "FlankingPower",
        PowersNs + "FrailPower",
        PowersNs + "GravityPower",
        PowersNs + "HatchPower",
        PowersNs + "HellraiserPower",
        PowersNs + "HighVoltagePower",
        PowersNs + "InterceptPower",
        PowersNs + "JugglingPower",
        PowersNs + "KiVersePower",
        PowersNs + "KnockdownPower",
        PowersNs + "MonologuePower",
        PowersNs + "NemesisPower",
        PowersNs + "NoBlockPower",
        PowersNs + "NoDrawPower",
        PowersNs + "NoEnergyGainPower",
        PowersNs + "OblivionPower",
        PowersNs + "OneTwoPunchPower",
        PowersNs + "PaleBlueDotPower",
        PowersNs + "PanachePower",
        PowersNs + "QuietusPower",
        PowersNs + "RagePower",
        PowersNs + "ReboundPower",
        PowersNs + "RetainHandPower",
        PowersNs + "RingingPower",
        PowersNs + "RitualPower",
        PowersNs + "ShowOffPower",
        // AfterCardExhausted / AfterBlockGained / AfterCurrentHpChanged listeners that do not
        // alter single-player end-of-turn HP, block, or enemy attack resolution
        CardsNs + "DrumOfBattle",
        CardsNs + "Midnight",
        AchievementsNs + "SkillIronclad1Achievement",
        PowersNs + "BeaconOfHopePower",
        MonstersNs + "Crusher",
        MonstersNs + "Rocket",
        RelicsNs + "MeatOnTheBone",
        RelicsNs + "RedSkull",
        RelicsNs + "Wuppy",
        PowersNs + "ShrinkPower",
        PowersNs + "SicEmPower",
        PowersNs + "SkittishPower",
        PowersNs + "SmoggyPower",
        PowersNs + "StranglePower",
        PowersNs + "TaintedPower",
        PowersNs + "TangledPower",
        PowersNs + "TerritorialPower",
        PowersNs + "UnderworldPower",
        PowersNs + "VulnerablePower",
        PowersNs + "WeakPower",
        // Temporary stat powers (TemporaryDexterity/Strength/Focus/Thorns revert at Owner.Side end;
        // Stage 3 orb passives already read current Focus before Stage 4, and enemy Strength reverts after enemy attacks)
        PowersNs + "AnticipatePower",
        PowersNs + "ChoBarbsPower",
        PowersNs + "CoordinatePower",
        PowersNs + "CrushUnderPower",
        PowersNs + "DarkShacklesPower",
        PowersNs + "DyingStarPower",
        PowersNs + "EnfeeblingTouchPower",
        PowersNs + "FadePower",
        PowersNs + "FeedingFrenzyPower",
        PowersNs + "FlexPotionPower",
        PowersNs + "FocusedStrikePower",
        PowersNs + "HelicalDartPower",
        PowersNs + "HotfixPower",
        PowersNs + "HyperbeamFocusDownPower",
        PowersNs + "ManglePower",
        PowersNs + "MonarchsGazeStrengthDownPower",
        PowersNs + "PiercingWailPower",
        PowersNs + "ReptileTrinketPower",
        PowersNs + "SetupStrikePower",
        PowersNs + "ShacklingPotionPower",
        PowersNs + "SpeedPotionPower",
        PowersNs + "SynchronizePower",
    ];

    internal static readonly ImmutableHashSet<Type> ModeledModels;
    internal static readonly ImmutableHashSet<Type> UncertainModels;
    internal static readonly ImmutableHashSet<Type> BenignModels;
    internal static readonly ImmutableArray<string> UnresolvedBaselineTypes;

    static EndTurnHookRegistry()
    {
        ModeledModels = MechanismCompatibility.ResolveModelTypeSet(ModeledModelNames, out var missingModeled);
        UncertainModels = MechanismCompatibility.ResolveModelTypeSet(UncertainModelNames, out var missingUncertain);
        BenignModels = MechanismCompatibility.ResolveModelTypeSet(BenignModelNames, out var missingBenign);
        UnresolvedBaselineTypes = [.. missingModeled, .. missingUncertain, .. missingBenign];
        if (UnresolvedBaselineTypes.Length > 0 && MegaCrit.Sts2.Core.Nodes.NGame.Instance is not null)
        {
            Godot.GD.PushWarning(
                $"[sts2agent] Unresolved EndTurnHookRegistry model types ({UnresolvedBaselineTypes.Length}): {string.Join(", ", UnresolvedBaselineTypes)}");
        }
    }

    private static readonly ImmutableHashSet<Type> BaseModelTypes =
    [
        typeof(AbstractModel),
        typeof(CardModel),
        typeof(RelicModel),
        typeof(PowerModel),
        typeof(MonsterModel),
        typeof(OrbModel),
        typeof(EnchantmentModel),
        typeof(AfflictionModel),
        typeof(PotionModel),
    ];

    private static readonly System.Collections.Concurrent.ConcurrentDictionary<Type, MethodInfo[]> AuditedHookMethodCache = new();

    internal static MethodInfo[] GetAuditedHookMethods(Type type)
    {
        return AuditedHookMethodCache.GetOrAdd(type, static t =>
        {
            var methods = new List<MethodInfo>();
            for (var current = t; current is not null && !BaseModelTypes.Contains(current); current = current.BaseType)
            {
                foreach (var method in current.GetMethods(
                    BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.DeclaredOnly))
                {
                    if (method.IsVirtual && !method.IsSpecialName && AuditedHooks.Contains(method.Name))
                        methods.Add(method);
                }
            }
            return methods.ToArray();
        });
    }

    internal static bool OverridesAnyAuditedHook(Type type)
        => GetAuditedHookMethods(type).Length > 0;
}

/// <summary>
/// Read-only adapter that gathers public live combat state via pure native Hook methods
/// and DynamicVars without mutating HP, Block, Powers, or RNG.
/// </summary>
internal static class EndTurnPreviewReader
{
    private static readonly MethodBase[] SharedEndTurnCommandMethods = CollectSharedEndTurnCommandMethods();

    private static MethodBase[] CollectSharedEndTurnCommandMethods()
    {
        const BindingFlags staticFlags = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static | BindingFlags.DeclaredOnly;
        var methods = new List<MethodBase>();
        void AddByNames(Type type, params string[] names)
        {
            foreach (var m in type.GetMethods(staticFlags))
            {
                if (names.Contains(m.Name, StringComparer.Ordinal))
                    methods.Add(m);
            }
        }
        AddByNames(typeof(CreatureCmd), "GainBlock", "LoseBlock", "Damage", "Heal");
        AddByNames(typeof(PlayerCmd), "LoseHp");
        AddByNames(
            typeof(Hook),
            nameof(Hook.ModifyPreBlockDamageTarget),
            nameof(Hook.ModifyUnblockedDamageTarget),
            nameof(Hook.ModifyHpLost),
            nameof(Hook.ModifyBlock),
            nameof(Hook.ModifyOrbPassiveTriggerCount),
            nameof(Hook.ShouldClearBlock),
            nameof(Hook.ShouldTakeExtraTurn),
            nameof(Hook.ShouldDie));
        return methods.ToArray();
    }

    private static readonly PropertyInfo? BeatingRemnantDamageProp =
        MechanismCompatibility.ResolveModelType("MegaCrit.Sts2.Core.Models.Relics.BeatingRemnant") is { } beatingRemnantType
            ? AccessTools.Property(beatingRemnantType, "DamageReceivedThisTurn")
            : null;

    private static readonly PropertyInfo? BurningSticksUsedProp =
        MechanismCompatibility.ResolveModelType("MegaCrit.Sts2.Core.Models.Relics.BurningSticks") is { } burningSticksType
            ? AccessTools.Property(burningSticksType, "WasUsedThisCombat")
            : null;

    private static readonly ImmutableHashSet<string> EnemyLightningDamageReactionHooks =
    [
        "BeforeDamageReceived",
        "AfterDamageReceived",
        "AfterDamageReceivedLate",
        "AfterBlockBroken",
        "AfterBlockCleared",
        "AfterCurrentHpChanged",
        "ModifyDamageCap",
        "ModifyHpLostBeforeOsty",
        "ModifyHpLostBeforeOstyLate",
        "ModifyHpLostAfterOsty",
        "ModifyHpLostAfterOstyLate",
        "ModifyPreBlockDamageTarget",
        "ModifyUnblockedDamageTarget",
    ];

    private static readonly ImmutableHashSet<string> EnemyLightningDeathReactionHooks =
    [
        "BeforeDeath",
        "AfterDeath",
        "ShouldDie",
        "ShouldDieLate",
        "ShouldStopCombatFromEnding",
    ];

    private static readonly ImmutableHashSet<string> EnemyPoisonDamageReactionHooks =
    [
        "BeforeDamageReceived",
        "AfterDamageReceived",
        "AfterDamageReceivedLate",
        "AfterCurrentHpChanged",
    ];

    private static readonly ImmutableHashSet<Type> BaseHookModelTypes =
    [
        typeof(AbstractModel),
        typeof(CardModel),
        typeof(RelicModel),
        typeof(PowerModel),
        typeof(MonsterModel),
        typeof(OrbModel),
        typeof(EnchantmentModel),
        typeof(AfflictionModel),
        typeof(PotionModel),
    ];

    public static EndTurnPreview? TryCapture(RunState run, CombatState combat, Player player, TurnActivity? turnActivity)
    {
        try
        {
            return Capture(run, combat, player, turnActivity);
        }
        catch (Exception error)
        {
            GD.PrintErr($"[sts2agent] EndTurnPreview capture unavailable: {error}");
            return null;
        }
    }

    internal static EndTurnPreview? Capture(RunState run, CombatState combat, Player player, TurnActivity? turnActivity)
    {
        if (combat.CurrentSide != CombatSide.Player)
            return null;

        var pcs = player.PlayerCombatState;
        if (pcs is null)
            return null;

        var actor = player.Creature;
        var uncertain = new List<string>();
        var livingEnemies = combat.Enemies.Where(enemy => enemy.IsAlive).ToList();
        var targets = combat.PlayerCreatures.Where(target => target.IsAlive).ToList();
        var attacksPlayedThisTurn = turnActivity?.AttacksPlayed ?? 0;

        // Stage 5 (early read-only probe): ShouldTakeExtraTurn checks ShouldTakeExtraTurnEarly (PaelsEye)
        // before ShouldTakeExtraTurn (ExtraTurnPower).
        var takesExtraTurn = Hook.ShouldTakeExtraTurn(combat, player, out var extraTurnSource);
        if (takesExtraTurn && extraTurnSource is not null && extraTurnSource is not ExtraTurnPower and not PaelsEye)
            uncertain.Add($"unmodeled extra-turn source: {FormatModel(extraTurnSource)}");

        var paelsEyeArmed = takesExtraTurn && extraTurnSource is PaelsEye;

        // Stage 2 inputs: relics & powers on player.
        var rawOrichalcumBlock = 0;
        var rawFakeOrichalcumBlock = 0;
        var cloakClaspBlockPerCard = 0;
        var rawRippleBasinBlock = 0;
        var tungstenRodReduction = 0;
        var tungstenRodIndex = -1;
        var hasBeatingRemnant = false;
        var beatingRemnantIndex = -1;
        var beatingRemnantCap = 20;
        var beatingRemnantDamageThisTurn = 0;
        var hasDemonTongue = false;

        for (var relicIndex = 0; relicIndex < player.Relics.Count; relicIndex++)
        {
            var relic = player.Relics[relicIndex];
            if (relic.IsMelted)
                continue;
            switch (relic)
            {
                case Orichalcum orichalcum:
                    rawOrichalcumBlock += ReadDynamicVarInt(orichalcum, "Block", 6);
                    break;
                case FakeOrichalcum fakeOrichalcum:
                    rawFakeOrichalcumBlock += ReadDynamicVarInt(fakeOrichalcum, "Block", 3);
                    break;
                case CloakClasp cloakClasp:
                    cloakClaspBlockPerCard += ReadDynamicVarInt(cloakClasp, "Block", 1);
                    break;
                case RippleBasin rippleBasin:
                    if (attacksPlayedThisTurn == 0)
                        rawRippleBasinBlock += ReadDynamicVarInt(rippleBasin, "Block", 4);
                    break;
                case TungstenRod tungstenRod:
                    if (tungstenRodIndex < 0)
                        tungstenRodIndex = relicIndex;
                    tungstenRodReduction += ReadDynamicVarInt(tungstenRod, "HpLossReduction", 1);
                    break;
                case BeatingRemnant beatingRemnant:
                    if (beatingRemnantIndex < 0)
                        beatingRemnantIndex = relicIndex;
                    hasBeatingRemnant = true;
                    beatingRemnantCap = ReadDynamicVarInt(beatingRemnant, "MaxHpLoss", 20);
                    beatingRemnantDamageThisTurn = BeatingRemnantDamageProp?.GetValue(beatingRemnant) is decimal received
                        ? Math.Max(0, (int)decimal.Truncate(received))
                        : 0;
                    break;
                case DemonTongue:
                    hasDemonTongue = true;
                    break;
            }
        }
        var beatingRemnantBeforeTungstenRod = beatingRemnantIndex >= 0
            && tungstenRodIndex >= 0
            && beatingRemnantIndex < tungstenRodIndex;

        var rawPlatingBlock = 0;
        var feelNoPainPerCard = 0;
        var regenHeal = 0;
        var constrictDamage = 0;
        var demiseDamage = 0;
        var magicBombDamage = 0;
        var disintegrationDamage = 0;
        var playerDoomAmount = 0;
        var afterTurnEndEffects = ImmutableArray.CreateBuilder<AfterTurnEndEffect>();
        var thornsAmount = 0;
        var flameBarrierAmount = 0;
        var hasReflect = false;
        var intangibleStacks = 0;
        var slipperyStacks = 0;
        var bufferStacks = 0;
        var nextTurnStartSelfDamages = ImmutableArray.CreateBuilder<int>();
        var playerPoisonAmount = 0;

        foreach (var power in actor.Powers)
        {
            var amount = (int)decimal.Truncate(power.Amount);
            switch (power)
            {
                case PlatingPower when amount > 0:
                    rawPlatingBlock += amount;
                    break;
                case FeelNoPainPower when amount > 0:
                    feelNoPainPerCard += amount;
                    break;
                case RegenPower when amount > 0:
                    regenHeal += amount;
                    break;
                case ConstrictPower when amount > 0:
                    constrictDamage += amount;
                    afterTurnEndEffects.Add(new AfterTurnEndEffect(AfterTurnEndEffectKind.Constrict, amount));
                    break;
                case DemisePower when amount > 0:
                    demiseDamage += amount;
                    afterTurnEndEffects.Add(new AfterTurnEndEffect(AfterTurnEndEffectKind.Demise, amount));
                    break;
                case MagicBombPower magicBomb when amount > 0:
                    if (magicBomb.Applier is { IsDead: false })
                    {
                        magicBombDamage += amount;
                        afterTurnEndEffects.Add(new AfterTurnEndEffect(AfterTurnEndEffectKind.MagicBomb, amount));
                    }
                    break;
                case DisintegrationPower when amount > 0:
                    disintegrationDamage += amount;
                    break;
                case DoomPower when amount > 0:
                    playerDoomAmount += amount;
                    afterTurnEndEffects.Add(new AfterTurnEndEffect(AfterTurnEndEffectKind.PlayerDoom, amount));
                    break;
                case ThornsPower when amount > 0:
                    thornsAmount += amount;
                    break;
                case FlameBarrierPower when amount > 0:
                    flameBarrierAmount += amount;
                    break;
                case ReflectPower when amount > 0:
                    hasReflect = true;
                    break;
                case IntangiblePower when amount > 0:
                    intangibleStacks += amount;
                    break;
                case SlipperyPower when amount > 0:
                    slipperyStacks += amount;
                    break;
                case BufferPower when amount > 0:
                    bufferStacks += amount;
                    break;
                case CrimsonMantlePower crimsonMantle:
                    var mantleSelfDamage = ReadDynamicVarInt(crimsonMantle, "SelfDamage", 0);
                    if (mantleSelfDamage > 0)
                        nextTurnStartSelfDamages.Add(mantleSelfDamage);
                    break;
                case InfernoPower inferno:
                    var infernoSelfDamage = ReadDynamicVarInt(inferno, "SelfDamage", 0);
                    if (infernoSelfDamage > 0)
                        nextTurnStartSelfDamages.Add(infernoSelfDamage);
                    break;
                case PoisonPower when amount > 0:
                    playerPoisonAmount += amount;
                    break;
            }
        }

        // PoisonPower.AfterSideTurnStart triggers after SetupPlayerTurn (AfterPlayerTurnStart).
        if (playerPoisonAmount > 0)
        {
            var accelerant = livingEnemies.Sum(enemy => enemy.GetPowerAmount<AccelerantPower>());
            var triggers = Math.Min(playerPoisonAmount, 1 + Math.Max(0, accelerant));
            for (var i = 0; i < triggers; i++)
            {
                var hit = playerPoisonAmount - i;
                if (hit > 0)
                    nextTurnStartSelfDamages.Add(hit);
            }
        }

        var orichalcumBlock = ModifyUnpoweredBlock(combat, actor, rawOrichalcumBlock);
        var fakeOrichalcumBlock = ModifyUnpoweredBlock(combat, actor, rawFakeOrichalcumBlock);
        var platingBlock = ModifyUnpoweredBlock(combat, actor, rawPlatingBlock);
        var rippleBasinBlock = ModifyUnpoweredBlock(combat, actor, rawRippleBasinBlock);

        // Stage 3a: OrbQueue.BeforeTurnEnd (FrostOrb passive x ModifyOrbPassiveTriggerCount,
        // plus provable single-target LightningOrb passive when only one clean enemy is hittable).
        var frostOrbTotalBlock = 0;
        var hasFrostOrb = false;
        var combatEndsInOrbStage = false;
        var singleLightningTarget = TryFindProvableSingleLightningTarget(
            combat,
            actor,
            livingEnemies,
            out var singleLightningTargetHasDeathReaction);
        var singleTargetBlock = singleLightningTarget is not null ? Math.Max(0, singleLightningTarget.Block) : 0;
        var singleTargetHp = singleLightningTarget is not null ? Math.Max(0, singleLightningTarget.CurrentHp) : 0;
        var lightningTargetUncertain = false;

        foreach (var orb in pcs.OrbQueue.Orbs)
        {
            var triggerCount = Hook.ModifyOrbPassiveTriggerCount(combat, orb, 1, out _);
            switch (orb)
            {
                case FrostOrb:
                    hasFrostOrb = true;
                    if (triggerCount > 0)
                    {
                        var perTrigger = ModifyUnpoweredBlock(combat, actor, Math.Max(0, (int)decimal.Truncate(orb.PassiveVal)));
                        frostOrbTotalBlock += perTrigger * triggerCount;
                    }
                    break;
                case LightningOrb:
                    if (triggerCount > 0 && livingEnemies.Count > 0)
                    {
                        var perHit = Math.Max(0, (int)decimal.Truncate(orb.PassiveVal));
                        if (!lightningTargetUncertain
                            && singleLightningTarget is not null
                            && IsUnmodifiedSingleLightningHit(run, combat, actor, singleLightningTarget, perHit))
                        {
                            for (var hit = 0; hit < triggerCount; hit++)
                            {
                                var remaining = perHit;
                                if (singleTargetBlock > 0)
                                {
                                    var blocked = Math.Min(singleTargetBlock, remaining);
                                    singleTargetBlock -= blocked;
                                    remaining -= blocked;
                                }
                                if (remaining > 0)
                                {
                                    singleTargetHp = Math.Max(0, singleTargetHp - remaining);
                                    if (singleTargetHp <= 0)
                                    {
                                        if (singleLightningTargetHasDeathReaction)
                                        {
                                            lightningTargetUncertain = true;
                                            uncertain.Add($"{FormatModel(orb)} random-target end-of-turn damage");
                                        }
                                        else
                                        {
                                            combatEndsInOrbStage = true;
                                        }
                                        break;
                                    }
                                }
                            }
                        }
                        else
                        {
                            lightningTargetUncertain = true;
                            uncertain.Add($"{FormatModel(orb)} random-target end-of-turn damage");
                        }
                    }
                    break;
                case GlassOrb:
                    if (triggerCount > 0 && livingEnemies.Count > 0)
                    {
                        lightningTargetUncertain = true;
                        uncertain.Add($"{FormatModel(orb)} end-of-turn AOE damage may kill an attacker");
                    }
                    break;
                case DarkOrb or PlasmaOrb:
                    break;
                default:
                    if (EndTurnHookRegistry.OverridesAnyAuditedHook(orb.GetType()))
                    {
                        lightningTargetUncertain = true;
                        uncertain.Add($"unmodeled end-of-turn orb: {FormatModel(orb)}");
                    }
                    break;
            }

            if (combatEndsInOrbStage)
                break;
        }

        if (!lightningTargetUncertain
            && !combatEndsInOrbStage
            && singleLightningTarget is not null
            && singleTargetHp < singleLightningTarget.CurrentHp
            && combat.IterateHookListeners().Any(model => model is UndyingSigil)
            && singleLightningTarget.Powers.OfType<DoomPower>().FirstOrDefault(p => p.Amount > 0) is { } lightningDoom
            && singleLightningTarget.CurrentHp > lightningDoom.Amount
            && singleTargetHp <= lightningDoom.Amount)
        {
            lightningTargetUncertain = true;
            uncertain.Add($"{FormatModelType(typeof(LightningOrb))} random-target end-of-turn damage");
        }

        // Stage 3b: Hand ethereal exhaust & OnTurnEndInHand cards.
        // CombatManager.DoTurnEnd first exhausts Ethereal cards WITHOUT HasTurnEndInHandEffect,
        // then runs OnTurnEndInHand sequentially and exhausts Ethereal turn-end cards afterward.
        var handCards = pcs.Hand.Cards;
        var handCountBeforeEthereal = handCards.Count;
        var preHandEffectExhaustCount = 0;
        var totalExhaustingCardCount = 0;
        var hasExhaustingSkill = false;
        var feelNoPainBlockPerCard = feelNoPainPerCard > 0
            ? ModifyUnpoweredBlock(combat, actor, feelNoPainPerCard)
            : 0;
        var handDamages = ImmutableArray.CreateBuilder<HandTurnEndDamage>();
        var hasUnmodeledTurnEndHandCard = false;

        if (paelsEyeArmed)
        {
            // PaelsEye.BeforeSideTurnEndEarly exhausts the entire hand before CloakClasp and OnTurnEndInHand.
            preHandEffectExhaustCount = handCountBeforeEthereal;
            totalExhaustingCardCount = handCountBeforeEthereal;
            hasExhaustingSkill = handCards.Any(card => card.Type == CardType.Skill);
        }
        else
        {
            foreach (var card in handCards)
            {
                var isEthereal = card.Keywords.Contains(CardKeyword.Ethereal);
                var hasTurnEndEffect = card.HasTurnEndInHandEffect;
                var etherealTriggers = !hasTurnEndEffect && isEthereal && Hook.ShouldEtherealTrigger(combat, card);
                var postEffectExhaustBlock = 0;

                if (hasTurnEndEffect)
                {
                    if (isEthereal)
                    {
                        totalExhaustingCardCount++;
                        if (card.Type == CardType.Skill)
                            hasExhaustingSkill = true;
                        postEffectExhaustBlock = feelNoPainBlockPerCard;
                    }
                }
                else if (etherealTriggers)
                {
                    preHandEffectExhaustCount++;
                    totalExhaustingCardCount++;
                    if (card.Type == CardType.Skill)
                        hasExhaustingSkill = true;
                }

                switch (card)
                {
                    case HowlFromBeyond or IAmInvincible:
                        // Auto-play checks Exhaust / Draw piles in ScanActiveModels, not Hand.
                        break;
                    case Burn:
                        handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 2), Unblockable: false, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    case Decay:
                        handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 2), Unblockable: false, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    case Infection:
                        handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 3), Unblockable: false, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    case Toxic:
                        handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 5), Unblockable: false, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    case Wither:
                        handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 3), Unblockable: false, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    case BadLuck:
                        handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "HpLoss", 13), Unblockable: true, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    case Beckon:
                        handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "HpLoss", 6), Unblockable: true, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    case Regret:
                        handDamages.Add(new HandTurnEndDamage(handCountBeforeEthereal, Unblockable: true, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    case Debt or Doubt or Shame:
                        if (postEffectExhaustBlock > 0)
                            handDamages.Add(new HandTurnEndDamage(0, Unblockable: false, isEthereal, etherealTriggers, postEffectExhaustBlock));
                        break;
                    default:
                        var cardType = card.GetType();
                        if (hasTurnEndEffect
                            || (EndTurnHookRegistry.OverridesAnyAuditedHook(cardType)
                                && !EndTurnHookRegistry.BenignModels.Contains(cardType)))
                        {
                            hasUnmodeledTurnEndHandCard = true;
                            uncertain.Add($"unmodeled turn-end hand card: {FormatModel(card)}");
                        }
                        break;
                }
            }
        }

        var cloakClaspTotalBlock = !paelsEyeArmed && cloakClaspBlockPerCard > 0 && handCountBeforeEthereal > 0
            ? ModifyUnpoweredBlock(combat, actor, cloakClaspBlockPerCard * handCountBeforeEthereal)
            : 0;
        var etherealExhaustBlock = feelNoPainBlockPerCard * preHandEffectExhaustCount;

        // Stage 6a: Pre-block & unblocked target redirection (Wuppy / Osty).
        var preBlockTarget = Hook.ModifyPreBlockDamageTarget(combat, actor, 1m, ValueProp.Move, dealer: null);
        var wuppyActive = false;
        var wuppyHp = 0;
        if (preBlockTarget is not null && !ReferenceEquals(preBlockTarget, actor))
        {
            if (preBlockTarget.Monster is MegaCrit.Sts2.Core.Models.Monsters.Wuppy && preBlockTarget.IsAlive)
            {
                wuppyActive = true;
                wuppyHp = Math.Max(0, preBlockTarget.CurrentHp);

                foreach (var wuppyPower in preBlockTarget.Powers)
                {
                    if (wuppyPower is WuppysLoyaltyPower)
                        continue;
                    var wuppyPowerType = wuppyPower.GetType();
                    if (wuppyPower is HardToKillPower
                        || (EndTurnHookRegistry.OverridesAnyAuditedHook(wuppyPowerType)
                            && !EndTurnHookRegistry.BenignModels.Contains(wuppyPowerType)))
                    {
                        uncertain.Add($"{FormatModel(wuppyPower)} on {FormatCreature(preBlockTarget)} affects end-of-turn resolution");
                    }
                }
            }
            else
            {
                uncertain.Add($"pre-block damage redirection to {FormatCreature(preBlockTarget)} is active");
            }
        }

        var unblockedTarget = Hook.ModifyUnblockedDamageTarget(combat, actor, 1m, ValueProp.Move, dealer: null);
        var ostyActive = false;
        var ostyHp = 0;
        if (unblockedTarget is not null && !ReferenceEquals(unblockedTarget, actor))
        {
            if (unblockedTarget.Monster is Osty && unblockedTarget.IsAlive)
            {
                ostyActive = true;
                ostyHp = Math.Max(0, unblockedTarget.CurrentHp);

                _ = Hook.ModifyHpLost(
                    run,
                    combat,
                    unblockedTarget,
                    amount: 100m,
                    ValueProp.Move,
                    dealer: null,
                    cardSource: null,
                    DamagePreviewTiming.None,
                    HpLossHookPhase.All,
                    out var ostyHpLostModifiers);
                foreach (var modifier in ostyHpLostModifiers)
                    uncertain.Add($"{FormatModel(modifier)} modifies {FormatCreature(unblockedTarget)} HP loss");

                foreach (var ostyPower in unblockedTarget.Powers)
                {
                    if (ostyPower is DieForYouPower)
                        continue;
                    var ostyPowerType = ostyPower.GetType();
                    if (ostyPower is HardToKillPower
                        || (EndTurnHookRegistry.OverridesAnyAuditedHook(ostyPowerType)
                            && !EndTurnHookRegistry.BenignModels.Contains(ostyPowerType)))
                    {
                        uncertain.Add($"{FormatModel(ostyPower)} on {FormatCreature(unblockedTarget)} affects end-of-turn resolution");
                    }
                }
            }
            else
            {
                uncertain.Add($"unmodeled unblocked damage redirection to {FormatCreature(unblockedTarget)}");
            }
        }

        // Cross-check ModifyHpLost modifiers (pure read-only; never call AfterModifyingHpLost*).
        _ = Hook.ModifyHpLost(
            run,
            combat,
            actor,
            amount: 100m,
            ValueProp.Move,
            dealer: null,
            cardSource: null,
            DamagePreviewTiming.None,
            HpLossHookPhase.All,
            out var hpLostModifiers);
        foreach (var modifier in hpLostModifiers)
        {
            if (!EndTurnHookRegistry.ModeledModels.Contains(modifier.GetType()))
                uncertain.Add($"unmodeled HP-loss modifier: {FormatModel(modifier)}");
        }

        // Stage 6b: Visible enemy intents in combat.Enemies order (skipped when taking an extra turn).
        var enemyAttacks = ImmutableArray.CreateBuilder<EnemyAttackHit>();
        var enemyRetaliationInfos = new List<EnemyRetaliationInfo>(livingEnemies.Count);
        var enemyHasAttack = new bool[livingEnemies.Count];
        var enemyHasCoupling = new bool[livingEnemies.Count];
        var enemyAttackFirst = new bool[livingEnemies.Count];
        var poisonOutcomes = new PoisonTurnStartOutcome[livingEnemies.Count];
        var anyAttackIntent = false;
        var anySummonIntent = false;
        var combatEndsBeforeEnemyTurn = false;
        var combatEndsAfterEnemyTurn = false;
        var hasUndyingSigil = combat.IterateHookListeners().Any(model => model is UndyingSigil);

        if (!takesExtraTurn && !combatEndsInOrbStage)
        {
            var poisonDamages = new int[livingEnemies.Count];
            var effectiveHps = new int[livingEnemies.Count];
            var hasPrimaryEnemy = false;
            var allPrimaryKilledByPoison = true;

            for (var i = 0; i < livingEnemies.Count; i++)
            {
                var enemy = livingEnemies[i];
                var effectiveHp = ReferenceEquals(enemy, singleLightningTarget) && !lightningTargetUncertain
                    ? singleTargetHp
                    : enemy.CurrentHp;
                effectiveHps[i] = effectiveHp;
                poisonOutcomes[i] = TryEvaluatePoisonBeforeEnemyTurn(run, combat, enemy, effectiveHp, out poisonDamages[i]);
                if (poisonOutcomes[i] == PoisonTurnStartOutcome.Uncertain)
                    uncertain.Add($"{FormatModelType(typeof(PoisonPower))} may alter or kill {FormatCreature(enemy)} before enemy intents resolve");

                if (enemy.IsPrimaryEnemy)
                {
                    hasPrimaryEnemy = true;
                    if (poisonOutcomes[i] != PoisonTurnStartOutcome.GuaranteedKill)
                        allPrimaryKilledByPoison = false;
                }
            }

            if (hasPrimaryEnemy && allPrimaryKilledByPoison)
            {
                // CreatureCmd.Kill sweeps remaining secondary enemies when the last primary enemy dies.
                combatEndsBeforeEnemyTurn = true;
            }
            else
            {
                for (var i = 0; i < livingEnemies.Count; i++)
                {
                    if (poisonOutcomes[i] == PoisonTurnStartOutcome.GuaranteedKill)
                        continue;

                    var enemy = livingEnemies[i];
                    var nextMove = enemy.Monster?.NextMove;
                    if (nextMove is null)
                    {
                        uncertain.Add($"{FormatCreature(enemy)} next move unavailable");
                        continue;
                    }

                    var enemyHasSummon = false;
                    var enemyHits = 0;
                    var enemyTotalDamage = 0;
                    var enemyLastHitDamage = 0;
                    foreach (var intent in nextMove.Intents)
                    {
                        if (intent.IntentType is IntentType.Hidden or IntentType.Unknown)
                        {
                            uncertain.Add("hidden or unknown enemy intent");
                            continue;
                        }
                        if (intent.IntentType == IntentType.DeathBlow)
                        {
                            uncertain.Add($"{FormatCreature(enemy)} deathblow intent");
                        }
                        if (intent is AttackIntent attack)
                        {
                            anyAttackIntent = true;
                            enemyHasAttack[i] = true;
                            try
                            {
                                var singleDamage = attack.GetSingleDamage(targets, enemy);
                                var repeats = Math.Max(0, attack.Repeats);
                                enemyAttacks.Add(new EnemyAttackHit(singleDamage, attack.Repeats));
                                if (repeats > 0)
                                {
                                    enemyHits += repeats;
                                    enemyTotalDamage += Math.Max(0, singleDamage) * repeats;
                                    enemyLastHitDamage = Math.Max(0, singleDamage);
                                }
                            }
                            catch (Exception)
                            {
                                uncertain.Add($"failed to compute attack damage for {FormatCreature(enemy)}");
                            }
                            continue;
                        }
                        if (intent.IntentType is IntentType.Buff or IntentType.Debuff or IntentType.DebuffStrong or IntentType.Summon)
                        {
                            enemyHasCoupling[i] = true;
                            if (intent.IntentType == IntentType.Summon)
                            {
                                anySummonIntent = true;
                                enemyHasSummon = true;
                            }
                        }
                    }

                    if (enemyHits > 0)
                    {
                        var hpBeforeRetaliation = poisonOutcomes[i] == PoisonTurnStartOutcome.GuaranteedSurvives
                            ? Math.Max(1, effectiveHps[i] - poisonDamages[i])
                            : effectiveHps[i];
                        var retainedEnemyBlock = Hook.ShouldClearBlock(combat, enemy, out _)
                            ? 0
                            : Math.Max(0, enemy.Block);
                        var enemyDamageReaction = (enemy.Monster is { } m && HasEnemyLightningDamageReaction(m.GetType()))
                            || enemy.Powers.Any(p => HasEnemyLightningDamageReaction(p.GetType()));
                        var unpoweredAmplified = IsUnpoweredDamageAmplified(run, combat, actor, enemy);
                        int? doomAmount = null;
                        if (enemy.Powers.OfType<DoomPower>().FirstOrDefault(p => p.Amount > 0) is { } enemyDoom
                            && hpBeforeRetaliation > enemyDoom.Amount)
                        {
                            doomAmount = enemyDoom.Amount;
                        }
                        enemyRetaliationInfos.Add(new EnemyRetaliationInfo(
                            Hits: enemyHits,
                            TotalDamage: enemyTotalDamage,
                            DamageBeforeLastHit: enemyHits > 1 ? Math.Max(0, enemyTotalDamage - enemyLastHitDamage) : 0,
                            EffectiveHpBeforeRetaliation: hpBeforeRetaliation,
                            RetainedBlock: retainedEnemyBlock,
                            IsPrimaryEnemy: enemy.IsPrimaryEnemy,
                            HasDamageReaction: enemyDamageReaction,
                            PoisonUncertain: poisonOutcomes[i] == PoisonTurnStartOutcome.Uncertain,
                            UnpoweredDamageAmplified: unpoweredAmplified,
                            DoomAmount: doomAmount));
                    }

                    if (enemyHasAttack[i]
                        && enemyHasCoupling[i]
                        && !enemyHasSummon
                        && enemy.Monster is { } attackingMonster)
                    {
                        enemyAttackFirst[i] = EnemyMechanismReader.IsMoveProvablyAttackFirst(attackingMonster, nextMove);
                    }
                }

                if (hasPrimaryEnemy && !anySummonIntent && !HasGlobalDeathReactionListener(combat))
                {
                    var allPrimaryKilledByEndOfEnemyTurn = true;
                    for (var i = 0; i < livingEnemies.Count; i++)
                    {
                        var enemy = livingEnemies[i];
                        if (!enemy.IsPrimaryEnemy)
                            continue;
                        if (poisonOutcomes[i] == PoisonTurnStartOutcome.GuaranteedKill)
                            continue;
                        if (poisonOutcomes[i] == PoisonTurnStartOutcome.Uncertain)
                        {
                            allPrimaryKilledByEndOfEnemyTurn = false;
                            break;
                        }

                        var hpAfterPoison = poisonOutcomes[i] == PoisonTurnStartOutcome.GuaranteedSurvives
                            ? Math.Max(1, effectiveHps[i] - poisonDamages[i])
                            : effectiveHps[i];
                        if (!IsGuaranteedDoomKillAtEnemyTurnEnd(enemy, hpAfterPoison))
                        {
                            allPrimaryKilledByEndOfEnemyTurn = false;
                            break;
                        }
                    }

                    combatEndsAfterEnemyTurn = allPrimaryKilledByEndOfEnemyTurn;
                }
            }
        }

        if (!takesExtraTurn && !combatEndsInOrbStage && anyAttackIntent
            && ShouldEmitAttackCoupling(enemyHasAttack, enemyHasCoupling, enemyAttackFirst, anySummonIntent))
        {
            uncertain.Add("in-turn enemy buff/debuff/summon may alter attack damage");
        }

        // Stage 7: Next-turn block retention via Hook.ShouldClearBlock.
        var blockRetention = EndTurnBlockRetentionKind.Clear;
        var blockRetentionCap = 0;
        if (!Hook.ShouldClearBlock(combat, actor, out var preventer))
        {
            switch (preventer)
            {
                case BarricadePower or BlurPower:
                    blockRetention = EndTurnBlockRetentionKind.KeepAll;
                    break;
                case SturdyClamp sturdyClamp:
                    blockRetention = EndTurnBlockRetentionKind.KeepUpTo;
                    blockRetentionCap = ReadDynamicVarInt(sturdyClamp, "Block", 10);
                    break;
                default:
                    blockRetention = EndTurnBlockRetentionKind.KeepAll;
                    if (preventer is not null)
                        uncertain.Add($"unmodeled block-retention hook: {FormatModel(preventer)}");
                    break;
            }
        }

        // Scan all active combat hook listeners for uncertain or unmodeled end-of-turn/damage hooks.
        var hasPlayerSelfDamage = !combatEndsInOrbStage
            && (handDamages.Any(d => d.Amount > 0)
                || constrictDamage > 0
                || demiseDamage > 0
                || magicBombDamage > 0
                || disintegrationDamage > 0);
        var hasEndTurnBlockGain = (actor.Block == 0 && (orichalcumBlock > 0 || fakeOrichalcumBlock > 0))
            || platingBlock > 0
            || cloakClaspTotalBlock > 0
            || rippleBasinBlock > 0
            || frostOrbTotalBlock > 0
            || (!combatEndsInOrbStage && (etherealExhaustBlock > 0 || (feelNoPainBlockPerCard > 0 && totalExhaustingCardCount > 0)));
        var maxBlockBeforeAfterSideTurnEnd = Math.Max(0, actor.Block)
            + (actor.Block == 0 ? orichalcumBlock + fakeOrichalcumBlock : 0)
            + platingBlock
            + cloakClaspTotalBlock
            + rippleBasinBlock
            + frostOrbTotalBlock
            + (!combatEndsInOrbStage ? feelNoPainBlockPerCard * totalExhaustingCardCount : 0);
        var allListeners = combat.IterateHookListeners().ToList();
        var hasGlobalDamageGiven = HasGlobalDamageGivenListener(allListeners);
        var hasGlobalDeathReaction = HasGlobalDeathReactionListener(allListeners);
        var combatEndAffectsPreview = !combatEndsAfterEnemyTurn
            && (blockRetention != EndTurnBlockRetentionKind.Clear || nextTurnStartSelfDamages.Count > 0);
        if (!takesExtraTurn
            && !combatEndsInOrbStage
            && !combatEndsBeforeEnemyTurn
            && (combatEndAffectsPreview || hasGlobalDeathReaction))
        {
            for (var i = 0; i < livingEnemies.Count; i++)
            {
                if (poisonOutcomes[i] == PoisonTurnStartOutcome.GuaranteedKill)
                    continue;
                var enemy = livingEnemies[i];
                foreach (var enemyPower in enemy.Powers)
                {
                    if ((enemyPower is DemisePower && enemyPower.Amount > 0)
                        || (enemyPower is MagicBombPower enemyBomb && enemyBomb.Amount > 0 && enemyBomb.Applier is { IsDead: false }))
                    {
                        uncertain.Add($"{FormatModel(enemyPower)} on {FormatCreature(enemy)} may kill enemy at end of enemy turn");
                    }
                }
            }
        }
        var retaliationCanAffectPreview = (thornsAmount > 0 || flameBarrierAmount > 0 || (hasReflect && maxBlockBeforeAfterSideTurnEnd > 0))
            && anyAttackIntent
            && !takesExtraTurn
            && !combatEndsInOrbStage
            && !combatEndsBeforeEnemyTurn
            && CanRetaliationAffectEndTurnPreview(
                enemyRetaliationInfos,
                fixedRetaliationPerHit: thornsAmount + flameBarrierAmount,
                hasReflect: hasReflect,
                maxBlockBeforeEnemies: maxBlockBeforeAfterSideTurnEnd,
                hasUndyingSigil: hasUndyingSigil,
                hasGlobalDeathReaction: hasGlobalDeathReaction,
                hasGlobalDamageGiven: hasGlobalDamageGiven,
                combatEndAffectsPreview: combatEndAffectsPreview);
        var provableSoloTargetSurvivesParryDamage = singleLightningTarget is not null
            && !lightningTargetUncertain
            && !singleLightningTarget.Powers.Any(power => power is PoisonPower { Amount: > 0 } or DoomPower { Amount: > 0 })
            && !hasGlobalDamageGiven;
        var provableSoloTargetEffectivePool = provableSoloTargetSurvivesParryDamage
            ? singleTargetHp + singleTargetBlock
            : 0;
        var hasPreEnemyTurnEnemyRisk = lightningTargetUncertain || hasUnmodeledTurnEndHandCard;
        var externalPatchInvalidatesBaseline = false;
        if (MechanismCompatibility.IsEnabled)
        {
            var sharedPatchOwners = MechanismCompatibility.FindExternalHarmonyPatchOwners(SharedEndTurnCommandMethods);
            if (sharedPatchOwners.Count > 0)
            {
                externalPatchInvalidatesBaseline = true;
                hasPreEnemyTurnEnemyRisk = true;
                uncertain.Add($"external mod patch ({string.Join(", ", sharedPatchOwners)}) on shared end-turn combat command");
            }
        }
        if (MechanismCompatibility.IsEnabled && !takesExtraTurn && !combatEndsInOrbStage && !combatEndsBeforeEnemyTurn)
        {
            foreach (var enemy in livingEnemies)
            {
                if (enemy.Monster is not { NextMove: { } nextMove } monster)
                    continue;
                if (!EnemyMechanismReader.IsPublicMove(nextMove))
                    continue;
                if (EnemyMechanismReader.ReadMoveHandlerMethod(nextMove) is { } handler)
                {
                    var movePatchOwners = MechanismCompatibility.FindExternalHarmonyPatchOwners([handler]);
                    if (movePatchOwners.Count > 0)
                    {
                        externalPatchInvalidatesBaseline = true;
                        hasPreEnemyTurnEnemyRisk = true;
                        uncertain.Add($"external mod patch ({string.Join(", ", movePatchOwners)}) on enemy move: {FormatModel(monster)}.{nextMove.Id}");
                    }
                }
            }
        }
        var activeSandpits = new List<SandpitPower>();
        ScanActiveModels(
            run,
            combat,
            actor,
            livingEnemies.Count > 0,
            anyAttackIntent && !takesExtraTurn && !combatEndsInOrbStage,
            retaliationCanAffectPreview,
            hasFrostOrb,
            !combatEndsInOrbStage && totalExhaustingCardCount > 0,
            !combatEndsInOrbStage && hasExhaustingSkill,
            hasPlayerSelfDamage,
            hasEndTurnBlockGain,
            ostyActive,
            paelsEyeArmed,
            maxBlockBeforeAfterSideTurnEnd,
            singleLightningTarget,
            provableSoloTargetSurvivesParryDamage,
            provableSoloTargetEffectivePool,
            activeSandpits,
            ref hasPreEnemyTurnEnemyRisk,
            ref externalPatchInvalidatesBaseline,
            uncertain);

        var sandpitLethal = false;
        if (!takesExtraTurn && !combatEndsInOrbStage && !combatEndsBeforeEnemyTurn && activeSandpits.Count > 0)
        {
            foreach (var sandpit in activeSandpits)
            {
                if (sandpit.Amount > 1)
                    continue;

                var ownerIndex = livingEnemies.FindIndex(enemy => ReferenceEquals(enemy, sandpit.Owner));
                if (ownerIndex < 0)
                    continue;

                var ownerPoison = poisonOutcomes[ownerIndex];
                if (ownerPoison == PoisonTurnStartOutcome.GuaranteedKill)
                    continue;

                if (ReferenceEquals(sandpit.Target, actor)
                    && ownerPoison is PoisonTurnStartOutcome.NoPoison or PoisonTurnStartOutcome.GuaranteedSurvives
                    && !hasPreEnemyTurnEnemyRisk)
                {
                    sandpitLethal = true;
                }
                else
                {
                    uncertain.Add($"{FormatModel(sandpit)} countdown triggers lethal swallow on enemy turn");
                }
            }
        }

        var input = new EndTurnPreviewInput(actor.CurrentHp, actor.MaxHp, actor.Block)
        {
            WuppyActive = wuppyActive,
            WuppyHp = wuppyHp,
            OstyActive = ostyActive,
            OstyHp = ostyHp,
            OrichalcumBlock = orichalcumBlock,
            FakeOrichalcumBlock = fakeOrichalcumBlock,
            PlatingBlock = platingBlock,
            RegenHeal = regenHeal,
            CloakClaspTotalBlock = cloakClaspTotalBlock,
            HandCountBeforeEthereal = handCountBeforeEthereal,
            RippleBasinBlock = rippleBasinBlock,
            FrostOrbTotalBlock = frostOrbTotalBlock,
            CombatEndsInOrbStage = combatEndsInOrbStage,
            EtherealExhaustBlock = etherealExhaustBlock,
            HandSelfDamages = handDamages.ToImmutable(),
            AfterTurnEndEffects = afterTurnEndEffects.ToImmutable(),
            ConstrictDamage = constrictDamage,
            PlayerDoomAmount = playerDoomAmount,
            DisintegrationDamage = disintegrationDamage,
            TakesExtraTurn = takesExtraTurn,
            CombatEndsBeforeEnemyTurn = combatEndsBeforeEnemyTurn,
            CombatEndsAfterEnemyTurn = combatEndsAfterEnemyTurn,
            SandpitLethal = sandpitLethal,
            EnemyAttacks = enemyAttacks.ToImmutable(),
            HasIntangible = intangibleStacks > 0,
            IntangibleStacks = intangibleStacks,
            SlipperyStacks = slipperyStacks,
            TungstenRodReduction = tungstenRodReduction,
            HasBeatingRemnant = hasBeatingRemnant,
            BeatingRemnantBeforeTungstenRod = beatingRemnantBeforeTungstenRod,
            BeatingRemnantCap = beatingRemnantCap,
            BeatingRemnantDamageReceivedThisTurn = beatingRemnantDamageThisTurn,
            BufferStacks = bufferStacks,
            HasDemonTongue = hasDemonTongue,
            BlockRetention = blockRetention,
            BlockRetentionCap = blockRetentionCap,
            NextTurnStartSelfDamages = nextTurnStartSelfDamages.ToImmutable(),
            DeathPreventionFactor = FindPlayerDeathPreventer(combat, actor),
            ExternalPatchInvalidatesBaseline = externalPatchInvalidatesBaseline,
            UncertainFactors = [.. uncertain],
        };

        return EndTurnPreviewCalculator.Calculate(input);
    }

    private static string? FindPlayerDeathPreventer(CombatState combat, Creature actor)
    {
        AbstractModel? latePreventer = null;
        foreach (var model in combat.IterateHookListeners())
        {
            if (model is FairyInABottle fairy)
            {
                if (ReferenceEquals(fairy.Owner?.Creature, actor))
                    return $"{FormatModel(fairy)} prevents lethal damage and revives player";
                continue;
            }

            if (model is LizardTail lizardTail)
            {
                if (!lizardTail.IsMelted
                    && !lizardTail.IsUsedUp
                    && ReferenceEquals(lizardTail.Owner?.Creature, actor))
                {
                    latePreventer ??= lizardTail;
                }
                continue;
            }

            var type = model.GetType();
            if (OverridesSingleHook(type, "ShouldDie") || OverridesSingleHook(type, "ShouldDieLate"))
                latePreventer ??= model;
        }

        return latePreventer is not null
            ? $"{FormatModel(latePreventer)} may prevent lethal damage and revive player"
            : null;
    }

    private static void ScanActiveModels(
        RunState run,
        CombatState combat,
        Creature playerCreature,
        bool hasLivingEnemies,
        bool enemiesAttacking,
        bool retaliationCanAffectPreview,
        bool hasFrostOrb,
        bool hasExhaustingCards,
        bool hasExhaustingSkill,
        bool hasPlayerSelfDamage,
        bool hasEndTurnBlockGain,
        bool ostyActive,
        bool paelsEyeArmed,
        int maxBlockBeforeAfterSideTurnEnd,
        Creature? singleLightningTarget,
        bool provableSoloTargetSurvivesParryDamage,
        int provableSoloTargetEffectivePool,
        List<SandpitPower> activeSandpits,
        ref bool hasPreEnemyTurnEnemyRisk,
        ref bool externalPatchInvalidatesBaseline,
        List<string> uncertain)
    {
        var compatEnabled = MechanismCompatibility.IsEnabled;
        foreach (var model in combat.IterateHookListeners())
        {
            var type = model.GetType();
            var auditedMethods = EndTurnHookRegistry.GetAuditedHookMethods(type);
            if (auditedMethods.Length == 0)
                continue;

            // External Harmony patches on any audited end-turn hook invalidate modeled/benign assumptions.
            if (compatEnabled)
            {
                var patchOwners = MechanismCompatibility.FindExternalHarmonyPatchOwners(auditedMethods);
                if (patchOwners.Count > 0)
                {
                    externalPatchInvalidatesBaseline = true;
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"external mod patch ({string.Join(", ", patchOwners)}) on end-of-turn hook: {FormatModel(model)}");
                }
            }

            if (EndTurnHookRegistry.ModeledModels.Contains(type) || EndTurnHookRegistry.BenignModels.Contains(type))
                continue;

            if (EndTurnHookRegistry.UncertainModels.Contains(type))
            {
                AddContextualUncertainty(
                    model,
                    run,
                    combat,
                    playerCreature,
                    hasLivingEnemies,
                    enemiesAttacking,
                    retaliationCanAffectPreview,
                    hasFrostOrb,
                    hasExhaustingCards,
                    hasExhaustingSkill,
                    hasPlayerSelfDamage,
                    hasEndTurnBlockGain,
                    ostyActive,
                    paelsEyeArmed,
                    maxBlockBeforeAfterSideTurnEnd,
                    singleLightningTarget,
                    provableSoloTargetSurvivesParryDamage,
                    provableSoloTargetEffectivePool,
                    activeSandpits,
                    ref hasPreEnemyTurnEnemyRisk,
                    uncertain);
                continue;
            }

            hasPreEnemyTurnEnemyRisk = true;
            uncertain.Add($"unmodeled end-of-turn/damage hook: {FormatModel(model)}");
        }
    }

    private static void AddContextualUncertainty(
        AbstractModel model,
        RunState run,
        CombatState combat,
        Creature playerCreature,
        bool hasLivingEnemies,
        bool enemiesAttacking,
        bool retaliationCanAffectPreview,
        bool hasFrostOrb,
        bool hasExhaustingCards,
        bool hasExhaustingSkill,
        bool hasPlayerSelfDamage,
        bool hasEndTurnBlockGain,
        bool ostyActive,
        bool paelsEyeArmed,
        int maxBlockBeforeAfterSideTurnEnd,
        Creature? singleLightningTarget,
        bool provableSoloTargetSurvivesParryDamage,
        int provableSoloTargetEffectivePool,
        List<SandpitPower> activeSandpits,
        ref bool hasPreEnemyTurnEnemyRisk,
        List<string> uncertain)
    {
        switch (model)
        {
            case HowlFromBeyond howl:
                if (howl.Pile?.Type == PileType.Exhaust)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(howl)} auto-plays from exhaust pile at end of turn");
                }
                break;
            case IAmInvincible invincible:
                // Membership check only; never inspect draw-pile order.
                if (invincible.Pile?.Type == PileType.Draw)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(invincible)} in draw pile may auto-play at end of turn");
                }
                break;
            case SimpletonPower or StampedePower:
                hasPreEnemyTurnEnemyRisk = true;
                uncertain.Add($"{FormatModel(model)} auto-play at end of turn");
                break;
            case PaelsEye paelsEye:
                if (paelsEyeArmed)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(paelsEye)} extra turn and hand exhaust at end of turn");
                }
                break;
            case HailstormPower:
                if (hasFrostOrb && hasLivingEnemies)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(model)} end-of-turn AOE damage may kill an attacker");
                }
                break;
            case TheBombPower bomb:
                if (bomb.Amount <= 1 && hasLivingEnemies)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(bomb)} detonates at end of turn");
                }
                break;
            case StoneCalendar calendar:
                if (combat.RoundNumber == ReadDynamicVarInt(calendar, "DamageTurn", 7) && hasLivingEnemies)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(calendar)} deals end-of-turn AOE damage");
                }
                break;
            case ObsidianVice or ScreamingFlagon:
                if (hasLivingEnemies)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(model)} end-of-turn damage may kill an attacker");
                }
                break;
            case ParryingShield parryingShield:
                if (hasLivingEnemies
                    && maxBlockBeforeAfterSideTurnEnd >= ReadDynamicVarInt(parryingShield, "Block", 10))
                {
                    var parryDamage = ReadDynamicVarInt(parryingShield, "Damage", 6);
                    var parryProvablySurvived = provableSoloTargetSurvivesParryDamage
                        && singleLightningTarget is not null
                        && provableSoloTargetEffectivePool > parryDamage
                        && IsUnmodifiedSingleLightningHit(run, combat, playerCreature, singleLightningTarget, parryDamage);
                    if (!parryProvablySurvived)
                    {
                        hasPreEnemyTurnEnemyRisk = true;
                        uncertain.Add($"{FormatModel(parryingShield)} random-target end-of-turn damage");
                    }
                }
                break;
            case ConsumingShadowPower:
                hasPreEnemyTurnEnemyRisk = true;
                uncertain.Add($"{FormatModel(model)} evokes last orb at end of turn");
                break;
            case DarkEmbracePower or JossPaper:
                if (hasExhaustingCards)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(model)} draws cards on end-of-turn exhaust");
                }
                break;
            case CharonsAshes:
                if (hasExhaustingCards && hasLivingEnemies)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(model)} end-of-turn exhaust AOE damage may kill an attacker");
                }
                break;
            case ForgottenSoul:
                if (hasExhaustingCards && hasLivingEnemies)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(model)} random-target exhaust damage may kill an attacker");
                }
                break;
            case BurningSticks burningSticks:
                if (!IsBurningSticksUsed(burningSticks) && hasExhaustingSkill)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(burningSticks)} clones exhausted Skill into hand");
                }
                break;
            case JuggernautPower juggernaut:
                if (ReferenceEquals(juggernaut.Owner, playerCreature) && hasEndTurnBlockGain && hasLivingEnemies)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(juggernaut)} random-target damage on end-of-turn block gain may kill an attacker");
                }
                break;
            case NecroMasteryPower necroMastery:
                if (ReferenceEquals(necroMastery.Owner, playerCreature) && ostyActive && enemiesAttacking)
                    uncertain.Add($"{FormatModel(necroMastery)} AOE damage when {FormatModelType(typeof(Osty))} loses HP may kill an attacker");
                break;
            case ThornsPower thorns:
                if (ReferenceEquals(thorns.Owner, playerCreature) && thorns.Amount > 0 && enemiesAttacking && retaliationCanAffectPreview)
                    uncertain.Add($"{FormatModel(thorns)} retaliation may kill an attacker mid-turn");
                break;
            case FlameBarrierPower flameBarrier:
                if (ReferenceEquals(flameBarrier.Owner, playerCreature) && flameBarrier.Amount > 0 && enemiesAttacking && retaliationCanAffectPreview)
                    uncertain.Add($"{FormatModel(flameBarrier)} retaliation may kill an attacker mid-turn");
                break;
            case ReflectPower reflect:
                if (ReferenceEquals(reflect.Owner, playerCreature) && reflect.Amount > 0 && maxBlockBeforeAfterSideTurnEnd > 0 && enemiesAttacking && retaliationCanAffectPreview)
                    uncertain.Add($"{FormatModel(reflect)} reflected damage may kill an attacker");
                break;
            case InfernoPower inferno:
                if (ReferenceEquals(inferno.Owner, playerCreature) && hasPlayerSelfDamage && hasLivingEnemies)
                {
                    hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(inferno)} may damage or kill enemies on self-damage");
                }
                break;
            case TheGambitPower gambit:
                if (ReferenceEquals(gambit.Owner, playerCreature) && enemiesAttacking)
                    uncertain.Add($"{FormatModel(gambit)} kills player on unblocked attack damage");
                break;
            case CentennialPuzzle puzzle:
                if (!puzzle.UsedThisCombat && (hasPlayerSelfDamage || enemiesAttacking))
                {
                    if (hasPlayerSelfDamage)
                        hasPreEnemyTurnEnemyRisk = true;
                    uncertain.Add($"{FormatModel(puzzle)} may draw cards on HP loss");
                }
                break;
            case DemonTongue:
                if (hasPlayerSelfDamage)
                    uncertain.Add($"{FormatModel(model)} may heal on player-turn HP loss");
                break;
            case TenderPower tender:
                if (!ReferenceEquals(tender.Owner, playerCreature) && enemiesAttacking)
                    uncertain.Add($"{FormatModel(tender)} restores enemy {FormatModelType(typeof(StrengthPower))} before enemy turn");
                break;
            case SandpitPower sandpit:
                activeSandpits.Add(sandpit);
                break;
            case InsatiableDominionPower or LagavulinMatriarchDominionPower:
                hasPreEnemyTurnEnemyRisk = true;
                uncertain.Add($"{FormatModel(model)} end-of-turn effect");
                break;
            case LightningOrb or GlassOrb:
                // Handled in orb queue pass above.
                break;
            default:
                hasPreEnemyTurnEnemyRisk = true;
                uncertain.Add($"{FormatModel(model)} end-of-turn/damage effect");
                break;
        }
    }

    internal readonly record struct EnemyRetaliationInfo(
        int Hits,
        int TotalDamage,
        int DamageBeforeLastHit,
        int EffectiveHpBeforeRetaliation,
        int RetainedBlock,
        bool IsPrimaryEnemy,
        bool HasDamageReaction,
        bool PoisonUncertain,
        bool UnpoweredDamageAmplified,
        int? DoomAmount);

    /// <summary>
    /// Per CreatureCmd.Damage, BeforeDamageReceived (Thorns) and AfterDamageReceived (FlameBarrier/Reflect)
    /// execute AFTER GetDamageResults has already locked in the current hit's damage, so retaliation can NEVER
    /// cancel a single-hit attack; it can only abort subsequent hits of a multi-hit attack (Hits &gt; 1) if the
    /// attacker can die before its final hit, or trigger reactions/death effects (such as ExplosivePower) or
    /// Doom threshold crossings that alter later attackers, player damage, or combat-end state.
    /// </summary>
    internal static bool CanRetaliationAffectEndTurnPreview(
        IReadOnlyList<EnemyRetaliationInfo> enemies,
        int fixedRetaliationPerHit,
        bool hasReflect,
        int maxBlockBeforeEnemies,
        bool hasUndyingSigil,
        bool hasGlobalDeathReaction,
        bool hasGlobalDamageGiven,
        bool combatEndAffectsPreview)
    {
        var clampedFixed = Math.Max(0, fixedRetaliationPerHit);
        var clampedBlock = Math.Max(0, maxBlockBeforeEnemies);

        for (var i = 0; i < enemies.Count; i++)
        {
            var enemy = enemies[i];
            if (enemy.Hits <= 0)
                continue;

            var reflectBeforeLast = hasReflect ? Math.Min(clampedBlock, Math.Max(0, enemy.DamageBeforeLastHit)) : 0;
            var maxBeforeLast = enemy.Hits > 1 ? (enemy.Hits - 1) * clampedFixed + reflectBeforeLast : 0;
            var reflectAll = hasReflect ? Math.Min(clampedBlock, Math.Max(0, enemy.TotalDamage)) : 0;
            var maxAll = enemy.Hits * clampedFixed + reflectAll;
            if (maxAll <= 0)
                continue;

            var hasLaterAttacker = false;
            for (var j = i + 1; j < enemies.Count; j++)
            {
                if (enemies[j].Hits > 0)
                {
                    hasLaterAttacker = true;
                    break;
                }
            }

            if (enemy.PoisonUncertain || enemy.UnpoweredDamageAmplified)
            {
                if (enemy.Hits > 1 || hasGlobalDeathReaction)
                    return true;
                if ((hasLaterAttacker && (enemy.IsPrimaryEnemy || enemy.HasDamageReaction || hasGlobalDamageGiven))
                    || (combatEndAffectsPreview && enemy.IsPrimaryEnemy))
                    return true;
                continue;
            }

            var pool = Math.Max(0, enemy.EffectiveHpBeforeRetaliation) + Math.Max(0, enemy.RetainedBlock);
            if (enemy.Hits > 1 && maxBeforeLast > 0)
            {
                if (pool <= maxBeforeLast)
                    return true;
                if (enemy.HasDamageReaction || hasGlobalDamageGiven)
                    return true;
                if (hasUndyingSigil && enemy.DoomAmount is { } doomMid && pool - maxBeforeLast <= doomMid)
                    return true;
            }

            if (hasLaterAttacker && (enemy.HasDamageReaction || hasGlobalDamageGiven))
                return true;

            if (pool <= maxAll)
            {
                // Death-triggered listeners (e.g. ExplosivePower) can damage the player even on the sole/final attacker.
                if (hasGlobalDeathReaction)
                    return true;
                if (hasLaterAttacker && enemy.IsPrimaryEnemy)
                    return true;
                if (combatEndAffectsPreview && enemy.IsPrimaryEnemy)
                    return true;
            }

            // Even if retaliation does not kill the attacker directly, dropping its HP to or below DoomAmount
            // can cause DoomPower to kill it at enemy turn end (ending combat or firing death listeners).
            if (enemy.DoomAmount is { } doomEnd && pool - maxAll <= doomEnd)
            {
                if (hasGlobalDeathReaction || (combatEndAffectsPreview && enemy.IsPrimaryEnemy))
                    return true;
            }
        }

        return false;
    }

    private static bool IsUnpoweredDamageAmplified(RunState run, CombatState combat, Creature actor, Creature target)
    {
        var modifiedDamage = Hook.ModifyDamage(
            run,
            combat,
            target,
            actor,
            100m,
            ValueProp.Unpowered,
            cardSource: null,
            cardPlay: null,
            ModifyDamageHookType.All,
            CardPreviewMode.None,
            out _);
        if (modifiedDamage > 100m)
            return true;

        var modifiedHpLoss = Hook.ModifyHpLost(
            run,
            combat,
            target,
            100m,
            ValueProp.Unpowered,
            actor,
            cardSource: null,
            DamagePreviewTiming.None,
            HpLossHookPhase.All,
            out _);
        return modifiedHpLoss > 100m;
    }

    private enum PoisonTurnStartOutcome
    {
        NoPoison,
        GuaranteedSurvives,
        GuaranteedKill,
        Uncertain,
    }

    private static readonly ImmutableHashSet<string> GlobalDeathReactionHooks =
    [
        "BeforeDeath",
        "AfterDeath",
        "ShouldDie",
        "ShouldDieLate",
        "ShouldStopCombatFromEnding",
    ];

    private static bool HasGlobalDeathReactionListener(CombatState combat)
        => HasGlobalDeathReactionListener(combat.IterateHookListeners());

    internal static bool HasGlobalDeathReactionListener(IEnumerable<AbstractModel> listeners)
    {
        foreach (var listener in listeners)
        {
            var listenerType = listener.GetType();
            if (listenerType == typeof(FairyInABottle) || listenerType == typeof(LizardTail))
                continue;
            if (OverridesAnyHook(listenerType, GlobalDeathReactionHooks))
                return true;
            if (listenerType != typeof(BookRepairKnife) && OverridesSingleHook(listenerType, "AfterDiedToDoom"))
                return true;
        }
        return false;
    }

    private static bool IsGuaranteedDoomKillAtEnemyTurnEnd(Creature enemy, int hpAfterPoison)
    {
        var doom = enemy.Powers.OfType<DoomPower>().FirstOrDefault(p => p.Amount > 0);
        if (doom is null || hpAfterPoison > doom.Amount)
            return false;

        var nextMove = enemy.Monster?.NextMove;
        if (nextMove is null)
            return false;

        foreach (var intent in nextMove.Intents)
        {
            if (intent.IntentType is IntentType.Heal or IntentType.Hidden or IntentType.Unknown or IntentType.Summon)
                return false;
        }

        foreach (var power in enemy.Powers)
        {
            if (power is RegenPower)
                return false;
        }

        return true;
    }

    private static PoisonTurnStartOutcome TryEvaluatePoisonBeforeEnemyTurn(
        RunState run,
        CombatState combat,
        Creature enemy,
        int effectiveEnemyHp,
        out int poisonDamage)
    {
        poisonDamage = 0;
        var poison = enemy.Powers.OfType<PoisonPower>().FirstOrDefault(p => p.Amount > 0);
        if (poison is null)
            return PoisonTurnStartOutcome.NoPoison;

        // Poison deals Unblockable | Unpowered damage (ignores attack modifiers and Block).
        // Only damage-reaction hooks can alter combat on a non-lethal tick; death hooks are checked
        // below only when Poison damage is sufficient to kill the enemy.
        if (enemy.Monster is { } monster && HasEnemyPoisonDamageReaction(monster.GetType()))
            return PoisonTurnStartOutcome.Uncertain;

        foreach (var power in enemy.Powers)
        {
            if (ReferenceEquals(power, poison))
                continue;
            if (HasEnemyPoisonDamageReaction(power.GetType()))
                return PoisonTurnStartOutcome.Uncertain;
        }

        const ValueProp poisonProps = ValueProp.Unblockable | ValueProp.Unpowered;
        var preBlockTarget = Hook.ModifyPreBlockDamageTarget(combat, enemy, poison.Amount, poisonProps, dealer: null);
        if (preBlockTarget is not null && !ReferenceEquals(preBlockTarget, enemy))
            return PoisonTurnStartOutcome.Uncertain;

        var unblockedTarget = Hook.ModifyUnblockedDamageTarget(combat, enemy, poison.Amount, poisonProps, dealer: null);
        if (unblockedTarget is not null && !ReferenceEquals(unblockedTarget, enemy))
            return PoisonTurnStartOutcome.Uncertain;

        _ = Hook.ModifyHpLost(
            run,
            combat,
            enemy,
            poison.Amount,
            poisonProps,
            dealer: null,
            cardSource: null,
            DamagePreviewTiming.Poison,
            HpLossHookPhase.All,
            out var hpLostModifiers);
        if (hpLostModifiers.Any())
            return PoisonTurnStartOutcome.Uncertain;

        try
        {
            poisonDamage = poison.CalculateTotalDamageNextTurn();
        }
        catch (Exception)
        {
            poisonDamage = 0;
            return PoisonTurnStartOutcome.Uncertain;
        }

        if (poisonDamage < effectiveEnemyHp)
        {
            var listeners = combat.IterateHookListeners().ToList();
            if (HasGlobalDamageGivenListener(listeners))
                return PoisonTurnStartOutcome.Uncertain;
            if (listeners.Any(model => model is UndyingSigil)
                && enemy.Powers.OfType<DoomPower>().FirstOrDefault(p => p.Amount > 0) is { } doom
                && effectiveEnemyHp > doom.Amount
                && effectiveEnemyHp - poisonDamage <= doom.Amount)
            {
                return PoisonTurnStartOutcome.Uncertain;
            }
            return PoisonTurnStartOutcome.GuaranteedSurvives;
        }

        if (enemy.Monster is { } lethalMonster && OverridesAnyHook(lethalMonster.GetType(), GlobalDeathReactionHooks))
            return PoisonTurnStartOutcome.Uncertain;

        foreach (var power in enemy.Powers)
        {
            if (ReferenceEquals(power, poison))
                continue;
            if (OverridesAnyHook(power.GetType(), GlobalDeathReactionHooks))
                return PoisonTurnStartOutcome.Uncertain;
        }

        // Before cancelling a Poison-killed enemy's turn, ensure no listener (e.g., Queen Enrage,
        // revive/split powers, or death-triggered relics) alters combat resolution on its death.
        if (HasPoisonKillReactionListener(combat.IterateHookListeners()))
            return PoisonTurnStartOutcome.Uncertain;

        return PoisonTurnStartOutcome.GuaranteedKill;
    }

    internal static bool HasEnemyPoisonDamageReaction(Type modelType)
        => OverridesAnyHook(modelType, EnemyPoisonDamageReactionHooks);

    internal static bool HasGlobalDamageGivenListener(IEnumerable<AbstractModel> listeners)
    {
        foreach (var listener in listeners)
        {
            var listenerType = listener.GetType();
            if (OverridesSingleHook(listenerType, "AfterDamageGiven")
                && listenerType != typeof(SkillIronclad2Achievement))
                return true;
        }
        return false;
    }

    internal static bool HasPoisonKillReactionListener(IEnumerable<AbstractModel> listeners)
    {
        foreach (var listener in listeners)
        {
            var listenerType = listener.GetType();
            if (listenerType == typeof(FairyInABottle) || listenerType == typeof(LizardTail))
                continue;
            if (OverridesAnyHook(listenerType, GlobalDeathReactionHooks))
                return true;
            if (OverridesSingleHook(listenerType, "AfterDamageGiven")
                && listenerType != typeof(SkillIronclad2Achievement))
                return true;
        }
        return false;
    }

    private static bool IsBurningSticksUsed(BurningSticks relic)
        => BurningSticksUsedProp?.GetValue(relic) is bool used && used;

    internal static bool ShouldEmitAttackCoupling(
        bool[] enemyHasAttack,
        bool[] enemyHasCoupling,
        bool[] enemyAttackFirst,
        bool anySummonIntent)
    {
        if (anySummonIntent)
            return true;

        var count = Math.Min(enemyHasAttack.Length, Math.Min(enemyHasCoupling.Length, enemyAttackFirst.Length));
        for (var i = 0; i < count; i++)
        {
            if (!enemyHasCoupling[i])
                continue;
            if (enemyHasAttack[i] && !enemyAttackFirst[i])
                return true;
            for (var j = i + 1; j < count; j++)
            {
                if (enemyHasAttack[j])
                    return true;
            }
        }
        return false;
    }

    internal static bool HasEnemyLightningDamageReaction(Type modelType)
        => OverridesAnyHook(modelType, EnemyLightningDamageReactionHooks);

    internal static bool HasEnemyLightningDeathReaction(Type modelType)
        => OverridesAnyHook(modelType, EnemyLightningDeathReactionHooks);

    private static Creature? TryFindProvableSingleLightningTarget(
        CombatState combat,
        Creature actor,
        List<Creature> livingEnemies,
        out bool targetHasDeathReaction)
    {
        targetHasDeathReaction = false;
        if (combat.Enemies.Count != 1 || livingEnemies.Count != 1)
            return null;

        var target = livingEnemies[0];
        var hittable = combat.GetOpponentsOf(actor).Where(enemy => enemy.IsHittable).ToList();
        if (hittable.Count != 1 || !ReferenceEquals(hittable[0], target))
            return null;

        if (target.Monster is { } monster)
        {
            if (HasEnemyLightningDamageReaction(monster.GetType()))
                return null;
            if (HasEnemyLightningDeathReaction(monster.GetType()))
                targetHasDeathReaction = true;
        }

        foreach (var power in target.Powers)
        {
            var powerType = power.GetType();
            if (HasEnemyLightningDamageReaction(powerType))
                return null;
            if (HasEnemyLightningDeathReaction(powerType))
                targetHasDeathReaction = true;
        }

        foreach (var listener in combat.IterateHookListeners())
        {
            var listenerType = listener.GetType();
            if (OverridesSingleHook(listenerType, "AfterDamageGiven")
                && listenerType != typeof(SkillIronclad2Achievement))
                return null;
            if (OverridesSingleHook(listenerType, "AfterBlockBroken"))
                return null;
            if (listenerType != typeof(FairyInABottle)
                && listenerType != typeof(LizardTail)
                && OverridesAnyHook(listenerType, EnemyLightningDeathReactionHooks))
            {
                targetHasDeathReaction = true;
            }
        }

        return target;
    }

    private static bool IsUnmodifiedSingleLightningHit(
        RunState run,
        CombatState combat,
        Creature actor,
        Creature target,
        int perHit)
    {
        if (perHit <= 0)
            return true;

        var preBlockTarget = Hook.ModifyPreBlockDamageTarget(combat, target, perHit, ValueProp.Unpowered, actor);
        if (preBlockTarget is not null && !ReferenceEquals(preBlockTarget, target))
            return false;

        var unblockedTarget = Hook.ModifyUnblockedDamageTarget(combat, target, perHit, ValueProp.Unpowered, actor);
        if (unblockedTarget is not null && !ReferenceEquals(unblockedTarget, target))
            return false;

        var modifiedDamage = Hook.ModifyDamage(
            run,
            combat,
            target,
            actor,
            perHit,
            ValueProp.Unpowered,
            cardSource: null,
            cardPlay: null,
            ModifyDamageHookType.All,
            CardPreviewMode.None,
            out var damageModifiers);
        if (damageModifiers.Any() || (int)decimal.Truncate(modifiedDamage) != perHit)
            return false;

        var modifiedHpLoss = Hook.ModifyHpLost(
            run,
            combat,
            target,
            perHit,
            ValueProp.Unpowered,
            actor,
            cardSource: null,
            DamagePreviewTiming.None,
            HpLossHookPhase.All,
            out var hpLostModifiers);
        if (hpLostModifiers.Any() || (int)decimal.Truncate(modifiedHpLoss) != perHit)
            return false;

        return true;
    }

    private static bool OverridesAnyHook(Type type, ImmutableHashSet<string> hooks)
    {
        for (var current = type; current is not null && !BaseHookModelTypes.Contains(current); current = current.BaseType)
        {
            foreach (var method in current.GetMethods(
                BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.DeclaredOnly))
            {
                if (method.IsVirtual && !method.IsSpecialName && hooks.Contains(method.Name))
                    return true;
            }
        }
        return false;
    }

    private static bool OverridesSingleHook(Type type, string hookName)
    {
        for (var current = type; current is not null && !BaseHookModelTypes.Contains(current); current = current.BaseType)
        {
            foreach (var method in current.GetMethods(
                BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.DeclaredOnly))
            {
                if (method.IsVirtual && !method.IsSpecialName && string.Equals(method.Name, hookName, StringComparison.Ordinal))
                    return true;
            }
        }
        return false;
    }

    private static int ModifyUnpoweredBlock(CombatState combat, Creature actor, int rawBlock)
    {
        if (rawBlock <= 0)
            return 0;
        var modified = Hook.ModifyBlock(
            combat,
            actor,
            rawBlock,
            ValueProp.Unpowered,
            cardSource: null,
            cardPlay: null,
            out _);
        return Math.Max(0, (int)decimal.Truncate(modified));
    }

    private static string FormatModel(AbstractModel model)
    {
        try
        {
            return NativeRuleText.ModelLabel(model.GetType());
        }
        catch
        {
            return model.Id.ToString();
        }
    }

    private static string FormatModelType(Type type)
    {
        try
        {
            return NativeRuleText.ModelLabel(type);
        }
        catch
        {
            return ModelDb.GetId(type).ToString();
        }
    }

    private static string FormatCreature(Creature creature)
    {
        if (creature.Monster is { } monster)
            return FormatModel(monster);
        if (creature.Player is { } player)
        {
            try
            {
                var title = player.Character.Title.GetFormattedText();
                if (!string.IsNullOrWhiteSpace(title))
                    return $"{title} ({creature.ModelId})";
            }
            catch
            {
                // Fall back to stable ID when character localization is unavailable.
            }
        }
        return creature.ModelId.ToString();
    }

    private static int ReadDynamicVarInt(AbstractModel model, string key, int fallback)
    {
        try
        {
            var prop = model.GetType().GetProperty("DynamicVars", BindingFlags.Public | BindingFlags.Instance);
            if (prop?.GetValue(model) is not { } vars)
                return fallback;

            var indexer = vars.GetType().GetProperty("Item", [typeof(string)]);
            if (indexer?.GetValue(vars, [key]) is not { } dynamicVar)
                return fallback;

            var baseValueProp = dynamicVar.GetType().GetProperty("BaseValue", BindingFlags.Public | BindingFlags.Instance);
            if (baseValueProp?.GetValue(dynamicVar) is decimal value)
                return (int)decimal.Truncate(value);
        }
        catch
        {
            // Fall back to canonical default when dynamic var lookup is unavailable.
        }
        return fallback;
    }
}
