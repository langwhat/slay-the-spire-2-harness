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
/// <c>GET /run/bootstrap</c> never touches Godot or game objects off-thread.
/// </summary>
internal static class RunBootstrapReader
{
    private static readonly FieldInfo? SaveStoreField =
        typeof(SaveManager).GetField("_saveStore", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly FieldInfo? SettingsManagerField =
        typeof(SaveManager).GetField("_settingsSaveManager", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly PropertyInfo? SettingsPathProperty =
        typeof(SettingsSaveManager).GetProperty("SettingsPath", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);

    private static string _latestJson = NoRunJson();

    internal static void Reset() =>
        Volatile.Write(ref _latestJson, NoRunJson());

    internal static string ReadJson() =>
        Volatile.Read(ref _latestJson);

    internal static void PublishCurrentFrame()
    {
        if (!ObservationHub.IsRunActive
            || !RunManager.Instance.IsInProgress
            || RunManager.Instance.IsCleaningUp)
        {
            Volatile.Write(ref _latestJson, NoRunJson());
            return;
        }

        var run = RunManager.Instance.DebugOnlyGetState();
        if (run is null
            || run.Players.Count != 1
            || string.IsNullOrWhiteSpace(run.Rng.StringSeed))
        {
            Volatile.Write(ref _latestJson, NoRunJson());
            return;
        }

        var player = run.Players[0];
        var saveManager = SaveManager.Instance;
        var profileFiles = ReadProfileFilePaths(saveManager);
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
            ExecutablePath: OS.GetExecutablePath(),
            ProfileFiles: profileFiles,
            SaveIdle: saveManager.CurrentRunSaveTask is not { IsCompleted: false },
            ActionQueueEmpty: RunManager.Instance.ActionQueueSet.IsEmpty,
            HasRunSave: saveManager.HasRunSave);

        Volatile.Write(ref _latestJson, JsonContract.Serialize<RunBootstrapReply>(new CompletedRunBootstrap(info)));
    }

    private static ProfileFilePaths ReadProfileFilePaths(SaveManager saveManager)
    {
        if (!saveManager.IsProfileInitialized
            || SaveStoreField?.GetValue(saveManager) is not ISaveStore store)
        {
            return new ProfileFilePaths(null, null, null, null);
        }

        var profileId = saveManager.CurrentProfileId;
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
}
