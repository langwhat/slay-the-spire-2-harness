using System.Collections.Concurrent;
using System.Collections.Immutable;
using System.Text.Json;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;

namespace Sts2Mod.Core.Execution;

/// <summary>
/// Pile surface targeted by a viewer-only pile showcase request.
/// </summary>
public enum PileShowcasePile
{
    Draw,
    Discard,
    Exhaust,
    Deck,
}

/// <summary>
/// Terminal outcome reported by <c>POST /pile/present</c>.
/// </summary>
public enum PileShowcaseStatus
{
    Shown,
    Skipped,
    Aborted,
}

public sealed record PileShowcaseRequest(
    StepRoute ExpectedRoute,
    PileShowcasePile Pile,
    ImmutableArray<string> Cards);

public sealed record PileShowcaseReply(PileShowcaseStatus Status, int ShownCards);

public readonly record struct NormalizedViewportRect(
    double X,
    double Y,
    double Width,
    double Height);

public readonly record struct PileShowcaseCandidate(
    string StableId,
    int UpgradeLevel,
    bool HasEnchantment,
    int GridIndex);

public sealed record PendingPileShowcaseRequest(
    PileShowcaseRequest Request,
    long EnqueuedAt,
    TaskCompletionSource<HttpReply> Reply);

/// <summary>
/// Pure selection and viewport-rect normalization helpers for pile showcase presentation.
/// </summary>
public static class PileShowcaseSelector
{
    public static ImmutableArray<string> DeduplicateCardIds(IReadOnlyList<string> cardIds)
    {
        if (cardIds.Count == 0)
            return ImmutableArray<string>.Empty;

        var seen = new HashSet<string>(StringComparer.Ordinal);
        var builder = ImmutableArray.CreateBuilder<string>(cardIds.Count);
        for (var i = 0; i < cardIds.Count; i++)
        {
            var id = cardIds[i];
            if (string.IsNullOrWhiteSpace(id))
                continue;
            if (seen.Add(id))
                builder.Add(id);
        }
        return builder.ToImmutable();
    }

    /// <summary>
    /// Selects at most one representative grid index per deduplicated requested card ID,
    /// preserving request order and ranking duplicate copies by upgrade level descending,
    /// enchantment presence descending, and grid index ascending.
    /// </summary>
    public static ImmutableArray<int> SelectRepresentatives(
        IReadOnlyList<string> requestedCardIds,
        IReadOnlyList<PileShowcaseCandidate> candidates)
    {
        var uniqueIds = DeduplicateCardIds(requestedCardIds);
        if (uniqueIds.IsEmpty || candidates.Count == 0)
            return ImmutableArray<int>.Empty;

        var selected = ImmutableArray.CreateBuilder<int>(uniqueIds.Length);
        for (var i = 0; i < uniqueIds.Length; i++)
        {
            var targetId = uniqueIds[i];
            PileShowcaseCandidate? best = null;
            for (var j = 0; j < candidates.Count; j++)
            {
                var candidate = candidates[j];
                if (!string.Equals(candidate.StableId, targetId, StringComparison.Ordinal))
                    continue;
                if (best is null || IsBetterCandidate(candidate, best.Value))
                    best = candidate;
            }
            if (best is { } winner)
                selected.Add(winner.GridIndex);
        }
        return selected.ToImmutable();
    }

    /// <summary>
    /// Normalizes a window-space rectangle into clamped <c>[0, 1]</c> viewport proportions
    /// satisfying <c>width &gt; 0</c>, <c>height &gt; 0</c>, <c>x + width &lt;= 1</c>, and <c>y + height &lt;= 1</c>.
    /// </summary>
    public static NormalizedViewportRect? NormalizeViewportRect(
        double x,
        double y,
        double width,
        double height,
        double boundsWidth,
        double boundsHeight)
    {
        if (!double.IsFinite(x)
            || !double.IsFinite(y)
            || !double.IsFinite(width)
            || !double.IsFinite(height)
            || !double.IsFinite(boundsWidth)
            || !double.IsFinite(boundsHeight)
            || boundsWidth <= 0.0
            || boundsHeight <= 0.0
            || width <= 0.0
            || height <= 0.0)
        {
            return null;
        }

        var x0 = Math.Clamp(x / boundsWidth, 0.0, 1.0);
        var y0 = Math.Clamp(y / boundsHeight, 0.0, 1.0);
        var x1 = Math.Clamp((x + width) / boundsWidth, 0.0, 1.0);
        var y1 = Math.Clamp((y + height) / boundsHeight, 0.0, 1.0);
        var normWidth = Math.Min(x1 - x0, 1.0 - x0);
        var normHeight = Math.Min(y1 - y0, 1.0 - y0);
        if (normWidth <= 0.0 || normHeight <= 0.0)
            return null;

        return new NormalizedViewportRect(x0, y0, normWidth, normHeight);
    }

