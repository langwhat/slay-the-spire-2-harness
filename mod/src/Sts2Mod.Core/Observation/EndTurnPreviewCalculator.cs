using System.Collections.Immutable;

namespace Sts2Mod.Core.Observation;

public enum EndTurnBlockRetentionKind
{
    Clear,
    KeepAll,
    KeepUpTo,
}

public readonly record struct HandTurnEndDamage(
    int Amount,
    bool Unblockable,
    bool Ethereal = false,
    bool ShouldEtherealTrigger = true,
    int PostEffectExhaustBlock = 0);

public enum AfterTurnEndEffectKind
{
    Constrict,
    Demise,
    MagicBomb,
    PlayerDoom,
}

public readonly record struct AfterTurnEndEffect(AfterTurnEndEffectKind Kind, int Amount);

public readonly record struct EnemyAttackHit(int DamagePerHit, int Repeats);

public sealed record EndTurnPreviewInput(
    int PlayerHp,
    int PlayerMaxHp,
    int PlayerBlock)
{
    public bool WuppyActive { get; init; }
    public int WuppyHp { get; init; }
    public bool OstyActive { get; init; }
    public int OstyHp { get; init; }

    // Stage 2: BeforeSideTurnEnd
    public int OrichalcumBlock { get; init; }
    public int FakeOrichalcumBlock { get; init; }
    public int PlatingBlock { get; init; }
    public int RegenHeal { get; init; }
    public int CloakClaspBlockPerCard { get; init; }
    public int CloakClaspTotalBlock { get; init; }
    public int HandCountBeforeEthereal { get; init; }
    public int RippleBasinBlock { get; init; }

    // Stage 3: OrbQueue.BeforeTurnEnd -> Ethereal -> OnTurnEndInHand
    public int FrostOrbTotalBlock { get; init; }
    public bool CombatEndsInOrbStage { get; init; }
    public int EtherealExhaustBlock { get; init; }
    public ImmutableArray<HandTurnEndDamage> HandSelfDamages { get; init; } = [];

    // Stage 4: AfterSideTurnEnd & AfterSideTurnEndLate
    public ImmutableArray<AfterTurnEndEffect> AfterTurnEndEffects { get; init; } = [];
    public int ConstrictDamage { get; init; }
    public int PlayerDoomAmount { get; init; }
    public int DisintegrationDamage { get; init; }

    // Stage 5: ShouldTakeExtraTurn & poison/doom-cleared combat end
    public bool TakesExtraTurn { get; init; }
    public bool CombatEndsBeforeEnemyTurn { get; init; }
    public bool CombatEndsAfterEnemyTurn { get; init; }
    public bool SandpitLethal { get; init; }

    // Stage 6: Visible enemy attacks & player HP-loss modifiers
    public ImmutableArray<EnemyAttackHit> EnemyAttacks { get; init; } = [];
    public bool HasIntangible { get; init; }
    public int IntangibleStacks { get; init; }
    public int SlipperyStacks { get; init; }
    public int TungstenRodReduction { get; init; }
    public bool HasBeatingRemnant { get; init; }
    public bool BeatingRemnantBeforeTungstenRod { get; init; }
    public int BeatingRemnantCap { get; init; } = 20;
    public int BeatingRemnantDamageReceivedThisTurn { get; init; }
    public int BufferStacks { get; init; }
    public bool HasDemonTongue { get; init; }

    // Stage 7: Next-turn block retention
    public EndTurnBlockRetentionKind BlockRetention { get; init; } = EndTurnBlockRetentionKind.Clear;
    public int BlockRetentionCap { get; init; }

    // Stage 8: Start-of-next-turn player self-damage hits (Unblockable | Unpowered)
    public ImmutableArray<int> NextTurnStartSelfDamages { get; init; } = [];

    // Player death-prevention listener (e.g., FairyInABottle, unspent LizardTail)
    public string? DeathPreventionFactor { get; init; }
    public bool ExternalPatchInvalidatesBaseline { get; init; }

    // Uncertainty factors collected across all stages
    public ImmutableArray<string> UncertainFactors { get; init; } = [];
}

/// <summary>
/// Pure, zero-side-effect value-type calculator for CombatManager's 6-stage end-of-turn
/// resolution pipeline and next-turn block retention.
/// </summary>
public static class EndTurnPreviewCalculator
{
    private struct ShadowState
    {
        public int PlayerHp;
        public int PlayerMaxHp;
        public int PlayerBlock;
        public bool WuppyActive;
        public int WuppyHp;
        public bool OstyActive;
        public int OstyHp;
        public int SlipperyStacks;
        public int BufferStacks;
        public int BeatingRemnantDamageThisTurn;
        public int HandSelfDamage;
        public int OtherSelfDamage;
        public int OstyHpLoss;
        public int PlayerHpLoss;
    }

