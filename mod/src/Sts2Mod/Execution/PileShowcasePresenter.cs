using Godot;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.ControllerInput;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Entities.Players;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Nodes;
using MegaCrit.Sts2.Core.Nodes.Cards;
using MegaCrit.Sts2.Core.Nodes.Cards.Holders;
using MegaCrit.Sts2.Core.Nodes.Combat;
using MegaCrit.Sts2.Core.Nodes.CommonUi;
using MegaCrit.Sts2.Core.Nodes.HoverTips;
using MegaCrit.Sts2.Core.Nodes.Screens;
using MegaCrit.Sts2.Core.Nodes.Screens.Capstones;
using MegaCrit.Sts2.Core.Nodes.Screens.CardSelection;
using MegaCrit.Sts2.Core.Nodes.Screens.Map;
using MegaCrit.Sts2.Core.Nodes.Screens.Overlays;
using MegaCrit.Sts2.Core.Runs;
using Sts2Mod.Core.Control;
using Sts2Mod.Core.Execution;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;
using Sts2Mod.Observation;
using Sts2Mod.Ui;

namespace Sts2Mod.Execution;

/// <summary>
/// Frame-driven viewer presentation state machine for <c>POST /pile/present</c>.
/// Opens native pile/deck screens, highlights specific cards with native focus hover and
/// non-blocking <c>gpt-pet</c> laser coordinates, and guarantees idempotent cleanup on any interruption.
/// </summary>
internal sealed class PileShowcasePresenter
{
    private const int MinInitFrames = 2;
    private const double OpenSettleSeconds = 0.18;
    private const double ScrollTweenSeconds = 0.16;
    private const double SingleCardHoverHoldSeconds = 0.70;
    private const double TwoCardHoverHoldSeconds = 0.50;
    private const double MultiCardHoverHoldSeconds = 0.38;
    private const double InterCardGapSeconds = 0.05;
    private const double BrowseScrollSeconds = 0.55;
    private const double BrowseTotalSeconds = 1.50;
    private const double CloseSettleSeconds = 0.18;
    private const double OverlayRestoreMaxWaitSeconds = 1.0;
    private const double HardTimeoutSeconds = 8.0;
    private const int LaserTtlPaddingMs = 350;
    private const float ScrollSnapEpsilon = 2.0f;

    private static double HoverHoldSecondsFor(int cardCount) => cardCount switch
    {
        <= 1 => SingleCardHoverHoldSeconds,
        2 => TwoCardHoverHoldSeconds,
        _ => MultiCardHoverHoldSeconds,
    };

    private static int LaserDurationMsFor(int cardCount) =>
        (int)Math.Ceiling(HoverHoldSecondsFor(cardCount) * 1000.0) + LaserTtlPaddingMs;

    private enum ShowcasePhase
    {
        WaitOpenSettle,
        ScrollToCard,
        AllocateAndWaitFrame,
        WaitHoverTransformFrame,
        HoverHold,
        InterCardGap,
        BrowseScroll,
        BrowseHold,
        WaitCloseSettle,
    }

    private sealed class ActiveShowcase(
        PileShowcaseRequest request,
        StepLocation expectedLocation,
        bool isCombatContext,
        TaskCompletionSource<HttpReply> reply,
        ICapstoneScreen ownedScreen,
        Node ownedScreenNode,
        IOverlayScreen? overlayBeforeOpen,
        double startedAtSec)
    {
        public readonly PileShowcaseRequest Request = request;
        public readonly StepLocation ExpectedLocation = expectedLocation;
        public readonly bool IsCombatContext = isCombatContext;
        public readonly TaskCompletionSource<HttpReply> Reply = reply;
        public readonly IOverlayScreen? OverlayBeforeOpen = overlayBeforeOpen;
        public readonly double StartedAtSec = startedAtSec;

        public ICapstoneScreen? OwnedScreen = ownedScreen;
        public Node? OwnedScreenNode = ownedScreenNode;
        public NCardGrid? Grid;
        public NCardHolder? HoveredHolder;
        public ShowcasePhase Phase = ShowcasePhase.WaitOpenSettle;
        public double PhaseStartedAtSec = startedAtSec;
        public double? OpenSettleTimerStartedAtSec;
        public int OpenFrames;
        public int AllocateWaitFrames;
        public List<CardModel> TargetCards = [];
        public List<int> TargetIndices = [];
        public int CurrentCardCursor;
        public float ScrollStartY;
        public float ScrollTargetY;
        public double BrowseStartedAtSec;
        public int ShownCards;
        public PileShowcaseStatus FinalStatus = PileShowcaseStatus.Shown;
    }

    private readonly AgentControlState _control;
    private readonly object _inputAdmission;
    private readonly Func<bool> _isBusyExternal;
    private readonly PetBridgeLaserClient _laserClient;
    private readonly PileShowcaseQueue _queue = new();
    private readonly ManualResetEventSlim _idleEvent = new(initialState: true);
    private volatile bool _starting;
    private volatile bool _cancelRequested;
    private volatile ActiveShowcase? _active;

