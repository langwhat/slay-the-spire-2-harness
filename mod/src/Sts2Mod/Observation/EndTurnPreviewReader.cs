using System.Collections.Immutable;
using System.Reflection;
using Godot;
using HarmonyLib;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Hooks;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Cards;
using MegaCrit.Sts2.Core.Models.Enchantments;
using MegaCrit.Sts2.Core.Models.Monsters;
using MegaCrit.Sts2.Core.Models.Orbs;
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
    ];

    internal static readonly ImmutableHashSet<Type> ModeledModels =
    [
        // Relics
        typeof(Orichalcum),
        typeof(FakeOrichalcum),
        typeof(CloakClasp),
        typeof(RippleBasin),
        typeof(TungstenRod),
        typeof(BeatingRemnant),
        typeof(SturdyClamp),
        typeof(GoldPlatedCables),
        // Powers
        typeof(PlatingPower),
        typeof(RegenPower),
        typeof(ConstrictPower),
        typeof(DisintegrationPower),
        typeof(DoomPower),
        typeof(DieForYouPower),
        typeof(IntangiblePower),
        typeof(SlipperyPower),
        typeof(BufferPower),
        typeof(BarricadePower),
        typeof(BlurPower),
        typeof(BurrowedPower),
        typeof(ExtraTurnPower),
        // Cards (OnTurnEndInHand & BeforeSideTurnEnd)
        typeof(Burn),
        typeof(Decay),
        typeof(Infection),
        typeof(Toxic),
        typeof(Wither),
        typeof(BadLuck),
        typeof(Beckon),
        typeof(Regret),
        typeof(Debt),
        typeof(Doubt),
        typeof(Shame),
        // Orbs
        typeof(FrostOrb),
        typeof(DarkOrb),
    ];

    internal static readonly ImmutableHashSet<Type> UncertainModels =
    [
        // Stage 1 auto post-play
        typeof(HowlFromBeyond),
        typeof(IAmInvincible),
        typeof(SimpletonPower),
        typeof(StampedePower),
        // Pre-block damage redirection
        typeof(WuppysLoyaltyPower),
        // End-of-turn extra turn / hand exhaust
        typeof(PaelsEye),
        // End-of-turn enemy/player damage, orb evoke, or power application before enemy turn
        typeof(HailstormPower),
        typeof(TheBombPower),
        typeof(StoneCalendar),
        typeof(ObsidianVice),
        typeof(ScreamingFlagon),
        typeof(SandpitPower),
        typeof(Storyteller),
        typeof(ConsumingShadowPower),
        typeof(ParryingShield),
        typeof(DemisePower),
        typeof(MagicBombPower),
        typeof(InsatiableDominionPower),
        typeof(LagavulinMatriarchDominionPower),
        typeof(TenderPower),
        // End-of-turn ethereal draw triggers
        typeof(DarkEmbracePower),
        typeof(JossPaper),
        // Random-target / AOE turn-end orbs
        typeof(LightningOrb),
        typeof(GlassOrb),
        // Damage-triggered counterattacks, instant death, draw, or player-turn healing
        typeof(ThornsPower),
        typeof(FlameBarrierPower),
        typeof(ReflectPower),
        typeof(InfernoPower),
        typeof(TheGambitPower),
        typeof(CentennialPuzzle),
        typeof(DemonTongue),
    ];

    // Models whose overrides on audited hooks do not change player HP, player block,
    // or incoming enemy attack damage between clicking End Turn and next player turn start.
    internal static readonly ImmutableHashSet<Type> BenignModels =
    [
        // Relics & enchantments affecting next-turn setup or card costs only
        typeof(PaelsTears),
        typeof(ArtOfWar),
        typeof(Kusarigama),
        typeof(LunarPastry),
        typeof(Bookmark),
        typeof(SlumberingEssence),
        typeof(EmotionChip),
        typeof(LavaLamp),
        typeof(SelfFormingClay),
        typeof(TheBoot),
        // Enemy-side HP-loss / damage-reaction hooks (only trigger if enemy takes damage,
        // which is already flagged uncertain whenever end-of-turn enemy damage is present)
        typeof(LagavulinMatriarch),
        typeof(AsleepPower),
        typeof(CurlUpPower),
        typeof(FlutterPower),
        typeof(HardenedShellPower),
        typeof(HardToKillPower),
        typeof(ImpaledPower),
        typeof(PlowPower),
        typeof(ShriekPower),
        typeof(SlumberPower),
        typeof(PersonalHivePower),
        typeof(RupturePower),
        // Powers whose AfterSideTurnEnd only ticks down / cleans up after enemy turn
        // or affects player-turn card plays / next-turn resources
        typeof(AmnesiaPower),
        typeof(BattlewornDummyTimeLimitPower),
        typeof(BorrowedTimePower),
        typeof(BurstPower),
        typeof(ChainsOfBindingPower),
        typeof(ColossusPower),
        typeof(ConcoctPower),
        typeof(ConquerorPower),
        typeof(CorrosiveWavePower),
        typeof(CoveredPower),
        typeof(DebilitatePower),
        typeof(DislikeYouPower),
        typeof(DoubleDamagePower),
        typeof(DuplicationPower),
        typeof(EncorePower),
        typeof(EscapeArtistPower),
        typeof(FlankingPower),
        typeof(FrailPower),
        typeof(GravityPower),
        typeof(HatchPower),
        typeof(HellraiserPower),
        typeof(HighVoltagePower),
        typeof(InterceptPower),
        typeof(JugglingPower),
        typeof(KiVersePower),
        typeof(KnockdownPower),
        typeof(MonologuePower),
        typeof(NemesisPower),
        typeof(NoBlockPower),
        typeof(NoDrawPower),
        typeof(NoEnergyGainPower),
        typeof(OblivionPower),
        typeof(OneTwoPunchPower),
        typeof(PaleBlueDotPower),
        typeof(PanachePower),
        typeof(QuietusPower),
        typeof(RagePower),
        typeof(ReboundPower),
        typeof(RetainHandPower),
        typeof(RingingPower),
        typeof(RitualPower),
        typeof(ShadowmeldPower),
        typeof(ShowOffPower),
        typeof(ShrinkPower),
        typeof(SicEmPower),
        typeof(SkittishPower),
        typeof(SmoggyPower),
        typeof(StranglePower),
        typeof(TaintedPower),
        typeof(TangledPower),
        typeof(TerritorialPower),
        typeof(UnderworldPower),
        typeof(VulnerablePower),
        typeof(WeakPower),
        // Temporary stat powers (TemporaryDexterity/Strength/Focus/Thorns revert at Owner.Side end;
        // Stage 3 orb passives already read current Focus before Stage 4, and enemy Strength reverts after enemy attacks)
        typeof(AnticipatePower),
        typeof(ChoBarbsPower),
        typeof(CoordinatePower),
        typeof(CrushUnderPower),
        typeof(DarkShacklesPower),
        typeof(DyingStarPower),
        typeof(EnfeeblingTouchPower),
        typeof(FadePower),
        typeof(FeedingFrenzyPower),
        typeof(FlexPotionPower),
        typeof(FocusedStrikePower),
        typeof(HelicalDartPower),
        typeof(HotfixPower),
        typeof(HyperbeamFocusDownPower),
        typeof(ManglePower),
        typeof(MonarchsGazeStrengthDownPower),
        typeof(PiercingWailPower),
        typeof(ReptileTrinketPower),
        typeof(SetupStrikePower),
        typeof(ShacklingPotionPower),
        typeof(SpeedPotionPower),
        typeof(SynchronizePower),
    ];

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

    internal static bool OverridesAnyAuditedHook(Type type)
    {
        for (var current = type; current is not null && !BaseModelTypes.Contains(current); current = current.BaseType)
        {
            foreach (var method in current.GetMethods(
                BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.DeclaredOnly))
            {
                if (method.IsVirtual && !method.IsSpecialName && AuditedHooks.Contains(method.Name))
                    return true;
            }
        }
        return false;
    }
}

