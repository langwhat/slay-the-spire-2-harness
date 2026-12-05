using System.Collections.Concurrent;
using System.Collections.Immutable;
using System.Text.Json;
using Godot;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Commands;
using MegaCrit.Sts2.Core.DevConsole;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Relics;
using MegaCrit.Sts2.Core.Nodes.CommonUi;
using MegaCrit.Sts2.Core.Runs;
using Sts2Mod.Catalog;
using Sts2Mod.Core.Control;
using Sts2Mod.Core.Developer;
using Sts2Mod.Core.Execution;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;
using Sts2Mod.Observation;

namespace Sts2Mod.Developer;

/// <summary>
/// Owns <c>/operator/eval/scenario</c> unified laboratory construction and post-reload state mutation
/// in headless developer sessions.
/// </summary>
internal sealed class LaboratoryService(
    bool enabled,
    AgentControlState control,
    GameCatalogProvider catalog,
    Func<NativeStepStatus> readStepStatus,
    object admissionLock)
{
    private sealed record MainThreadWork(Action Run, TaskCompletionSource Completion);

    private readonly ConcurrentQueue<MainThreadWork> _workQueue = new();
    private DevConsole? _console;
    private volatile bool _active;
    private volatile bool _ownsInput;

    public bool OwnsInput => _ownsInput;

    public void Advance()
    {
        while (_workQueue.TryDequeue(out var item))
        {
            try
            {
                item.Run();
                item.Completion.TrySetResult();
            }
            catch (Exception error)
            {
                item.Completion.TrySetException(error);
            }
        }
    }