    public PileShowcasePresenter(
        AgentControlState control,
        object inputAdmission,
        Func<bool> isBusyExternal,
        PetBridgeLaserClient? laserClient = null)
    {
        _control = control;
        _inputAdmission = inputAdmission;
        _isBusyExternal = isBusyExternal;
        _laserClient = laserClient ?? PetBridgeLaserClient.Shared;
        Transport = new PileShowcaseTransport(SubmitAsync);
    }

    public PileShowcaseTransport Transport { get; }

    public bool IsBusy => _starting || _active is not null;

    public bool HasQueued => !_queue.IsEmpty;

    public void RequestCancel()
    {
        _queue.DrainAll(PileShowcaseStatus.Skipped);
        if (IsBusy)
            _cancelRequested = true;
    }

    public bool WaitUntilIdle(TimeSpan timeout) => _idleEvent.Wait(timeout);

    public void Advance(StepLocation location, NativeInputReadiness readiness)
    {
        if (_active is { } active)
        {
            AdvanceActive(active, location);
            return;
        }

        while (_queue.TryDequeueValid(out var pending))
        {
            if (TryStart(pending, location, readiness))
                return;
        }
    }

    public void OnCombatEnded()
    {
        if (_active is { IsCombatContext: true })
            AbortAndCleanup();
        _queue.DrainAll(PileShowcaseStatus.Skipped);
    }

    public void ResetForRunBoundary()
    {
        AbortAndCleanup();
        _queue.DrainAll(PileShowcaseStatus.Skipped);
    }

