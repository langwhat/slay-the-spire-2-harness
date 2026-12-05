using System.Reflection;
using System.Runtime.CompilerServices;
using Godot;
using HarmonyLib;
using MegaCrit.Sts2.Core.Entities.RestSite;
using MegaCrit.Sts2.Core.Nodes.RestSite;
using MegaCrit.Sts2.Core.Nodes.Rooms;
using MegaCrit.Sts2.Core.Nodes.Screens.Map;
using MegaCrit.Sts2.Core.Nodes.Screens.Overlays;
using MegaCrit.Sts2.Core.Rooms;
using MegaCrit.Sts2.Core.Runs;
using Sts2Mod.Observation;

namespace Sts2Mod.Execution;

/// <summary>
/// Tracks async rest-site option execution and post-select UI refresh so multi-option rest sites
/// (such as Miniature Tent) do not report ready while Proceed is already enabled and remaining
/// option buttons are still fading out, running VFX, or being recreated.
/// </summary>
internal static class RestSiteInputProbe
{
    private static readonly FieldInfo? RoomExitingField =
        typeof(NRestSiteRoom).GetField("_roomExiting", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly FieldInfo? ChoicesContainerField =
        typeof(NRestSiteRoom).GetField("_choicesContainer", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly FieldInfo? ButtonExecutingOptionField =
        typeof(NRestSiteButton).GetField("_executingOption", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly FieldInfo? ButtonOptionField =
        typeof(NRestSiteButton).GetField("_option", BindingFlags.Instance | BindingFlags.NonPublic);

    private static readonly ConditionalWeakTable<NRestSiteRoom, Task> AfterSelectingTasks = new();
    private static readonly ConditionalWeakTable<NRestSiteRoom, Task> SelectOptionTasks = new();

    internal static void TrackAfterSelecting(NRestSiteRoom room, Task task) =>
        AfterSelectingTasks.AddOrUpdate(room, task);

    internal static void TrackSelectOption(NRestSiteRoom? room, Task task)
    {
        if (room is not null)
            SelectOptionTasks.AddOrUpdate(room, task);
    }

    public static bool HasNonMapOverlayOrSelection() =>
        CardSelectionInterceptor.GetPending() is not null
        || (NOverlayStack.Instance is { } overlays
            && GodotObject.IsInstanceValid(overlays)
            && overlays.Peek() is not null);

    public static bool IsRestSiteSettling(IRunState? run)
    {
        if (!TryInspectRestSite(
                run,
                out var roomExiting,
                out var hasIncompleteAfterSelectingTask,
                out var hasExecutingOption,
                out var hasMissingOrDisabledEnabledOption))
        {
            return false;
        }

        return IsRestSiteSettlingCore(
            HasNonMapOverlayOrSelection(),
            roomExiting,
            hasIncompleteAfterSelectingTask,
            hasExecutingOption,
            hasMissingOrDisabledEnabledOption);
    }

    public static bool IsMapTravelBlocked(IRunState? run)
    {
        if (!TryInspectRestSite(
                run,
                out var roomExiting,
                out var hasIncompleteAfterSelectingTask,
                out var hasExecutingOption,
                out var hasMissingOrDisabledEnabledOption))
        {
            return false;
        }

        return IsMapTravelBlockedCore(
            roomExiting,
            hasIncompleteAfterSelectingTask,
            hasExecutingOption,
            hasMissingOrDisabledEnabledOption);
    }

    private static bool TryInspectRestSite(
        IRunState? run,
        out bool roomExiting,
        out bool hasIncompleteAfterSelectingTask,
        out bool hasExecutingOption,
        out bool hasMissingOrDisabledEnabledOption)
    {
        roomExiting = false;
        hasIncompleteAfterSelectingTask = false;
        hasExecutingOption = false;
        hasMissingOrDisabledEnabledOption = false;

        if (run?.CurrentRoom is not RestSiteRoom)
            return false;

        var room = NRestSiteRoom.Instance;
        if (room is null || !GodotObject.IsInstanceValid(room) || !room.IsInsideTree())
            return false;

        roomExiting = RoomExitingField?.GetValue(room) is true;
        hasIncompleteAfterSelectingTask = AfterSelectingTasks.TryGetValue(room, out var afterTask)
                                          && !afterTask.IsCompleted;
        var hasIncompleteSelectOptionTask = SelectOptionTasks.TryGetValue(room, out var selectTask)
                                            && !selectTask.IsCompleted;

        var buttonSource = ChoicesContainerField?.GetValue(room) is Control choicesContainer
                           && GodotObject.IsInstanceValid(choicesContainer)
            ? choicesContainer.GetChildren().OfType<NRestSiteButton>()
            : NodeHierarchy.Descendants(room).OfType<NRestSiteButton>();

        var liveButtons = buttonSource
            .Where(button => GodotObject.IsInstanceValid(button) && !button.IsQueuedForDeletion())
            .ToArray();

        hasExecutingOption = hasIncompleteSelectOptionTask
                             || liveButtons.Any(button => ButtonExecutingOptionField?.GetValue(button) is true);

        hasMissingOrDisabledEnabledOption = !AreEnabledOptionsReadyCore(
            room.Options.Select(option =>
            {
                var button = liveButtons.FirstOrDefault(candidate =>
                    ReferenceEquals(ButtonOptionField?.GetValue(candidate) as RestSiteOption, option));
                return (
                    OptionEnabled: option.IsEnabled,
                    HasLiveButton: button is not null,
                    ButtonEnabled: button is { IsEnabled: true },
                    ButtonVisible: button is not null && button.IsVisibleInTree());
            }));
        return true;
    }

    internal static bool AreEnabledOptionsReadyCore(
        IEnumerable<(bool OptionEnabled, bool HasLiveButton, bool ButtonEnabled, bool ButtonVisible)> options)
    {
        foreach (var option in options)
        {
            if (!option.OptionEnabled)
                continue;
            if (!option.HasLiveButton || !option.ButtonEnabled || !option.ButtonVisible)
                return false;
        }
        return true;
    }

    internal static bool IsMapTravelBlockedCore(
        bool roomExiting,
        bool hasIncompleteAfterSelectingTask,
        bool hasExecutingOption,
        bool hasMissingOrDisabledEnabledOption) =>
        roomExiting
        || hasIncompleteAfterSelectingTask
        || hasExecutingOption
        || hasMissingOrDisabledEnabledOption;

    internal static bool IsRestSiteSettlingCore(
        bool hasNonMapOverlayOrSelection,
        bool roomExiting,
        bool hasIncompleteAfterSelectingTask,
        bool hasExecutingOption,
        bool hasMissingOrDisabledEnabledOption) =>
        !hasNonMapOverlayOrSelection
        && IsMapTravelBlockedCore(
            roomExiting,
            hasIncompleteAfterSelectingTask,
            hasExecutingOption,
            hasMissingOrDisabledEnabledOption);
}

[HarmonyPatch(typeof(NRestSiteRoom), "AfterSelectingOptionAsync")]
internal static class RestSiteRoomAfterSelectingPatch
{
    private static void Postfix(NRestSiteRoom __instance, Task __result) =>
        RestSiteInputProbe.TrackAfterSelecting(__instance, __result);
}

[HarmonyPatch(typeof(NRestSiteButton), "SelectOption")]
internal static class RestSiteButtonSelectOptionPatch
{
    private static void Postfix(Task __result) =>
        RestSiteInputProbe.TrackSelectOption(NRestSiteRoom.Instance, __result);
}
