using System.Collections.Immutable;
using System.IO;
using System.Text.Json;
using Sts2Mod.Core.Developer;
using Sts2Mod.Core.Execution;
using Sts2Mod.Core.Observation;
using Sts2Mod.Core.Transport;
using Xunit;

namespace Sts2Mod.Core.Tests;

public sealed class DeveloperContractTests
{
    [Fact]
    public void HeadlessRunConfigurationMenuReadinessAndStartReceipt_ValidateStrictly()
    {
        var settled = new MainMenuReadinessObservation(
            GamePresent: true,
            MainMenuPresent: true,
            MainMenuValid: true,
            MainMenuInsideTree: true,
            MainMenuVisibleInTree: true,
            SubmenuStackPresent: true,
            SubmenusOpen: false,
            TransitionInProgress: false);
        Assert.True(MainMenuReadinessRules.IsRunStartReady(settled));
        Assert.True(MainMenuReadinessRules.IsMenuSettled(settled));
        Assert.False(MainMenuReadinessRules.IsMenuSettled(settled with { TransitionInProgress = true }));
        Assert.False(MainMenuReadinessRules.IsRunStartReady(settled with { SubmenusOpen = true }));

        var parsed = HeadlessRunConfiguration.Parse("{\"character\":\"SILENT\",\"ascension\":7,\"seed\":\"SEED123\"}");
        Assert.Equal(StandardCharacter.Silent, parsed.Character);
        Assert.Equal(7, parsed.Ascension);
        Assert.Equal("SEED123", parsed.Seed);

        var fool = HeadlessRunConfiguration.Parse("{\"character\":\"FOOL\",\"ascension\":10}");
        Assert.Equal(StandardCharacter.Fool, fool.Character);
        Assert.Equal(10, fool.Ascension);
        Assert.False(fool.ContinueExistingRun);
        Assert.Equal("\"FOOL\"", JsonSerializer.Serialize(fool.Character));

        var continued = HeadlessRunConfiguration.Parse(
            "{\"character\":\"SILENT\",\"ascension\":3,\"seed\":\"SEED99\",\"continue_existing_run\":true}");
        Assert.Equal(StandardCharacter.Silent, continued.Character);
        Assert.Equal(3, continued.Ascension);
        Assert.Equal("SEED99", continued.Seed);
        Assert.True(continued.ContinueExistingRun);

        Assert.Throws<ArgumentException>(() => HeadlessRunConfiguration.Parse("{\"character\":\"WATCHER\"}"));
        Assert.Throws<ArgumentException>(() => HeadlessRunConfiguration.Parse("{\"character\":\"DEFECT\",\"ascension\":11}"));
        Assert.Throws<ArgumentException>(() => HeadlessRunConfiguration.Parse("{\"character\":\"DEFECT\",\"seed\":\"\"}"));

        var receiptJson = JsonContract.Serialize(HeadlessStartReceipt.Completed("CANONICAL99"));
        using var doc = JsonDocument.Parse(receiptJson);
        Assert.Equal("completed", doc.RootElement.GetProperty("status").GetString());
        Assert.True(doc.RootElement.GetProperty("effect_verified").GetBoolean());
        Assert.Equal(JsonValueKind.Null, doc.RootElement.GetProperty("reason_code").ValueKind);
        Assert.Equal("CANONICAL99", doc.RootElement.GetProperty("seed").GetString());
    }