    public async Task<HttpReply> PrepareScenarioAsync(string body, Func<bool> otherDeveloperWorkBusy)
    {
        LaboratoryScenario recipe;
        try
        {
            recipe = JsonContract.DeserializeUnique<LaboratoryScenario>(body) ?? throw new JsonException();
        }
        catch (JsonException)
        {
            return Reply(
                200,
                LaboratoryOutcome.Rejected,
                LaboratoryErrorCode.InvalidRecipe,
                "The laboratory scenario request JSON is invalid.");
        }

        if (!enabled)
        {
            return Reply(
                200,
                LaboratoryOutcome.Rejected,
                LaboratoryErrorCode.DevelopmentDisabled,
                "Laboratory setup is disabled for this launch.");
        }

        try
        {
            recipe.Validate();
        }
        catch (ArgumentException error)
        {
            return Reply(200, LaboratoryOutcome.Rejected, LaboratoryErrorCode.InvalidRecipe, error.Message);
        }

        long expectedRunInstanceId;
        ObservationOwner initialOwner;
        lock (admissionLock)
        {
            var status = readStepStatus();
            var current = ObservationHub.Current.Reply as CompletedStateRead;
            var acceptableReadiness = status.Location.Owner == ObservationOwner.Combat
                ? status.InputReadiness is NativeInputReadiness.Ready or NativeInputReadiness.Selection
                : status.InputReadiness == NativeInputReadiness.Ready;
            var currentReadinessOk = status.Location.Owner == ObservationOwner.Combat
                ? current?.Observation.InputReadiness is NativeInputReadiness.Ready or NativeInputReadiness.Selection
                : current?.Observation.InputReadiness == NativeInputReadiness.Ready;

            if (_active
                || _ownsInput
                || otherDeveloperWorkBusy()
                || control.Mode != AgentControlMode.Paused
                || !acceptableReadiness
                || !currentReadinessOk
                || status.Receipt is PendingStep or UnknownStep
                || status.Presentation is { Gate: PresentationGate.Locked }
                || status.Location.Owner is not (ObservationOwner.Run or ObservationOwner.Combat)
                || status.Location.RunId != $"run-{ObservationHub.CurrentRunInstanceId}")
            {
                return Reply(
                    200,
                    LaboratoryOutcome.Rejected,
                    LaboratoryErrorCode.NativeBusy,
                    "Laboratory setup requires a ready, paused single-player Run or Combat state without pending input.");
            }

            expectedRunInstanceId = ObservationHub.CurrentRunInstanceId;
            initialOwner = status.Location.Owner.Value;
            _active = true;
            _ownsInput = true;
        }

        var mutated = false;
        var completedCleanly = false;
        NativeObservation? prepared = null;
        try
        {
            var initialState = await CapturePlayerStateOnGameThreadAsync().ConfigureAwait(false);
            if (initialState is null || ObservationHub.CurrentRunInstanceId != expectedRunInstanceId)
            {
                return Reply(
                    200,
                    LaboratoryOutcome.Rejected,
                    LaboratoryErrorCode.NativeBusy,
                    "Native run state is unavailable for laboratory setup.");
            }

            try
            {
                recipe.ValidateAgainstState(initialState);
            }
            catch (ArgumentException error)
            {
                return Reply(200, LaboratoryOutcome.Rejected, LaboratoryErrorCode.InvalidRecipe, error.Message);
            }

            var valid = await catalog.ValidateScenarioAsync(recipe)
                .WaitAsync(TimeSpan.FromSeconds(30))
                .ConfigureAwait(false);
            if (!valid)
            {
                return Reply(
                    200,
                    LaboratoryOutcome.Rejected,
                    LaboratoryErrorCode.InvalidRecipe,
                    "A recipe definition ID is missing from its native object category; no native step was started.");
            }

            void MarkMutated() => mutated = true;

            var mutationError = await ApplyStructuredMutationsAsync(recipe, expectedRunInstanceId, MarkMutated)
                .ConfigureAwait(false);
            if (mutationError is not null)
            {
                return mutated
                    ? Unknown(LaboratoryErrorCode.NativeIncomplete, prepared)
                    : Reply(200, LaboratoryOutcome.Rejected, LaboratoryErrorCode.InvalidRecipe, mutationError);
            }

            foreach (var command in recipe.ConsoleCommands ?? [])
            {
                if (!await ExecuteConsoleCommandAsync(command, expectedRunInstanceId, MarkMutated).ConfigureAwait(false))
                    return Unknown(LaboratoryErrorCode.NativeIncomplete, prepared);
            }

            long minSequence = 0;
            await RunOnGameThreadAsync(() =>
            {
                minSequence = (ObservationHub.Current.Reply as CompletedStateRead)?.Observation.Stamp.ObservationSequence ?? 0;
                ObservationHub.Identities?.RegisterCurrent();
                ObservationHub.PublishCurrentFrame();
            }).ConfigureAwait(false);

            var settledAfterMutation = await WaitSettledObservationAsync(
                expectedRunInstanceId,
                expectedOwner: null,
                minSequence: minSequence).ConfigureAwait(false);
            if (settledAfterMutation is null || ObservationHub.CurrentRunInstanceId != expectedRunInstanceId)
                return Unknown(LaboratoryErrorCode.NativeIncomplete, prepared);

            if (recipe.Encounter is not null)
            {
                prepared = settledAfterMutation;
                var fightCommand = $"fight {LaboratoryScenario.EntryName(recipe.Encounter)}";
                if (!await ExecuteConsoleCommandAsync(fightCommand, expectedRunInstanceId, MarkMutated).ConfigureAwait(false))
                    return Unknown(LaboratoryErrorCode.NativeIncomplete, prepared);

                var combatObservation = await WaitSettledObservationAsync(
                    expectedRunInstanceId,
                    ObservationOwner.Combat,
                    minSequence: settledAfterMutation.Stamp.ObservationSequence).ConfigureAwait(false);
                var finalState = await CapturePlayerStateOnGameThreadAsync().ConfigureAwait(false);
                if (combatObservation is null
                    || finalState is null
                    || ObservationHub.CurrentRunInstanceId != expectedRunInstanceId
                    || finalState.EncounterId != recipe.Encounter)
                {
                    return Unknown(LaboratoryErrorCode.NativeConflict, prepared);
                }

                var completedJson = JsonContract.Serialize(new LaboratoryReply(
                    LaboratoryOutcome.Completed,
                    Error: null,
                    PreparedObservation: prepared,
                    Observation: combatObservation));
                completedCleanly = true;
                return new HttpReply(200, SemanticText.Json(completedJson, combatObservation.GameLanguage));
            }

            var finalJson = JsonContract.Serialize(new LaboratoryReply(
                LaboratoryOutcome.Completed,
                Error: null,
                PreparedObservation: initialOwner == ObservationOwner.Run ? settledAfterMutation : null,
                Observation: settledAfterMutation));
            completedCleanly = true;
            return new HttpReply(200, SemanticText.Json(finalJson, settledAfterMutation.GameLanguage));
        }
        catch (Exception error)
        {
            GD.PrintErr($"[sts2agent] Laboratory scenario setup failed: {error}");
            if (!mutated)
            {
                return Reply(
                    200,
                    LaboratoryOutcome.Rejected,
                    LaboratoryErrorCode.InvalidRecipe,
                    "Laboratory validation failed before native mutation.");
            }
            return Unknown(LaboratoryErrorCode.NativeIncomplete, prepared);
        }
        finally
        {
            if (!mutated || completedCleanly)
            {
                lock (admissionLock)
                {
                    _ownsInput = false;
                    _active = false;
                }
            }
        }
    }

