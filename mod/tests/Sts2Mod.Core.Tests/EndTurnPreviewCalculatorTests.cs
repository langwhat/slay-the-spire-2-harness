using System.Collections.Immutable;
using System.Text.Json;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;
using Xunit;

namespace Sts2Mod.Core.Tests;

public sealed class EndTurnPreviewCalculatorTests
{
    [Fact]
    public void Stage2_OrichalcumAndFakeOrichalcum_CheckZeroBlockBeforePlating()
    {
        var withZeroBlock = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 0)
        {
            OrichalcumBlock = 6,
            FakeOrichalcumBlock = 3,
            PlatingBlock = 4,
            EnemyAttacks = [new EnemyAttackHit(15, 1)],
        });

        Assert.Equal(EndTurnCertainty.Exact, withZeroBlock.Certainty);
        Assert.Equal(13, withZeroBlock.BlockBeforeEnemies);
        Assert.Equal(15, withZeroBlock.IncomingAttackDamage);
        Assert.Equal(2, withZeroBlock.PlayerHpLoss);
        Assert.Equal(48, withZeroBlock.PlayerHpAfter);
        Assert.Equal(false, withZeroBlock.Lethal);

        var withNonZeroBlock = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 1)
        {
            OrichalcumBlock = 6,
            FakeOrichalcumBlock = 3,
            PlatingBlock = 4,
            EnemyAttacks = [new EnemyAttackHit(15, 1)],
        });

        Assert.Equal(5, withNonZeroBlock.BlockBeforeEnemies);
        Assert.Equal(10, withNonZeroBlock.PlayerHpLoss);
        Assert.Equal(40, withNonZeroBlock.PlayerHpAfter);
    }

    [Fact]
    public void Stage2And3_FrostOrbCloakClaspRippleBasin_BlockBeforeHandSelfDamage()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(40, 80, PlayerBlock: 0)
        {
            PlatingBlock = 2,
            OrichalcumBlock = 6,
            CloakClaspBlockPerCard = 1,
            HandCountBeforeEthereal = 4,
            RippleBasinBlock = 4,
            FrostOrbTotalBlock = 6, // e.g., 2 Frost x 3 or Gold-Plated Cables
            HandSelfDamages =
            [
                new HandTurnEndDamage(Amount: 2, Unblockable: false), // Burn
                new HandTurnEndDamage(Amount: 3, Unblockable: false), // Wither
            ],
            EnemyAttacks = [new EnemyAttackHit(20, 1)],
        });

        // Total block before hand damage: 2 + 6 + 4 + 4 + 6 = 22.
        // Hand self-damage (Burn 2 + Wither 3 = 5) is absorbed by block -> 17 left for enemies.
        Assert.Equal(EndTurnCertainty.Exact, preview.Certainty);
        Assert.Equal(5, preview.HandSelfDamage);
        Assert.Equal(17, preview.BlockBeforeEnemies);
        Assert.Equal(20, preview.IncomingAttackDamage);
        Assert.Equal(3, preview.PlayerHpLoss);
        Assert.Equal(37, preview.PlayerHpAfter);
        Assert.Equal(false, preview.Lethal);
    }

    [Fact]
    public void Stage3_RegretBadLuckBeckon_BypassBlockAndRespectEtherealTrigger()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 25)
        {
            HandCountBeforeEthereal = 5,
            HandSelfDamages =
            [
                new HandTurnEndDamage(Amount: 5, Unblockable: true), // Regret latched at 5
                new HandTurnEndDamage(Amount: 6, Unblockable: true), // Beckon
                new HandTurnEndDamage(Amount: 2, Unblockable: false, Ethereal: true, ShouldEtherealTrigger: false), // ShouldEtherealTrigger=false -> fires
            ],
            EnemyAttacks = [new EnemyAttackHit(20, 1)],
        });

        // Regret (5) + Beckon (6) bypass block (11 HP loss); Burn-like (2) consumes 2 block -> 23 block left.
        // Enemy attacks for 20 -> fully blocked by 23 block.
        Assert.Equal(13, preview.HandSelfDamage);
        Assert.Equal(23, preview.BlockBeforeEnemies);
        Assert.Equal(11, preview.PlayerHpLoss);
        Assert.Equal(19, preview.PlayerHpAfter);
        Assert.Equal(false, preview.Lethal);
    }

    [Fact]
    public void Stage3_HexedEtherealBurnAndFeelNoPain_DamageResolvesBeforePostEffectExhaustBlock()
    {
        // Native CombatManager.DoTurnEnd exhausts non-turn-end Ethereal cards first (EtherealExhaustBlock),
        // then resolves HasTurnEndInHandEffect cards sequentially and exhausts each Ethereal turn-end card
        // after its own OnTurnEndInHand effect (PostEffectExhaustBlock).
        var singleHexedWither = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(20, 80, PlayerBlock: 0)
        {
            EtherealExhaustBlock = 0, // no non-turn-end Ethereal card in hand
            HandSelfDamages =
            [
                new HandTurnEndDamage(Amount: 3, Unblockable: false, Ethereal: true, ShouldEtherealTrigger: false, PostEffectExhaustBlock: 3),
            ],
            EnemyAttacks = [new EnemyAttackHit(5, 1)],
        });

        // Hexed Wither (3) hits player BEFORE its own Feel No Pain (3) block arrives -> 3 HP loss, then +3 block -> enemy 5 deals 2 HP loss.
        Assert.Equal(EndTurnCertainty.Exact, singleHexedWither.Certainty);
        Assert.Equal(3, singleHexedWither.HandSelfDamage);
        Assert.Equal(3, singleHexedWither.BlockBeforeEnemies);
        Assert.Equal(5, singleHexedWither.PlayerHpLoss);
        Assert.Equal(15, singleHexedWither.PlayerHpAfter);
        Assert.Equal(false, singleHexedWither.Lethal);

        // Two Hexed Burns (2 dmg each) in hand order: Burn #1 deals 2 HP loss then grants +3 FNP block, which absorbs Burn #2 (2),
        // then Burn #2 grants +3 FNP block (total 4 block left before enemy).
        var twoHexedBurns = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(20, 80, PlayerBlock: 0)
        {
            HandSelfDamages =
            [
                new HandTurnEndDamage(Amount: 2, Unblockable: false, Ethereal: true, ShouldEtherealTrigger: false, PostEffectExhaustBlock: 3),
                new HandTurnEndDamage(Amount: 2, Unblockable: false, Ethereal: true, ShouldEtherealTrigger: false, PostEffectExhaustBlock: 3),
            ],
            EnemyAttacks = [new EnemyAttackHit(4, 1)],
        });

        Assert.Equal(4, twoHexedBurns.HandSelfDamage);
        Assert.Equal(4, twoHexedBurns.BlockBeforeEnemies);
        Assert.Equal(2, twoHexedBurns.PlayerHpLoss);
        Assert.Equal(18, twoHexedBurns.PlayerHpAfter);
        Assert.Equal(false, twoHexedBurns.Lethal);
    }

    [Fact]
    public void Stage6_CombatEndsBeforeEnemyTurn_SkipsAttacksAndClearsRetainedBlock()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(20, 80, PlayerBlock: 12)
        {
            CombatEndsBeforeEnemyTurn = true,
            EnemyAttacks = [new EnemyAttackHit(30, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
        });

        Assert.Equal(EndTurnCertainty.Exact, preview.Certainty);
        Assert.Equal(0, preview.IncomingAttackDamage);
        Assert.Equal(12, preview.BlockBeforeEnemies);
        Assert.Equal(0, preview.PlayerHpLoss);
        Assert.Equal(20, preview.PlayerHpAfter);
        Assert.Equal(0, preview.RetainedBlock);
        Assert.Equal(false, preview.Lethal);
    }

    [Fact]
    public void Stage2RegenAndStage4ConstrictDisintegrationDoom_ResolveInOrder()
    {
        var survives = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(20, 25, PlayerBlock: 4)
        {
            RegenHeal = 10, // heals to MaxHp 25
            ConstrictDamage = 5, // 4 block + 1 HP -> HP 24
            PlayerDoomAmount = 23, // 23 < 24 -> does NOT kill
            DisintegrationDamage = 3, // 0 block -> 3 HP -> HP 21
            EnemyAttacks = [new EnemyAttackHit(6, 1)], // HP 15
        });

        Assert.Equal(8, survives.OtherSelfDamage);
        Assert.Equal(0, survives.BlockBeforeEnemies);
        Assert.Equal(10, survives.PlayerHpLoss);
        Assert.Equal(15, survives.PlayerHpAfter);
        Assert.Equal(false, survives.Lethal);

        var doomed = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(12, 80, PlayerBlock: 50)
        {
            PlayerDoomAmount = 12, // Doom >= HP kills through block in Stage 4
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
        });

        Assert.Equal(12, doomed.OtherSelfDamage);
        Assert.Equal(10, doomed.IncomingAttackDamage);
        Assert.Equal(12, doomed.PlayerHpLoss);
        Assert.Equal(0, doomed.PlayerHpAfter);
        Assert.Equal(true, doomed.Lethal);
    }

    [Fact]
    public void Stage5_ExtraTurn_SkipsEnemyAttacksAndPreservesRetainedBlock()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(20, 80, PlayerBlock: 18)
        {
            TakesExtraTurn = true,
            EnemyAttacks = [new EnemyAttackHit(30, 2)],
            BlockRetention = EndTurnBlockRetentionKind.KeepUpTo,
            BlockRetentionCap = 10,
        });

        Assert.Equal(EndTurnCertainty.Exact, preview.Certainty);
        Assert.Equal(0, preview.IncomingAttackDamage);
        Assert.Equal(18, preview.BlockBeforeEnemies);
        Assert.Equal(0, preview.PlayerHpLoss);
        Assert.Equal(20, preview.PlayerHpAfter);
        Assert.Equal(10, preview.RetainedBlock);
        Assert.Equal(false, preview.Lethal);
    }

    [Fact]
    public void Stage6_OstyAbsorbsPoweredAttacksOnlyWithOverflowToPlayer()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(40, 80, PlayerBlock: 5)
        {
            OstyActive = true,
            OstyHp = 10,
            HandSelfDamages = [new HandTurnEndDamage(Amount: 7, Unblockable: false)], // 5 blocked, 2 unpowered -> hits player directly, NOT Osty
            EnemyAttacks = [new EnemyAttackHit(6, 3)], // Hit1: Osty 10->4; Hit2: Osty 4->0, overflow 2 to player; Hit3: 6 to player
        });

        Assert.Equal(7, preview.HandSelfDamage);
        Assert.Equal(0, preview.BlockBeforeEnemies);
        Assert.Equal(18, preview.IncomingAttackDamage);
        Assert.Equal(10, preview.OstyHpLoss);
        Assert.Equal(10, preview.PlayerHpLoss); // 2 from Burn + 2 overflow + 6 third hit
        Assert.Equal(30, preview.PlayerHpAfter);
    }

    [Fact]
    public void Stage6_IntangibleSlipperyTungstenRodBeatingRemnantBuffer_ApplyInNativeOrder()
    {
        // Intangible + TungstenRod reduces each hit to 1 -> 0, never consuming Buffer.
        var intangibleAndRod = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 0)
        {
            HasIntangible = true,
            TungstenRodReduction = 1,
            BufferStacks = 1,
            EnemyAttacks = [new EnemyAttackHit(1, 3)],
        });
        Assert.Equal(0, intangibleAndRod.PlayerHpLoss);
        Assert.Equal(30, intangibleAndRod.PlayerHpAfter);

        // Slippery (2 stacks) caps first 2 hits to 1 each, third hit deals full 9; Buffer (1) blocks hit 1 only.
        var slipperyAndBuffer = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 0)
        {
            SlipperyStacks = 2,
            BufferStacks = 1,
            EnemyAttacks = [new EnemyAttackHit(9, 3)],
        });
        // Hit 1: Slippery caps 9->1, Buffer turns 1->0 (no actual HP loss -> Slippery not decremented).
        // Hit 2: Slippery caps 9->1, player loses 1 (Slippery 2->1).
        // Hit 3: Slippery caps 9->1, player loses 1 (Slippery 1->0).
        Assert.Equal(2, slipperyAndBuffer.PlayerHpLoss);
        Assert.Equal(28, slipperyAndBuffer.PlayerHpAfter);

        // Slippery without Buffer: 1 stack caps hit 1 to 1, hit 2 takes full 9.
        var slipperyOnly = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 0)
        {
            SlipperyStacks = 1,
            EnemyAttacks = [new EnemyAttackHit(9, 2)],
        });
        Assert.Equal(10, slipperyOnly.PlayerHpLoss);
        Assert.Equal(20, slipperyOnly.PlayerHpAfter);

        // BeatingRemnant caps cumulative HP loss across hand damage + enemy hits using DamageReceivedThisTurn.
        var beatingRemnant = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 0)
        {
            HasBeatingRemnant = true,
            BeatingRemnantCap = 20,
            BeatingRemnantDamageReceivedThisTurn = 12, // 8 HP loss budget remaining
            HandSelfDamages = [new HandTurnEndDamage(Amount: 5, Unblockable: true)], // takes 5 -> 3 left
            EnemyAttacks = [new EnemyAttackHit(10, 2)], // takes 3 then 0
        });
        Assert.Equal(8, beatingRemnant.PlayerHpLoss);
        Assert.Equal(42, beatingRemnant.PlayerHpAfter);
    }

    [Fact]
    public void Stage7_RetainedBlock_HandlesClearKeepAllAndSturdyClamp()
    {
        var cleared = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 25)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            BlockRetention = EndTurnBlockRetentionKind.Clear,
        });
        Assert.Equal(0, cleared.RetainedBlock);

        var barricade = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 25)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
        });
        Assert.Equal(15, barricade.RetainedBlock);

        var sturdyClamp = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 25)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepUpTo,
            BlockRetentionCap = 10,
        });
        Assert.Equal(10, sturdyClamp.RetainedBlock);

        var sturdyClampHigh = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 40)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepUpTo,
            BlockRetentionCap = 10,
        });
        Assert.Equal(10, sturdyClampHigh.RetainedBlock);

        var sturdyClampUnderCap = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 16)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepUpTo,
            BlockRetentionCap = 10,
        });
        Assert.Equal(6, sturdyClampUnderCap.RetainedBlock);
    }

    [Fact]
    public void PartialCertaintyAndRevivalItems_FollowConservativeLethalContract()
    {
        // Partial non-lethal baseline -> lethal MUST be null (never false).
        var partialSafe = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(40, 80, PlayerBlock: 5)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            UncertainFactors = ["hidden or unknown enemy intent", "hidden or unknown enemy intent"],
        });
        Assert.Equal(EndTurnCertainty.Partial, partialSafe.Certainty);
        Assert.Null(partialSafe.Lethal);
        Assert.Equal(new[] { "hidden or unknown enemy intent" }, partialSafe.UncertainFactors);

        // Partial already-lethal baseline -> lethal MUST be true (and body HP bar depletes to 0 regardless of LizardTail/Fairy).
        var partialLethal = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(12, 80, PlayerBlock: 0)
        {
            EnemyAttacks = [new EnemyAttackHit(15, 1)],
            UncertainFactors = ["POWER.POISON_POWER may kill an attacking enemy before its turn"],
        });
        Assert.Equal(EndTurnCertainty.Partial, partialLethal.Certainty);
        Assert.Equal(true, partialLethal.Lethal);
        Assert.Equal(0, partialLethal.PlayerHpAfter);
        Assert.Equal(12, partialLethal.PlayerHpLoss);
    }

    [Fact]
    public void JsonContract_SerializesAndDeserializesEndTurnPreviewWithSnakeCase()
    {
        var preview = new EndTurnPreview(
            EndTurnCertainty.Partial,
            IncomingAttackDamage: 18,
            BlockBeforeEnemies: 6,
            HandSelfDamage: 2,
            OtherSelfDamage: 0,
            OstyHpLoss: 4,
            PlayerHpLoss: 8,
            PlayerHpAfter: 32,
            RetainedBlock: 0,
            Lethal: null,
            UncertainFactors: ["Lightning Orb random-target end-of-turn damage"]);

        var json = JsonContract.Serialize(preview);
        using var doc = JsonDocument.Parse(json);
        var root = doc.RootElement;
        Assert.Equal("partial", root.GetProperty("certainty").GetString());
        Assert.Equal(18, root.GetProperty("incoming_attack_damage").GetInt32());
        Assert.Equal(6, root.GetProperty("block_before_enemies").GetInt32());
        Assert.Equal(2, root.GetProperty("hand_self_damage").GetInt32());
        Assert.Equal(0, root.GetProperty("other_self_damage").GetInt32());
        Assert.Equal(4, root.GetProperty("osty_hp_loss").GetInt32());
        Assert.Equal(8, root.GetProperty("player_hp_loss").GetInt32());
        Assert.Equal(32, root.GetProperty("player_hp_after").GetInt32());
        Assert.Equal(0, root.GetProperty("retained_block").GetInt32());
        Assert.Equal(JsonValueKind.Null, root.GetProperty("lethal").ValueKind);
        Assert.Equal("Lightning Orb random-target end-of-turn damage", root.GetProperty("uncertain_factors")[0].GetString());

        var roundTripped = JsonContract.DeserializeUnique<EndTurnPreview>(json);
        Assert.NotNull(roundTripped);
        Assert.Equal(preview.Certainty, roundTripped!.Certainty);
        Assert.Equal(preview.Lethal, roundTripped.Lethal);
        Assert.Equal(preview.UncertainFactors.AsEnumerable(), roundTripped.UncertainFactors.AsEnumerable());
    }

    [Fact]
    public void Intangible_CapsBlockableSelfDamageBeforeBlockAbsorption()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(10, 80, PlayerBlock: 2)
        {
            HasIntangible = true,
            ConstrictDamage = 5, // capped to 1 before Block -> leaves 1 Block
            EnemyAttacks = [new EnemyAttackHit(1, 1)], // absorbed by remaining 1 Block -> 0 HP loss
        });

        Assert.Equal(EndTurnCertainty.Exact, preview.Certainty);
        Assert.Equal(1, preview.BlockBeforeEnemies);
        Assert.Equal(0, preview.PlayerHpLoss);
        Assert.Equal(10, preview.PlayerHpAfter);
        Assert.Equal(false, preview.Lethal);
    }

    [Fact]
    public void Stage3_EtherealExhaustBlockAndPreModifiedCloakClasp_ApplyBeforeHandSelfDamage()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(5, 80, PlayerBlock: 0)
        {
            CloakClaspTotalBlock = 10, // e.g., 5 cards x 1 x 2 from ShadowmeldPower
            EtherealExhaustBlock = 6, // FeelNoPainPower on exhausting Dazed
            HandSelfDamages = [new HandTurnEndDamage(Amount: 2, Unblockable: false)],
            EnemyAttacks = [new EnemyAttackHit(15, 1)],
        });

        Assert.Equal(EndTurnCertainty.Exact, preview.Certainty);
        Assert.Equal(14, preview.BlockBeforeEnemies);
        Assert.Equal(1, preview.PlayerHpLoss);
        Assert.Equal(4, preview.PlayerHpAfter);
        Assert.Equal(false, preview.Lethal);
    }

    [Fact]
    public void Stage4_DeathStopsPostDeathDisintegrationOstyAndRetainedBlockMutations()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(10, 80, PlayerBlock: 30)
        {
            OstyActive = true,
            OstyHp = 15,
            PlayerDoomAmount = 10, // kills player in Stage 4
            DisintegrationDamage = 8, // must not apply after Doom death
            EnemyAttacks = [new EnemyAttackHit(40, 1)], // must not damage Osty or alter retained block after death
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
        });

        Assert.Equal(10, preview.OtherSelfDamage);
        Assert.Equal(0, preview.OstyHpLoss);
        Assert.Equal(10, preview.PlayerHpLoss);
        Assert.Equal(0, preview.PlayerHpAfter);
        Assert.Equal(0, preview.RetainedBlock);
        Assert.Equal(true, preview.Lethal);
    }

    [Fact]
    public void Stage3a_CombatEndingInOrbStage_SkipsHandSelfDamageStage4AndEnemyAttacks()
    {
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(25, 75, PlayerBlock: 0)
        {
            FrostOrbTotalBlock = 4,
            CombatEndsInOrbStage = true,
            HandSelfDamages = [new HandTurnEndDamage(Amount: 6, Unblockable: true)],
            ConstrictDamage = 10,
            DisintegrationDamage = 6,
            PlayerDoomAmount = 99,
            EnemyAttacks = [new EnemyAttackHit(30, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
        });

        Assert.Equal(EndTurnCertainty.Exact, preview.Certainty);
        Assert.Equal(4, preview.BlockBeforeEnemies);
        Assert.Equal(0, preview.HandSelfDamage);
        Assert.Equal(0, preview.OtherSelfDamage);
        Assert.Equal(0, preview.IncomingAttackDamage);
        Assert.Equal(0, preview.PlayerHpLoss);
        Assert.Equal(25, preview.PlayerHpAfter);
        Assert.Equal(0, preview.RetainedBlock);
        Assert.Equal(false, preview.Lethal);
        Assert.Null(preview.NextTurnStartSelfDamage);
    }

    [Fact]
    public void Stage8_NextTurnStartSelfDamage_ModelsUnblockableHitsModifiersAndOmissionRules()
    {
        // CrimsonMantle (2) + Inferno (1) with Block retained: unblockable self-damage ignores Block
        // and does NOT alter end-turn PlayerHpLoss/PlayerHpAfter/Lethal.
        var basic = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 20)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
            NextTurnStartSelfDamages = [2, 1],
        });
        Assert.Equal(EndTurnCertainty.Exact, basic.Certainty);
        Assert.Equal(0, basic.PlayerHpLoss);
        Assert.Equal(15, basic.PlayerHpAfter);
        Assert.Equal(10, basic.RetainedBlock);
        Assert.Equal(false, basic.Lethal);
        Assert.Equal(3, basic.NextTurnStartSelfDamage);

        // TungstenRod reduces each hit independently: CrimsonMantle (2->1) + Inferno (1->0) = 1.
        var withRod = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            TungstenRodReduction = 1,
            NextTurnStartSelfDamages = [2, 1],
        });
        Assert.Equal(1, withRod.NextTurnStartSelfDamage);

        // TungstenRod reducing all hits to 0 omits NextTurnStartSelfDamage (null).
        var rodCancelsAll = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            TungstenRodReduction = 1,
            NextTurnStartSelfDamages = [1, 1],
        });
        Assert.Null(rodCancelsAll.NextTurnStartSelfDamage);

        // Buffer carries over from Stage 6: 1 Buffer absorbed by enemy attack leaves 0 for next turn;
        // 2 Buffers leave 1 to block the first next-turn hit.
        var bufferConsumedByEnemy = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            BufferStacks = 1,
            EnemyAttacks = [new EnemyAttackHit(8, 1)],
            NextTurnStartSelfDamages = [2],
        });
        Assert.Equal(0, bufferConsumedByEnemy.PlayerHpLoss);
        Assert.Equal(2, bufferConsumedByEnemy.NextTurnStartSelfDamage);

        var bufferRemainsForNextTurn = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            BufferStacks = 2,
            EnemyAttacks = [new EnemyAttackHit(8, 1)],
            NextTurnStartSelfDamages = [2, 3],
        });
        Assert.Equal(0, bufferRemainsForNextTurn.PlayerHpLoss);
        Assert.Equal(3, bufferRemainsForNextTurn.NextTurnStartSelfDamage);

        // Intangible: 1 stack expires at enemy turn end -> does NOT cap next-turn self-damage;
        // 2 stacks (or 1 stack with TakesExtraTurn) persists -> caps each hit to 1.
        var intangible1Expires = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            HasIntangible = true,
            IntangibleStacks = 1,
            EnemyAttacks = [new EnemyAttackHit(20, 1)],
            NextTurnStartSelfDamages = [3],
        });
        Assert.Equal(1, intangible1Expires.PlayerHpLoss);
        Assert.Equal(3, intangible1Expires.NextTurnStartSelfDamage);

        var intangible2Persists = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            HasIntangible = true,
            IntangibleStacks = 2,
            EnemyAttacks = [new EnemyAttackHit(20, 1)],
            NextTurnStartSelfDamages = [3, 2],
        });
        Assert.Equal(1, intangible2Persists.PlayerHpLoss);
        Assert.Equal(2, intangible2Persists.NextTurnStartSelfDamage);

        var intangible1ExtraTurn = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            HasIntangible = true,
            IntangibleStacks = 1,
            TakesExtraTurn = true,
            NextTurnStartSelfDamages = [3],
        });
        Assert.Equal(1, intangible1ExtraTurn.NextTurnStartSelfDamage);

        // BeatingRemnant resets its per-turn damage cap at BeforeSideTurnStart (fresh cap next turn).
        var beatingRemnantFreshCap = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(40, 80, PlayerBlock: 0)
        {
            HasBeatingRemnant = true,
            BeatingRemnantCap = 5,
            BeatingRemnantDamageReceivedThisTurn = 5, // exhausted this turn, fresh 5 budget next turn
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            NextTurnStartSelfDamages = [7],
        });
        Assert.Equal(0, beatingRemnantFreshCap.PlayerHpLoss);
        Assert.Equal(5, beatingRemnantFreshCap.NextTurnStartSelfDamage);

        // Omitted (null) when PlayerHpAfter <= 0, CombatEndsBeforeEnemyTurn, or CombatEndsInOrbStage.
        var deadThisTurn = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(5, 80, PlayerBlock: 0)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            NextTurnStartSelfDamages = [2],
        });
        Assert.Equal(0, deadThisTurn.PlayerHpAfter);
        Assert.Null(deadThisTurn.NextTurnStartSelfDamage);

        var endsBeforeEnemy = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(20, 80, PlayerBlock: 0)
        {
            CombatEndsBeforeEnemyTurn = true,
            NextTurnStartSelfDamages = [2],
        });
        Assert.Null(endsBeforeEnemy.NextTurnStartSelfDamage);

        var endsInOrbs = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(20, 80, PlayerBlock: 0)
        {
            CombatEndsInOrbStage = true,
            NextTurnStartSelfDamages = [2],
        });
        Assert.Null(endsInOrbs.NextTurnStartSelfDamage);
    }

    [Fact]
    public void JsonContract_EndTurnPreview_SerializesNextTurnStartSelfDamageAndOmitsWhenNull()
    {
        var omitted = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 0));
        using (var doc = JsonDocument.Parse(JsonContract.Serialize(omitted)))
        {
            Assert.False(doc.RootElement.TryGetProperty("next_turn_start_self_damage", out _));
        }

        var present = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 0)
        {
            NextTurnStartSelfDamages = [2],
        });
        var json = JsonContract.Serialize(present);
        using (var doc = JsonDocument.Parse(json))
        {
            Assert.Equal(2, doc.RootElement.GetProperty("next_turn_start_self_damage").GetInt32());
        }

        var roundTripped = JsonContract.DeserializeUnique<EndTurnPreview>(json);
        Assert.NotNull(roundTripped);
        Assert.Equal(2, roundTripped!.NextTurnStartSelfDamage);
    }

    [Fact]
    public void CombatEndsAfterEnemyTurn_SimulatesEnemyAttacksButOmitsNextTurnSelfDamageAndRetainedBlock()
    {
        // Enemy attacks for 10, then dies to end-of-enemy-turn Doom.
        // Enemy attack still resolves against player Block/HP, while player's next turn never begins.
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 15)
        {
            CombatEndsAfterEnemyTurn = true,
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
            NextTurnStartSelfDamages = [3],
        });

        Assert.Equal(10, preview.IncomingAttackDamage);
        Assert.Equal(15, preview.BlockBeforeEnemies);
        Assert.Equal(0, preview.PlayerHpLoss);
        Assert.Equal(30, preview.PlayerHpAfter);
        Assert.Equal(0, preview.RetainedBlock);
        Assert.Null(preview.NextTurnStartSelfDamage);
        Assert.False(preview.Lethal);
    }

    [Fact]
    public void NextTurnStartSelfDamage_StopsWhenShadowHpReachesZero()
    {
        // 1 HP facing 2x1 next-turn self-damage dies on the first hit; second hit never resolves.
        var twoOnes = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(1, 80, PlayerBlock: 0)
        {
            NextTurnStartSelfDamages = [1, 1],
        });
        Assert.Equal(1, twoOnes.NextTurnStartSelfDamage);
        Assert.Equal(1, twoOnes.PlayerHpAfter);
        Assert.False(twoOnes.Lethal);

        // 2 HP facing [5, 5] caps at remaining HP (2) and stops before the second hit.
        var overkill = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(2, 80, PlayerBlock: 0)
        {
            NextTurnStartSelfDamages = [5, 5],
        });
        Assert.Equal(2, overkill.NextTurnStartSelfDamage);
    }

    [Fact]
    public void BeatingRemnantAndTungstenRod_RespectNativeRelicOrder()
    {
        // BeatingRemnant before TungstenRod: 21 -> capped to 20 -> reduced to 19.
        var remnantFirst = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 0)
        {
            HasBeatingRemnant = true,
            BeatingRemnantCap = 20,
            TungstenRodReduction = 1,
            BeatingRemnantBeforeTungstenRod = true,
            EnemyAttacks = [new EnemyAttackHit(21, 1)],
            NextTurnStartSelfDamages = [21],
        });
        Assert.Equal(19, remnantFirst.PlayerHpLoss);
        Assert.Equal(31, remnantFirst.PlayerHpAfter);
        Assert.Equal(19, remnantFirst.NextTurnStartSelfDamage);

        // TungstenRod before BeatingRemnant: 21 -> reduced to 20 -> capped at 20.
        var rodFirst = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 0)
        {
            HasBeatingRemnant = true,
            BeatingRemnantCap = 20,
            TungstenRodReduction = 1,
            BeatingRemnantBeforeTungstenRod = false,
            EnemyAttacks = [new EnemyAttackHit(21, 1)],
            NextTurnStartSelfDamages = [21],
        });
        Assert.Equal(20, rodFirst.PlayerHpLoss);
        Assert.Equal(30, rodFirst.PlayerHpAfter);
        Assert.Equal(20, rodFirst.NextTurnStartSelfDamage);
    }

    [Fact]
    public void NextTurnStartSelfDamage_WithDemonTongue_OmitsMultiHitInterHitHealButKeepsLethalFirstHit()
    {
        // 2 HP facing [1, 1] with DemonTongue: hit 1 drops 2->1 and DemonTongue heals before hit 2.
        // Multi-hit total is omitted rather than misleadingly reporting 2 against 2 HP.
        var survivesWithHeal = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(2, 80, PlayerBlock: 0)
        {
            HasDemonTongue = true,
            NextTurnStartSelfDamages = [1, 1],
        });
        Assert.Null(survivesWithHeal.NextTurnStartSelfDamage);

        // 1 HP facing [1, 1] with DemonTongue: hit 1 kills before DemonTongue can heal.
        var diesOnFirstHit = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(1, 80, PlayerBlock: 0)
        {
            HasDemonTongue = true,
            NextTurnStartSelfDamages = [1, 1],
        });
        Assert.Equal(1, diesOnFirstHit.NextTurnStartSelfDamage);

        // Buffer absorbs hit 1 so DemonTongue does not trigger between hits; single remaining hit is exact.
        var bufferedFirstHit = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(2, 80, PlayerBlock: 0)
        {
            HasDemonTongue = true,
            BufferStacks = 1,
            NextTurnStartSelfDamages = [1, 1],
        });
        Assert.Equal(1, bufferedFirstHit.NextTurnStartSelfDamage);
    }

    [Fact]
    public void DeathPreventionFactor_MarksLethalPartialAndLeavesNonLethalExact()
    {
        const string factor = "Fairy in a Bottle (POTION.FAIRY_IN_A_BOTTLE) prevents lethal damage and revives player";

        var nonLethal = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 5)
        {
            EnemyAttacks = [new EnemyAttackHit(15, 1)],
            DeathPreventionFactor = factor,
        });
        Assert.Equal(EndTurnCertainty.Exact, nonLethal.Certainty);
        Assert.Equal(false, nonLethal.Lethal);
        Assert.Equal(20, nonLethal.PlayerHpAfter);
        Assert.Empty(nonLethal.UncertainFactors);

        var lethalBlocked = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(17, 97, PlayerBlock: 8)
        {
            EnemyAttacks = [new EnemyAttackHit(11, 5)],
            TungstenRodReduction = 1,
            DeathPreventionFactor = factor,
        });
        Assert.Equal(EndTurnCertainty.Partial, lethalBlocked.Certainty);
        Assert.Null(lethalBlocked.Lethal);
        Assert.Equal(0, lethalBlocked.PlayerHpAfter);
        Assert.Contains(factor, lethalBlocked.UncertainFactors);
    }

    [Fact]
    public void Stage5_SandpitLethal_IsDeterministicForceKillBypassingDeathPrevention()
    {
        const string fairyFactor = "Fairy in a Bottle (POTION.FAIRY_IN_A_BOTTLE) prevents lethal damage and revives player";

        // Sandpit countdown at 1 with no attacks: deterministic lethal=true, hp_after=0, hp_loss=full HP.
        var sandpitKill = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(7, 75, PlayerBlock: 20)
        {
            SandpitLethal = true,
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
            NextTurnStartSelfDamages = [2],
        });
        Assert.Equal(EndTurnCertainty.Exact, sandpitKill.Certainty);
        Assert.Equal(true, sandpitKill.Lethal);
        Assert.Equal(0, sandpitKill.PlayerHpAfter);
        Assert.Equal(7, sandpitKill.PlayerHpLoss);
        Assert.Equal(0, sandpitKill.RetainedBlock);
        Assert.Null(sandpitKill.NextTurnStartSelfDamage);
        Assert.Empty(sandpitKill.UncertainFactors);

        // force:true bypasses FairyInABottle / LizardTail: DeathPreventionFactor must NOT downgrade lethal to null.
        var bypassesFairy = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(35, 75, PlayerBlock: 0)
        {
            SandpitLethal = true,
            DeathPreventionFactor = fairyFactor,
            OstyActive = true,
            OstyHp = 15,
            EnemyAttacks = [new EnemyAttackHit(18, 1)],
        });
        Assert.Equal(EndTurnCertainty.Exact, bypassesFairy.Certainty);
        Assert.Equal(true, bypassesFairy.Lethal);
        Assert.Equal(0, bypassesFairy.PlayerHpAfter);
        Assert.Equal(35, bypassesFairy.PlayerHpLoss);
        Assert.Equal(15, bypassesFairy.OstyHpLoss);
        Assert.Equal(0, bypassesFairy.IncomingAttackDamage);
        Assert.Empty(bypassesFairy.UncertainFactors);

        // Extra turn / pre-enemy-turn combat end / orb-stage combat end all prevent enemy AfterSideTurnStartLate.
        var extraTurnSkips = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(7, 75, PlayerBlock: 0)
        {
            SandpitLethal = true,
            TakesExtraTurn = true,
        });
        Assert.Equal(EndTurnCertainty.Exact, extraTurnSkips.Certainty);
        Assert.Equal(false, extraTurnSkips.Lethal);
        Assert.Equal(7, extraTurnSkips.PlayerHpAfter);

        var poisonKillSkips = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(7, 75, PlayerBlock: 0)
        {
            SandpitLethal = true,
            CombatEndsBeforeEnemyTurn = true,
        });
        Assert.Equal(EndTurnCertainty.Exact, poisonKillSkips.Certainty);
        Assert.Equal(false, poisonKillSkips.Lethal);
        Assert.Equal(7, poisonKillSkips.PlayerHpAfter);

        var orbKillSkips = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(7, 75, PlayerBlock: 0)
        {
            SandpitLethal = true,
            CombatEndsInOrbStage = true,
        });
        Assert.Equal(EndTurnCertainty.Exact, orbKillSkips.Certainty);
        Assert.Equal(false, orbKillSkips.Lethal);
        Assert.Equal(7, orbKillSkips.PlayerHpAfter);
    }

    [Fact]
    public void Stage4_DemiseAndMagicBomb_ResolveDeterministicallyWithCorrectBlockAndOrder()
    {
        // DemisePower is unblockable (ValueProp.Unblockable | ValueProp.Unpowered) and kills through Block.
        var demiseLethal = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(12, 80, PlayerBlock: 50)
        {
            AfterTurnEndEffects = [new AfterTurnEndEffect(AfterTurnEndEffectKind.Demise, 15)],
        });
        Assert.Equal(EndTurnCertainty.Exact, demiseLethal.Certainty);
        Assert.Equal(15, demiseLethal.OtherSelfDamage);
        Assert.Equal(50, demiseLethal.BlockBeforeEnemies);
        Assert.Equal(12, demiseLethal.PlayerHpLoss);
        Assert.Equal(0, demiseLethal.PlayerHpAfter);
        Assert.Equal(true, demiseLethal.Lethal);

        // MagicBombPower is blockable (ValueProp.Unpowered); multiple instances resolve sequentially.
        var magicBombs = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(30, 80, PlayerBlock: 12)
        {
            BufferStacks = 1,
            AfterTurnEndEffects =
            [
                new AfterTurnEndEffect(AfterTurnEndEffectKind.MagicBomb, 10), // fully blocked -> 2 block left
                new AfterTurnEndEffect(AfterTurnEndEffectKind.MagicBomb, 8),  // 2 blocked, 6 -> absorbed by Buffer
                new AfterTurnEndEffect(AfterTurnEndEffectKind.MagicBomb, 5),  // 0 block, 0 Buffer -> 5 HP loss
            ],
        });
        Assert.Equal(EndTurnCertainty.Exact, magicBombs.Certainty);
        Assert.Equal(23, magicBombs.OtherSelfDamage);
        Assert.Equal(0, magicBombs.BlockBeforeEnemies);
        Assert.Equal(5, magicBombs.PlayerHpLoss);
        Assert.Equal(25, magicBombs.PlayerHpAfter);
        Assert.Equal(false, magicBombs.Lethal);
    }

    [Fact]
    public void Stage4_ConstrictVsDoom_RespectsPowerApplicationOrder()
    {
        // Constrict applied BEFORE Doom: Constrict drops HP 15 -> 10, then Doom 10 kills player.
        var constrictFirst = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            AfterTurnEndEffects =
            [
                new AfterTurnEndEffect(AfterTurnEndEffectKind.Constrict, 5),
                new AfterTurnEndEffect(AfterTurnEndEffectKind.PlayerDoom, 10),
            ],
        });
        Assert.Equal(EndTurnCertainty.Exact, constrictFirst.Certainty);
        Assert.Equal(15, constrictFirst.OtherSelfDamage);
        Assert.Equal(15, constrictFirst.PlayerHpLoss);
        Assert.Equal(0, constrictFirst.PlayerHpAfter);
        Assert.Equal(true, constrictFirst.Lethal);

        // Doom applied BEFORE Constrict: Doom 10 checks pre-Constrict HP (15 > 10 -> survives),
        // then Constrict deals 5 -> survives at 10 HP.
        var doomFirst = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(15, 80, PlayerBlock: 0)
        {
            AfterTurnEndEffects =
            [
                new AfterTurnEndEffect(AfterTurnEndEffectKind.PlayerDoom, 10),
                new AfterTurnEndEffect(AfterTurnEndEffectKind.Constrict, 5),
            ],
        });
        Assert.Equal(EndTurnCertainty.Exact, doomFirst.Certainty);
        Assert.Equal(5, doomFirst.OtherSelfDamage);
        Assert.Equal(5, doomFirst.PlayerHpLoss);
        Assert.Equal(10, doomFirst.PlayerHpAfter);
        Assert.Equal(false, doomFirst.Lethal);
    }

    [Fact]
    public void Stage6_WuppyAbsorbsPoweredAttacksBeforeBlockWithOverkillToBlockThenOstyThenPlayer()
    {
        // Wuppy (15 HP), Player Block (10), Osty (6 HP), Player HP (40).
        // Unpowered hand damage (4) skips Wuppy -> hits Player Block (10 -> 6).
        // Hit 1 (12 powered): Wuppy absorbs 12 (15 -> 3), Player Block stays 6.
        // Hit 2 (12 powered): Wuppy absorbs 3 (3 -> 0, overkill 9) -> Player Block absorbs 6 (6 -> 0, remaining 3) -> Osty absorbs 3 (6 -> 3).
        // Hit 3 (10 powered): Wuppy dead, Block 0 -> Osty absorbs 3 (3 -> 0, remaining 7) -> Player loses 7 HP (40 -> 33).
        var preview = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(40, 80, PlayerBlock: 10)
        {
            WuppyActive = true,
            WuppyHp = 15,
            OstyActive = true,
            OstyHp = 6,
            HandSelfDamages = [new HandTurnEndDamage(Amount: 4, Unblockable: false)],
            EnemyAttacks =
            [
                new EnemyAttackHit(12, 2),
                new EnemyAttackHit(10, 1),
            ],
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
        });

        Assert.Equal(EndTurnCertainty.Exact, preview.Certainty);
        Assert.Equal(4, preview.HandSelfDamage);
        Assert.Equal(6, preview.BlockBeforeEnemies);
        Assert.Equal(34, preview.IncomingAttackDamage);
        Assert.Equal(6, preview.OstyHpLoss);
        Assert.Equal(7, preview.PlayerHpLoss);
        Assert.Equal(33, preview.PlayerHpAfter);
        Assert.Equal(0, preview.RetainedBlock);
        Assert.Equal(false, preview.Lethal);

        // When Wuppy absorbs the entire attack, Player Block is preserved for retention.
        var fullyAbsorbedByWuppy = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(40, 80, PlayerBlock: 12)
        {
            WuppyActive = true,
            WuppyHp = 30,
            EnemyAttacks = [new EnemyAttackHit(18, 1)],
            BlockRetention = EndTurnBlockRetentionKind.KeepAll,
        });
        Assert.Equal(EndTurnCertainty.Exact, fullyAbsorbedByWuppy.Certainty);
        Assert.Equal(0, fullyAbsorbedByWuppy.PlayerHpLoss);
        Assert.Equal(40, fullyAbsorbedByWuppy.PlayerHpAfter);
        Assert.Equal(12, fullyAbsorbedByWuppy.RetainedBlock);
    }

    [Fact]
    public void AdditivePublicMacroFields_SerializeWithExpectedSnakeCaseKeysAndOmitWhenNull()
    {
        var runPlayer = new RunPlayer("Ironclad", "CHARACTER.IRONCLAD", 70, 80, 120, 3, 2, 5, 3, 0)
        {
            NextShopRemovalCost = 100,
        };
        var playerJson = JsonContract.Serialize(runPlayer);
        Assert.Contains("\"next_shop_removal_cost\":100", playerJson);

        var runPlayerOmitted = new RunPlayer("Ironclad", "CHARACTER.IRONCLAD", 70, 80, 120, 3, 2, 5, 3, 0);
        Assert.DoesNotContain("next_shop_removal_cost", JsonContract.Serialize(runPlayerOmitted));

        var map = new PublicMap(
            [new NamedDefinition("The Guardian", "ENCOUNTER.GUARDIAN")],
            [])
        {
            ElitesFoughtThisAct = ["ENCOUNTER.KNIGHTS_ELITE"],
            NormalCombatsThisAct = 2,
            WeakEncountersInAct = 3,
        };
        var mapJson = JsonContract.Serialize(map);
        Assert.Contains("\"elites_fought_this_act\":[\"ENCOUNTER.KNIGHTS_ELITE\"]", mapJson);
        Assert.Contains("\"normal_combats_this_act\":2", mapJson);
        Assert.Contains("\"weak_encounters_in_act\":3", mapJson);

        var enemy = new EnemyView("enemy_0", "Soul Nexus", "MONSTER.SOUL_NEXUS", 254, 254, 0, HpDisplay.Numeric, [], [])
        {
            NextMoveId = "MAELSTROM_MOVE",
            RecentMoves = ["SOUL_BURN_MOVE", "DRAIN_LIFE_MOVE"],
        };
        var enemyJson = JsonContract.Serialize(enemy);
        Assert.Contains("\"recent_moves\":[\"SOUL_BURN_MOVE\",\"DRAIN_LIFE_MOVE\"]", enemyJson);
    }
}