/// <summary>
/// Read-only adapter that gathers public live combat state via pure native Hook methods
/// and DynamicVars without mutating HP, Block, Powers, or RNG.
/// </summary>
internal static class EndTurnPreviewReader
{
    private static readonly PropertyInfo? BeatingRemnantDamageProp =
        AccessTools.Property(typeof(BeatingRemnant), "DamageReceivedThisTurn");

    private static readonly PropertyInfo? PaelsEyeUsedProp =
        AccessTools.Property(typeof(PaelsEye), "UsedThisCombat");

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
        var pcs = player.PlayerCombatState;
        if (pcs is null)
            return null;

        var actor = player.Creature;
        var uncertain = new List<string>();
        var livingEnemies = combat.Enemies.Where(enemy => enemy.IsAlive).ToList();
        var targets = combat.PlayerCreatures.Where(target => target.IsAlive).ToList();
        var cardsPlayedThisTurn = turnActivity?.CardsPlayed ?? 0;
        var attacksPlayedThisTurn = turnActivity?.AttacksPlayed ?? 0;

        // Stage 2 inputs: relics & powers on player.
        var orichalcumBlock = 0;
        var fakeOrichalcumBlock = 0;
        var cloakClaspBlockPerCard = 0;
        var rippleBasinBlock = 0;
        var tungstenRodReduction = 0;
        var hasBeatingRemnant = false;
        var beatingRemnantCap = 20;
        var beatingRemnantDamageThisTurn = 0;

