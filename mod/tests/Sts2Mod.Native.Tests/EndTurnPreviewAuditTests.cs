using System.Reflection;
using System.Reflection.Emit;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.Entities.Creatures;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Hooks;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Cards;
using MegaCrit.Sts2.Core.Models.Potions;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Models.Relics;
using MegaCrit.Sts2.Core.Runs;
using MegaCrit.Sts2.Core.ValueProps;
using Sts2Mod.Observation;
using Xunit;

namespace Sts2Mod.Native.Tests;

public sealed class EndTurnPreviewAuditTests
{
    [Fact]
    public void AllNonMockModelsOverridingAuditedEndTurnHooks_AreExplicitlyClassified()
    {
        Assert.Empty(EndTurnHookRegistry.UnresolvedBaselineTypes);

        var modeled = EndTurnHookRegistry.ModeledModels;
        var uncertain = EndTurnHookRegistry.UncertainModels;
        var benign = EndTurnHookRegistry.BenignModels;

        Assert.Empty(modeled.Intersect(uncertain));
        Assert.Empty(modeled.Intersect(benign));
        Assert.Empty(uncertain.Intersect(benign));

        var gameAssembly = typeof(AbstractModel).Assembly;
        var unclassified = new List<string>();

        foreach (var type in gameAssembly.GetTypes().OrderBy(t => t.FullName, StringComparer.Ordinal))
        {
            if (type.IsAbstract || !typeof(AbstractModel).IsAssignableFrom(type))
                continue;
            if (type.Namespace is not null && type.Namespace.Contains("Mock", StringComparison.Ordinal))
                continue;
            if (!EndTurnHookRegistry.OverridesAnyAuditedHook(type))
                continue;

            if (!modeled.Contains(type) && !uncertain.Contains(type) && !benign.Contains(type))
                unclassified.Add(type.FullName ?? type.Name);
        }

        Assert.Empty(unclassified);
    }

