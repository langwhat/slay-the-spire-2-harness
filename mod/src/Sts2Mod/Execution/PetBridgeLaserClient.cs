using System.Net.Http;
using System.Text;
using System.Threading.Channels;
using Sts2Mod.Core.Execution;
using Sts2Mod.Core.Transport;

namespace Sts2Mod.Execution;

/// <summary>
/// Strictly fire-and-forget FIFO HTTP client for pushing non-blocking card laser highlights to <c>gpt-pet</c>.
/// Never blocks the Godot main thread and swallows all network or serialization failures.
/// </summary>
internal sealed class PetBridgeLaserClient
{
    public const string EnvVarName = "PET_BRIDGE_URL";
    public const string DefaultBaseUrl = "http://127.0.0.1:4173";
    public const int DefaultPointDurationMs = 1200;
    public static readonly TimeSpan DefaultTimeout = TimeSpan.FromMilliseconds(500);
    private const int MaxQueuedMessages = 32;

    private sealed record GuidePointPayload(
        double X,
        double Y,
        double Width,
        double Height,
        int Ms);

    private sealed record GuideClearPayload(bool Clear);

    private static readonly string ClearPayloadJson = JsonContract.Serialize(new GuideClearPayload(true));

    private static readonly Lazy<PetBridgeLaserClient> LazyShared = new(static () =>
    {
        var client = new HttpClient { Timeout = DefaultTimeout };
        var pointUri = ResolvePointUri(Environment.GetEnvironmentVariable(EnvVarName));
        return new PetBridgeLaserClient(client, pointUri);
    });

    private readonly HttpClient _http;
    private readonly Uri? _pointUri;
    private readonly Channel<string>? _channel;
    private readonly Task? _worker;

    internal PetBridgeLaserClient(HttpClient http, Uri? pointUri)
    {
        _http = http;
        _pointUri = pointUri;
        if (_pointUri is not null)
        {
            _channel = Channel.CreateBounded<string>(new BoundedChannelOptions(MaxQueuedMessages)
            {
                SingleReader = true,
                SingleWriter = false,
                FullMode = BoundedChannelFullMode.DropOldest,
            });
            _worker = Task.Run(DrainLoopAsync);
        }
    }

    public static PetBridgeLaserClient Shared => LazyShared.Value;

    public bool IsEnabled => _pointUri is not null;

    public Uri? PointUri => _pointUri;

    /// <summary>
    /// Resolves the <c>POST /guide/point</c> target URI from <c>PET_BRIDGE_URL</c>.
    /// Unset or whitespace defaults to <c>http://127.0.0.1:4173/guide/point</c>;
    /// <c>off</c> or <c>none</c> (case-insensitive) disables laser requests.
    /// </summary>
    public static Uri? ResolvePointUri(string? rawEnvValue)
    {
        string baseUrl;
        if (string.IsNullOrWhiteSpace(rawEnvValue))
        {
            baseUrl = DefaultBaseUrl;
        }
        else
        {
            var trimmed = rawEnvValue.Trim();
            if (string.Equals(trimmed, "off", StringComparison.OrdinalIgnoreCase)
                || string.Equals(trimmed, "none", StringComparison.OrdinalIgnoreCase))
            {
                return null;
            }

            baseUrl = trimmed;
        }

        if (!Uri.TryCreate(baseUrl, UriKind.Absolute, out var baseUri))
            return null;

        if (!string.Equals(baseUri.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase)
            && !string.Equals(baseUri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase))
        {
            return null;
        }

        var builder = new UriBuilder(baseUri)
        {
            Query = string.Empty,
            Fragment = string.Empty,
        };
        var basePath = builder.Path.TrimEnd('/');
        builder.Path = $"{basePath}/guide/point";
        return builder.Uri;
    }

    public static string SerializePointPayload(NormalizedViewportRect rect, int durationMs = DefaultPointDurationMs) =>
        JsonContract.Serialize(new GuidePointPayload(rect.X, rect.Y, rect.Width, rect.Height, durationMs));

    public static string SerializeClearPayload() => ClearPayloadJson;

    public void SendPoint(NormalizedViewportRect rect, int durationMs = DefaultPointDurationMs)
    {
        if (_pointUri is null)
            return;

        string payload;
        try
        {
            payload = SerializePointPayload(rect, durationMs);
        }
        catch
        {
            return;
        }

        FireAndForget(payload);
    }

    public void SendClear()
    {
        if (_pointUri is null)
            return;

        FireAndForget(ClearPayloadJson);
    }

    internal async Task SendPayloadAsync(string payload)
    {
        if (_pointUri is null)
            return;

        try
        {
            using var content = new StringContent(payload, Encoding.UTF8, "application/json");
            using var response = await _http.PostAsync(_pointUri, content).ConfigureAwait(false);
        }
        catch
        {
            // Swallow all network, timeout, and cancellation errors so gameplay and showcase never stall.
        }
    }

    internal async Task CompleteAndDrainAsync()
    {
        _channel?.Writer.TryComplete();
        if (_worker is not null)
            await _worker.ConfigureAwait(false);
    }

    private void FireAndForget(string payload)
    {
        _channel?.Writer.TryWrite(payload);
    }

    private async Task DrainLoopAsync()
    {
        if (_channel is null)
            return;

        await foreach (var payload in _channel.Reader.ReadAllAsync().ConfigureAwait(false))
            await SendPayloadAsync(payload).ConfigureAwait(false);
    }
}