        foreach (var relic in player.Relics)
        {
            if (relic.IsMelted)
                continue;
            switch (relic)
            {
                case Orichalcum orichalcum:
                    orichalcumBlock += ReadDynamicVarInt(orichalcum, "Block", 6);
                    break;
                case FakeOrichalcum fakeOrichalcum:
                    fakeOrichalcumBlock += ReadDynamicVarInt(fakeOrichalcum, "Block", 3);
                    break;
                case CloakClasp cloakClasp:
                    cloakClaspBlockPerCard += ReadDynamicVarInt(cloakClasp, "Block", 1);
                    break;
                case RippleBasin rippleBasin:
                    if (attacksPlayedThisTurn == 0)
                        rippleBasinBlock += ReadDynamicVarInt(rippleBasin, "Block", 4);
                    break;
                case TungstenRod tungstenRod:
                    tungstenRodReduction += ReadDynamicVarInt(tungstenRod, "HpLossReduction", 1);
                    break;
                case BeatingRemnant beatingRemnant:
                    hasBeatingRemnant = true;
                    beatingRemnantCap = ReadDynamicVarInt(beatingRemnant, "MaxHpLoss", 20);
                    beatingRemnantDamageThisTurn = BeatingRemnantDamageProp?.GetValue(beatingRemnant) is decimal received
                        ? Math.Max(0, (int)decimal.Truncate(received))
                        : 0;
                    break;
            }
        }

        var platingBlock = 0;
        var regenHeal = 0;
        var constrictDamage = 0;
        var disintegrationDamage = 0;
        var playerDoomAmount = 0;
        var hasIntangible = false;
        var slipperyStacks = 0;
        var bufferStacks = 0;

        foreach (var power in actor.Powers)
        {
            var amount = (int)decimal.Truncate(power.Amount);
            switch (power)
            {
                case PlatingPower when amount > 0:
                    platingBlock += amount;
                    break;
                case RegenPower when amount > 0:
                    regenHeal += amount;
                    break;
                case ConstrictPower when amount > 0:
                    constrictDamage += amount;
                    break;
                case DisintegrationPower when amount > 0:
                    disintegrationDamage += amount;
                    break;
                case DoomPower when amount > 0:
                    playerDoomAmount += amount;
                    break;
                case IntangiblePower when amount > 0:
                    hasIntangible = true;
                    break;
                case SlipperyPower when amount > 0:
                    slipperyStacks += amount;
                    break;
                case BufferPower when amount > 0:
                    bufferStacks += amount;
                    break;
            }
        }