    [Fact]
    public void PureReadOnlyNativeHooks_ExistWithExpectedSignatures()
    {
        Assert.NotNull(typeof(Hook).GetMethod(
            nameof(Hook.ModifyPreBlockDamageTarget),
            BindingFlags.Public | BindingFlags.Static,
            [typeof(ICombatState), typeof(Creature), typeof(decimal), typeof(ValueProp), typeof(Creature)]));

        Assert.NotNull(typeof(Hook).GetMethod(
            nameof(Hook.ModifyUnblockedDamageTarget),
            BindingFlags.Public | BindingFlags.Static,
            [typeof(ICombatState), typeof(Creature), typeof(decimal), typeof(ValueProp), typeof(Creature)]));

        Assert.NotNull(typeof(Hook).GetMethod(
            nameof(Hook.ModifyHpLost),
            BindingFlags.Public | BindingFlags.Static));

        Assert.NotNull(typeof(Hook).GetMethod(
            nameof(Hook.ModifyBlock),
            BindingFlags.Public | BindingFlags.Static));

        Assert.NotNull(typeof(Hook).GetMethod(
            nameof(Hook.ModifyOrbPassiveTriggerCount),
            BindingFlags.Public | BindingFlags.Static));

        Assert.NotNull(typeof(Hook).GetMethod(
            nameof(Hook.ShouldClearBlock),
            BindingFlags.Public | BindingFlags.Static));

        Assert.NotNull(typeof(Hook).GetMethod(
            nameof(Hook.ShouldEtherealTrigger),
            BindingFlags.Public | BindingFlags.Static,
            [typeof(ICombatState), typeof(CardModel)]));

        Assert.NotNull(typeof(Hook).GetMethod(
            nameof(Hook.ShouldTakeExtraTurn),
            BindingFlags.Public | BindingFlags.Static));

        var beatingDamageProp = typeof(BeatingRemnant).GetProperty(
            "DamageReceivedThisTurn",
            BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
        Assert.NotNull(beatingDamageProp);
        Assert.Equal(typeof(decimal), beatingDamageProp!.PropertyType);

        var burningSticksUsedProp = typeof(BurningSticks).GetProperty(
            "WasUsedThisCombat",
            BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
        Assert.NotNull(burningSticksUsedProp);
        Assert.Equal(typeof(bool), burningSticksUsedProp!.PropertyType);

        var centennialPuzzleUsedProp = typeof(CentennialPuzzle).GetProperty(
            nameof(CentennialPuzzle.UsedThisCombat),
            BindingFlags.Public | BindingFlags.Instance);
        Assert.NotNull(centennialPuzzleUsedProp);
        Assert.Equal(typeof(bool), centennialPuzzleUsedProp!.PropertyType);
    }

    [Fact]
    public void EndTurnPreviewReader_NeverCallsMutatingDamageCommandsOrAfterModifyingHooks()
    {
        var readerType = typeof(EndTurnPreviewReader);
        var forbiddenMethods = new List<string>();

        foreach (var method in readerType.GetMethods(
            BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static | BindingFlags.Instance | BindingFlags.DeclaredOnly))
        {
            if (method.GetMethodBody() is null)
                continue;

            var labels = new DynamicMethod("AuditLabels", typeof(void), Type.EmptyTypes).GetILGenerator();
            foreach (var instruction in NativeRuleBody.ReadOriginalInstructions(method, labels))
            {
                if ((instruction.opcode == OpCodes.Call || instruction.opcode == OpCodes.Callvirt)
                    && instruction.operand is MethodBase called)
                {
                    var declaring = called.DeclaringType;
                    if (declaring == typeof(CreatureCmd) || declaring == typeof(PowerCmd) || declaring == typeof(CardPileCmd))
                        forbiddenMethods.Add($"{method.Name} -> {declaring.Name}.{called.Name}");
                    if (declaring == typeof(Hook) && called.Name.StartsWith("AfterModifying", StringComparison.Ordinal))
                        forbiddenMethods.Add($"{method.Name} -> Hook.{called.Name}");
                }
            }
        }

        Assert.Empty(forbiddenMethods);
    }

    [Fact]
    public void ModeledCardsAndRelics_ExposeExpectedCanonicalVars()
    {
        NativeTestBootstrap.EnsureModelDb();

        AssertCanonicalVar(typeof(Orichalcum), "Block", 6m);
        AssertCanonicalVar(typeof(FakeOrichalcum), "Block", 3m);
        AssertCanonicalVar(typeof(CloakClasp), "Block", 1m);
        AssertCanonicalVar(typeof(RippleBasin), "Block", 4m);
        AssertCanonicalVar(typeof(TungstenRod), "HpLossReduction", 1m);
        AssertCanonicalVar(typeof(BeatingRemnant), "MaxHpLoss", 20m);
        AssertCanonicalVar(typeof(SturdyClamp), "Block", 10m);
        AssertCanonicalVar(typeof(StoneCalendar), "DamageTurn", 7m);
        AssertCanonicalVar(typeof(Burn), "Damage", 2m);
        AssertCanonicalVar(typeof(Decay), "Damage", 2m);
        AssertCanonicalVar(typeof(Infection), "Damage", 3m);
        AssertCanonicalVar(typeof(Toxic), "Damage", 5m);
        AssertCanonicalVar(typeof(Wither), "Damage", 3m);
        AssertCanonicalVar(typeof(BadLuck), "HpLoss", 13m);
        AssertCanonicalVar(typeof(Beckon), "HpLoss", 6m);
        AssertCanonicalVar(typeof(CrimsonMantlePower), "SelfDamage", 0m);
        AssertCanonicalVar(typeof(InfernoPower), "SelfDamage", 0m);
    }

    [Fact]
    public void ModifyPreBlockDamageTarget_ReturnsNullWhenNoRedirectListenerIsActive()
    {
        var emptyCombat = EmptyCombatProxy.Create();
        var redirected = Hook.ModifyPreBlockDamageTarget(
            emptyCombat,
            null!,
            1m,
            ValueProp.Move,
            null);

        Assert.Null(redirected);
    }

    [Fact]
    public void EndTurnUncertainLabels_IncludeStableIds()
    {
        NativeTestBootstrap.EnsureModelDb();

        Assert.Contains("ORB.LIGHTNING_ORB", NativeRuleText.ModelLabel(typeof(MegaCrit.Sts2.Core.Models.Orbs.LightningOrb)));
        Assert.Contains("ORB.GLASS_ORB", NativeRuleText.ModelLabel(typeof(MegaCrit.Sts2.Core.Models.Orbs.GlassOrb)));
        Assert.Contains("POWER.POISON_POWER", NativeRuleText.ModelLabel(typeof(MegaCrit.Sts2.Core.Models.Powers.PoisonPower)));
        Assert.Contains("POWER.FEEL_NO_PAIN_POWER", NativeRuleText.ModelLabel(typeof(MegaCrit.Sts2.Core.Models.Powers.FeelNoPainPower)));
        Assert.Contains("RELIC.CHARONS_ASHES", NativeRuleText.ModelLabel(typeof(CharonsAshes)));
        Assert.Contains("RELIC.BURNING_STICKS", NativeRuleText.ModelLabel(typeof(BurningSticks)));
    }

    [Fact]
    public void PlayerDeathPreventers_DoNotBlockEnemyDoomOrPoisonKillChecks()
    {
        NativeTestBootstrap.EnsureModelDb();

        AbstractModel fairy = ModelDb.GetById<PotionModel>(ModelDb.GetId(typeof(FairyInABottle)));
        AbstractModel lizardTail = ModelDb.GetById<RelicModel>(ModelDb.GetId(typeof(LizardTail)));
        AbstractModel bookRepairKnife = ModelDb.GetById<RelicModel>(ModelDb.GetId(typeof(BookRepairKnife)));
        AbstractModel gremlinHorn = ModelDb.GetById<RelicModel>(ModelDb.GetId(typeof(GremlinHorn)));

        Assert.False(EndTurnPreviewReader.HasGlobalDeathReactionListener([fairy, lizardTail, bookRepairKnife]));
        Assert.False(EndTurnPreviewReader.HasPoisonKillReactionListener([fairy, lizardTail]));
        Assert.True(EndTurnPreviewReader.HasGlobalDeathReactionListener([fairy, gremlinHorn]));
        Assert.True(EndTurnPreviewReader.HasPoisonKillReactionListener([lizardTail, gremlinHorn]));
    }

    [Fact]
    public void AllNonMockShouldDieHooks_ArePlayerOnlyDeathPreventers()
    {
        var gameAssembly = typeof(AbstractModel).Assembly;
        var overrides = new List<Type>();

        foreach (var type in gameAssembly.GetTypes())
        {
            if (type.IsAbstract || !typeof(AbstractModel).IsAssignableFrom(type))
                continue;
            if (type.Namespace is not null && type.Namespace.Contains("Mock", StringComparison.Ordinal))
                continue;

            var shouldDie = type.GetMethod("ShouldDie", BindingFlags.Public | BindingFlags.Instance);
            var shouldDieLate = type.GetMethod("ShouldDieLate", BindingFlags.Public | BindingFlags.Instance);
            if ((shouldDie is not null && shouldDie.DeclaringType != typeof(AbstractModel))
                || (shouldDieLate is not null && shouldDieLate.DeclaringType != typeof(AbstractModel)))
            {
                overrides.Add(type);
            }
        }

        Assert.Equal([typeof(FairyInABottle), typeof(LizardTail)], overrides.OrderBy(t => t.Name, StringComparer.Ordinal).ToArray());
    }

    [Fact]
    public void NonLethalPoisonDamageCheck_IgnoresAttackModifierPowersAndDeathOnlyHooks()
    {
        // Strength / Weak / Vulnerable / Queen (AfterDeath only) must NOT invalidate non-lethal Poison ticks.
        Assert.False(EndTurnPreviewReader.HasEnemyPoisonDamageReaction(typeof(StrengthPower)));
        Assert.False(EndTurnPreviewReader.HasEnemyPoisonDamageReaction(typeof(WeakPower)));
        Assert.False(EndTurnPreviewReader.HasEnemyPoisonDamageReaction(typeof(VulnerablePower)));
        Assert.False(EndTurnPreviewReader.HasEnemyPoisonDamageReaction(typeof(MegaCrit.Sts2.Core.Models.Monsters.Queen)));

        // Powers that genuinely react to taking damage must still trigger uncertainty.
        Assert.True(EndTurnPreviewReader.HasEnemyPoisonDamageReaction(typeof(CurlUpPower)));
        Assert.True(EndTurnPreviewReader.HasEnemyPoisonDamageReaction(typeof(AsleepPower)));
    }

    [Fact]
    public void Storyteller_IsBenignForEndTurnPreview()
    {
        Assert.Contains(typeof(Storyteller), EndTurnHookRegistry.BenignModels);
        Assert.DoesNotContain(typeof(Storyteller), EndTurnHookRegistry.UncertainModels);
    }

    [Fact]
    public void AttackFirstMoves_AreProvablyAttackFirstAndRespectMultiEnemyCouplingOrder()
    {
        NativeTestBootstrap.EnsureModelDb();

        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.KnowledgeDemon), "PONDER_MOVE", expected: true);
        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.CeremonialBeast), "PLOW_MOVE", expected: true);
        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.CeremonialBeast), "CRUSH_MOVE", expected: true);
        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.TestSubject), "SKULL_BASH_MOVE", expected: true);
        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.OwlMagistrate), "VERDICT", expected: true);
        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.InfestedPrism), "PULSATE_MOVE", expected: true);

        // Negative controls: non-attack moves, pre-attack special moves, and summon moves must NOT prove attack-first.
        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.CeremonialBeast), "STAMP_MOVE", expected: false);
        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.ThievingHopper), "THIEVERY_MOVE", expected: false);
        AssertMoveProvablyAttackFirst(typeof(MegaCrit.Sts2.Core.Models.Monsters.TwoTailedRat), "CALL_FOR_BACKUP_MOVE", expected: false);

        // Solo attack-first move suppresses false-positive same-enemy coupling.
        Assert.False(EndTurnPreviewReader.ShouldEmitAttackCoupling([true], [true], [true], anySummonIntent: false));
        // Unproven same-enemy attack+coupling still emits coupling.
        Assert.True(EndTurnPreviewReader.ShouldEmitAttackCoupling([true], [true], [false], anySummonIntent: false));
        // Multi-enemy: enemy 0's post-attack buff/debuff still affects later attacker enemy 1.
        Assert.True(EndTurnPreviewReader.ShouldEmitAttackCoupling([true, true], [true, false], [true, false], anySummonIntent: false));
        // Multi-enemy: enemy 0 attack-first with enemy 1 non-attacking has no affected later attack.
        Assert.False(EndTurnPreviewReader.ShouldEmitAttackCoupling([true, false], [true, false], [true, false], anySummonIntent: false));
        // Multi-enemy: earlier pure buff/debuff before a later attacker still emits coupling.
        Assert.True(EndTurnPreviewReader.ShouldEmitAttackCoupling([false, true], [true, false], [false, false], anySummonIntent: false));
        // Any summon intent always preserves coupling.
        Assert.True(EndTurnPreviewReader.ShouldEmitAttackCoupling([true], [true], [true], anySummonIntent: true));
    }

    [Fact]
    public void SoloLightningTargetHooks_ExcludePoweredOnlyModifiersAndSeparateDeathReactions()
    {
        // Powered-attack-only modifiers (Vulnerable, Weak, Strength, Soar) do not alter Unpowered Lightning damage.
        Assert.False(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(VulnerablePower)));
        Assert.False(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(WeakPower)));
        Assert.False(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(StrengthPower)));
        Assert.False(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(SoarPower)));

        // Death/combat-end hooks (AdaptablePower, TestSubject) are separated from nonlethal damage reactions.
        Assert.False(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(AdaptablePower)));
        Assert.True(EndTurnPreviewReader.HasEnemyLightningDeathReaction(typeof(AdaptablePower)));
        Assert.False(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(MegaCrit.Sts2.Core.Models.Monsters.TestSubject)));
        Assert.True(EndTurnPreviewReader.HasEnemyLightningDeathReaction(typeof(MegaCrit.Sts2.Core.Models.Monsters.TestSubject)));

        // Nonlethal damage/block-break reaction powers must remain rejected.
        Assert.True(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(CurlUpPower)));
        Assert.True(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(HardenedShellPower)));
        Assert.True(EndTurnPreviewReader.HasEnemyLightningDamageReaction(typeof(BurrowedPower)));
    }

    private static void AssertMoveProvablyAttackFirst(Type monsterType, string moveId, bool expected)
    {
        var monster = (MonsterModel)ModelDb.GetById<MonsterModel>(ModelDb.GetId(monsterType)).ToMutable();
        monster.SetUpForCombat();
        var machine = monster.MoveStateMachine;
        Assert.NotNull(machine);
        Assert.True(machine!.States.TryGetValue(moveId, out var state), $"Missing move state {moveId} on {monsterType.Name}");
        var move = Assert.IsType<MegaCrit.Sts2.Core.MonsterMoves.MonsterMoveStateMachine.MoveState>(state);
        Assert.Equal(expected, EnemyMechanismReader.IsMoveProvablyAttackFirst(monster, move));
    }

    private class EmptyCombatProxy : DispatchProxy
    {
        public static ICombatState Create() => Create<ICombatState, EmptyCombatProxy>();

        protected override object? Invoke(MethodInfo? targetMethod, object?[]? args)
        {
            if (targetMethod?.Name == nameof(ICombatState.IterateHookListeners))
                return Array.Empty<AbstractModel>();
            var returnType = targetMethod?.ReturnType;
            return returnType is not null && returnType.IsValueType && returnType != typeof(void)
                ? Activator.CreateInstance(returnType)
                : null;
        }
    }

    private static void AssertCanonicalVar(Type modelType, string varName, decimal expectedBase)
    {
        var modelId = ModelDb.GetId(modelType);
        AbstractModel instance = typeof(RelicModel).IsAssignableFrom(modelType)
            ? ModelDb.GetById<RelicModel>(modelId)
            : typeof(PowerModel).IsAssignableFrom(modelType)
                ? ModelDb.GetById<PowerModel>(modelId)
                : ModelDb.GetById<CardModel>(modelId);
        var canonicalVarsProp = modelType.GetProperty(
            "CanonicalVars",
            BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
        Assert.NotNull(canonicalVarsProp);

        var vars = canonicalVarsProp!.GetValue(instance) as System.Collections.IEnumerable;
        Assert.NotNull(vars);

        decimal? found = null;
        foreach (var item in vars!)
        {
            var name = item.GetType().GetProperty("Name")?.GetValue(item) as string;
            if (string.Equals(name, varName, StringComparison.Ordinal))
            {
                found = item.GetType().GetProperty("BaseValue")?.GetValue(item) as decimal?;
                break;
            }
        }

        Assert.Equal(expectedBase, found);
    }
}
