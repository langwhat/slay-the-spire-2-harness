using System.Text.Json.Serialization;

namespace Sts2Mod.Core.Observation;

/// <summary>
/// Read-only host-side profile paths exposed by <c>GET /run/bootstrap</c> for spawning
/// an isolated shadow worker; never included in model-facing <c>NativeObservation</c>.
/// </summary>
public sealed record ProfileFilePaths(
    string? SettingsPath,
    string? ProgressPath,
    string? PrefsPath,
    string? CurrentRunSavePath);

/// <summary>
/// Read-only run metadata captured on the game thread for shadow worker bootstrap and resync.
/// </summary>
public sealed record RunBootstrapInfo(
    string GameInstanceId,
    string RunId,
    string CanonicalSeed,
    string GameMode,
    bool IsCustomGame,
    string Character,
    int Ascension,
    int Act,
    int Floor,
    string ExecutablePath,
    ProfileFilePaths ProfileFiles,
    bool SaveIdle,
    bool ActionQueueEmpty,
    bool HasRunSave,
    int ProfileId = 1);

[JsonDerivedType(typeof(CompletedRunBootstrap))]
[JsonDerivedType(typeof(FailedRunBootstrap))]
public abstract record RunBootstrapReply(ReadOutcome Status);

public sealed record CompletedRunBootstrap(RunBootstrapInfo Bootstrap)
    : RunBootstrapReply(ReadOutcome.Completed);

public sealed record FailedRunBootstrap(ReadCause Error)
    : RunBootstrapReply(ReadOutcome.Failed);