        // Stage 3a: OrbQueue.BeforeTurnEnd (FrostOrb passive x ModifyOrbPassiveTriggerCount).
        var frostOrbTotalBlock = 0;
        var hasFrostOrb = false;
        foreach (var orb in pcs.OrbQueue.Orbs)
        {
            var triggerCount = Hook.ModifyOrbPassiveTriggerCount(combat, orb, 1, out _);
            switch (orb)
            {
                case FrostOrb:
                    hasFrostOrb = true;
                    if (triggerCount > 0)
                        frostOrbTotalBlock += Math.Max(0, (int)decimal.Truncate(orb.PassiveVal)) * triggerCount;
                    break;
                case LightningOrb:
                    if (triggerCount > 0 && livingEnemies.Count > 0)
                        uncertain.Add("Lightning Orb random-target end-of-turn damage");
                    break;
                case GlassOrb:
                    if (triggerCount > 0 && livingEnemies.Count > 0)
                        uncertain.Add("Glass Orb end-of-turn AOE damage may kill an attacker");
                    break;
                case DarkOrb or PlasmaOrb:
                    break;
                default:
                    if (EndTurnHookRegistry.OverridesAnyAuditedHook(orb.GetType()))
                        uncertain.Add($"unmodeled end-of-turn orb: {orb.GetType().Name}");
                    break;
            }
        }