    [Fact]
    public void CheckpointContractFilesStoreAndIdentityReader_EnforceInvariants()
    {
        Assert.True(CheckpointContract.IsValidCommandId("cmd_01:alpha-beta.1"));
        Assert.False(CheckpointContract.IsValidCommandId("invalid space"));

        var tempRoot = Path.Combine(Path.GetTempPath(), "sts2mod-tests-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tempRoot);
        try
        {
            var sourceSave = Path.Combine(tempRoot, "source.save");
            File.WriteAllText(sourceSave, "{\"save\":true}");
            var captureDir = Path.Combine(tempRoot, "captured");

            var proof = CheckpointFiles.Capture(sourceSave, captureDir);
            Assert.Equal(Path.Combine(captureDir, "current_run.save"), proof.Path);
            Assert.Equal(13, proof.Bytes);
            Assert.Equal(64, proof.Sha256.Length);
            Assert.Throws<IOException>(() => CheckpointFiles.Capture(sourceSave, captureDir));

            var captureRequest = Assert.IsType<CaptureCheckpointRequest>(CheckpointContract.Decode($$"""
                {
                  "command_id": "cap-1",
                  "kind": "capture",
                  "expected_route": {
                    "game_instance_id": "game-1",
                    "run_id": "run-1",
                    "node_id": "node-1",
                    "owner": "run"
                  },
                  "output_directory": {{JsonSerializer.Serialize(Path.Combine(tempRoot, "next"))}}
                }
                """));
            Assert.Equal("cap-1", captureRequest.CommandId);

            var loadRequest = Assert.IsType<LoadCheckpointRequest>(CheckpointContract.Decode($$"""
                {
                  "command_id": "load-1",
                  "kind": "load",
                  "checkpoint_path": {{JsonSerializer.Serialize(proof.Path)}},
                  "checkpoint_sha256": "{{proof.Sha256}}",
                  "target": {
                    "canonical_seed": "SEED1",
                    "game_mode": "standard",
                    "character": "CHARACTER.SILENT",
                    "ascension": 2,
                    "act": 1,
                    "floor": 4
                  }
                }
                """));
            Assert.Equal(proof.Sha256, loadRequest.CheckpointSha256);
            Assert.Equal(64, CheckpointContract.Fingerprint(loadRequest).Length);

            var store = new CheckpointCommandStore(capacity: 2);
            var (first, added) = store.ReservePending("c1", CheckpointKind.Capture, "fp1");
            Assert.True(added);
            Assert.False(store.ReservePending("c1", CheckpointKind.Capture, "fp1").Added);
            Assert.True(store.HasNonTerminalOtherThan("c2"));

            store.MarkDispatched("c1");
            Assert.True(Assert.IsType<PendingCheckpoint>(store.Get("c1")!.Reply).NativeDispatched);

            store.ReservePending("c2", CheckpointKind.Load, "fp2");
            store.Settle("c1", new RejectedCheckpoint("c1", new CheckpointCause(CheckpointErrorCode.Conflict, "Done.")));
            store.ReservePending("c3", CheckpointKind.Status, "fp3");
            Assert.Null(store.Get("c1"));
            Assert.NotNull(store.Get("c2"));
            Assert.NotNull(store.Get("c3"));
        }
        finally
        {
            if (Directory.Exists(tempRoot))
                Directory.Delete(tempRoot, recursive: true);
        }

        var noRunPub = new NativeReadPublication(new FailedStateRead(new ReadCause(NativeReadError.NoRun, "None.")));
        Assert.IsType<FailedCheckpointIdentityRead>(CheckpointIdentityReader.Read(noRunPub));

        var formattedRun = new RunStateView(
            PublicInputControl.Ready,
            new PublicProgress(1, 3, 1, "map:0:0", "monster", "[gold]Underdocks[/gold]", "ACT.UNDERDOCKS"),
            new RunPlayer("Ironclad", "CHARACTER.IRONCLAD", 80, 80, 99, 3, 3, 5, 3, 0),
            [],
            [],
            [],
            null,
            ObservationPhase.Run,
            RunScreen.Map,
            [],
            [])
        {
            CardRarityOffset = -0.05f,
        };
        var identityPub = new NativeReadPublication(new CompletedStateRead(new NativeObservation(
            new ObservationStamp("game-1", 1),
            new ObservationLocation("game-1", "run-1", "node-1", ObservationOwner.Run),
            "eng",
            NativeInputReadiness.Ready,
            formattedRun,
            ImmutableDictionary<string, ObservedObject>.Empty,
            ImmutableDictionary<string, string?>.Empty.Add("card:1:1", "Gain [img]res://energy_red.png[/img]."),
            ImmutableDictionary<string, CardModifierDescriptions>.Empty,
            ImmutableDictionary<string, UpgradePreview>.Empty,
            ImmutableDictionary<string, ImmutableArray<GeneratedCard>>.Empty,
            [],
            new RunRules(0, []))))
        {
            CheckpointIdentities = new CheckpointIdentityFacts([], [], [], [], [], []),
        };
        using var identityDoc = JsonDocument.Parse(CheckpointIdentityReader.ReadJson(identityPub));
        Assert.Equal(
            "Underdocks",
            identityDoc.RootElement.GetProperty("observation").GetProperty("state").GetProperty("progress").GetProperty("name").GetString());
        Assert.Equal(
            "Gain 1 energy.",
            identityDoc.RootElement.GetProperty("observation").GetProperty("descriptions").GetProperty("card:1:1").GetString());
    }

    [Fact]
    public void LaboratoryScenarioAndReplaySettings_ValidateUnifiedMutationAndGuards()
    {
        var scenario = new LaboratoryScenario(
            Deck: ["CARD.STRIKE_RED", "CARD.STRIKE_RED", "CARD.BASH"],
            Relics: ["RELIC.BURNING_BLOOD"],
            Potions: ["POTION.FIRE_POTION"],
            HealFull: true,
            Encounter: "ENCOUNTER.JAW_WORM");
        scenario.Validate();

        var initialState = new LaboratoryPlayerState(
            PlayerCount: 1,
            Hp: 60,
            MaxHp: 80,
            Gold: 120,
            PotionSlotCount: 3,
            EncounterId: null,
            Phase: ObservationPhase.Run,
            Deck: [new LaboratoryCardState("CARD.DEFEND_RED", false, null)],
            Relics: ["RELIC.OLD_COIN"],
            Potions: []);
        scenario.ValidateAgainstState(initialState);

        // Incremental post-reload mutation works on Run or Combat states, and partial JSON decodes cleanly.
        var parsedMutation = JsonContract.DeserializeUnique<LaboratoryScenario>("""
            {
              "add_cards": [{"id": "CARD.TEST_A", "upgrades": 1, "pile": "hand"}],
              "remove_cards": [{"id": "CARD.DEFEND_RED", "count": 1}],
              "add_relics": ["RELIC.TEST_R"],
              "remove_potions": ["POTION.TEST_P"],
              "hp": 45,
              "gold": 200,
              "console_commands": ["gold 10"]
            }
            """);
        Assert.NotNull(parsedMutation);
        parsedMutation!.Validate();
        Assert.Equal(LaboratoryPile.Hand, parsedMutation.AddCards![0].Pile);
        Assert.Equal(LaboratoryPile.Deck, parsedMutation.RemoveCards![0].Pile);
        parsedMutation.ValidateAgainstState(initialState with { Phase = ObservationPhase.Combat });

        // Deck replacement combined with combat-pile card additions is valid in Combat.
        var deckAndHand = new LaboratoryScenario(
            Deck: ["CARD.TEST_A"],
            AddCards: [new LaboratoryCardAdd("CARD.TEST_B", Pile: LaboratoryPile.Hand)]);
        deckAndHand.Validate();
        deckAndHand.ValidateAgainstState(initialState with { Phase = ObservationPhase.Combat });

        // Guard rails: empty recipe, conflicting replace+incremental, combat pile in Run, encounter in Combat.
        Assert.Throws<ArgumentException>(() => new LaboratoryScenario().Validate());
        Assert.Throws<ArgumentException>(() => new LaboratoryScenario(
            Deck: ["CARD.TEST_A"],
            AddCards: [new LaboratoryCardAdd("CARD.TEST_B")]).Validate());
        Assert.Throws<ArgumentException>(() => new LaboratoryScenario(
            Hp: 50,
            HealFull: true).Validate());
        Assert.Throws<ArgumentException>(() => new LaboratoryScenario(
            AddCards: [new LaboratoryCardAdd("CARD.TEST_A", Pile: LaboratoryPile.Hand)])
            .ValidateAgainstState(initialState));
        Assert.Throws<ArgumentException>(() => new LaboratoryScenario(
            Encounter: "ENCOUNTER.JAW_WORM")
            .ValidateAgainstState(initialState with { Phase = ObservationPhase.Combat }));

        Assert.False(ReplayPresentation.Parse(null, headless: false, replay: false));
        Assert.True(ReplayPresentation.Parse("instant", headless: true, replay: true));
        Assert.Throws<InvalidOperationException>(() => ReplayPresentation.Parse("instant", headless: false, replay: true));

        Assert.False(HeadlessPresentationSettings.Parse(null, null, headless: true, replay: false));
        Assert.False(HeadlessPresentationSettings.Parse("normal", null, headless: true, replay: false));
        Assert.False(HeadlessPresentationSettings.Parse("normal", null, headless: false, replay: false));
        Assert.True(HeadlessPresentationSettings.Parse("instant", null, headless: true, replay: false));
        Assert.Throws<InvalidOperationException>(() => HeadlessPresentationSettings.Parse("instant", null, headless: false, replay: false));
        Assert.Throws<InvalidOperationException>(() => HeadlessPresentationSettings.Parse("fast", null, headless: true, replay: false));
        Assert.True(HeadlessPresentationSettings.Parse(null, "instant", headless: true, replay: true));
        Assert.Throws<InvalidOperationException>(() => HeadlessPresentationSettings.Parse(null, "instant", headless: true, replay: false));

        var bootstrapReply = JsonContract.Serialize<RunBootstrapReply>(new CompletedRunBootstrap(
            new RunBootstrapInfo(
                GameInstanceId: "game-1",
                RunId: "run-1",
                CanonicalSeed: "SEED1",
                GameMode: "standard",
                IsCustomGame: false,
                Character: "SILENT",
                Ascension: 2,
                Act: 1,
                Floor: 0,
                ExecutablePath: "/Applications/SlayTheSpire2",
                ProfileFiles: new ProfileFilePaths("/a/settings.save", "/a/progress.save", "/a/prefs.save", "/a/current_run.save"),
                SaveIdle: true,
                ActionQueueEmpty: true,
                HasRunSave: false,
                ProfileId: 2)));
        using var bootstrapDoc = JsonDocument.Parse(bootstrapReply);
        Assert.Equal("completed", bootstrapDoc.RootElement.GetProperty("status").GetString());
        Assert.Equal("SEED1", bootstrapDoc.RootElement.GetProperty("bootstrap").GetProperty("canonical_seed").GetString());
        Assert.Equal(2, bootstrapDoc.RootElement.GetProperty("bootstrap").GetProperty("profile_id").GetInt32());
        Assert.Equal("/a/prefs.save", bootstrapDoc.RootElement.GetProperty("bootstrap").GetProperty("profile_files").GetProperty("prefs_path").GetString());

        var activated = 0;
        var lifecycle = new ReplayPresentationLifecycle(enabled: true);
        Assert.True(lifecycle.Activate(() => activated++));
        Assert.False(lifecycle.Activate(() => activated++));
        Assert.True(lifecycle.Active);
        Assert.Equal(1, activated);

        var scale = ReplayTimeScale.Parse("2.5", headless: true, replay: true)!;
        Assert.Equal(2.5, scale.BaseScale);
        Assert.Equal(0.5f, scale.ApplyHitStop(0.2f), precision: 4);
        Assert.Throws<ArgumentOutOfRangeException>(() => ReplayTimeScale.Parse("5.0", headless: true, replay: true));
    }

    [Fact]
    public void DreadHeadlessConfigAndRunRulesContract_ValidateAndStripRichText()
    {
        var standard = HeadlessRunConfiguration.Parse("""{"character":"DEFECT","ascension":10}""");
        Assert.Equal(HeadlessGameMode.Standard, standard.GameMode);

        var dread = HeadlessRunConfiguration.Parse("""{"character":"DEFECT","ascension":10,"game_mode":"dread"}""");
        Assert.Equal(HeadlessGameMode.Dread, dread.GameMode);
        Assert.Equal(10, dread.Ascension);

        Assert.Throws<ArgumentException>(() =>
            HeadlessRunConfiguration.Parse("""{"character":"DEFECT","ascension":5,"game_mode":"dread"}"""));
        Assert.Throws<ArgumentException>(() =>
            HeadlessRunConfiguration.Parse("""{"character":"DEFECT","ascension":10,"game_mode":"blitz"}"""));

        var plainStandard = JsonContract.Serialize(new RunRules(10, []));
        using (var doc = JsonDocument.Parse(plainStandard))
        {
            Assert.False(doc.RootElement.TryGetProperty("game_mode", out _));
            Assert.False(doc.RootElement.TryGetProperty("mode_rules", out _));
            Assert.False(doc.RootElement.TryGetProperty("dominion", out _));
        }

        var dreadRules = new RunRules(10, [])
        {
            GameMode = "dread",
            ModeRules = ["2. At the end of each Act, an [purple]Ascender's Bane[/purple] is added to your [gold]Deck[/gold]."],
            Dominion = new DominionRule(
                "DOMINION.VANTOM_DOMINION",
                "ENCOUNTER.VANTOM_BOSS",
                "[gold]Vantom's Dominion[/gold]",
                "Normal enemies gain [blue]1[/blue] [gold]Slippery[/gold]. Elites gain [blue]2[/blue] [gold]Slippery[/gold].")
            {
                Mechanism = "Non-Boss combats only (removed on entering the Act Boss). Applies [blue]1[/blue] POWER.SLIPPERY_POWER.",
                Completeness = MechanismCompleteness.Partial,
            },
        };
        var cleaned = SemanticText.Json(JsonContract.Serialize(dreadRules), "eng");
        using var cleanedDoc = JsonDocument.Parse(cleaned);
        Assert.Equal("dread", cleanedDoc.RootElement.GetProperty("game_mode").GetString());
        Assert.Equal(
            "2. At the end of each Act, an Ascender's Bane is added to your Deck.",
            cleanedDoc.RootElement.GetProperty("mode_rules")[0].GetString());
        var dom = cleanedDoc.RootElement.GetProperty("dominion");
        Assert.Equal("DOMINION.VANTOM_DOMINION", dom.GetProperty("definition_id").GetString());
        Assert.Equal("ENCOUNTER.VANTOM_BOSS", dom.GetProperty("boss_id").GetString());
        Assert.Equal("Vantom's Dominion", dom.GetProperty("name").GetString());
        Assert.Equal("Normal enemies gain 1 Slippery. Elites gain 2 Slippery.", dom.GetProperty("text").GetString());
        Assert.Equal(
            "Non-Boss combats only (removed on entering the Act Boss). Applies 1 POWER.SLIPPERY_POWER.",
            dom.GetProperty("mechanism").GetString());
        Assert.Equal("partial", dom.GetProperty("completeness").GetString());
    }
}