    public static EndTurnPreview Calculate(EndTurnPreviewInput input)
    {
        var shadow = new ShadowState
        {
            PlayerHp = Math.Max(0, input.PlayerHp),
            PlayerMaxHp = Math.Max(0, input.PlayerMaxHp),
            PlayerBlock = Math.Max(0, input.PlayerBlock),
            WuppyActive = input.WuppyActive && input.WuppyHp > 0,
            WuppyHp = Math.Max(0, input.WuppyHp),
            OstyActive = input.OstyActive && input.OstyHp > 0,
            OstyHp = Math.Max(0, input.OstyHp),
            SlipperyStacks = Math.Max(0, input.SlipperyStacks),
            BufferStacks = Math.Max(0, input.BufferStacks),
            BeatingRemnantDamageThisTurn = Math.Max(0, input.BeatingRemnantDamageReceivedThisTurn),
        };

        // Stage 2a (BeforeSideTurnEndVeryEarly): Orichalcum/FakeOrichalcum check block == 0 before PlatingPower.
        var orichalcumTriggers = shadow.PlayerBlock == 0;

        // Stage 2b (BeforeSideTurnEndEarly): PlatingPower (+unpowered block) and RegenPower (+heal).
        if (input.PlatingBlock > 0)
            shadow.PlayerBlock += input.PlatingBlock;
        if (input.RegenHeal > 0 && shadow.PlayerHp > 0)
            shadow.PlayerHp = Math.Min(shadow.PlayerMaxHp, shadow.PlayerHp + input.RegenHeal);

        // Stage 2c (BeforeSideTurnEnd): Orichalcum/FakeOrichalcum, CloakClasp, RippleBasin.
        if (orichalcumTriggers)
        {
            if (input.OrichalcumBlock > 0)
                shadow.PlayerBlock += input.OrichalcumBlock;
            if (input.FakeOrichalcumBlock > 0)
                shadow.PlayerBlock += input.FakeOrichalcumBlock;
        }
        if (input.CloakClaspTotalBlock > 0)
            shadow.PlayerBlock += input.CloakClaspTotalBlock;
        else if (input.CloakClaspBlockPerCard > 0 && input.HandCountBeforeEthereal > 0)
            shadow.PlayerBlock += input.CloakClaspBlockPerCard * input.HandCountBeforeEthereal;
        if (input.RippleBasinBlock > 0)
            shadow.PlayerBlock += input.RippleBasinBlock;

        // Stage 3: OrbQueue.BeforeTurnEnd (FrostOrb passive) -> Ethereal exhaust -> OnTurnEndInHand.
        if (input.FrostOrbTotalBlock > 0)
            shadow.PlayerBlock += input.FrostOrbTotalBlock;

        var intangibleStacks = input.IntangibleStacks > 0
            ? input.IntangibleStacks
            : (input.HasIntangible ? 1 : 0);
        var hasIntangibleThisTurn = intangibleStacks > 0;

        var incomingAttackDamage = 0;
        var blockBeforeEnemies = shadow.PlayerBlock;
        var retainedBlock = 0;
        var forceLethal = false;

        if (!input.CombatEndsInOrbStage)
        {
            if (input.EtherealExhaustBlock > 0)
                shadow.PlayerBlock += input.EtherealExhaustBlock;

            if (!input.HandSelfDamages.IsDefaultOrEmpty)
            {
                foreach (var cardDamage in input.HandSelfDamages)
                {
                    if (cardDamage.Amount > 0 && shadow.PlayerHp > 0)
                    {
                        shadow.HandSelfDamage += cardDamage.Amount;
                        ApplyDamage(ref shadow, cardDamage.Amount, cardDamage.Unblockable, isPoweredAttack: false, hasIntangibleThisTurn, input);
                    }

                    // CombatManager.ResolveTurnEndCardEffects exhausts Ethereal HasTurnEndInHandEffect cards
                    // after OnTurnEndInHand resolves, so Feel No Pain block arrives in hand order after damage.
                    if (cardDamage.PostEffectExhaustBlock > 0 && shadow.PlayerHp > 0)
                        shadow.PlayerBlock += cardDamage.PostEffectExhaustBlock;
                }
            }

            // Stage 4: AfterSideTurnEnd (ConstrictPower, DemisePower, MagicBombPower, player DoomPower in actor.Powers order)
            // & AfterSideTurnEndLate (DisintegrationPower).
            if (!input.AfterTurnEndEffects.IsDefaultOrEmpty)
            {
                foreach (var effect in input.AfterTurnEndEffects)
                {
                    if (effect.Amount <= 0 || shadow.PlayerHp <= 0)
                        continue;

                    switch (effect.Kind)
                    {
                        case AfterTurnEndEffectKind.Constrict:
                        case AfterTurnEndEffectKind.MagicBomb:
                            shadow.OtherSelfDamage += effect.Amount;
                            ApplyDamage(ref shadow, effect.Amount, unblockable: false, isPoweredAttack: false, hasIntangibleThisTurn, input);
                            break;
                        case AfterTurnEndEffectKind.Demise:
                            shadow.OtherSelfDamage += effect.Amount;
                            ApplyDamage(ref shadow, effect.Amount, unblockable: true, isPoweredAttack: false, hasIntangibleThisTurn, input);
                            break;
                        case AfterTurnEndEffectKind.PlayerDoom:
                            if (effect.Amount >= shadow.PlayerHp)
                            {
                                shadow.OtherSelfDamage += shadow.PlayerHp;
                                shadow.PlayerHpLoss += shadow.PlayerHp;
                                shadow.PlayerHp = 0;
                            }
                            break;
                    }
                }
            }
            else
            {
                if (input.ConstrictDamage > 0 && shadow.PlayerHp > 0)
                {
                    shadow.OtherSelfDamage += input.ConstrictDamage;
                    ApplyDamage(ref shadow, input.ConstrictDamage, unblockable: false, isPoweredAttack: false, hasIntangibleThisTurn, input);
                }

                if (input.PlayerDoomAmount > 0 && shadow.PlayerHp > 0 && input.PlayerDoomAmount >= shadow.PlayerHp)
                {
                    shadow.OtherSelfDamage += shadow.PlayerHp;
                    shadow.PlayerHpLoss += shadow.PlayerHp;
                    shadow.PlayerHp = 0;
                }
            }

            if (input.DisintegrationDamage > 0 && shadow.PlayerHp > 0)
            {
                shadow.OtherSelfDamage += input.DisintegrationDamage;
                ApplyDamage(ref shadow, input.DisintegrationDamage, unblockable: false, isPoweredAttack: false, hasIntangibleThisTurn, input);
            }

            blockBeforeEnemies = shadow.PlayerBlock;

            // Stage 5 & 6: Extra turn or enemy-turn-start combat end skips enemy turn;
            // otherwise SandpitPower (AfterSideTurnStartLate, force:true) resolves before enemy attacks
            // and ends single-player combat (killing player and any active Osty) before enemies act.
            if (!input.TakesExtraTurn && !input.CombatEndsBeforeEnemyTurn)
            {
                if (input.SandpitLethal)
                {
                    forceLethal = true;
                    if (shadow.PlayerHp > 0)
                    {
                        shadow.PlayerHpLoss += shadow.PlayerHp;
                        shadow.PlayerHp = 0;
                    }
                    if (shadow.OstyActive && shadow.OstyHp > 0)
                    {
                        shadow.OstyHpLoss += shadow.OstyHp;
                        shadow.OstyHp = 0;
                    }
                }
                else if (!input.EnemyAttacks.IsDefaultOrEmpty)
                {
                    foreach (var attack in input.EnemyAttacks)
                    {
                        var damagePerHit = Math.Max(0, attack.DamagePerHit);
                        var repeats = Math.Max(0, attack.Repeats);
                        if (damagePerHit == 0 || repeats == 0)
                            continue;

                        incomingAttackDamage += damagePerHit * repeats;
                        for (var hit = 0; hit < repeats; hit++)
                            ApplyDamage(ref shadow, damagePerHit, unblockable: false, isPoweredAttack: true, hasIntangibleThisTurn, input);
                    }
                }
            }

            // Stage 7: Next-turn retained block (zero when player dies or combat ends before next turn).
            retainedBlock = (shadow.PlayerHp <= 0 || input.CombatEndsBeforeEnemyTurn || input.CombatEndsAfterEnemyTurn)
                ? 0
                : input.BlockRetention switch
                {
                    EndTurnBlockRetentionKind.KeepAll => shadow.PlayerBlock,
                    EndTurnBlockRetentionKind.KeepUpTo => Math.Min(shadow.PlayerBlock, Math.Max(0, input.BlockRetentionCap)),
                    _ => 0,
                };
        }

        // Stage 8: Start-of-next-turn player self-damage (Unblockable | Unpowered).
        // Reported separately without altering end-turn PlayerHpLoss/PlayerHpAfter/Lethal semantics.
        int? nextTurnStartSelfDamage = null;
        if (shadow.PlayerHp > 0
            && !input.CombatEndsInOrbStage
            && !input.CombatEndsBeforeEnemyTurn
            && !input.CombatEndsAfterEnemyTurn
            && !input.NextTurnStartSelfDamages.IsDefaultOrEmpty)
        {
            // IntangiblePower decrements in AfterSideTurnEnd(CombatSide.Enemy), so 1 stack expires
            // before next turn unless the player takes an extra turn (skipping the enemy turn).
            var intangibleNextTurn = input.TakesExtraTurn ? intangibleStacks > 0 : intangibleStacks > 1;
            var slipperyNextTurn = shadow.SlipperyStacks;
            var bufferNextTurn = shadow.BufferStacks;
            // BeatingRemnant.BeforeSideTurnStart resets DamageReceivedThisTurn to 0 at start of next turn.
            var beatingRemnantNextTurn = 0;
            var nextTurnHp = shadow.PlayerHp;
            var demonTongueTriggered = false;
            var unreliableDueToInterHitHealing = false;
            var totalNextTurnSelfDamage = 0;

            foreach (var rawHit in input.NextTurnStartSelfDamages)
            {
                if (nextTurnHp <= 0)
                    break;

                var hpLoss = rawHit;
                if (hpLoss <= 0)
                    continue;

                if (intangibleNextTurn && hpLoss > 1)
                    hpLoss = 1;

                var slipperyActive = slipperyNextTurn > 0;
                if (slipperyActive && hpLoss > 1)
                    hpLoss = 1;

                hpLoss = ApplyRelicHpLossModifiers(hpLoss, input, beatingRemnantNextTurn);

                if (hpLoss > 0 && bufferNextTurn > 0)
                {
                    bufferNextTurn--;
                    hpLoss = 0;
                }

                if (hpLoss <= 0)
                    continue;

                if (demonTongueTriggered)
                {
                    // DemonTongue heals between surviving hits on the player's turn, so summing
                    // multi-hit damage would overstate lethality when compared to PlayerHpAfter.
                    unreliableDueToInterHitHealing = true;
                    break;
                }

                var actualLoss = Math.Min(nextTurnHp, hpLoss);
                nextTurnHp -= actualLoss;
                totalNextTurnSelfDamage += actualLoss;
                if (input.HasBeatingRemnant)
                    beatingRemnantNextTurn += hpLoss;
                if (slipperyActive)
                    slipperyNextTurn--;

                if (input.HasDemonTongue && nextTurnHp > 0)
                    demonTongueTriggered = true;
            }

            if (!unreliableDueToInterHitHealing && totalNextTurnSelfDamage > 0)
                nextTurnStartSelfDamage = totalNextTurnSelfDamage;
        }

        var baselineLethal = shadow.PlayerHp <= 0;
        var deathPrevented = baselineLethal && !forceLethal && !string.IsNullOrWhiteSpace(input.DeathPreventionFactor);
        var combinedUncertain = deathPrevented
            ? input.UncertainFactors.Add(input.DeathPreventionFactor!)
            : input.UncertainFactors;
        var uncertainFactors = DeduplicateFactors(combinedUncertain);
        var certainty = uncertainFactors.IsEmpty ? EndTurnCertainty.Exact : EndTurnCertainty.Partial;
        bool? lethal = deathPrevented || input.ExternalPatchInvalidatesBaseline
            ? null
            : (certainty == EndTurnCertainty.Exact ? baselineLethal : (baselineLethal ? true : null));

        return new EndTurnPreview(
            Certainty: certainty,
            IncomingAttackDamage: incomingAttackDamage,
            BlockBeforeEnemies: blockBeforeEnemies,
            HandSelfDamage: shadow.HandSelfDamage,
            OtherSelfDamage: shadow.OtherSelfDamage,
            OstyHpLoss: shadow.OstyHpLoss,
            PlayerHpLoss: shadow.PlayerHpLoss,
            PlayerHpAfter: shadow.PlayerHp,
            RetainedBlock: retainedBlock,
            Lethal: lethal,
            UncertainFactors: uncertainFactors)
        {
            NextTurnStartSelfDamage = nextTurnStartSelfDamage,
        };
    }