        // Stage 3b: Hand ethereal exhaust & OnTurnEndInHand cards.
        var handCards = pcs.Hand.Cards;
        var handCountBeforeEthereal = handCards.Count;
        var hasExhaustingEtherealCard = false;
        var handDamages = ImmutableArray.CreateBuilder<HandTurnEndDamage>();
        foreach (var card in handCards)
        {
            var isEthereal = card.Keywords.Contains(CardKeyword.Ethereal);
            var etherealTriggers = isEthereal && Hook.ShouldEtherealTrigger(combat, card);
            if (etherealTriggers)
                hasExhaustingEtherealCard = true;

            switch (card)
            {
                case HowlFromBeyond or IAmInvincible:
                    uncertain.Add($"{card.Id} auto-play at end of turn");
                    break;
                case Burn:
                    handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 2), Unblockable: false, isEthereal, etherealTriggers));
                    break;
                case Decay:
                    handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 2), Unblockable: false, isEthereal, etherealTriggers));
                    break;
                case Infection:
                    handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 3), Unblockable: false, isEthereal, etherealTriggers));
                    break;
                case Toxic:
                    handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 5), Unblockable: false, isEthereal, etherealTriggers));
                    break;
                case Wither:
                    handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "Damage", 3), Unblockable: false, isEthereal, etherealTriggers));
                    break;
                case BadLuck:
                    handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "HpLoss", 13), Unblockable: true, isEthereal, etherealTriggers));
                    break;
                case Beckon:
                    handDamages.Add(new HandTurnEndDamage(ReadDynamicVarInt(card, "HpLoss", 6), Unblockable: true, isEthereal, etherealTriggers));
                    break;
                case Regret:
                    handDamages.Add(new HandTurnEndDamage(handCountBeforeEthereal, Unblockable: true, isEthereal, etherealTriggers));
                    break;
                case Debt or Doubt or Shame:
                    break;
                default:
                    if (card.HasTurnEndInHandEffect || EndTurnHookRegistry.OverridesAnyAuditedHook(card.GetType()))
                        uncertain.Add($"unmodeled turn-end hand card: {card.Id}");
                    break;
            }
        }

        // Stage 5: ShouldTakeExtraTurn.
        var takesExtraTurn = Hook.ShouldTakeExtraTurn(combat, player, out var extraTurnSource);
        if (takesExtraTurn && extraTurnSource is not null && extraTurnSource is not ExtraTurnPower)
            uncertain.Add($"unmodeled extra-turn source: {extraTurnSource.GetType().Name}");

        // Stage 6a: Pre-block & unblocked target redirection (Osty / Wuppy).
        var preBlockTarget = Hook.ModifyPreBlockDamageTarget(combat, actor, 1m, ValueProp.Move, dealer: null);
        if (!ReferenceEquals(preBlockTarget, actor))
            uncertain.Add("pre-block damage redirection is active");

        var unblockedTarget = Hook.ModifyUnblockedDamageTarget(combat, actor, 1m, ValueProp.Move, dealer: null);
        var ostyActive = false;
        var ostyHp = 0;
        if (!ReferenceEquals(unblockedTarget, actor))
        {
            if (unblockedTarget.Monster is Osty && unblockedTarget.IsAlive)
            {
                ostyActive = true;
                ostyHp = Math.Max(0, unblockedTarget.CurrentHp);
            }
            else
            {
                uncertain.Add($"unmodeled unblocked damage redirection to {unblockedTarget.ModelId}");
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
            HpLossHookPhase.All,
            out var hpLostModifiers);
        foreach (var modifier in hpLostModifiers)
        {
            if (!EndTurnHookRegistry.ModeledModels.Contains(modifier.GetType()))
                uncertain.Add($"unmodeled HP-loss modifier: {modifier.GetType().Name}");
        }

        // Stage 6b: Visible enemy intents in combat.Enemies order.
        var enemyAttacks = ImmutableArray.CreateBuilder<EnemyAttackHit>();
        var enemyHasAttack = new bool[livingEnemies.Count];
        var enemyHasCoupling = new bool[livingEnemies.Count];
        var anyAttackIntent = false;
        var anySummonIntent = false;

        for (var i = 0; i < livingEnemies.Count; i++)
        {
            var enemy = livingEnemies[i];
            var nextMove = enemy.Monster?.NextMove;
            if (nextMove is null)
            {
                uncertain.Add($"{enemy.ModelId} next move unavailable");
                continue;
            }

            var hasAttackOrUnknown = false;
            foreach (var intent in nextMove.Intents)
            {
                if (intent.IntentType is IntentType.Hidden or IntentType.Unknown)
                {
                    uncertain.Add("hidden or unknown enemy intent");
                    hasAttackOrUnknown = true;
                    continue;
                }
                if (intent.IntentType == IntentType.DeathBlow)
                {
                    uncertain.Add("enemy DeathBlow intent");
                    hasAttackOrUnknown = true;
                    continue;
                }
                if (intent is AttackIntent attack)
                {
                    anyAttackIntent = true;
                    enemyHasAttack[i] = true;
                    hasAttackOrUnknown = true;
                    try
                    {
                        var singleDamage = attack.GetSingleDamage(targets, enemy);
                        enemyAttacks.Add(new EnemyAttackHit(singleDamage, attack.Repeats));
                    }
                    catch (Exception)
                    {
                        uncertain.Add($"failed to compute attack damage for {enemy.ModelId}");
                    }
                    continue;
                }
                if (intent.IntentType is IntentType.Buff or IntentType.Debuff or IntentType.DebuffStrong or IntentType.Summon)
                {
                    enemyHasCoupling[i] = true;
                    if (intent.IntentType == IntentType.Summon)
                        anySummonIntent = true;
                }
            }

            if (hasAttackOrUnknown && enemy.Powers.Any(p => p is PoisonPower && p.Amount > 0))
                uncertain.Add("POWER.POISON_POWER may kill an attacking enemy before its turn");
        }

        if (!takesExtraTurn && anyAttackIntent)
        {
            var couplingDetected = anySummonIntent;
            for (var i = 0; !couplingDetected && i < livingEnemies.Count; i++)
            {
                if (!enemyHasCoupling[i])
                    continue;
                if (enemyHasAttack[i])
                {
                    couplingDetected = true;
                    break;
                }
                for (var j = i + 1; j < livingEnemies.Count; j++)
                {
                    if (enemyHasAttack[j])
                    {
                        couplingDetected = true;
                        break;
                    }
                }
            }
            if (couplingDetected)
                uncertain.Add("in-turn enemy buff/debuff/summon may alter attack damage");
        }

        // Stage 7: Next-turn block retention via Hook.ShouldClearBlock.
        var blockRetention = EndTurnBlockRetentionKind.Clear;
        var blockRetentionLoss = 0;
        if (!Hook.ShouldClearBlock(combat, actor, out var preventer))
        {
            switch (preventer)
            {
                case BarricadePower or BlurPower:
                    blockRetention = EndTurnBlockRetentionKind.KeepAll;
                    break;
                case SturdyClamp sturdyClamp:
                    blockRetention = EndTurnBlockRetentionKind.LoseUpTo;
                    blockRetentionLoss = ReadDynamicVarInt(sturdyClamp, "Block", 10);
                    break;
                default:
                    blockRetention = EndTurnBlockRetentionKind.KeepAll;
                    if (preventer is not null)
                        uncertain.Add($"unmodeled block-retention hook: {preventer.GetType().Name}");
                    break;
            }
        }

        // Scan all active combat hook listeners for uncertain or unmodeled end-of-turn/damage hooks.
        var hasPlayerSelfDamage = handDamages.Count > 0 || constrictDamage > 0 || disintegrationDamage > 0;
        ScanActiveModels(
            combat,
            actor,
            livingEnemies.Count > 0,
            anyAttackIntent && !takesExtraTurn,
            hasFrostOrb,
            hasExhaustingEtherealCard,
            hasPlayerSelfDamage,
            cardsPlayedThisTurn,
            uncertain);

        var input = new EndTurnPreviewInput(actor.CurrentHp, actor.MaxHp, actor.Block)
        {
            OstyActive = ostyActive,
            OstyHp = ostyHp,
            OrichalcumBlock = orichalcumBlock,
            FakeOrichalcumBlock = fakeOrichalcumBlock,
            PlatingBlock = platingBlock,
            RegenHeal = regenHeal,
            CloakClaspBlockPerCard = cloakClaspBlockPerCard,
            HandCountBeforeEthereal = handCountBeforeEthereal,
            RippleBasinBlock = rippleBasinBlock,
            FrostOrbTotalBlock = frostOrbTotalBlock,
            HandSelfDamages = handDamages.ToImmutable(),
            ConstrictDamage = constrictDamage,
            PlayerDoomAmount = playerDoomAmount,
            DisintegrationDamage = disintegrationDamage,
            TakesExtraTurn = takesExtraTurn,
            EnemyAttacks = enemyAttacks.ToImmutable(),
            HasIntangible = hasIntangible,
            SlipperyStacks = slipperyStacks,
            TungstenRodReduction = tungstenRodReduction,
            HasBeatingRemnant = hasBeatingRemnant,
            BeatingRemnantCap = beatingRemnantCap,
            BeatingRemnantDamageReceivedThisTurn = beatingRemnantDamageThisTurn,
            BufferStacks = bufferStacks,
            BlockRetention = blockRetention,
            BlockRetentionLoss = blockRetentionLoss,
            UncertainFactors = [.. uncertain],
        };

        return EndTurnPreviewCalculator.Calculate(input);
    }

    private static void ScanActiveModels(
        CombatState combat,
        Creature playerCreature,
        bool hasLivingEnemies,
        bool enemiesAttacking,
        bool hasFrostOrb,
        bool hasExhaustingEtherealCard,
        bool hasPlayerSelfDamage,
        int cardsPlayedThisTurn,
        List<string> uncertain)
    {
        foreach (var model in combat.IterateHookListeners())
        {
            var type = model.GetType();
            if (!EndTurnHookRegistry.OverridesAnyAuditedHook(type))
                continue;
            if (EndTurnHookRegistry.ModeledModels.Contains(type) || EndTurnHookRegistry.BenignModels.Contains(type))
                continue;

            if (EndTurnHookRegistry.UncertainModels.Contains(type))
            {
                AddContextualUncertainty(
                    model,
                    combat,
                    playerCreature,
                    hasLivingEnemies,
                    enemiesAttacking,
                    hasFrostOrb,
                    hasExhaustingEtherealCard,
                    hasPlayerSelfDamage,
                    cardsPlayedThisTurn,
                    uncertain);
                continue;
            }

            uncertain.Add($"unmodeled end-of-turn/damage hook: {type.Name}");
        }
    }

    private static void AddContextualUncertainty(
        AbstractModel model,
        CombatState combat,
        Creature playerCreature,
        bool hasLivingEnemies,
        bool enemiesAttacking,
        bool hasFrostOrb,
        bool hasExhaustingEtherealCard,
        bool hasPlayerSelfDamage,
        int cardsPlayedThisTurn,
        List<string> uncertain)
    {
        switch (model)
        {
            case HowlFromBeyond or IAmInvincible:
                // Hand copies are already recorded in the hand loop; non-hand copies do not auto-play.
                break;
            case SimpletonPower or StampedePower:
                uncertain.Add($"{model.Id} auto-play at end of turn");
                break;
            case WuppysLoyaltyPower:
                uncertain.Add($"{model.Id} pre-block damage redirection");
                break;
            case PaelsEye paelsEye:
                var paelsEyeUsed = PaelsEyeUsedProp?.GetValue(paelsEye) is bool used && used;
                if (!paelsEyeUsed && cardsPlayedThisTurn == 0)
                    uncertain.Add($"{paelsEye.Id} extra turn and end-of-turn trigger");
                break;
            case HailstormPower:
                if (hasFrostOrb && hasLivingEnemies)
                    uncertain.Add($"{model.Id} end-of-turn AOE damage may kill an attacker");
                break;
            case TheBombPower bomb:
                if (bomb.Amount <= 1 && hasLivingEnemies)
                    uncertain.Add($"{bomb.Id} detonates at end of turn");
                break;
            case StoneCalendar calendar:
                if (combat.RoundNumber == ReadDynamicVarInt(calendar, "DamageTurn", 7) && hasLivingEnemies)
                    uncertain.Add($"{calendar.Id} deals end-of-turn AOE damage");
                break;
            case ObsidianVice or ScreamingFlagon:
                if (hasLivingEnemies)
                    uncertain.Add($"{model.Id} end-of-turn damage may kill an attacker");
                break;
            case ParryingShield:
                if (hasLivingEnemies)
                    uncertain.Add($"{model.Id} random-target end-of-turn damage");
                break;
            case ConsumingShadowPower:
                uncertain.Add($"{model.Id} evokes last orb at end of turn");
                break;
            case DarkEmbracePower or JossPaper:
                if (hasExhaustingEtherealCard)
                    uncertain.Add($"{model.Id} draws cards on ethereal exhaust");
                break;
            case ThornsPower thorns:
                if (ReferenceEquals(thorns.Owner, playerCreature) && enemiesAttacking)
                    uncertain.Add($"{thorns.Id} retaliation may kill an attacker mid-turn");
                break;
            case FlameBarrierPower flameBarrier:
                if (ReferenceEquals(flameBarrier.Owner, playerCreature) && enemiesAttacking)
                    uncertain.Add($"{flameBarrier.Id} retaliation may kill an attacker mid-turn");
                break;
            case ReflectPower reflect:
                if (ReferenceEquals(reflect.Owner, playerCreature) && enemiesAttacking)
                    uncertain.Add($"{reflect.Id} reflected damage may kill an attacker");
                break;
            case InfernoPower inferno:
                if (ReferenceEquals(inferno.Owner, playerCreature) && hasPlayerSelfDamage && hasLivingEnemies)
                    uncertain.Add($"{inferno.Id} may damage or kill enemies on self-damage");
                break;
            case TheGambitPower gambit:
                if (ReferenceEquals(gambit.Owner, playerCreature) && enemiesAttacking)
                    uncertain.Add($"{gambit.Id} kills player on unblocked attack damage");
                break;
            case CentennialPuzzle puzzle:
                if (!puzzle.IsUsedUp && (hasPlayerSelfDamage || enemiesAttacking))
                    uncertain.Add($"{puzzle.Id} may draw cards on HP loss");
                break;
            case DemonTongue:
                if (hasPlayerSelfDamage)
                    uncertain.Add($"{model.Id} may heal on player-turn HP loss");
                break;
            case TenderPower tender:
                if (!ReferenceEquals(tender.Owner, playerCreature) && enemiesAttacking)
                    uncertain.Add($"{tender.Id} restores enemy Strength before enemy turn");
                break;
            case SandpitPower or Storyteller or DemisePower or MagicBombPower or InsatiableDominionPower or LagavulinMatriarchDominionPower:
                uncertain.Add($"{model.Id} end-of-turn effect");
                break;
            case LightningOrb or GlassOrb:
                // Handled in orb queue pass above.
                break;
            default:
                uncertain.Add($"{model.Id} end-of-turn/damage effect");
                break;
        }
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
