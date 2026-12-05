using System.Text.Json;
using Sts2Mod.Core.Execution;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;
using Xunit;

namespace Sts2Mod.Core.Tests;

public sealed class PileShowcaseContractTests
{
    private sealed class ManualTimeProvider : TimeProvider
    {
        private long _ticks;

        public override long TimestampFrequency => TimeSpan.TicksPerSecond;

        public override long GetTimestamp() => _ticks;

        public void Advance(TimeSpan delta) => _ticks += delta.Ticks;
    }

    private const string ValidRouteJson =
        """{"game_instance_id":"g1","run_id":"run-1","node_id":"node-2","owner":"combat"}""";

    [Theory]
    [InlineData("draw", PileShowcasePile.Draw)]
    [InlineData("discard", PileShowcasePile.Discard)]
    [InlineData("exhaust", PileShowcasePile.Exhaust)]
    [InlineData("deck", PileShowcasePile.Deck)]
    public void ParseRequest_AcceptsAllFourPilesAndOptionalCards(string wirePile, PileShowcasePile expectedPile)
    {
        var json = $$"""{"expected_route":{{ValidRouteJson}},"pile":"{{wirePile}}"}""";
        var request = PileShowcaseTransport.ParseRequest(json);

        Assert.Equal("g1", request.ExpectedRoute.GameInstanceId);
        Assert.Equal("run-1", request.ExpectedRoute.RunId);
        Assert.Equal("node-2", request.ExpectedRoute.NodeId);
        Assert.Equal(ObservationOwner.Combat, request.ExpectedRoute.Owner);
        Assert.Equal(expectedPile, request.Pile);
        Assert.Empty(request.Cards);
    }

    [Fact]
    public void ParseRequest_AcceptsZeroToFourCardsAndPreservesOrder()
    {
        var emptyCards = PileShowcaseTransport.ParseRequest(
            $$"""{"expected_route":{{ValidRouteJson}},"pile":"deck","cards":[]}""");
        Assert.Empty(emptyCards.Cards);

        var fourCards = PileShowcaseTransport.ParseRequest(
            $$"""{"expected_route":{{ValidRouteJson}},"pile":"draw","cards":["CARD.CLAW","CARD.ALL_FOR_ONE","CARD.SEEK","CARD.CLAW"]}""");
        Assert.Equal<string>(["CARD.CLAW", "CARD.ALL_FOR_ONE", "CARD.SEEK", "CARD.CLAW"], fourCards.Cards);
    }