    private async Task<string?> ApplyStructuredMutationsAsync(
        LaboratoryScenario recipe,
        long expectedRunInstanceId,
        Action markMutated)
    {
        Task? workTask = null;
        string? validationFailure = null;

        await RunOnGameThreadAsync(() =>
        {
            var run = RunManager.Instance.DebugOnlyGetState();
            if (!ObservationHub.IsRunActive
                || ObservationHub.CurrentRunInstanceId != expectedRunInstanceId
                || control.Mode != AgentControlMode.Paused
                || run is null
                || run.Players.Count != 1)
            {
                validationFailure = "Native run state changed before laboratory mutation.";
                return;
            }

            var player = run.Players[0];
            var combat = CombatManager.Instance.IsInProgress ? CombatManager.Instance.DebugOnlyGetState() : null;
            var catalogs = LoadCatalogMaps();
            validationFailure = PrevalidateAgainstLivePlayer(run, combat, player, recipe, catalogs);
            if (validationFailure is not null)
                return;

            workTask = ExecuteMutationsOnGameThreadAsync(run, combat, player, recipe, catalogs, markMutated);
        }).ConfigureAwait(false);

        if (validationFailure is not null)
            return validationFailure;

        if (workTask is not null)
            await workTask.WaitAsync(TimeSpan.FromSeconds(30)).ConfigureAwait(false);

        return null;
    }

    private sealed record CatalogMaps(
        Dictionary<string, CardModel> Cards,
        Dictionary<string, RelicModel> Relics,
        Dictionary<string, PotionModel> Potions,
        Dictionary<string, EnchantmentModel> Enchantments);

    private static CatalogMaps LoadCatalogMaps() => new(
        ModelDb.AllCards
            .Where(model => !model.IsMock)
            .ToDictionary(model => model.Id.ToString(), StringComparer.Ordinal),
        ModelDb.AllRelics
            .Where(model => !model.IsMock)
            .ToDictionary(model => model.Id.ToString(), StringComparer.Ordinal),
        ModelDb.AllPotions
            .Where(model => !model.IsMock)
            .ToDictionary(model => model.Id.ToString(), StringComparer.Ordinal),
        ModelDb.DebugEnchantments
            .Where(model => !model.IsMock)
            .ToDictionary(model => model.Id.ToString(), StringComparer.Ordinal));

