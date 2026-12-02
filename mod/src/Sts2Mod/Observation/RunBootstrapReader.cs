using System.Reflection;
using Godot;
using MegaCrit.Sts2.Core.Runs;
using MegaCrit.Sts2.Core.Saves;
using MegaCrit.Sts2.Core.Saves.Managers;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;

namespace Sts2Mod.Observation;

/// <summary>
/// Captures a read-only <see cref="RunBootstrapReply"/> snapshot on the game thread so
/// <c>GET /run/bootstrap</c> never touches Godot or game objects off-thread, and contains
/// all capture failures so optional bootstrap metadata can never stall ordinary Mod input.
/// </summary>
internal static class RunBootstrapReader
{
    private static readonly FieldInfo? SaveStoreField =
        typeof(SaveManager).GetField("_saveStore", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly FieldInfo? SettingsManagerField =
        typeof(SaveManager).GetField("_settingsSaveManager", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly PropertyInfo? SettingsPathProperty =
        typeof(SettingsSaveManager).GetProperty("SettingsPath", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);

    private static readonly string NoRunSerialized = NoRunJson();
    private static readonly string UnavailableSerialized = UnavailableJson();

    private static string? _cachedExecutablePath;
    private static RunBootstrapInfo? _lastPublished;
    private static bool _loggedFailure;
    private static string _latestJson = NoRunSerialized;

    internal static void Reset()
    {
        _lastPublished = null;
        _loggedFailure = false;
        Volatile.Write(ref _latestJson, NoRunSerialized);
    }

    internal static string ReadJson() =>
        Volatile.Read(ref _latestJson);

    internal static void PublishCurrentFrame()
    {
        try
        {
            if (!ObservationHub.IsRunActive
                || !RunManager.Instance.IsInProgress
                || RunManager.Instance.IsCleaningUp)
            {
                if (_lastPublished is not null || !ReferenceEquals(_latestJson, NoRunSerialized))
                {
                    _lastPublished = null;
                    Volatile.Write(ref _latestJson, NoRunSerialized);
                }
                return;
            }

            var run = RunManager.Instance.DebugOnlyGetState();
            if (run is null
                || run.Players.Count != 1
                || string.IsNullOrWhiteSpace(run.Rng.StringSeed))
            {
                if (_lastPublished is not null || !ReferenceEquals(_latestJson, NoRunSerialized))
                {
                    _lastPublished = null;
                    Volatile.Write(ref _latestJson, NoRunSerialized);
                }
                return;
            }

            var player = run.Players[0];
            var saveManager = SaveManager.Instance;
            var profileId = saveManager.IsProfileInitialized ? Math.Max(1, saveManager.CurrentProfileId) : 1;
            var profileFiles = ReadProfileFilePaths(saveManager, profileId);
            var saveTask = saveManager.CurrentRunSaveTask;
            // Failed or cancelled saves are never reported as clean idle saves.
            var saveIdle = saveTask is null || saveTask.IsCompletedSuccessfully;
            var executablePath = _cachedExecutablePath ??= OS.GetExecutablePath();

            var info = new RunBootstrapInfo(
                GameInstanceId: ObservationHub.GameInstanceId,
                RunId: $"run-{ObservationHub.CurrentRunInstanceId}",
                CanonicalSeed: run.Rng.StringSeed,
                GameMode: run.GameMode.ToString().ToLowerInvariant(),
                IsCustomGame: run.IsCustomGame,
                Character: player.Character.Id.Entry,
                Ascension: run.AscensionLevel,
                Act: run.CurrentActIndex + 1,
                Floor: run.TotalFloor,
                ExecutablePath: executablePath,
                ProfileFiles: profileFiles,
                SaveIdle: saveIdle,
                ActionQueueEmpty: RunManager.Instance.ActionQueueSet.IsEmpty,
                HasRunSave: saveManager.HasRunSave,
                ProfileId: profileId);

            _loggedFailure = false;
            if (info == _lastPublished)
                return;

            _lastPublished = info;
            Volatile.Write(
                ref _latestJson,
                JsonContract.Serialize<RunBootstrapReply>(new CompletedRunBootstrap(info)));
        }
        catch (Exception error)
        {
            _lastPublished = null;
            Volatile.Write(ref _latestJson, UnavailableSerialized);
            if (!_loggedFailure)
            {
                _loggedFailure = true;
                GD.PrintErr($"[sts2agent] Optional run bootstrap capture failed: {error.Message}");
            }
        }
    }

    private static ProfileFilePaths ReadProfileFilePaths(SaveManager saveManager, int profileId)
    {
        if (!saveManager.IsProfileInitialized
            || SaveStoreField?.GetValue(saveManager) is not ISaveStore store)
        {
            return new ProfileFilePaths(null, null, null, null);
        }

        var settingsKey = SettingsManagerField?.GetValue(saveManager) is SettingsSaveManager settingsManager
            && SettingsPathProperty?.GetValue(settingsManager) is string resolvedSettingsKey
            && !string.IsNullOrWhiteSpace(resolvedSettingsKey)
            ? resolvedSettingsKey
            : SettingsSaveManager.settingsSaveFileName;

        var settingsPath = ResolvePath(store, settingsKey);
        var progressPath = ResolvePath(store, ProgressSaveManager.GetProgressPathForProfile(profileId, null));
        var prefsPath = ResolvePath(store, PrefsSaveManager.GetPrefsPath(profileId, null));
        var currentRunPath = ResolvePath(
            store,
            RunSaveManager.GetRunSavePath(profileId, RunSaveManager.runSaveFileName, null));
        return new ProfileFilePaths(settingsPath, progressPath, prefsPath, currentRunPath);
    }

    private static string? ResolvePath(ISaveStore store, string? key)
    {
        if (string.IsNullOrWhiteSpace(key))
            return null;
        try
        {
            var full = store.GetFullPath(key);
            if (string.IsNullOrWhiteSpace(full))
                return null;
            return ProjectSettings.GlobalizePath(full);
        }
        catch
        {
            return null;
        }
    }

    private static string NoRunJson() =>
        JsonContract.Serialize<RunBootstrapReply>(
            new FailedRunBootstrap(new ReadCause(NativeReadError.NoRun, "No active run is available for bootstrap.")));

    private static string UnavailableJson() =>
        JsonContract.Serialize<RunBootstrapReply>(
            new FailedRunBootstrap(new ReadCause(NativeReadError.ReadUnavailable, "Run bootstrap metadata is temporarily unavailable.")));
}
