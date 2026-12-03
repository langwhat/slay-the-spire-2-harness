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
            BlockRetention = EndTurnBlockRetentionKind.LoseUpTo,
            BlockRetentionLoss = 10,
        });

        Assert.Equal(EndTurnCertainty.Exact, preview.Certainty);
        Assert.Equal(0, preview.IncomingAttackDamage);
        Assert.Equal(18, preview.BlockBeforeEnemies);
        Assert.Equal(0, preview.PlayerHpLoss);
        Assert.Equal(20, preview.PlayerHpAfter);
        Assert.Equal(8, preview.RetainedBlock);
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
            BlockRetention = EndTurnBlockRetentionKind.LoseUpTo,
            BlockRetentionLoss = 10,
        });
        Assert.Equal(5, sturdyClamp.RetainedBlock);

        var sturdyClampFloor = EndTurnPreviewCalculator.Calculate(new EndTurnPreviewInput(50, 80, PlayerBlock: 16)
        {
            EnemyAttacks = [new EnemyAttackHit(10, 1)],
            BlockRetention = EndTurnBlockRetentionKind.LoseUpTo,
            BlockRetentionLoss = 10,
        });
        Assert.Equal(0, sturdyClampFloor.RetainedBlock);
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
    }
}