    private static string? PrevalidateAgainstLivePlayer(
        RunState run,
        CombatState? combat,
        Player player,
        LaboratoryScenario recipe,
        CatalogMaps catalogs)
    {
        // Validate hand capacity before adding cards to Hand.
        if (combat is not null)
        {
            var handRemove = (recipe.RemoveCards ?? [])
                .Where(item => item.Pile == LaboratoryPile.Hand)
                .Sum(item => item.Count);
            var handAdd = (recipe.AddCards ?? []).Count(item => item.Pile == LaboratoryPile.Hand);
            if (handAdd > 0)
            {
                var currentHand = PileType.Hand.GetPile(player).Cards.Count;
                if (currentHand - handRemove + handAdd > CardPile.MaxCardsInHand)
                    return $"Adding {handAdd} hand card(s) exceeds hand capacity ({CardPile.MaxCardsInHand}).";
            }
        }

        // Validate upgrades and enchantments on added cards before mutating anything.
        foreach (var add in recipe.AddCards ?? [])
        {
            var cardModel = catalogs.Cards[add.Id];
            var probe = cardModel.ToMutable();
            if (add.Upgrades > 0 && (!probe.IsUpgradable || add.Upgrades > probe.MaxUpgradeLevel))
                return $"Card '{add.Id}' cannot be upgraded to level {add.Upgrades} (max {probe.MaxUpgradeLevel}).";
            if (add.EnchantmentId is null)
                continue;
            var enchantment = catalogs.Enchantments[add.EnchantmentId].ToMutable();
            if (!enchantment.CanEnchant(probe))
                return $"Enchantment '{add.EnchantmentId}' cannot be applied to '{add.Id}'.";
        }

        // Validate RemoveRelics sequentially and compute effective relics after relic mutations
        // (which run before card and potion mutations) so Egg auto-upgrades, Sozu, and slot changes
        // are accurately pre-checked before any mutation occurs.
        var simulatedRelics = player.Relics.Select(relic => relic.Id.ToString()).ToList();
        var effectiveRelics = new HashSet<string>(StringComparer.Ordinal);
        var simPotionSlots = player.PotionSlots.Count;
        var simOccupiedPotions = player.Potions.Count();
        if (recipe.Relics is not null)
        {
            foreach (var id in recipe.Relics)
            {
                effectiveRelics.Add(id);
                var (addedSlots, procuredPotions) = AddedPotionCapacityOnObtain(catalogs.Relics[id]);
                simPotionSlots += addedSlots;
                simOccupiedPotions = Math.Min(simPotionSlots, simOccupiedPotions + procuredPotions);
            }
        }
        else
        {
            foreach (var id in recipe.RemoveRelics ?? [])
            {
                if (!simulatedRelics.Remove(id))
                    return $"Cannot remove relic '{id}'; player does not own enough copies.";
            }
            foreach (var id in simulatedRelics)
                effectiveRelics.Add(id);
            foreach (var id in recipe.AddRelics ?? [])
            {
                if (effectiveRelics.Add(id))
                {
                    var (addedSlots, procuredPotions) = AddedPotionCapacityOnObtain(catalogs.Relics[id]);
                    simPotionSlots += addedSlots;
                    simOccupiedPotions = Math.Min(simPotionSlots, simOccupiedPotions + procuredPotions);
                }
            }
        }
        bool HasMatchingEgg(CardModel probe) =>
            effectiveRelics.Any(id =>
                catalogs.Relics.TryGetValue(id, out var relic)
                && ((probe.Type == CardType.Attack && relic is MoltenEgg)
                    || (probe.Type == CardType.Skill && relic is ToxicEgg)
                    || (probe.Type == CardType.Power && relic is FrozenEgg)));

        // Validate target counts sequentially per pile so duplicate removal/upgrade clauses fail before mutating.
        var simulatedPiles = new Dictionary<PileType, List<(string Id, int Upgrades, bool IsUpgradable, int MaxUpgradeLevel)>>();
        List<(string Id, int Upgrades, bool IsUpgradable, int MaxUpgradeLevel)> GetSimulatedPile(PileType pileType)
        {
            if (!simulatedPiles.TryGetValue(pileType, out var list))
            {
                if (pileType == PileType.Deck && recipe.Deck is not null)
                {
                    list = recipe.Deck
                        .Select(id =>
                        {
                            var probe = catalogs.Cards[id].ToMutable();
                            var upgrades = probe.IsUpgradable && HasMatchingEgg(probe) ? 1 : 0;
                            return (id, upgrades, probe.IsUpgradable && upgrades < probe.MaxUpgradeLevel, probe.MaxUpgradeLevel);
                        })
                        .ToList();
                }
                else
                {
                    var pile = pileType.GetPile(player);
                    list = pile.Cards
                        .Select(card => (card.Id.ToString(), card.CurrentUpgradeLevel, card.IsUpgradable, card.MaxUpgradeLevel))
                        .ToList();
                }
                simulatedPiles[pileType] = list;
            }
            return list;
        }

        foreach (var match in recipe.RemoveCards ?? [])
        {
            var sim = GetSimulatedPile(ToPileType(match.Pile));
            var matchedIndices = new List<int>(match.Count);
            for (var i = 0; i < sim.Count && matchedIndices.Count < match.Count; i++)
            {
                if (sim[i].Id == match.Id && (match.Upgrades is null || sim[i].Upgrades == match.Upgrades.Value))
                    matchedIndices.Add(i);
            }
            if (matchedIndices.Count < match.Count)
                return $"Cannot remove {match.Count} copy(s) of '{match.Id}' from {match.Pile}; only {matchedIndices.Count} available.";
            for (var j = matchedIndices.Count - 1; j >= 0; j--)
                sim.RemoveAt(matchedIndices[j]);
        }

        foreach (var add in recipe.AddCards ?? [])
        {
            var probe = catalogs.Cards[add.Id].ToMutable();
            var pileType = ToPileType(add.Pile);
            var effectiveUpgrades = add.Upgrades;
            if (pileType == PileType.Deck && effectiveUpgrades == 0 && probe.IsUpgradable && HasMatchingEgg(probe))
                effectiveUpgrades = 1;
            GetSimulatedPile(pileType)
                .Add((add.Id, effectiveUpgrades, effectiveUpgrades < probe.MaxUpgradeLevel && probe.IsUpgradable, probe.MaxUpgradeLevel));
        }

        foreach (var match in recipe.UpgradeCards ?? [])
        {
            var sim = GetSimulatedPile(ToPileType(match.Pile));
            var matchedIndices = new List<int>(match.Count);
            for (var i = 0; i < sim.Count && matchedIndices.Count < match.Count; i++)
            {
                if (sim[i].Id == match.Id
                    && sim[i].IsUpgradable
                    && (match.Upgrades is null || sim[i].Upgrades == match.Upgrades.Value))
                {
                    matchedIndices.Add(i);
                }
            }
            if (matchedIndices.Count < match.Count)
                return $"Cannot upgrade {match.Count} copy(s) of '{match.Id}' in {match.Pile}; only {matchedIndices.Count} upgradable.";
            foreach (var idx in matchedIndices)
            {
                var entry = sim[idx];
                var nextLevel = entry.Upgrades + 1;
                sim[idx] = (entry.Id, nextLevel, nextLevel < entry.MaxUpgradeLevel, entry.MaxUpgradeLevel);
            }
        }

        var ownedPotions = player.Potions.Select(p => p.Id.ToString()).ToList();
        foreach (var id in recipe.RemovePotions ?? [])
        {
            if (!ownedPotions.Remove(id))
                return $"Cannot remove potion '{id}'; player does not own enough copies.";
        }

        var hasSozu = effectiveRelics.Any(id => catalogs.Relics.TryGetValue(id, out var relic) && relic is Sozu);
        if (hasSozu && ((recipe.Potions is { Length: > 0 }) || (recipe.AddPotions is { Length: > 0 })))
            return "Cannot procure potions while RELIC.SOZU is active.";

        if (recipe.Potions is not null)
        {
            if (recipe.Potions.Length > simPotionSlots)
                return $"Cannot procure {recipe.Potions.Length} potion(s); only {simPotionSlots} slot(s) available.";
        }
        else if (recipe.AddPotions is { Length: > 0 })
        {
            var remainingOccupied = Math.Max(0, simOccupiedPotions - (recipe.RemovePotions?.Length ?? 0));
            var requiredSlots = remainingOccupied + recipe.AddPotions.Length;
            if (requiredSlots > simPotionSlots)
                return $"Cannot add {recipe.AddPotions.Length} potion(s); {remainingOccupied} occupied plus {recipe.AddPotions.Length} exceeds {simPotionSlots} slot(s).";
        }

        return null;
    }