    private static void ApplyDamage(
        ref ShadowState shadow,
        int amount,
        bool unblockable,
        bool isPoweredAttack,
        bool hasIntangible,
        EndTurnPreviewInput input)
    {
        var remaining = amount;
        if (remaining <= 0 || shadow.PlayerHp <= 0)
            return;

        // IntangiblePower.ModifyDamageCap caps blockable damage to 1 before Wuppy & Block absorption.
        if (hasIntangible && remaining > 1)
            remaining = 1;

        // WuppysLoyaltyPower.ModifyPreBlockDamageTarget redirects powered attack damage to Wuppy
        // before player Block, with overkill flowing into player Block and then Osty/player HP.
        if (isPoweredAttack && shadow.WuppyActive && shadow.WuppyHp > 0)
        {
            var wuppyAbsorbed = Math.Min(shadow.WuppyHp, remaining);
            shadow.WuppyHp -= wuppyAbsorbed;
            remaining -= wuppyAbsorbed;
            if (shadow.WuppyHp <= 0)
                shadow.WuppyActive = false;
        }

        if (remaining <= 0)
            return;

        if (!unblockable && shadow.PlayerBlock > 0)
        {
            var blocked = Math.Min(shadow.PlayerBlock, remaining);
            shadow.PlayerBlock -= blocked;
            remaining -= blocked;
        }

        if (remaining <= 0)
            return;

        if (isPoweredAttack && shadow.OstyActive && shadow.OstyHp > 0)
        {
            var ostyAbsorbed = Math.Min(shadow.OstyHp, remaining);
            shadow.OstyHp -= ostyAbsorbed;
            shadow.OstyHpLoss += ostyAbsorbed;
            remaining -= ostyAbsorbed;
            if (shadow.OstyHp <= 0)
                shadow.OstyActive = false;
        }

        if (remaining <= 0 || shadow.PlayerHp <= 0)
            return;

        // ModifyHpLostAfterOsty: powers (IntangiblePower -> SlipperyPower) then relics in native list order.
        var hpLoss = remaining;
        if (hasIntangible && hpLoss > 1)
            hpLoss = 1;

        var slipperyActive = shadow.SlipperyStacks > 0;
        if (slipperyActive && hpLoss > 1)
            hpLoss = 1;

        hpLoss = ApplyRelicHpLossModifiers(hpLoss, input, shadow.BeatingRemnantDamageThisTurn);

        // ModifyHpLostAfterOstyLate: BufferPower prevents one hit with post-modifier HP loss > 0.
        if (hpLoss > 0 && shadow.BufferStacks > 0)
        {
            shadow.BufferStacks--;
            hpLoss = 0;
        }

        if (hpLoss <= 0)
            return;

        var actualLoss = Math.Min(shadow.PlayerHp, hpLoss);
        shadow.PlayerHp -= actualLoss;
        shadow.PlayerHpLoss += actualLoss;

        if (input.HasBeatingRemnant)
            shadow.BeatingRemnantDamageThisTurn += hpLoss;
        if (slipperyActive)
            shadow.SlipperyStacks--;
    }

