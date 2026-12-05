using System.Collections.Immutable;
using Sts2Mod.Core.Observation;

namespace Sts2Mod.Core.Developer;

public enum LaboratoryPile
{
    Deck,
    Hand,
    Draw,
    Discard,
    Exhaust,
}

public sealed record LaboratoryCardAdd(
    string Id,
    int Upgrades = 0,
    string? EnchantmentId = null,
    int EnchantmentAmount = 1,
    LaboratoryPile Pile = LaboratoryPile.Deck);

public sealed record LaboratoryCardMatch(
    string Id,
    int? Upgrades = null,
    int Count = 1,
    LaboratoryPile Pile = LaboratoryPile.Deck);

public sealed record LaboratoryCardState(
    string DefinitionId,
    bool Upgraded,
    string? EnchantmentId);

public sealed record LaboratoryPlayerState(
    int PlayerCount,
    int Hp,
    int MaxHp,
    int Gold,
    int PotionSlotCount,
    string? EncounterId,
    ObservationPhase Phase,
    ImmutableArray<LaboratoryCardState> Deck,
    ImmutableArray<string> Relics,
    ImmutableArray<string> Potions);

public enum LaboratoryOutcome
{
    Completed,
    Rejected,
    Unknown,
}

public enum LaboratoryErrorCode
{
    InvalidRecipe,
    Unsupported,
    NativeBusy,
    DevelopmentDisabled,
    NativeConflict,
    NativeIncomplete,
}

public sealed record LaboratoryError(LaboratoryErrorCode Code, string Message);

public sealed record LaboratoryReply(
    LaboratoryOutcome Status,
    LaboratoryError? Error,
    NativeObservation? PreparedObservation,
    NativeObservation? Observation);