    private static bool IsBetterCandidate(PileShowcaseCandidate candidate, PileShowcaseCandidate currentBest)
    {
        if (candidate.UpgradeLevel != currentBest.UpgradeLevel)
            return candidate.UpgradeLevel > currentBest.UpgradeLevel;
        if (candidate.HasEnchantment != currentBest.HasEnchantment)
            return candidate.HasEnchantment;
        return candidate.GridIndex < currentBest.GridIndex;
    }
}

/// <summary>
/// Bounded deadline-aware queue for viewer pile showcase requests.
/// </summary>
public sealed class PileShowcaseQueue(
    TimeProvider? timeProvider = null,
    TimeSpan? queueLimit = null,
    int maxQueued = PileShowcaseQueue.DefaultMaxQueued)
{
    public const int DefaultMaxQueued = 8;
    private static readonly TimeSpan DefaultQueueLimit = TimeSpan.FromSeconds(2);

    private readonly TimeProvider _clock = timeProvider ?? TimeProvider.System;
    private readonly TimeSpan _queueLimit = queueLimit ?? DefaultQueueLimit;
    private readonly int _maxQueued = maxQueued > 0
        ? maxQueued
        : throw new ArgumentOutOfRangeException(nameof(maxQueued));
    private readonly ConcurrentQueue<PendingPileShowcaseRequest> _items = new();
    private int _count;

    public bool IsEmpty => Volatile.Read(ref _count) <= 0;

    public Task<HttpReply> Enqueue(PileShowcaseRequest request)
    {
        if (Interlocked.Increment(ref _count) > _maxQueued)
        {
            Interlocked.Decrement(ref _count);
            return Task.FromResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
        }

        var reply = new TaskCompletionSource<HttpReply>(TaskCreationOptions.RunContinuationsAsynchronously);
        _items.Enqueue(new(request, _clock.GetTimestamp(), reply));
        return reply.Task;
    }

    public bool TryDequeueValid(out PendingPileShowcaseRequest item)
    {
        while (_items.TryDequeue(out var candidate))
        {
            Interlocked.Decrement(ref _count);
            if (_clock.GetElapsedTime(candidate.EnqueuedAt) >= _queueLimit)
            {
                candidate.Reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                continue;
            }
            item = candidate;
            return true;
        }
        item = null!;
        return false;
    }

    public void DrainAll(PileShowcaseStatus status = PileShowcaseStatus.Skipped)
    {
        while (_items.TryDequeue(out var pending))
        {
            Interlocked.Decrement(ref _count);
            pending.Reply.TrySetResult(PileShowcaseTransport.ReplyJson(status));
        }
    }
}

/// <summary>
/// Strict JSON codec and validator for <c>POST /pile/present</c>.
/// </summary>
public sealed class PileShowcaseTransport(Func<PileShowcaseRequest, Task<HttpReply>> present)
{
    public const int MaxCards = 4;

    public Task<HttpReply> Present(string body)
    {
        try
        {
            var request = ParseRequest(body);
            return present(request);
        }
        catch (JsonException)
        {
            return Task.FromResult(new HttpReply(400, InvalidRequestReply.Json(
                "The request does not match the pile showcase contract.",
                "expected_route",
                "pile",
                "cards")));
        }
    }

    public static PileShowcaseRequest ParseRequest(string body)
    {
        JsonContract.EnsureNoDuplicateProperties(body);
        using var document = JsonDocument.Parse(body);
        var root = document.RootElement;
        JsonContract.RequireKeys(root, ["expected_route", "pile"], ["cards"]);
        var route = StepRoute.ParseJson(root.GetProperty("expected_route"));
        var pile = ParsePile(JsonContract.RequireText(root, "pile"));

        var cards = ImmutableArray<string>.Empty;
        if (root.TryGetProperty("cards", out var cardsElement))
        {
            if (cardsElement.ValueKind != JsonValueKind.Array)
                throw new JsonException("Expected 'cards' to be an array.");

            var length = cardsElement.GetArrayLength();
            if (length > MaxCards)
                throw new JsonException($"At most {MaxCards} cards may be requested.");

            if (length > 0)
            {
                var builder = ImmutableArray.CreateBuilder<string>(length);
                foreach (var item in cardsElement.EnumerateArray())
                {
                    var cardId = JsonContract.RequireNonempty(item);
                    if (string.IsNullOrWhiteSpace(cardId))
                        throw new JsonException("Card ID must not be whitespace.");
                    builder.Add(cardId);
                }
                cards = builder.MoveToImmutable();
            }
        }

        return new PileShowcaseRequest(route, pile, cards);
    }

    public static HttpReply ReplyJson(PileShowcaseStatus status, int shownCards = 0) =>
        new(200, JsonContract.Serialize(new PileShowcaseReply(status, shownCards)));

    private static PileShowcasePile ParsePile(string value) =>
        value switch
        {
            "draw" => PileShowcasePile.Draw,
            "discard" => PileShowcasePile.Discard,
            "exhaust" => PileShowcasePile.Exhaust,
            "deck" => PileShowcasePile.Deck,
            _ => throw new JsonException($"Unknown pile '{value}'."),
        };
}
