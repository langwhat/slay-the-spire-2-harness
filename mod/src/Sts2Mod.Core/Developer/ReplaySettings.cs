using System.Globalization;

namespace Sts2Mod.Core.Developer;

public enum HeadlessPresentation
{
    Normal,
    Instant,
}

/// <summary>
/// Headless presentation configuration, supporting both <c>STS2AGENT_PRESENTATION</c>
/// and the legacy replay-only <c>STS2AGENT_REPLAY_PRESENTATION</c> variable.
/// Instant presentation is strictly restricted to headless processes.
/// </summary>
public static class HeadlessPresentationSettings
{
    public static bool Parse(
        string? presentation,
        string? legacyReplayPresentation,
        bool headless,
        bool replay)
    {
        if (presentation is not null)
        {
            return presentation switch
            {
                "normal" => false,
                "instant" when headless => true,
                "instant" => throw new InvalidOperationException(
                    "Instant presentation is supported only for headless launches."),
                _ => throw new InvalidOperationException(
                    "Unsupported STS2AGENT_PRESENTATION value; choose normal or instant."),
            };
        }

        return ReplayPresentation.Parse(legacyReplayPresentation, headless, replay);
    }
}

/// <summary>
/// Instant presentation configuration for explicit headless replay launches.
/// </summary>
public static class ReplayPresentation
{
    public static bool Parse(string? value, bool headless, bool replay)
    {
        if (value is null)
            return false;
        if (value != "instant" || !headless || !replay)
            throw new InvalidOperationException("Instant replay presentation is supported only for explicit headless replay launches.");
        return true;
    }
}

public sealed class ReplayPresentationLifecycle(bool enabled)
{
    public bool Enabled { get; } = enabled;
    public bool Active { get; private set; }

    public bool Activate(Action activate)
    {
        if (!Enabled || Active)
            return false;
        activate();
        Active = true;
        return true;
    }
}

/// <summary>
/// Base time-scale multiplier for explicit headless replay launches, preserving relative HitStop scaling.
/// </summary>
public sealed record ReplayTimeScale(double BaseScale)
{
    public static ReplayTimeScale? Parse(string? value, bool headless, bool replay)
    {
        if (value is null)
            return null;
        if (!headless || !replay)
            throw new InvalidOperationException("Replay base time scale is supported only for explicit headless replay launches.");
        if (!double.TryParse(value, NumberStyles.Float, CultureInfo.InvariantCulture, out var scale)
            || !double.IsFinite(scale)
            || scale is < 1 or > 4)
        {
            throw new ArgumentOutOfRangeException(nameof(value), "Replay base time scale must be between 1 and 4.");
        }
        return new ReplayTimeScale(scale);
    }

    public float ApplyHitStop(float relativeScale) => (float)(BaseScale * relativeScale);
}