    private static (int AddedSlots, int ProcuredPotions) AddedPotionCapacityOnObtain(RelicModel relic)
    {
        var addedSlots = relic is PotionBelt or PhialHolster or AlchemicalCoffer
            && relic.DynamicVars.TryGetValue("PotionSlots", out var slotVar)
            ? Math.Max(0, slotVar.IntValue)
            : 0;
        var procuredPotions = relic switch
        {
            AlchemicalCoffer => addedSlots,
            PhialHolster when relic.DynamicVars.TryGetValue("Potions", out var potionVar) => Math.Max(0, potionVar.IntValue),
            _ => 0,
        };
        return (addedSlots, procuredPotions);
    }

    private static async Task ExecuteMutationsOnGameThreadAsync(
        RunState run,
        CombatState? combat,
        Player player,
        LaboratoryScenario recipe,
        CatalogMaps catalogs,
        Action markMutated)
    {
        // 1. Relics FIRST (so removed relics such as Eggs cannot mutate newly added deck cards,
        // and added relics such as Potion Belt take effect before potion procurement).
        if (recipe.Relics is not null)
        {
            markMutated();
            foreach (var relic in player.Relics.ToList())
                await RelicCmd.Remove(relic);
            foreach (var id in recipe.Relics)
                await RelicCmd.Obtain(catalogs.Relics[id].ToMutable(), player);
        }
        else
        {
            foreach (var id in recipe.RemoveRelics ?? [])
            {
                var target = player.Relics.First(relic => relic.Id.ToString() == id);
                markMutated();
                await RelicCmd.Remove(target);
            }
            foreach (var id in recipe.AddRelics ?? [])
            {
                if (player.Relics.Any(relic => relic.Id.ToString() == id))
                    continue;
                markMutated();
                await RelicCmd.Obtain(catalogs.Relics[id].ToMutable(), player);
            }
        }

        // 2. Cards: optional full Deck replacement + incremental card ops (including combat piles).
        if (recipe.Deck is not null)
        {
            markMutated();
            var existing = player.Deck.Cards.ToList();
            if (existing.Count > 0)
                await CardPileCmd.RemoveFromDeck(existing, showPreview: false);
            foreach (var id in recipe.Deck)
            {
                var card = run.CreateCard(catalogs.Cards[id], player);
                var added = await CardPileCmd.Add(card, PileType.Deck, skipVisuals: true);
                var addedCard = added.cardAdded ?? card;
                if (!added.success || addedCard.Pile?.Type != PileType.Deck)
                    throw new InvalidOperationException($"Failed to add '{id}' to Deck.");
            }
        }

        foreach (var match in recipe.RemoveCards ?? [])
        {
            var pileType = ToPileType(match.Pile);
            var pile = pileType.GetPile(player);
            var targets = pile.Cards
                .Where(card => card.Id.ToString() == match.Id
                               && (match.Upgrades is null || card.CurrentUpgradeLevel == match.Upgrades.Value))
                .Take(match.Count)
                .ToList();
            if (targets.Count < match.Count)
                throw new InvalidOperationException($"Missing targets while removing '{match.Id}' from {match.Pile}.");
            markMutated();
            if (pileType == PileType.Deck)
                await CardPileCmd.RemoveFromDeck(targets, showPreview: false);
            else
                await CardPileCmd.RemoveFromCombat(targets, skipVisuals: pileType != PileType.Hand);
        }

        foreach (var add in recipe.AddCards ?? [])
        {
            var pileType = ToPileType(add.Pile);
            ICardScope scope = pileType.IsCombatPile()
                ? combat ?? throw new InvalidOperationException("Combat pile requires active combat.")
                : run;
            markMutated();
            var card = scope.CreateCard(catalogs.Cards[add.Id], player);
            for (var level = 0; level < add.Upgrades && card.IsUpgradable; level++)
                CardCmd.Upgrade(card, CardPreviewStyle.None);
            if (card.CurrentUpgradeLevel != add.Upgrades)
                throw new InvalidOperationException(
                    $"Card '{add.Id}' reached upgrade level {card.CurrentUpgradeLevel}, expected {add.Upgrades}.");
            if (add.EnchantmentId is not null)
                CardCmd.Enchant(catalogs.Enchantments[add.EnchantmentId].ToMutable(), card, add.EnchantmentAmount);
            var added = await CardPileCmd.Add(card, pileType, skipVisuals: pileType != PileType.Hand);
            var addedCard = added.cardAdded ?? card;
            if (!added.success || addedCard.Pile?.Type != pileType)
                throw new InvalidOperationException($"Failed to add '{add.Id}' to {add.Pile}.");
            if (addedCard.CurrentUpgradeLevel < add.Upgrades)
                throw new InvalidOperationException(
                    $"Card '{add.Id}' ended at upgrade level {addedCard.CurrentUpgradeLevel} after adding to {add.Pile}, expected at least {add.Upgrades}.");
        }

        foreach (var match in recipe.UpgradeCards ?? [])
        {
            var pileType = ToPileType(match.Pile);
            var pile = pileType.GetPile(player);
            var targets = pile.Cards
                .Where(card => card.Id.ToString() == match.Id
                               && card.IsUpgradable
                               && (match.Upgrades is null || card.CurrentUpgradeLevel == match.Upgrades.Value))
                .Take(match.Count)
                .ToList();
            if (targets.Count < match.Count)
                throw new InvalidOperationException($"Missing targets while upgrading '{match.Id}' in {match.Pile}.");
            markMutated();
            foreach (var card in targets)
            {
                var beforeLevel = card.CurrentUpgradeLevel;
                CardCmd.Upgrade(card, CardPreviewStyle.None);
                if (card.CurrentUpgradeLevel <= beforeLevel)
                    throw new InvalidOperationException($"Failed to upgrade '{match.Id}' in {match.Pile}.");
            }
        }

        // 3. Potions (replace or incremental remove then add)
        if (recipe.Potions is not null)
        {
            markMutated();
            foreach (var potion in player.Potions.ToList())
                await PotionCmd.Discard(potion);
            foreach (var id in recipe.Potions)
            {
                var procured = await PotionCmd.TryToProcure(catalogs.Potions[id].ToMutable(), player);
                if (!procured.success)
                    throw new InvalidOperationException($"Failed to procure potion '{id}'.");
            }
        }
        else
        {
            foreach (var id in recipe.RemovePotions ?? [])
            {
                var target = player.Potions.First(potion => potion.Id.ToString() == id);
                markMutated();
                await PotionCmd.Discard(target);
            }
            foreach (var id in recipe.AddPotions ?? [])
            {
                markMutated();
                var procured = await PotionCmd.TryToProcure(catalogs.Potions[id].ToMutable(), player);
                if (!procured.success)
                    throw new InvalidOperationException($"Failed to procure potion '{id}'.");
            }
        }

        // 4. MaxHP (direct SetMaxHp without heal/damage hooks), HP, Gold
        if (recipe.MaxHp is not null && recipe.MaxHp.Value != player.Creature.MaxHp)
        {
            markMutated();
            await CreatureCmd.SetMaxHp(player.Creature, recipe.MaxHp.Value);
        }

        if (recipe.HealFull)
        {
            markMutated();
            await CreatureCmd.SetCurrentHp(player.Creature, player.Creature.MaxHp);
        }
        else if (recipe.Hp is not null)
        {
            markMutated();
            var clamped = Math.Clamp(recipe.Hp.Value, 1, player.Creature.MaxHp);
            await CreatureCmd.SetCurrentHp(player.Creature, clamped);
        }

        if (recipe.Gold is not null)
        {
            markMutated();
            await PlayerCmd.SetGold(recipe.Gold.Value, player);
        }

        // 5. Post-mutation verification: never claim Completed if native hooks blocked a requested stat or resource.
        if (recipe.MaxHp is not null && player.Creature.MaxHp != recipe.MaxHp.Value)
            throw new InvalidOperationException($"MaxHp settled to {player.Creature.MaxHp} instead of {recipe.MaxHp.Value}.");
        if (recipe.HealFull && player.Creature.CurrentHp != player.Creature.MaxHp)
            throw new InvalidOperationException($"HealFull settled to {player.Creature.CurrentHp}/{player.Creature.MaxHp}.");
        if (recipe.Hp is not null)
        {
            var expectedHp = Math.Clamp(recipe.Hp.Value, 1, player.Creature.MaxHp);
            if (player.Creature.CurrentHp != expectedHp)
                throw new InvalidOperationException($"Hp settled to {player.Creature.CurrentHp} instead of {expectedHp}.");
        }
        if (recipe.Gold is not null && player.Gold != recipe.Gold.Value)
            throw new InvalidOperationException($"Gold settled to {player.Gold} instead of {recipe.Gold.Value}.");
        if (recipe.Relics is not null)
        {
            var expectedCounts = recipe.Relics.GroupBy(id => id, StringComparer.Ordinal).ToDictionary(g => g.Key, g => g.Count(), StringComparer.Ordinal);
            var actualCounts = player.Relics.GroupBy(relic => relic.Id.ToString(), StringComparer.Ordinal).ToDictionary(g => g.Key, g => g.Count(), StringComparer.Ordinal);
            if (expectedCounts.Count != actualCounts.Count || expectedCounts.Any(kv => !actualCounts.TryGetValue(kv.Key, out var n) || n != kv.Value))
                throw new InvalidOperationException("Final Relics did not match requested full relic replacement.");
        }
        else if (recipe.AddRelics is { Length: > 0 })
        {
            var actualRelics = player.Relics.Select(relic => relic.Id.ToString()).ToHashSet(StringComparer.Ordinal);
            foreach (var expectedId in recipe.AddRelics)
            {
                if (!actualRelics.Contains(expectedId))
                    throw new InvalidOperationException($"Relic '{expectedId}' missing after add_relics.");
            }
        }
        if (recipe.Deck is not null)
        {
            var expectedCounts = recipe.Deck.GroupBy(id => id, StringComparer.Ordinal).ToDictionary(g => g.Key, g => g.Count(), StringComparer.Ordinal);
            foreach (var match in recipe.RemoveCards ?? [])
            {
                if (match.Pile != LaboratoryPile.Deck)
                    continue;
                if (expectedCounts.TryGetValue(match.Id, out var current))
                {
                    var next = current - match.Count;
                    if (next > 0)
                        expectedCounts[match.Id] = next;
                    else
                        expectedCounts.Remove(match.Id);
                }
            }
            foreach (var add in recipe.AddCards ?? [])
            {
                if (add.Pile != LaboratoryPile.Deck)
                    continue;
                expectedCounts[add.Id] = expectedCounts.TryGetValue(add.Id, out var current) ? current + 1 : 1;
            }
            var actualCounts = player.Deck.Cards.GroupBy(c => c.Id.ToString(), StringComparer.Ordinal).ToDictionary(g => g.Key, g => g.Count(), StringComparer.Ordinal);
            if (expectedCounts.Count != actualCounts.Count || expectedCounts.Any(kv => !actualCounts.TryGetValue(kv.Key, out var n) || n != kv.Value))
                throw new InvalidOperationException("Final Deck cards did not match requested deck replacement.");
        }
        if (recipe.Potions is not null)
        {
            var expectedCounts = recipe.Potions.GroupBy(id => id, StringComparer.Ordinal).ToDictionary(g => g.Key, g => g.Count(), StringComparer.Ordinal);
            var actualCounts = player.Potions.GroupBy(p => p.Id.ToString(), StringComparer.Ordinal).ToDictionary(g => g.Key, g => g.Count(), StringComparer.Ordinal);
            if (expectedCounts.Count != actualCounts.Count || expectedCounts.Any(kv => !actualCounts.TryGetValue(kv.Key, out var n) || n != kv.Value))
                throw new InvalidOperationException("Final Potions did not match requested potion replacement.");
        }
        else if (recipe.AddPotions is { Length: > 0 })
        {
            var actualCounts = player.Potions.GroupBy(p => p.Id.ToString(), StringComparer.Ordinal).ToDictionary(g => g.Key, g => g.Count(), StringComparer.Ordinal);
            foreach (var group in recipe.AddPotions.GroupBy(id => id, StringComparer.Ordinal))
            {
                if (!actualCounts.TryGetValue(group.Key, out var n) || n < group.Count())
                    throw new InvalidOperationException($"Potion '{group.Key}' count ({n}) below requested add_potions count ({group.Count()}).");
            }
        }
    }