    private static int ApplyRelicHpLossModifiers(int hpLoss, EndTurnPreviewInput input, int beatingRemnantDamageThisTurn)
    {
        if (input.BeatingRemnantBeforeTungstenRod)
        {
            if (input.HasBeatingRemnant)
            {
                var remainingCap = Math.Max(0, input.BeatingRemnantCap - beatingRemnantDamageThisTurn);
                hpLoss = Math.Min(hpLoss, remainingCap);
            }
            if (input.TungstenRodReduction > 0)
                hpLoss = Math.Max(0, hpLoss - input.TungstenRodReduction);
            return hpLoss;
        }

        if (input.TungstenRodReduction > 0)
            hpLoss = Math.Max(0, hpLoss - input.TungstenRodReduction);

        if (input.HasBeatingRemnant)
        {
            var remainingCap = Math.Max(0, input.BeatingRemnantCap - beatingRemnantDamageThisTurn);
            hpLoss = Math.Min(hpLoss, remainingCap);
        }

        return hpLoss;
    }

    private static ImmutableArray<string> DeduplicateFactors(ImmutableArray<string> factors)
    {
        if (factors.IsDefaultOrEmpty)
            return [];

        var seen = new HashSet<string>(StringComparer.Ordinal);
        var builder = ImmutableArray.CreateBuilder<string>(factors.Length);
        foreach (var factor in factors)
        {
            if (!string.IsNullOrWhiteSpace(factor) && seen.Add(factor))
                builder.Add(factor);
        }
        return builder.ToImmutable();
    }
}
