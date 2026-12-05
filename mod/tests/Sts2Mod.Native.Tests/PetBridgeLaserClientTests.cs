using System.Collections.Concurrent;
using System.Net;
using System.Net.Http;
using System.Text.Json;
using Sts2Mod.Core.Execution;
using Sts2Mod.Execution;
using Xunit;

namespace Sts2Mod.Native.Tests;

public sealed class PetBridgeLaserClientTests
{
    private sealed class CapturingHandler(Func<HttpRequestMessage, string, Task<HttpResponseMessage>> responder)
        : HttpMessageHandler
    {
        public static CapturingHandler FromSync(Func<HttpRequestMessage, string, HttpResponseMessage> syncResponder) =>
            new((request, body) => Task.FromResult(syncResponder(request, body)));

        public Uri? LastUri { get; private set; }
        public string? LastBody { get; private set; }

        protected override async Task<HttpResponseMessage> SendAsync(
            HttpRequestMessage request,
            CancellationToken cancellationToken)
        {
            LastUri = request.RequestUri;
            LastBody = request.Content is not null
                ? await request.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false)
                : null;
            return await responder(request, LastBody ?? "").ConfigureAwait(false);
        }
    }

    [Theory]
    [InlineData(null, "http://127.0.0.1:4173/guide/point")]
    [InlineData("", "http://127.0.0.1:4173/guide/point")]
    [InlineData("   ", "http://127.0.0.1:4173/guide/point")]
    [InlineData("http://127.0.0.1:4999", "http://127.0.0.1:4999/guide/point")]
    [InlineData("http://127.0.0.1:4999/", "http://127.0.0.1:4999/guide/point")]
    [InlineData("https://pet.local:8443///", "https://pet.local:8443/guide/point")]
    [InlineData("https://pet.example?key=v", "https://pet.example/guide/point")]
    [InlineData("https://pet.example/sub/path/?key=v#frag", "https://pet.example/sub/path/guide/point")]
    [InlineData("http://127.0.0.1:4173/?foo=bar#section", "http://127.0.0.1:4173/guide/point")]
    public void ResolvePointUri_HandlesDefaultsOverridesAndStripsQueryOrFragment(string? rawEnv, string expectedUri)
    {
        var resolved = PetBridgeLaserClient.ResolvePointUri(rawEnv);
        Assert.NotNull(resolved);
        Assert.Equal(expectedUri, resolved!.AbsoluteUri);
    }

    [Theory]
    [InlineData("off")]
    [InlineData("OFF")]
    [InlineData("  none  ")]
    [InlineData("None")]
    [InlineData("not-a-url")]
    [InlineData("ftp://127.0.0.1:4173")]
    public void ResolvePointUri_DisablesWhenOffNoneOrInvalid(string rawEnv)
    {
        Assert.Null(PetBridgeLaserClient.ResolvePointUri(rawEnv));
    }

    [Fact]
    public void Payloads_SerializeExpectedGuidePointAndClearJson()
    {
        var pointJson = PetBridgeLaserClient.SerializePointPayload(
            new NormalizedViewportRect(0.25, 0.5, 0.125, 0.25),
            1200);
        using var pointDoc = JsonDocument.Parse(pointJson);
        Assert.Equal(0.25, pointDoc.RootElement.GetProperty("x").GetDouble(), precision: 6);
        Assert.Equal(0.5, pointDoc.RootElement.GetProperty("y").GetDouble(), precision: 6);
        Assert.Equal(0.125, pointDoc.RootElement.GetProperty("width").GetDouble(), precision: 6);
        Assert.Equal(0.25, pointDoc.RootElement.GetProperty("height").GetDouble(), precision: 6);
        Assert.Equal(1200, pointDoc.RootElement.GetProperty("ms").GetInt32());

        Assert.Equal("""{"clear":true}""", PetBridgeLaserClient.SerializeClearPayload());
    }

    [Fact]
    public async Task SendPayloadAsync_PostsJsonAndSwallowsNetworkFailures()
    {
        var okHandler = CapturingHandler.FromSync((_, _) => new HttpResponseMessage(HttpStatusCode.OK));
        using var okHttp = new HttpClient(okHandler) { Timeout = PetBridgeLaserClient.DefaultTimeout };
        var okClient = new PetBridgeLaserClient(okHttp, new Uri("http://127.0.0.1:4173/guide/point"));

        var payload = PetBridgeLaserClient.SerializePointPayload(new NormalizedViewportRect(0.1, 0.2, 0.3, 0.4), 1200);
        await okClient.SendPayloadAsync(payload);

        Assert.Equal("http://127.0.0.1:4173/guide/point", okHandler.LastUri?.AbsoluteUri);
        Assert.Equal(payload, okHandler.LastBody);

        var failingHandler = CapturingHandler.FromSync((_, _) => throw new HttpRequestException("Connection refused"));
        using var failingHttp = new HttpClient(failingHandler) { Timeout = PetBridgeLaserClient.DefaultTimeout };
        var failingClient = new PetBridgeLaserClient(failingHttp, new Uri("http://127.0.0.1:4173/guide/point"));

        // Must never throw on network error.
        await failingClient.SendPayloadAsync(PetBridgeLaserClient.SerializeClearPayload());
        Assert.Equal("""{"clear":true}""", failingHandler.LastBody);

        await okClient.CompleteAndDrainAsync();
        await failingClient.CompleteAndDrainAsync();
    }

    [Fact]
    public async Task SendPointAndSendClear_PreserveStrictFifoOrdering()
    {
        var firstEntered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var releaseFirst = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var delivered = new ConcurrentQueue<string>();
        var callCount = 0;

        var handler = new CapturingHandler(async (_, body) =>
        {
            var index = Interlocked.Increment(ref callCount);
            if (index == 1)
            {
                firstEntered.TrySetResult();
                await releaseFirst.Task.ConfigureAwait(false);
            }
            delivered.Enqueue(body);
            return new HttpResponseMessage(HttpStatusCode.OK);
        });

        using var http = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(5) };
        var client = new PetBridgeLaserClient(http, new Uri("http://127.0.0.1:4173/guide/point"));

        var rect1 = new NormalizedViewportRect(0.1, 0.2, 0.15, 0.25);
        var rect2 = new NormalizedViewportRect(0.5, 0.4, 0.15, 0.25);
        client.SendPoint(rect1, 1200);
        client.SendClear();
        client.SendPoint(rect2, 1200);
        client.SendClear();

        await firstEntered.Task.WaitAsync(TimeSpan.FromSeconds(2));
        // Second message (clear) must not start while first message (point) is still in flight.
        await Task.Delay(30);
        Assert.Equal(1, Volatile.Read(ref callCount));

        releaseFirst.TrySetResult();
        await client.CompleteAndDrainAsync().WaitAsync(TimeSpan.FromSeconds(2));

        Assert.Equal(
            new[]
            {
                PetBridgeLaserClient.SerializePointPayload(rect1, 1200),
                PetBridgeLaserClient.SerializeClearPayload(),
                PetBridgeLaserClient.SerializePointPayload(rect2, 1200),
                PetBridgeLaserClient.SerializeClearPayload(),
            },
            delivered.ToArray());
    }
}