    private static PileType ToPileType(LaboratoryPile pile) => pile switch
    {
        LaboratoryPile.Deck => PileType.Deck,
        LaboratoryPile.Hand => PileType.Hand,
        LaboratoryPile.Draw => PileType.Draw,
        LaboratoryPile.Discard => PileType.Discard,
        LaboratoryPile.Exhaust => PileType.Exhaust,
        _ => throw new ArgumentOutOfRangeException(nameof(pile), pile, null),
    };

    private async Task<bool> ExecuteConsoleCommandAsync(
        string command,
        long expectedRunInstanceId,
        Action markMutated)
    {
        Task? commandTask = null;
        string? failure = null;
        var invoked = false;
        await RunOnGameThreadAsync(() =>
        {
            if (!ObservationHub.IsRunActive
                || ObservationHub.CurrentRunInstanceId != expectedRunInstanceId
                || control.Mode != AgentControlMode.Paused)
            {
                return;
            }

            invoked = true;
            _console ??= new DevConsole(shouldAllowDebugCommands: true);
            markMutated();
            var result = _console.ProcessCommand(command);
            if (!result.success)
                failure = result.msg;
            else
                commandTask = result.task;
        }).ConfigureAwait(false);

        if (!invoked)
            return false;

        if (failure is not null)
        {
            GD.PrintErr($"[sts2agent] Laboratory console command rejected '{command}': {failure}");
            return false;
        }

        if (commandTask is not null)
            await commandTask.WaitAsync(TimeSpan.FromSeconds(30)).ConfigureAwait(false);

        return ObservationHub.CurrentRunInstanceId == expectedRunInstanceId;
    }