/// <summary>
/// Unified developer-only laboratory recipe supporting both full scenario construction
/// and incremental post-reload state mutation (plus optional raw console commands).
/// </summary>
public sealed record LaboratoryScenario(
    string[]? Deck = null,
    string[]? Relics = null,
    string[]? Potions = null,
    LaboratoryCardAdd[]? AddCards = null,
    LaboratoryCardMatch[]? RemoveCards = null,
    LaboratoryCardMatch[]? UpgradeCards = null,
    string[]? AddRelics = null,
    string[]? RemoveRelics = null,
    string[]? AddPotions = null,
    string[]? RemovePotions = null,
    int? Hp = null,
    int? MaxHp = null,
    int? Gold = null,
    bool HealFull = false,
    string? Encounter = null,
    string[]? ConsoleCommands = null)
{
    public bool HasAnyOperation =>
        Deck is not null
        || Relics is not null
        || Potions is not null
        || (AddCards is { Length: > 0 })
        || (RemoveCards is { Length: > 0 })
        || (UpgradeCards is { Length: > 0 })
        || (AddRelics is { Length: > 0 })
        || (RemoveRelics is { Length: > 0 })
        || (AddPotions is { Length: > 0 })
        || (RemovePotions is { Length: > 0 })
        || Hp is not null
        || MaxHp is not null
        || Gold is not null
        || HealFull
        || Encounter is not null
        || (ConsoleCommands is { Length: > 0 });

    public bool UsesCombatPile =>
        (AddCards is not null && AddCards.Any(item => item.Pile != LaboratoryPile.Deck))
        || (RemoveCards is not null && RemoveCards.Any(item => item.Pile != LaboratoryPile.Deck))
        || (UpgradeCards is not null && UpgradeCards.Any(item => item.Pile != LaboratoryPile.Deck));

    public IEnumerable<string> ReferencedCardIds() =>
        (Deck ?? [])
            .Concat((AddCards ?? []).Select(item => item.Id))
            .Concat((RemoveCards ?? []).Select(item => item.Id))
            .Concat((UpgradeCards ?? []).Select(item => item.Id));

    public IEnumerable<string> ReferencedRelicIds() =>
        (Relics ?? []).Concat(AddRelics ?? []).Concat(RemoveRelics ?? []);

    public IEnumerable<string> ReferencedPotionIds() =>
        (Potions ?? []).Concat(AddPotions ?? []).Concat(RemovePotions ?? []);

    public IEnumerable<string> ReferencedEnchantmentIds() =>
        (AddCards ?? [])
            .Where(item => item.EnchantmentId is not null)
            .Select(item => item.EnchantmentId!);

    public void Validate()
    {
        if (!HasAnyOperation)
            throw new ArgumentException("Laboratory scenario requires at least one mutation, transition, or console command.");

        foreach (var add in AddCards ?? [])
        {
            if (add is null || !IsDefinitionId(add.Id, "CARD."))
                throw new ArgumentException("add_cards entries require a CARD.* definition ID.");
            if (add.Upgrades < 0)
                throw new ArgumentException("add_cards upgrades must be non-negative.");
            if (add.EnchantmentId is not null && !IsDefinitionId(add.EnchantmentId, "ENCHANTMENT."))
                throw new ArgumentException("add_cards enchantment_id must be an ENCHANTMENT.* definition ID.");
            if (add.EnchantmentAmount <= 0)
                throw new ArgumentException("add_cards enchantment_amount must be positive.");
        }

        foreach (var match in (RemoveCards ?? []).Concat(UpgradeCards ?? []))
        {
            if (match is null || !IsDefinitionId(match.Id, "CARD."))
                throw new ArgumentException("Card match entries require a CARD.* definition ID.");
            if (match.Count <= 0)
                throw new ArgumentException("Card match count must be positive.");
            if (match.Upgrades is < 0)
                throw new ArgumentException("Card match upgrades filter must be non-negative.");
        }

        if (Deck is not null)
        {
            if (Deck.Length == 0 || !Deck.All(id => IsDefinitionId(id, "CARD.")))
                throw new ArgumentException("Deck replacement requires a non-empty list of CARD.* definition IDs.");
            if ((AddCards is not null && AddCards.Any(item => item.Pile == LaboratoryPile.Deck))
                || (RemoveCards is not null && RemoveCards.Any(item => item.Pile == LaboratoryPile.Deck))
                || (UpgradeCards is not null && UpgradeCards.Any(item => item.Pile == LaboratoryPile.Deck)))
            {
                throw new ArgumentException("Cannot combine full deck replacement with incremental deck card mutations.");
            }
        }

        if (Relics is not null)
        {
            if (Relics.Distinct(StringComparer.Ordinal).Count() != Relics.Length
                || !Relics.All(id => IsDefinitionId(id, "RELIC.")))
            {
                throw new ArgumentException("Relic replacement requires distinct RELIC.* definition IDs.");
            }
            if ((AddRelics is { Length: > 0 }) || (RemoveRelics is { Length: > 0 }))
                throw new ArgumentException("Cannot combine full relic replacement with incremental relic mutations.");
        }

        if (Potions is not null)
        {
            if (!Potions.All(id => IsDefinitionId(id, "POTION.")))
                throw new ArgumentException("Potion replacement requires POTION.* definition IDs.");
            if ((AddPotions is { Length: > 0 }) || (RemovePotions is { Length: > 0 }))
                throw new ArgumentException("Cannot combine full potion replacement with incremental potion mutations.");
        }

        if (AddRelics is not null && (AddRelics.Distinct(StringComparer.Ordinal).Count() != AddRelics.Length
                                      || !AddRelics.All(id => IsDefinitionId(id, "RELIC."))))
        {
            throw new ArgumentException("add_relics requires distinct RELIC.* definition IDs.");
        }
        if (RemoveRelics is not null && !RemoveRelics.All(id => IsDefinitionId(id, "RELIC.")))
            throw new ArgumentException("remove_relics requires RELIC.* definition IDs.");

        if (AddPotions is not null && !AddPotions.All(id => IsDefinitionId(id, "POTION.")))
            throw new ArgumentException("add_potions requires POTION.* definition IDs.");
        if (RemovePotions is not null && !RemovePotions.All(id => IsDefinitionId(id, "POTION.")))
            throw new ArgumentException("remove_potions requires POTION.* definition IDs.");

        if (MaxHp is <= 0)
            throw new ArgumentException("max_hp must be positive.");
        if (Hp is <= 0)
            throw new ArgumentException("hp must be positive.");
        if (Hp is not null && HealFull)
            throw new ArgumentException("Cannot specify both hp and heal_full.");
        if (Gold is < 0)
            throw new ArgumentException("gold must be non-negative.");
        if (Encounter is not null && !IsDefinitionId(Encounter, "ENCOUNTER."))
            throw new ArgumentException("encounter must be an ENCOUNTER.* definition ID.");
        if (ConsoleCommands is not null && ConsoleCommands.Any(string.IsNullOrWhiteSpace))
            throw new ArgumentException("console_commands entries must be non-empty.");
    }

    public void ValidateAgainstState(LaboratoryPlayerState state)
    {
        if (state.PlayerCount != 1)
            throw new ArgumentException("Laboratory setup requires a single-player run.");
        if (state.Phase is not (ObservationPhase.Run or ObservationPhase.Combat))
            throw new ArgumentException("Laboratory setup requires an active Run or Combat phase.");
        if (Encounter is not null && state.Phase != ObservationPhase.Run)
            throw new ArgumentException("Transitioning to an encounter requires Run phase.");
        if (UsesCombatPile && state.Phase != ObservationPhase.Combat)
            throw new ArgumentException("Combat pile card mutations require Combat phase.");
        if (Potions is not null && Relics is null && AddRelics is null && Potions.Length > state.PotionSlotCount)
            throw new ArgumentException("Requested potions exceed available potion slots.");
        if (AddPotions is not null && Relics is null && AddRelics is null && AddPotions.Length > state.PotionSlotCount)
            throw new ArgumentException("Requested add_potions exceed available potion slots.");
        var effectiveMaxHp = MaxHp ?? state.MaxHp;
        if (Hp is not null && Relics is null && AddRelics is null && Hp > effectiveMaxHp)
            throw new ArgumentException("Requested hp exceeds effective max_hp.");
    }

    public static string EntryName(string modelId) => modelId[(modelId.IndexOf('.') + 1)..];

    private static readonly char[] InvalidIdChars = [' ', '\t', '\r', '\n', '.'];

    private static bool IsDefinitionId(string? id, string prefix) =>
        id is not null
        && id.StartsWith(prefix, StringComparison.Ordinal)
        && id.Length > prefix.Length
        && id.AsSpan(prefix.Length).IndexOfAny(InvalidIdChars) < 0;
}