    [Fact]
    public async Task Transport_SerializesReplyAndDispatchesParsedRequest()
    {
        PileShowcaseRequest? captured = null;
        var transport = new PileShowcaseTransport(request =>
        {
            captured = request;
            return Task.FromResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Shown, 2));
        });

        var reply = await transport.Present(
            $$"""{"expected_route":{{ValidRouteJson}},"pile":"draw","cards":["CARD.CLAW","CARD.ALL_FOR_ONE"]}""");

        Assert.NotNull(captured);
        Assert.Equal(PileShowcasePile.Draw, captured!.Pile);
        Assert.Equal<string>(["CARD.CLAW", "CARD.ALL_FOR_ONE"], captured.Cards);
        Assert.Equal(200, reply.StatusCode);
        Assert.Equal("""{"status":"shown","shown_cards":2}""", reply.Json);
    }

    [Theory]
    [InlineData(PileShowcaseStatus.Shown, 3, """{"status":"shown","shown_cards":3}""")]
    [InlineData(PileShowcaseStatus.Skipped, 0, """{"status":"skipped","shown_cards":0}""")]
    [InlineData(PileShowcaseStatus.Aborted, 1, """{"status":"aborted","shown_cards":1}""")]
    public void ReplyJson_FormatsSnakeCaseStatusAndShownCards(
        PileShowcaseStatus status,
        int shownCards,
        string expectedJson)
    {
        var reply = PileShowcaseTransport.ReplyJson(status, shownCards);
        Assert.Equal(200, reply.StatusCode);
        Assert.Equal(expectedJson, reply.Json);
    }

    [Theory]
    [InlineData("{")]
    [InlineData("{}")]
    [InlineData("""{"expected_route":{"game_instance_id":"g1","run_id":"r1","node_id":"n1","owner":"combat"},"pile":"hand"}""")]
    [InlineData("""{"expected_route":{"game_instance_id":"g1","run_id":"r1","node_id":"n1","owner":"combat"},"pile":"draw","extra":true}""")]
    [InlineData("""{"expected_route":{"game_instance_id":"g1","run_id":"r1","node_id":"n1","owner":"combat"},"pile":"draw","cards":null}""")]
    [InlineData("""{"expected_route":{"game_instance_id":"g1","run_id":"r1","node_id":"n1","owner":"combat"},"pile":"draw","cards":"CARD.CLAW"}""")]
    [InlineData("""{"expected_route":{"game_instance_id":"g1","run_id":"r1","node_id":"n1","owner":"combat"},"pile":"draw","cards":[""]}""")]
    [InlineData("""{"expected_route":{"game_instance_id":"g1","run_id":"r1","node_id":"n1","owner":"combat"},"pile":"draw","cards":["   "]}""")]
    [InlineData("""{"expected_route":{"game_instance_id":"g1","run_id":"r1","node_id":"n1","owner":"combat"},"pile":"draw","cards":["CARD.A","CARD.B","CARD.C","CARD.D","CARD.E"]}""")]
    [InlineData("""{"expected_route":{"run_id":"r1","node_id":"n1","owner":"combat"},"pile":"draw"}""")]
    [InlineData("""{"expected_route":{"game_instance_id":"g1","run_id":"r1","node_id":"n1","owner":"combat"},"pile":"draw","pile":"discard"}""")]
    public async Task Transport_RejectsInvalidRequestsWithHttp400(string invalidBody)
    {
        var invoked = false;
        var transport = new PileShowcaseTransport(_ =>
        {
            invoked = true;
            return Task.FromResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Shown));
        });

        var reply = await transport.Present(invalidBody);

        Assert.False(invoked);
        Assert.Equal(400, reply.StatusCode);
        using var doc = JsonDocument.Parse(reply.Json);
        Assert.Equal("rejected", doc.RootElement.GetProperty("status").GetString());
        Assert.Equal("invalid_request", doc.RootElement.GetProperty("error").GetProperty("code").GetString());
    }

    [Fact]
    public void Selector_DeduplicatesPreservingFirstOccurrenceOrder()
    {
        var unique = PileShowcaseSelector.DeduplicateCardIds(
            ["CARD.CLAW", "CARD.SEEK", "CARD.CLAW", " ", "", "CARD.ALL_FOR_ONE", "CARD.SEEK"]);

        Assert.Equal<string>(["CARD.CLAW", "CARD.SEEK", "CARD.ALL_FOR_ONE"], unique);
    }

    [Fact]
    public void Selector_RanksRepresentativesByUpgradeThenEnchantmentThenGridIndex()
    {
        var candidates = new PileShowcaseCandidate[]
        {
            new("CARD.STRIKE", UpgradeLevel: 0, HasEnchantment: false, GridIndex: 0),
            new("CARD.STRIKE", UpgradeLevel: 0, HasEnchantment: true, GridIndex: 1),
            new("CARD.STRIKE", UpgradeLevel: 1, HasEnchantment: false, GridIndex: 2),
            new("CARD.STRIKE", UpgradeLevel: 1, HasEnchantment: true, GridIndex: 3),
            new("CARD.STRIKE", UpgradeLevel: 1, HasEnchantment: true, GridIndex: 4),
            new("CARD.DEFEND", UpgradeLevel: 0, HasEnchantment: false, GridIndex: 5),
            new("CARD.DEFEND", UpgradeLevel: 0, HasEnchantment: true, GridIndex: 6),
            new("CARD.CLAW", UpgradeLevel: 0, HasEnchantment: false, GridIndex: 7),
            new("CARD.CLAW", UpgradeLevel: 0, HasEnchantment: false, GridIndex: 8),
        };

        var selected = PileShowcaseSelector.SelectRepresentatives(
            ["CARD.DEFEND", "CARD.MISSING", "CARD.STRIKE", "CARD.CLAW", "CARD.STRIKE"],
            candidates);

        // DEFEND -> enchanted index 6; MISSING -> omitted; STRIKE -> upgraded+enchanted earliest index 3;
        // CLAW -> tie broken by lowest GridIndex 7; duplicate STRIKE deduplicated.
        Assert.Equal<int>([6, 3, 7], selected);
    }

    [Fact]
    public void Selector_HigherUpgradeBeatsEnchantedUnupgradedCopy()
    {
        var candidates = new PileShowcaseCandidate[]
        {
            new("CARD.BASH", UpgradeLevel: 0, HasEnchantment: true, GridIndex: 0),
            new("CARD.BASH", UpgradeLevel: 2, HasEnchantment: false, GridIndex: 5),
            new("CARD.BASH", UpgradeLevel: 1, HasEnchantment: true, GridIndex: 2),
        };

        var selected = PileShowcaseSelector.SelectRepresentatives(["CARD.BASH"], candidates);
        Assert.Equal<int>([5], selected);
    }

    [Fact]
    public void NormalizeViewportRect_ComputesExactAndClampedProportions()
    {
        var interior = PileShowcaseSelector.NormalizeViewportRect(192, 108, 384, 540, 1920, 1080);
        Assert.NotNull(interior);
        Assert.Equal(0.1, interior!.Value.X, precision: 6);
        Assert.Equal(0.1, interior.Value.Y, precision: 6);
        Assert.Equal(0.2, interior.Value.Width, precision: 6);
        Assert.Equal(0.5, interior.Value.Height, precision: 6);

        // Partially overflowing top-left and bottom-right gets clamped inside [0, 1].
        var clamped = PileShowcaseSelector.NormalizeViewportRect(-50, 800, 300, 400, 1000, 1000);
        Assert.NotNull(clamped);
        Assert.Equal(0.0, clamped!.Value.X, precision: 6);
        Assert.Equal(0.8, clamped.Value.Y, precision: 6);
        Assert.Equal(0.25, clamped.Value.Width, precision: 6);
        Assert.Equal(0.2, clamped.Value.Height, precision: 6);
        Assert.True(clamped.Value.X + clamped.Value.Width <= 1.0);
        Assert.True(clamped.Value.Y + clamped.Value.Height <= 1.0);
    }

    [Theory]
    [InlineData(-200, 0, 100, 100, 1000, 1000)]
    [InlineData(1100, 0, 100, 100, 1000, 1000)]
    [InlineData(10, 10, 0, 100, 1000, 1000)]
    [InlineData(10, 10, 100, -5, 1000, 1000)]
    [InlineData(10, 10, 100, 100, 0, 1000)]
    [InlineData(double.NaN, 10, 100, 100, 1000, 1000)]
    [InlineData(10, double.PositiveInfinity, 100, 100, 1000, 1000)]
    public void NormalizeViewportRect_RejectsDegenerateOrOutOfBoundsInputs(
        double x,
        double y,
        double width,
        double height,
        double boundsWidth,
        double boundsHeight)
    {
        Assert.Null(PileShowcaseSelector.NormalizeViewportRect(x, y, width, height, boundsWidth, boundsHeight));
    }

    [Fact]
    public async Task Queue_ExpiresStaleItemsEnforcesMaxBoundAndDrainsAll()
    {
        var clock = new ManualTimeProvider();
        var queue = new PileShowcaseQueue(clock, TimeSpan.FromSeconds(2), maxQueued: 2);
        var route = new StepRoute("g1", "run-1", "node-1", ObservationOwner.Combat);

        var staleTask = queue.Enqueue(new PileShowcaseRequest(route, PileShowcasePile.Draw, []));
        clock.Advance(TimeSpan.FromSeconds(3));

        var freshTask = queue.Enqueue(new PileShowcaseRequest(route, PileShowcasePile.Discard, ["CARD.CLAW"]));
        // Queue currently holds 2 items (stale + fresh); a 3rd overflows immediately as Skipped.
        var overflowReply = await queue.Enqueue(new PileShowcaseRequest(route, PileShowcasePile.Exhaust, []));
        Assert.Equal("""{"status":"skipped","shown_cards":0}""", overflowReply.Json);

        Assert.True(queue.TryDequeueValid(out var dequeued));
        Assert.Equal(PileShowcasePile.Discard, dequeued.Request.Pile);

        var staleReply = await staleTask;
        Assert.Equal("""{"status":"skipped","shown_cards":0}""", staleReply.Json);

        dequeued.Reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Shown, 1));
        Assert.Equal("""{"status":"shown","shown_cards":1}""", (await freshTask).Json);

        var drainedTask = queue.Enqueue(new PileShowcaseRequest(route, PileShowcasePile.Deck, []));
        queue.DrainAll();
        Assert.Equal("""{"status":"skipped","shown_cards":0}""", (await drainedTask).Json);
        Assert.False(queue.TryDequeueValid(out _));
    }
}