    public void AbortAndCleanup()
    {
        var active = _active;
        if (active is null)
            return;

        try
        {
            CloseAndCleanupResources(active);
        }
        finally
        {
            _active = null;
            _cancelRequested = false;
            _idleEvent.Set();
        }

        active.Reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Aborted, active.ShownCards));
    }

    private Task<HttpReply> SubmitAsync(PileShowcaseRequest request)
    {
        if (!ViewerPacing.IsInteractiveGui)
            return Task.FromResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));

        return _queue.Enqueue(request);
    }

    private bool TryStart(PendingPileShowcaseRequest pending, StepLocation location, NativeInputReadiness readiness)
    {
        var request = pending.Request;
        var reply = pending.Reply;
        try
        {
            if (!ViewerPacing.IsInteractiveGui || !_control.IsRunning)
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            var expected = request.ExpectedRoute;
            var expectedLocation = new StepLocation(
                expected.GameInstanceId,
                expected.RunId,
                expected.NodeId,
                expected.Owner);
            if (location != expectedLocation)
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            if (_active is not null
                || _starting
                || _isBusyExternal()
                || readiness != NativeInputReadiness.Ready)
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            if (Engine.GetMainLoop() is not SceneTree tree || tree.Paused)
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            if (!RunManager.Instance.IsInProgress
                || RunManager.Instance.IsCleaningUp
                || RunManager.Instance.DebugOnlyGetState() is not { } run
                || run.Players.Count != 1)
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            if (NCapstoneContainer.Instance is not { } capstone
                || !GodotObject.IsInstanceValid(capstone)
                || capstone.InUse)
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            if (HasBlockingModalOrInspectScreen() || HasActiveCardSelection())
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            var player = run.Players[0];
            var isCombatContext = request.Pile != PileShowcasePile.Deck
                                  || expected.Owner == ObservationOwner.Combat
                                  || CombatManager.Instance.IsInProgress;
            if (!TryResolveTargetPile(request, run, player, isCombatContext, out var targetPile))
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            if (targetPile is null || targetPile.IsEmpty || targetPile.Cards.Count == 0)
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            if (!request.Cards.IsEmpty && !PileContainsAnyRequestedCard(targetPile, request.Cards))
            {
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }

            var overlayBeforeOpen = NOverlayStack.Instance is { } overlays && GodotObject.IsInstanceValid(overlays)
                ? overlays.Peek()
                : null;
            var screenBeforeOpen = capstone.CurrentCapstoneScreen;

            lock (_inputAdmission)
            {
                if (!_control.IsRunning || _active is not null || _starting || _isBusyExternal())
                {
                    reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                    return false;
                }

                _cancelRequested = false;
                _starting = true;
                _idleEvent.Reset();
            }

            var started = false;
            try
            {
                ICapstoneScreen? opened;
                try
                {
                    opened = OpenNativePileScreen(request.Pile, targetPile, player);
                }
                catch (Exception openError)
                {
                    GD.PrintErr($"[sts2agent] Pile showcase open failed: {openError.Message}");
                    TryCloseLeakedCapstone(capstone, screenBeforeOpen);
                    reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                    return false;
                }

                if (opened is null
                    || opened is not Node openedNode
                    || !GodotObject.IsInstanceValid(openedNode)
                    || !ReferenceEquals(capstone.CurrentCapstoneScreen, opened))
                {
                    TryCloseLeakedCapstone(capstone, screenBeforeOpen);
                    reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                    return false;
                }

                var now = NowSeconds();
                _active = new ActiveShowcase(
                    request,
                    expectedLocation,
                    isCombatContext,
                    reply,
                    opened,
                    openedNode,
                    overlayBeforeOpen,
                    now);
                started = true;
                return true;
            }
            catch (Exception error)
            {
                GD.PrintErr($"[sts2agent] Pile showcase start skipped: {error.Message}");
                TryCloseLeakedCapstone(capstone, screenBeforeOpen);
                reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
                return false;
            }
            finally
            {
                _starting = false;
                if (!started)
                {
                    _cancelRequested = false;
                    _idleEvent.Set();
                }
            }
        }
        catch (Exception error)
        {
            GD.PrintErr($"[sts2agent] Pile showcase start skipped: {error.Message}");
            reply.TrySetResult(PileShowcaseTransport.ReplyJson(PileShowcaseStatus.Skipped));
            return false;
        }
    }

    private void AdvanceActive(ActiveShowcase active, StepLocation location)
    {
        try
        {
            var now = NowSeconds();
            if (ShouldAbort(active, location, now))
            {
                AbortAndCleanup();
                return;
            }

            switch (active.Phase)
            {
                case ShowcasePhase.WaitOpenSettle:
                    AdvanceWaitOpenSettle(active, now);
                    break;
                case ShowcasePhase.ScrollToCard:
                    AdvanceScrollToCard(active, now);
                    break;
                case ShowcasePhase.AllocateAndWaitFrame:
                    AdvanceAllocateAndWaitFrame(active, now);
                    break;
                case ShowcasePhase.WaitHoverTransformFrame:
                    AdvanceWaitHoverTransformFrame(active, now);
                    break;
                case ShowcasePhase.HoverHold:
                    AdvanceHoverHold(active, now);
                    break;
                case ShowcasePhase.InterCardGap:
                    AdvanceInterCardGap(active, now);
                    break;
                case ShowcasePhase.BrowseScroll:
                    AdvanceBrowseScroll(active, now);
                    break;
                case ShowcasePhase.BrowseHold:
                    AdvanceBrowseHold(active, now);
                    break;
                case ShowcasePhase.WaitCloseSettle:
                    AdvanceWaitCloseSettle(active, now);
                    break;
            }
        }
        catch (Exception error)
        {
            GD.PrintErr($"[sts2agent] Pile showcase aborted due to error: {error.Message}");
            AbortAndCleanup();
        }
    }

    private bool ShouldAbort(ActiveShowcase active, StepLocation location, double now)
    {
        if (_cancelRequested)
            return true;
        if (now - active.StartedAtSec >= HardTimeoutSeconds)
            return true;
        if (Engine.GetMainLoop() is not SceneTree tree || tree.Paused)
            return true;
        if (!RunManager.Instance.IsInProgress || RunManager.Instance.IsCleaningUp)
            return true;
        if (!_control.IsRunning)
            return true;
        if (location != active.ExpectedLocation)
            return true;
        if (active.IsCombatContext && (!CombatManager.Instance.IsInProgress || CombatManager.Instance.IsOverOrEnding))
            return true;

        if (active.Phase == ShowcasePhase.WaitCloseSettle)
            return false;

        if (active.OwnedScreen is null
            || active.OwnedScreenNode is null
            || !GodotObject.IsInstanceValid(active.OwnedScreenNode)
            || !active.OwnedScreenNode.IsInsideTree())
        {
            return true;
        }

        if (NCapstoneContainer.Instance is not { } capstone
            || !GodotObject.IsInstanceValid(capstone)
            || !ReferenceEquals(capstone.CurrentCapstoneScreen, active.OwnedScreen))
        {
            return true;
        }

        if (HasBlockingModalOrInspectScreen())
            return true;

        return false;
    }

    private void AdvanceWaitOpenSettle(ActiveShowcase active, double now)
    {
        active.OpenFrames++;
        if (active.OpenFrames < MinInitFrames)
            return;

        if (active.OpenSettleTimerStartedAtSec is null)
        {
            active.OpenSettleTimerStartedAtSec = now;
            return;
        }

        if (now - active.OpenSettleTimerStartedAtSec.Value < OpenSettleSeconds)
            return;

        var grid = ResolveCardGrid(active.OwnedScreenNode);
        if (grid is null || !GodotObject.IsInstanceValid(grid))
        {
            BeginClose(active, PileShowcaseStatus.Aborted, now);
            return;
        }

        active.Grid = grid;
        var sortedCards = grid.SortedCards;
        if (sortedCards is null || sortedCards.Count == 0)
        {
            BeginClose(active, PileShowcaseStatus.Skipped, now);
            return;
        }

        if (active.Request.Cards.IsEmpty)
        {
            BeginBrowseMode(active, grid, now);
            return;
        }

        var candidates = new PileShowcaseCandidate[sortedCards.Count];
        for (var i = 0; i < sortedCards.Count; i++)
        {
            var card = sortedCards[i];
            candidates[i] = new PileShowcaseCandidate(
                card.Id.ToString(),
                card.CurrentUpgradeLevel,
                card.Enchantment is not null,
                i);
        }

        var selectedIndices = PileShowcaseSelector.SelectRepresentatives(active.Request.Cards, candidates);
        if (selectedIndices.IsEmpty)
        {
            BeginClose(active, PileShowcaseStatus.Skipped, now);
            return;
        }

        active.TargetCards.Clear();
        active.TargetIndices.Clear();
        for (var i = 0; i < selectedIndices.Length; i++)
        {
            var index = selectedIndices[i];
            if (index >= 0 && index < sortedCards.Count)
            {
                active.TargetCards.Add(sortedCards[index]);
                active.TargetIndices.Add(index);
            }
        }

        if (active.TargetCards.Count == 0)
        {
            BeginClose(active, PileShowcaseStatus.Skipped, now);
            return;
        }

        active.CurrentCardCursor = 0;
        StartNextCardTarget(active, now);
    }

    private void BeginBrowseMode(ActiveShowcase active, NCardGrid grid, double now)
    {
        active.BrowseStartedAtSec = now;
        var (top, bottom) = ReadScrollLimits(grid);
        var minY = MathF.Min(top, bottom);
        var maxY = MathF.Max(top, bottom);
        var currentY = ReadCurrentScrollY(grid, top);
        var span = maxY - minY;

        if (span > ScrollSnapEpsilon)
        {
            var scrollStep = MathF.Min(span, MathF.Max(grid.Size.Y * 0.9f, span * 0.65f));
            var targetY = Math.Clamp(currentY - scrollStep, minY, maxY);
            if (MathF.Abs(targetY - currentY) > ScrollSnapEpsilon)
            {
                active.ScrollStartY = currentY;
                active.ScrollTargetY = targetY;
                active.Phase = ShowcasePhase.BrowseScroll;
                active.PhaseStartedAtSec = now;
                return;
            }
        }

        active.Phase = ShowcasePhase.BrowseHold;
        active.PhaseStartedAtSec = now;
    }

    private void AdvanceBrowseScroll(ActiveShowcase active, double now)
    {
        var grid = active.Grid;
        if (grid is null || !GodotObject.IsInstanceValid(grid))
        {
            BeginClose(active, PileShowcaseStatus.Aborted, now);
            return;
        }

        var t = Math.Clamp((now - active.PhaseStartedAtSec) / BrowseScrollSeconds, 0.0, 1.0);
        var eased = EaseInOutCubic(t);
        var y = Mathf.Lerp(active.ScrollStartY, active.ScrollTargetY, (float)eased);
        ApplyScrollPosition(grid, y);

        if (t >= 1.0)
        {
            active.Phase = ShowcasePhase.BrowseHold;
            active.PhaseStartedAtSec = now;
        }
    }

    private void AdvanceBrowseHold(ActiveShowcase active, double now)
    {
        if (now - active.BrowseStartedAtSec >= BrowseTotalSeconds)
            BeginClose(active, PileShowcaseStatus.Shown, now);
    }

    private void StartNextCardTarget(ActiveShowcase active, double now)
    {
        var grid = active.Grid;
        if (grid is null || !GodotObject.IsInstanceValid(grid))
        {
            BeginClose(active, PileShowcaseStatus.Aborted, now);
            return;
        }

        if (active.CurrentCardCursor >= active.TargetCards.Count)
        {
            var status = active.ShownCards > 0 ? PileShowcaseStatus.Shown : PileShowcaseStatus.Skipped;
            BeginClose(active, status, now);
            return;
        }

        var targetCard = active.TargetCards[active.CurrentCardCursor];
        var gridIndex = FindCurrentGridIndex(grid, targetCard, active.TargetIndices[active.CurrentCardCursor]);
        if (gridIndex < 0)
        {
            active.CurrentCardCursor++;
            StartNextCardTarget(active, now);
            return;
        }

        var destination = ComputeCenteredScrollY(grid, gridIndex);
        var (top, _) = ReadScrollLimits(grid);
        var currentY = ReadCurrentScrollY(grid, top);
        active.ScrollStartY = currentY;
        active.ScrollTargetY = destination;
        active.AllocateWaitFrames = 0;

        if (MathF.Abs(currentY - destination) > ScrollSnapEpsilon)
        {
            // Clear any active laser before scrolling so it never lingers on stale coordinates.
            _laserClient.SendClear();
            active.Phase = ShowcasePhase.ScrollToCard;
            active.PhaseStartedAtSec = now;
        }
        else
        {
            ApplyScrollPosition(grid, destination);
            AllocateHolderForCard(grid, targetCard);
            active.Phase = ShowcasePhase.AllocateAndWaitFrame;
            active.PhaseStartedAtSec = now;
        }
    }

    private void AdvanceScrollToCard(ActiveShowcase active, double now)
    {
        var grid = active.Grid;
        if (grid is null || !GodotObject.IsInstanceValid(grid))
        {
            BeginClose(active, PileShowcaseStatus.Aborted, now);
            return;
        }

        var t = Math.Clamp((now - active.PhaseStartedAtSec) / ScrollTweenSeconds, 0.0, 1.0);
        var eased = EaseInOutCubic(t);
        var y = Mathf.Lerp(active.ScrollStartY, active.ScrollTargetY, (float)eased);
        ApplyScrollPosition(grid, y);

        if (t >= 1.0)
        {
            ApplyScrollPosition(grid, active.ScrollTargetY);
            AllocateHolderForCard(grid, active.TargetCards[active.CurrentCardCursor]);
            active.AllocateWaitFrames = 0;
            active.Phase = ShowcasePhase.AllocateAndWaitFrame;
            active.PhaseStartedAtSec = now;
        }
    }

    private void AdvanceAllocateAndWaitFrame(ActiveShowcase active, double now)
    {
        var grid = active.Grid;
        if (grid is null || !GodotObject.IsInstanceValid(grid))
        {
            BeginClose(active, PileShowcaseStatus.Aborted, now);
            return;
        }

        var targetCard = active.TargetCards[active.CurrentCardCursor];
        if (grid.GetCardHolder(targetCard) is null)
        {
            AllocateHolderForCard(grid, targetCard);
            if (active.AllocateWaitFrames == 0)
            {
                active.AllocateWaitFrames = 1;
                return;
            }
        }

        active.AllocateWaitFrames++;
        if (active.AllocateWaitFrames < 1)
            return;

        var holder = grid.GetCardHolder(targetCard);
        if (holder is null
            || !GodotObject.IsInstanceValid(holder)
            || !holder.IsInsideTree()
            || !ReferenceEquals(holder.CardModel, targetCard))
        {
            active.CurrentCardCursor++;
            StartNextCardTarget(active, now);
            return;
        }

        active.HoveredHolder = holder;
        holder.EmitSignal(Control.SignalName.FocusEntered);
        if (holder.Hitbox is { } hitbox && GodotObject.IsInstanceValid(hitbox))
            hitbox.ForceUpdateTransform();

        active.Phase = ShowcasePhase.WaitHoverTransformFrame;
        active.PhaseStartedAtSec = now;
    }

    private void AdvanceWaitHoverTransformFrame(ActiveShowcase active, double now)
    {
        var targetCard = active.TargetCards[active.CurrentCardCursor];
        var holder = active.HoveredHolder;
        if (holder is null
            || !GodotObject.IsInstanceValid(holder)
            || !holder.IsInsideTree()
            || !ReferenceEquals(holder.CardModel, targetCard))
        {
            ClearHoverSafely(active);
            active.CurrentCardCursor++;
            StartNextCardTarget(active, now);
            return;
        }

        if (TryComputeCardViewportRect(holder) is { } viewportRect)
            _laserClient.SendPoint(viewportRect, LaserDurationMsFor(active.TargetCards.Count));

        active.ShownCards++;
        active.Phase = ShowcasePhase.HoverHold;
        active.PhaseStartedAtSec = now;
    }

    private void AdvanceHoverHold(ActiveShowcase active, double now)
    {
        var targetCard = active.TargetCards[active.CurrentCardCursor];
        var holder = active.HoveredHolder;
        if (holder is null
            || !GodotObject.IsInstanceValid(holder)
            || !holder.IsInsideTree()
            || !ReferenceEquals(holder.CardModel, targetCard))
        {
            ClearHoverSafely(active);
            _laserClient.SendClear();
            active.CurrentCardCursor++;
            if (active.CurrentCardCursor < active.TargetCards.Count)
            {
                active.Phase = ShowcasePhase.InterCardGap;
                active.PhaseStartedAtSec = now;
                return;
            }

            var status = active.ShownCards > 0 ? PileShowcaseStatus.Shown : PileShowcaseStatus.Skipped;
            BeginClose(active, status, now);
            return;
        }

        if (now - active.PhaseStartedAtSec < HoverHoldSecondsFor(active.TargetCards.Count))
            return;

        ClearHoverSafely(active);
        active.CurrentCardCursor++;

        if (active.CurrentCardCursor < active.TargetCards.Count)
        {
            if (NextTargetNeedsScroll(active))
            {
                _laserClient.SendClear();
                active.Phase = ShowcasePhase.InterCardGap;
                active.PhaseStartedAtSec = now;
            }
            else
            {
                // Same-screen switch: skip clear/gap so gpt-pet sweeps the beam directly to the next card.
                StartNextCardTarget(active, now);
            }
            return;
        }

        _laserClient.SendClear();
        BeginClose(active, PileShowcaseStatus.Shown, now);
    }

    private static bool NextTargetNeedsScroll(ActiveShowcase active)
    {
        var grid = active.Grid;
        if (grid is null || !GodotObject.IsInstanceValid(grid) || active.CurrentCardCursor >= active.TargetCards.Count)
            return true;

        var targetCard = active.TargetCards[active.CurrentCardCursor];
        var gridIndex = FindCurrentGridIndex(grid, targetCard, active.TargetIndices[active.CurrentCardCursor]);
        if (gridIndex < 0)
            return true;

        var destination = ComputeCenteredScrollY(grid, gridIndex);
        var (top, _) = ReadScrollLimits(grid);
        var currentY = ReadCurrentScrollY(grid, top);
        return MathF.Abs(currentY - destination) > ScrollSnapEpsilon;
    }

    private void AdvanceInterCardGap(ActiveShowcase active, double now)
    {
        if (now - active.PhaseStartedAtSec < InterCardGapSeconds)
            return;

        StartNextCardTarget(active, now);
    }

    private void BeginClose(ActiveShowcase active, PileShowcaseStatus finalStatus, double now)
    {
        var closedCleanly = CloseAndCleanupResources(active);
        active.FinalStatus = closedCleanly ? finalStatus : PileShowcaseStatus.Aborted;
        active.Phase = ShowcasePhase.WaitCloseSettle;
        active.PhaseStartedAtSec = now;
    }

    private void AdvanceWaitCloseSettle(ActiveShowcase active, double now)
    {
        var elapsed = now - active.PhaseStartedAtSec;
        if (elapsed < CloseSettleSeconds)
            return;

        var overlayRestored = IsOverlayVisibilityRestored(active.OverlayBeforeOpen);
        if (!overlayRestored && elapsed < OverlayRestoreMaxWaitSeconds)
            return;

        if (!overlayRestored && active.FinalStatus == PileShowcaseStatus.Shown)
            active.FinalStatus = PileShowcaseStatus.Aborted;

        if (active.OwnedScreen is not null && !CloseAndCleanupResources(active))
            active.FinalStatus = PileShowcaseStatus.Aborted;

        _active = null;
        _cancelRequested = false;
        _idleEvent.Set();
        active.Reply.TrySetResult(PileShowcaseTransport.ReplyJson(active.FinalStatus, active.ShownCards));
    }

    private bool CloseAndCleanupResources(ActiveShowcase active)
    {
        try
        {
            ClearHoverSafely(active);
        }
        catch
        {
            // Ignore cleanup errors on already-freed Godot nodes.
        }

        try
        {
            _laserClient.SendClear();
        }
        catch
        {
            // Ignore fire-and-forget laser cleanup errors.
        }

        active.Grid = null;
        var ownedScreen = active.OwnedScreen;
        if (ownedScreen is null)
            return true;

        var closed = TryCloseOwnedCapstone(ownedScreen);
        if (closed)
        {
            active.OwnedScreen = null;
            active.OwnedScreenNode = null;
        }

        return closed;
    }

    private static void TryCloseLeakedCapstone(NCapstoneContainer capstone, ICapstoneScreen? screenBeforeOpen)
    {
        if (!GodotObject.IsInstanceValid(capstone))
            return;

        var current = capstone.CurrentCapstoneScreen;
        if (current is not null && !ReferenceEquals(current, screenBeforeOpen))
            TryCloseOwnedCapstone(current);
    }

    private static bool TryCloseOwnedCapstone(ICapstoneScreen ownedScreen)
    {
        try
        {
            if (NCapstoneContainer.Instance is not { } capstone
                || !GodotObject.IsInstanceValid(capstone)
                || !ReferenceEquals(capstone.CurrentCapstoneScreen, ownedScreen))
            {
                return true;
            }

            capstone.Close();
            return !GodotObject.IsInstanceValid(capstone)
                   || !ReferenceEquals(capstone.CurrentCapstoneScreen, ownedScreen);
        }
        catch (Exception error)
        {
            GD.PrintErr($"[sts2agent] Failed to close owned pile capstone screen: {error.Message}");
            return false;
        }
    }

    private static void ClearHoverSafely(ActiveShowcase active)
    {
        var holder = active.HoveredHolder;
        active.HoveredHolder = null;
        if (holder is not null && GodotObject.IsInstanceValid(holder) && holder.IsInsideTree())
            holder.EmitSignal(Control.SignalName.FocusExited);
        NHoverTipSet.Clear();
    }

    private static bool HasBlockingModalOrInspectScreen()
    {
        if (NModalContainer.Instance is { OpenModal: not null } modals && GodotObject.IsInstanceValid(modals))
            return true;

        if (NGame.Instance is { } game && GodotObject.IsInstanceValid(game))
        {
            if (game.InspectCardScreen is { Visible: true } inspectCard && GodotObject.IsInstanceValid(inspectCard))
                return true;
            if (game.InspectRelicScreen is { Visible: true } inspectRelic && GodotObject.IsInstanceValid(inspectRelic))
                return true;
        }

        return false;
    }

    private static bool HasActiveCardSelection()
    {
        if (CardSelectionInterceptor.GetPending() is not null)
            return true;

        if (NOverlayStack.Instance is { } overlays && GodotObject.IsInstanceValid(overlays))
        {
            var top = overlays.Peek();
            if (top is NCardGridSelectionScreen
                or NChooseACardSelectionScreen
                or NChooseABundleSelectionScreen
                or NCardRewardSelectionScreen)
            {
                return true;
            }
        }

        return false;
    }

    private static bool TryResolveTargetPile(
        PileShowcaseRequest request,
        IRunState run,
        Player player,
        bool isCombatContext,
        out CardPile? targetPile)
    {
        targetPile = null;

        if (HasActiveCardSelection())
            return false;

        if (isCombatContext)
        {
            if (request.Pile != PileShowcasePile.Deck && request.ExpectedRoute.Owner != ObservationOwner.Combat)
                return false;
            if (!CombatManager.Instance.IsInProgress || CombatManager.Instance.IsOverOrEnding)
                return false;
            if (NMapScreen.Instance is { IsOpen: true } map && GodotObject.IsInstanceValid(map))
                return false;
            if (NPlayerHand.Instance is { } hand
                && GodotObject.IsInstanceValid(hand)
                && (hand.InCardPlay || hand.CurrentMode != NPlayerHand.Mode.Play))
            {
                return false;
            }

            var combat = CombatManager.Instance.DebugOnlyGetState();
            if (!CombatInputProbe.IsCombatInputReady(player, combat))
                return false;

            if (player.PlayerCombatState is not { } pcs)
                return false;

            targetPile = request.Pile switch
            {
                PileShowcasePile.Draw => pcs.DrawPile,
                PileShowcasePile.Discard => pcs.DiscardPile,
                PileShowcasePile.Exhaust => pcs.ExhaustPile,
                PileShowcasePile.Deck => player.Deck,
                _ => null,
            };
            return targetPile is not null;
        }

        if (request.Pile != PileShowcasePile.Deck)
            return false;
        if (RunManager.Instance.IsChangingRooms
            || !CombatInputProbe.IsRunInputActionIdle()
            || ShopInputProbe.IsShopSettling(run)
            || RestSiteInputProbe.IsRestSiteSettling(run))
        {
            return false;
        }

        targetPile = player.Deck;
        return targetPile is not null;
    }

    private static bool PileContainsAnyRequestedCard(CardPile pile, IReadOnlyList<string> requestedCardIds)
    {
        var cards = pile.Cards;
        for (var i = 0; i < cards.Count; i++)
        {
            var cardId = cards[i].Id.ToString();
            for (var j = 0; j < requestedCardIds.Count; j++)
            {
                if (string.Equals(cardId, requestedCardIds[j], StringComparison.Ordinal))
                    return true;
            }
        }
        return false;
    }

    private static ICapstoneScreen? OpenNativePileScreen(PileShowcasePile pileKind, CardPile pile, Player player)
    {
        return pileKind switch
        {
            PileShowcasePile.Draw => NCardPileScreen.ShowScreen(pile, [MegaInput.viewDrawPile]),
            PileShowcasePile.Discard => NCardPileScreen.ShowScreen(pile, [MegaInput.viewDiscardPile]),
            PileShowcasePile.Exhaust => NCardPileScreen.ShowScreen(pile, [MegaInput.viewExhaustPileAndTabRight]),
            PileShowcasePile.Deck => NDeckViewScreen.ShowScreen(player),
            _ => null,
        };
    }

    private static NCardGrid? ResolveCardGrid(Node? screenNode)
    {
        if (screenNode is null || !GodotObject.IsInstanceValid(screenNode))
            return null;

        return screenNode.GetNodeOrNull<NCardGrid>("CardGrid")
               ?? screenNode.GetNodeOrNull<NCardGrid>("%CardGrid")
               ?? NodeHierarchy.Descendants(screenNode).OfType<NCardGrid>().FirstOrDefault();
    }

    private static (float Top, float Bottom) ReadScrollLimits(NCardGrid grid)
    {
        var top = grid.Get(NCardGrid.PropertyName.ScrollLimitTop).AsSingle();
        var bottom = grid.Get(NCardGrid.PropertyName.ScrollLimitBottom).AsSingle();
        return (top, bottom);
    }

    private static float ReadCurrentScrollY(NCardGrid grid, float fallbackY)
    {
        if (grid.Get(NCardGrid.PropertyName._scrollContainer).AsGodotObject() is Control scrollContainer
            && GodotObject.IsInstanceValid(scrollContainer))
        {
            return scrollContainer.Position.Y;
        }
        return fallbackY;
    }

    private static float ComputeCenteredScrollY(NCardGrid grid, int gridIndex)
    {
        var columns = Math.Max(1, grid.Get(NCardGrid.PropertyName.Columns).AsInt32());
        var cardSize = grid.Get(NCardGrid.PropertyName._cardSize).AsVector2();
        var (top, bottom) = ReadScrollLimits(grid);
        var rowCenter = grid.YOffset + 80f + cardSize.Y * 0.5f + (gridIndex / columns) * (cardSize.Y + 40f);
        return Math.Clamp(grid.Size.Y * 0.5f - rowCenter, MathF.Min(top, bottom), MathF.Max(top, bottom));
    }

    private static void ApplyScrollPosition(NCardGrid grid, float scrollY)
    {
        grid.SetScrollPosition(scrollY);
        grid.Call(NCardGrid.MethodName.AllocateCardHolders);
    }

    private static void AllocateHolderForCard(NCardGrid grid, CardModel targetCard)
    {
        var columns = Math.Max(1, grid.Get(NCardGrid.PropertyName.Columns).AsInt32());
        var cardCount = grid.SortedCards?.Count ?? 0;
        var totalRows = Math.Max(1, (cardCount + columns - 1) / columns);
        var maxSteps = Math.Max(16, totalRows);
        for (var step = 0; step < maxSteps && grid.GetCardHolder(targetCard) is null; step++)
            grid.Call(NCardGrid.MethodName.AllocateCardHolders);
    }

    private static int FindCurrentGridIndex(NCardGrid grid, CardModel targetCard, int fallbackIndex)
    {
        var sorted = grid.SortedCards;
        if (sorted is null || sorted.Count == 0)
            return -1;

        for (var i = 0; i < sorted.Count; i++)
        {
            if (ReferenceEquals(sorted[i], targetCard))
                return i;
        }

        return fallbackIndex >= 0 && fallbackIndex < sorted.Count ? fallbackIndex : -1;
    }

    private static bool IsOverlayVisibilityRestored(IOverlayScreen? overlayBeforeOpen)
    {
        if (overlayBeforeOpen is null)
            return true;

        var overlays = NOverlayStack.Instance;
        if (overlays is null || !GodotObject.IsInstanceValid(overlays))
            return true;

        var currentTop = overlays.Peek();
        if (!ReferenceEquals(currentTop, overlayBeforeOpen))
            return true;

        if (NMapScreen.Instance is { IsOpen: true } map && GodotObject.IsInstanceValid(map))
            return true;

        if (overlayBeforeOpen is CanvasItem canvasItem && GodotObject.IsInstanceValid(canvasItem))
            return canvasItem.IsVisibleInTree();

        return true;
    }

    private static NormalizedViewportRect? TryComputeCardViewportRect(NCardHolder holder)
    {
        if (!GodotObject.IsInstanceValid(holder) || !holder.IsInsideTree())
            return null;

        var viewport = holder.GetViewport();
        if (viewport is null || !GodotObject.IsInstanceValid(viewport))
            return null;

        Rect2 canvasRect;
        var hitbox = holder.Hitbox;
        if (hitbox is not null
            && GodotObject.IsInstanceValid(hitbox)
            && hitbox.IsInsideTree()
            && hitbox.Size.X > 0f
            && hitbox.Size.Y > 0f)
        {
            hitbox.ForceUpdateTransform();
            canvasRect = hitbox.GetGlobalTransformWithCanvas() * new Rect2(Vector2.Zero, hitbox.Size);
        }
        else
        {
            holder.ForceUpdateTransform();
            var fallbackSize = NCard.defaultSize;
            canvasRect = holder.GetGlobalTransformWithCanvas() * new Rect2(-fallbackSize * 0.5f, fallbackSize);
        }

        var visible = viewport.GetVisibleRect();
        if (visible.Size.X <= 0f || visible.Size.Y <= 0f || !canvasRect.Intersects(visible))
            return null;

        var clippedCanvas = canvasRect.Intersection(visible);
        Rect2 windowRect;
        Vector2 boundsSize;
        var window = viewport.GetWindow();
        if (window is not null
            && GodotObject.IsInstanceValid(window)
            && window.Size.X > 0
            && window.Size.Y > 0)
        {
            windowRect = viewport.GetFinalTransform() * clippedCanvas;
            boundsSize = new Vector2(window.Size.X, window.Size.Y);
        }
        else
        {
            windowRect = new Rect2(clippedCanvas.Position - visible.Position, clippedCanvas.Size);
            boundsSize = visible.Size;
        }

        return PileShowcaseSelector.NormalizeViewportRect(
            windowRect.Position.X,
            windowRect.Position.Y,
            windowRect.Size.X,
            windowRect.Size.Y,
            boundsSize.X,
            boundsSize.Y);
    }

    private static double EaseInOutCubic(double t) =>
        t < 0.5
            ? 4.0 * t * t * t
            : 1.0 - Math.Pow(-2.0 * t + 2.0, 3.0) / 2.0;

    private static double NowSeconds() => Time.GetTicksMsec() / 1000.0;
}