    private static async Task<NativeObservation?> WaitSettledObservationAsync(
        long expectedRunInstanceId,
        ObservationOwner? expectedOwner,
        long minSequence)
    {
        var deadline = DateTimeOffset.UtcNow.AddSeconds(25);
        while (DateTimeOffset.UtcNow < deadline)
        {
            if (ObservationHub.CurrentRunInstanceId != expectedRunInstanceId)
                return null;

            if (ObservationHub.Current.Reply is CompletedStateRead completed
                && completed.Observation.Stamp.ObservationSequence > minSequence
                && (expectedOwner is null || completed.Observation.Location.Owner == expectedOwner.Value)
                && completed.Observation.InputReadiness is NativeInputReadiness.Ready or NativeInputReadiness.Selection)
            {
                return completed.Observation;
            }
            await Task.Delay(25).ConfigureAwait(false);
        }
        return null;
    }

    private async Task<LaboratoryPlayerState?> CapturePlayerStateOnGameThreadAsync()
    {
        LaboratoryPlayerState? captured = null;
        await RunOnGameThreadAsync(() =>
        {
            var run = RunManager.Instance.DebugOnlyGetState();
            if (run is null || run.Players.Count == 0)
                return;

            var player = run.Players[0];
            var combat = CombatManager.Instance.IsInProgress ? CombatManager.Instance.DebugOnlyGetState() : null;

            captured = new LaboratoryPlayerState(
                run.Players.Count,
                player.Creature.CurrentHp,
                player.Creature.MaxHp,
                player.Gold,
                player.PotionSlots.Count,
                combat?.Encounter?.Id.ToString(),
                combat is not null ? ObservationPhase.Combat : ObservationPhase.Run,
                player.Deck.Cards.Select(card => new LaboratoryCardState(
                    card.Id.ToString(),
                    card.IsUpgraded,
                    card.Enchantment?.Id.ToString())).ToImmutableArray(),
                player.Relics.Select(relic => relic.Id.ToString()).ToImmutableArray(),
                player.Potions.Select(potion => potion.Id.ToString()).ToImmutableArray());
        }).ConfigureAwait(false);
        return captured;
    }

    private Task RunOnGameThreadAsync(Action action)
    {
        var tcs = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        _workQueue.Enqueue(new MainThreadWork(action, tcs));
        return tcs.Task;
    }

    private static HttpReply Reply(
        int statusCode,
        LaboratoryOutcome outcome,
        LaboratoryErrorCode code,
        string message) =>
        new(statusCode, JsonContract.Serialize(new LaboratoryReply(
            outcome,
            new LaboratoryError(code, message),
            PreparedObservation: null,
            Observation: null)));

    private static HttpReply Unknown(
        LaboratoryErrorCode code,
        NativeObservation? prepared)
    {
        var json = JsonContract.Serialize(new LaboratoryReply(
            LaboratoryOutcome.Unknown,
            new LaboratoryError(
                code,
                "Laboratory setup did not settle cleanly; keep the instance paused and discard it."),
            PreparedObservation: prepared,
            Observation: null));
        return new HttpReply(
            200,
            prepared is null ? json : SemanticText.Json(json, prepared.GameLanguage));
    }
}
