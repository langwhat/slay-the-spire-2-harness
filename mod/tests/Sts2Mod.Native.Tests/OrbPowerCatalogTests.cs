using System.Collections.Immutable;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text.Json;
using MegaCrit.Sts2.Core.HoverTips;
using MegaCrit.Sts2.Core.Localization;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Models.Afflictions;
using MegaCrit.Sts2.Core.Models.Cards;
using MegaCrit.Sts2.Core.Models.Monsters;
using MegaCrit.Sts2.Core.Models.Orbs;
using MegaCrit.Sts2.Core.Models.Powers;
using MegaCrit.Sts2.Core.Runs;
using Sts2Mod.Catalog;
using Sts2Mod.Core.Catalog;
using Sts2Mod.Core.Identity;
using Sts2Mod.Core.Observation;
using Sts2Mod.Observation;
using Xunit;

namespace Sts2Mod.Native.Tests;

public sealed class OrbPowerCatalogTests
{
    public OrbPowerCatalogTests()
    {
        NativeTestBootstrap.EnsureModelDb();
    }

    [Fact]
    public void GlassOrbAndAllNativeOrbs_ExtractNativeBaseDecayEvokeFormulaAndFocusRules()
    {
        var (glassText, glassGaps) = ModifierMechanismReader.DescribeOrbWithGaps(typeof(GlassOrb));
        Assert.Empty(glassGaps);
        Assert.NotNull(glassText);
        Assert.Contains("Initial base Passive: 4", glassText!, StringComparison.Ordinal);
        Assert.Contains("Evoke: 2× effective Passive", glassText!, StringComparison.Ordinal);
        Assert.Contains("Both Passive and Evoke scale with Focus.", glassText!, StringComparison.Ordinal);
        Assert.Contains("decreases passive base value by 1", glassText!, StringComparison.Ordinal);
        Assert.Contains("minimum base 0", glassText!, StringComparison.Ordinal);
        Assert.Contains("effective Passive value is > 0", glassText!, StringComparison.Ordinal);
        Assert.Contains("effective Passive value is ≤ 0", glassText!, StringComparison.Ordinal);
        Assert.Contains("effective Evoke value is > 0", glassText!, StringComparison.Ordinal);

        var (lightningText, lightningGaps) = ModifierMechanismReader.DescribeOrbWithGaps(typeof(LightningOrb));
        Assert.Empty(lightningGaps);
        Assert.Contains("Base Passive: 3; Base Evoke: 8.", lightningText!, StringComparison.Ordinal);

        var (frostText, frostGaps) = ModifierMechanismReader.DescribeOrbWithGaps(typeof(FrostOrb));
        Assert.Empty(frostGaps);
        Assert.Contains("Base Passive: 2; Base Evoke: 5.", frostText!, StringComparison.Ordinal);

        var (darkText, darkGaps) = ModifierMechanismReader.DescribeOrbWithGaps(typeof(DarkOrb));
        Assert.Empty(darkGaps);
        Assert.Contains("Base Passive: 6; Initial Evoke: 6.", darkText!, StringComparison.Ordinal);

        var (plasmaText, plasmaGaps) = ModifierMechanismReader.DescribeOrbWithGaps(typeof(PlasmaOrb));
        Assert.Empty(plasmaGaps);
        Assert.Contains("Base Passive: 1; Base Evoke: 2.", plasmaText!, StringComparison.Ordinal);
        Assert.Contains("Unaffected by Focus.", plasmaText!, StringComparison.Ordinal);

        // Generic IL extraction proof: synthetic orb with distinct initial passive (6), decay (-2), floor (1), and Evoke multiplier (3x).
        var (synthText, synthGaps) = ModifierMechanismReader.DescribeOrbWithGaps(typeof(SyntheticDecayingOrb));
        Assert.Empty(synthGaps);
        Assert.NotNull(synthText);
        Assert.Contains("Initial base Passive: 6", synthText!, StringComparison.Ordinal);
        Assert.Contains("Evoke: 3× effective Passive", synthText!, StringComparison.Ordinal);
        Assert.Contains("decreases passive base value by 2", synthText!, StringComparison.Ordinal);
        Assert.Contains("minimum base 1", synthText!, StringComparison.Ordinal);
        Assert.Contains("effective Passive value is > 0", synthText!, StringComparison.Ordinal);
        Assert.Contains("effective Evoke value is > 0", synthText!, StringComparison.Ordinal);
    }

    [Fact]
    public void HoverTipResolution_ResolvesOrbPowerAndAfflictionByIdWhenCanonicalModelIsNull()
    {
        var glassTip = CreateIdHoverTip("ORB.GLASS_ORB", "Glass", "Deals damage to ALL enemies.");
        var impaledTip = CreateIdHoverTip("POWER.IMPALED_POWER", "Impaled", "Every 3 hits dislodges an arrow.");
        var hexedTip = CreateIdHoverTip("AFFLICTION.HEXED", "Hexed", "Ethereal while Hexed.");
        var keywordTip = new HoverTip(new LocString("card_keywords", "EXHAUST.title"), "Removed until end of combat.");

        Assert.Null(glassTip.CanonicalModel);
        Assert.Null(impaledTip.CanonicalModel);
        Assert.Null(hexedTip.CanonicalModel);

        var resolvedGlass = GameObserver.ResolveHoverTipModel(glassTip);
        Assert.IsType<GlassOrb>(resolvedGlass);
        Assert.Equal((MechanismKind.Orb, "ORB.GLASS_ORB"), GameObserver.ClassifyHoverTip(glassTip, resolvedGlass));

        var resolvedImpaled = GameObserver.ResolveHoverTipModel(impaledTip);
        Assert.IsType<ImpaledPower>(resolvedImpaled);
        Assert.Equal((MechanismKind.Power, "POWER.IMPALED_POWER"), GameObserver.ClassifyHoverTip(impaledTip, resolvedImpaled));

        var resolvedHexed = GameObserver.ResolveHoverTipModel(hexedTip);
        Assert.IsType<Hexed>(resolvedHexed);
        Assert.Equal((MechanismKind.Affliction, "AFFLICTION.HEXED"), GameObserver.ClassifyHoverTip(hexedTip, resolvedHexed));

        Assert.Null(GameObserver.ResolveHoverTipModel(keywordTip));
        Assert.Equal((MechanismKind.Keyword, null), GameObserver.ClassifyHoverTip(keywordTip, null));

        // Exercise GameObserver hover-tip ingestion + power flush directly for card hover tips.
        var observer = CreateOfflineObserver();
        var addHoverTipMaterial = typeof(GameObserver).GetMethod("AddHoverTipMaterial", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var flushPowerMechanisms = typeof(GameObserver).GetMethod("FlushPowerMechanisms", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var mechanismsField = typeof(GameObserver).GetField("_mechanisms", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var pendingField = typeof(GameObserver).GetField("_pendingPowerRules", BindingFlags.Instance | BindingFlags.NonPublic)!;

        addHoverTipMaterial.Invoke(observer, ["c1", "Refract", "CARD.REFRACT", new IHoverTip[] { glassTip, impaledTip, hexedTip }]);
        // Queue ImpaledPower a second time for the same owner to verify deduplication.
        var pending = (List<(string Owner, Type PowerType, string FallbackName)>)pendingField.GetValue(observer)!;
        pending.Add(("c1", typeof(ImpaledPower), "Impaled"));
        flushPowerMechanisms.Invoke(observer, null);

        var mechanisms = (List<MechanismView>)mechanismsField.GetValue(observer)!;

        // Glass orb emits both its extracted rule (Other) and its classified Orb hover tip.
        var glassRule = Assert.Single(mechanisms, m => m.Kind == MechanismKind.Other && m.DefinitionId == "ORB.GLASS_ORB");
        Assert.Contains("Initial base Passive: 4", glassRule.Text!, StringComparison.Ordinal);
        Assert.Contains("Evoke: 2× effective Passive", glassRule.Text!, StringComparison.Ordinal);
        var glassTipEntry = Assert.Single(mechanisms, m => m.Kind == MechanismKind.Orb && m.DefinitionId == "ORB.GLASS_ORB");
        Assert.Equal("c1", glassTipEntry.Owner);

        // ImpaledPower emits once as extracted rule (Other), and its raw Power hover-tip is removed once covered.
        var impaledRule = Assert.Single(mechanisms, m => m.Kind == MechanismKind.Other && m.DefinitionId == "POWER.IMPALED_POWER");
        Assert.Contains("hit counter starts at 3", impaledRule.Text!, StringComparison.Ordinal);
        Assert.DoesNotContain(mechanisms, m => m.Kind == MechanismKind.Power && m.DefinitionId == "POWER.IMPALED_POWER");

        // Hexed emits extracted rule once plus classified Affliction hover tip.
        Assert.Single(mechanisms, m => m.Kind == MechanismKind.Other && m.DefinitionId == "AFFLICTION.HEXED");
        Assert.Single(mechanisms, m => m.Kind == MechanismKind.Affliction && m.DefinitionId == "AFFLICTION.HEXED");
    }

    [Fact]
    public void ImpaledPower_DeliveredUpfrontForArrowImpalingCardsOnly()
    {
        // ShootArrowAtTarget cards link ImpaledPower.
        Assert.Contains(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<FoolishShot>()));
        Assert.Contains(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<SkyShot>()));
        Assert.Contains(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<RepeatShot>()));
        Assert.Contains(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<BlossomShot>()));

        // ImpaleTarget card (with TryShootArrow + try/finally) links ImpaledPower.
        Assert.Contains(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<RainShot>()));

        // Non-impaling attacks and arrow retrievals must NOT be tagged by ReferencedPowers.
        Assert.DoesNotContain(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<BowSmack>()));
        Assert.DoesNotContain(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<Recall>()));
        Assert.DoesNotContain(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<Uproot>()));
        Assert.DoesNotContain(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<Quiver>()));
        Assert.DoesNotContain(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<ChoFirm>()));
        Assert.DoesNotContain(typeof(ImpaledPower), ItemMechanismReader.ReferencedPowers(ModelDb.Card<ArrowStab>()));

        // Existing no-arrow short-circuit card rules stay intact.
        var foolishRule = ItemMechanismReader.DescribeCard(ModelDb.Card<FoolishShot>());
        Assert.NotNull(foolishRule);
        Assert.Contains("requires 1 retrieved arrow", foolishRule!, StringComparison.Ordinal);

        // ImpaledPower rule text is distinct from MacroMechanismReader.FoolArrowsRule.
        var impaledRule = PowerMechanismReader.Read(typeof(ImpaledPower), "eng");
        Assert.NotNull(impaledRule);
        Assert.Contains("hit counter starts at 3", impaledRule!, StringComparison.Ordinal);
        Assert.DoesNotContain("hit counter starts at 3", MacroMechanismReader.FoolArrowsRule(), StringComparison.Ordinal);
    }

    [Fact]
    public void SummonedEnemies_EmittedIndependentlyPreSummonAndDeduplicatedOncePresent()
    {
        var phrog = ModelDb.Monster<PhrogParasite>().ToMutable();
        phrog.SetUpForCombat();
        var (phrogText, phrogGaps, _, _, phrogSummons) = EnemyMechanismReader.DescribeWithDetails(phrog);
        Assert.Empty(phrogGaps);
        Assert.NotNull(phrogText);
        Assert.Contains("Summoned MONSTER.WRIGGLER: First move: SPAWNED_MOVE (starts stunned)", phrogText!, StringComparison.Ordinal);
        Assert.DoesNotContain("WRIGGLE_MOVE", phrogText!, StringComparison.Ordinal);

        var wrigglerSummon = Assert.Single(phrogSummons, s => s.DefinitionId == "MONSTER.WRIGGLER");
        Assert.Contains("First move: SPAWNED_MOVE", wrigglerSummon.Text!, StringComparison.Ordinal);
        Assert.Contains("WRIGGLE_MOVE", wrigglerSummon.Text!, StringComparison.Ordinal);

        var merc = ModelDb.Monster<GremlinMerc>().ToMutable();
        merc.SetUpForCombat();
        var (mercText, mercGaps, _, _, mercSummons) = EnemyMechanismReader.DescribeWithDetails(merc);
        Assert.Empty(mercGaps);
        Assert.NotNull(mercText);
        Assert.Contains("MONSTER.FAT_GREMLIN", mercText!, StringComparison.Ordinal);
        Assert.Contains("MONSTER.SNEAKY_GREMLIN", mercText!, StringComparison.Ordinal);
        Assert.Contains(mercSummons, s => s.DefinitionId == "MONSTER.FAT_GREMLIN" && !string.IsNullOrWhiteSpace(s.Text));
        Assert.Contains(mercSummons, s => s.DefinitionId == "MONSTER.SNEAKY_GREMLIN" && !string.IsNullOrWhiteSpace(s.Text));

        // Pre-summon: emits independent mechanism once even when called for two summoners.
        var preSummonMechs = new List<MechanismView>();
        var presentPre = new HashSet<string>(StringComparer.Ordinal) { "MONSTER.PHROG_PARASITE" };
        var emittedPre = new HashSet<string>(StringComparer.Ordinal);
        GameObserver.AddSummonedEnemyMechanisms(preSummonMechs, phrogSummons, "e1", presentPre, emittedPre);
        GameObserver.AddSummonedEnemyMechanisms(preSummonMechs, phrogSummons, "e2", presentPre, emittedPre);
        var wrigglerEntry = Assert.Single(preSummonMechs, m => m.DefinitionId == "MONSTER.WRIGGLER");
        Assert.Equal("e1", wrigglerEntry.Owner);

        // Post-summon: skips Wriggler when already present in combat.Enemies.
        var postSummonMechs = new List<MechanismView>();
        var presentPost = new HashSet<string>(StringComparer.Ordinal) { "MONSTER.PHROG_PARASITE", "MONSTER.WRIGGLER" };
        var emittedPost = new HashSet<string>(StringComparer.Ordinal);
        GameObserver.AddSummonedEnemyMechanisms(postSummonMechs, phrogSummons, "e1", presentPost, emittedPost);
        Assert.Empty(postSummonMechs);
    }

    [Fact]
    public void CatalogPowerAndOrb_AllPowersUniqueNoNreLazyAndSupportsEnglishAndChineseSearch()
    {
        var allPowers = ModelDb.All
            .OfType<PowerModel>()
            .Where(power => !power.IsMock)
            .OrderBy(power => power.Id.ToString(), StringComparer.Ordinal)
            .ToArray();
        Assert.NotEmpty(allPowers);

        // Unique IDs and zero exceptions across every canonical PowerModel (no ToMutable(1) NRE!).
        var seenIds = new HashSet<string>(StringComparer.Ordinal);
        var powerRecords = new List<CatalogRecord>(allPowers.Length);
        foreach (var power in allPowers)
        {
            var id = power.Id.ToString();
            Assert.True(seenIds.Add(id), $"Duplicate power ID: {id}");
            var record = GameCatalogProvider.BuildPowerRecord(power, "eng");
            Assert.Equal(CatalogCategory.Power, record.Category);
            Assert.Equal(id, record.DefinitionId);
            powerRecords.Add(record);
        }

        // Verify Read() succeeds without throwing across every non-mock power.
        foreach (var record in powerRecords)
        {
            var def = Assert.IsType<PowerDefinition>(record.Read());
            Assert.Equal(record.DefinitionId, def.DefinitionId);
            Assert.False(string.IsNullOrWhiteSpace(def.Native.Type));
        }

        // Verify ImpaledPower and GlassOrb catalog search + lookup with localized Chinese + English text.
        var prevLoc = LocManager.Instance;
        var locTablesField = typeof(LocManager).GetField("_tables", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var tables = (Dictionary<string, LocTable>)locTablesField.GetValue(prevLoc)!;
        var origPowersTable = tables["powers"];
        var origOrbsTable = tables["orbs"];
        try
        {
            tables["powers"] = new LocTable("powers", new Dictionary<string, string>
            {
                ["IMPALED_POWER.title"] = "贯穿",
                ["IMPALED_POWER.description"] = "每受到3次攻击后拔出1支箭。",
                ["FOCUS_POWER.title"] = "集中",
                ["FOCUS_POWER.description"] = "提升充能球效果。",
            });
            tables["orbs"] = new LocTable("orbs", new Dictionary<string, string>
            {
                ["GLASS_ORB.title"] = "玻璃",
                ["GLASS_ORB.description"] = "回合结束时对所有敌人造成伤害并衰减。",
            });

            var records = ImmutableArray.Create(
                GameCatalogProvider.BuildPowerRecord(ModelDb.Power<ImpaledPower>(), "zhs"),
                GameCatalogProvider.BuildPowerRecord(ModelDb.Power<FocusPower>(), "zhs"),
                GameCatalogProvider.BuildOrbRecord(ModelDb.Orb<GlassOrb>(), "zhs"));
            var publication = new CatalogPublication(
                new CatalogData(
                    [CatalogCategory.Card, CatalogCategory.Relic, CatalogCategory.Potion, CatalogCategory.Power, CatalogCategory.Orb],
                    new CardFilterCatalog([], [], [], [])),
                records);

            // Catalog metadata lists Power and Orb.
            var (catCode, catJson) = CatalogReader.Read("{\"mode\":\"catalog\"}", () => publication, "zhs");
            Assert.Equal(200, catCode);
            using var catDoc = JsonDocument.Parse(catJson);
            var categories = catDoc.RootElement.GetProperty("data").GetProperty("categories")
                .EnumerateArray().Select(e => e.GetString()).ToArray();
            Assert.Contains("power", categories);
            Assert.Contains("orb", categories);

            // Chinese search on power preserves localized text.
            var (zhsPowerCode, zhsPowerJson) = CatalogReader.Read(
                "{\"mode\":\"search\",\"category\":\"power\",\"text\":\"拔出\"}",
                () => publication,
                "zhs");
            Assert.Equal(200, zhsPowerCode);
            using var zhsPowerDoc = JsonDocument.Parse(zhsPowerJson);
            Assert.Equal("POWER.IMPALED_POWER", zhsPowerDoc.RootElement.GetProperty("data").GetProperty("matches")[0].GetProperty("definition_id").GetString());

            // English ID search on power also matches.
            var (engPowerCode, engPowerJson) = CatalogReader.Read(
                "{\"mode\":\"search\",\"category\":\"power\",\"text\":\"IMPALED_POWER\"}",
                () => publication,
                "zhs");
            Assert.Equal(200, engPowerCode);
            using var engPowerDoc = JsonDocument.Parse(engPowerJson);
            Assert.Equal("POWER.IMPALED_POWER", engPowerDoc.RootElement.GetProperty("data").GetProperty("matches")[0].GetProperty("definition_id").GetString());

            // Chinese search on orb keeps localized NativeOrb.Text intact!
            var (zhsOrbCode, zhsOrbJson) = CatalogReader.Read(
                "{\"mode\":\"search\",\"category\":\"orb\",\"text\":\"衰减\"}",
                () => publication,
                "zhs");
            Assert.Equal(200, zhsOrbCode);
            using var zhsOrbDoc = JsonDocument.Parse(zhsOrbJson);
            Assert.Equal("ORB.GLASS_ORB", zhsOrbDoc.RootElement.GetProperty("data").GetProperty("matches")[0].GetProperty("definition_id").GetString());

            // Lookup lazily attaches Mechanisms to NativePower and NativeOrb while keeping localized Text.
            var (lookupCode, lookupJson) = CatalogReader.Read(
                "{\"mode\":\"lookup\",\"ids\":[\"POWER.IMPALED_POWER\",\"ORB.GLASS_ORB\"]}",
                () => publication,
                "zhs");
            Assert.Equal(200, lookupCode);
            using var lookupDoc = JsonDocument.Parse(lookupJson);
            var entries = lookupDoc.RootElement.GetProperty("data").GetProperty("entries");
            Assert.Equal(2, entries.GetArrayLength());

            var impaledNative = entries[0].GetProperty("native");
            Assert.Equal("贯穿", impaledNative.GetProperty("name").GetString());
            Assert.Contains("拔出", impaledNative.GetProperty("text").GetString()!, StringComparison.Ordinal);
            Assert.Equal("none", impaledNative.GetProperty("type").GetString());
            var impaledMechText = impaledNative.GetProperty("mechanisms")[0].GetProperty("text").GetString()!;
            Assert.Contains("hit counter starts at 3", impaledMechText, StringComparison.Ordinal);

            var glassNative = entries[1].GetProperty("native");
            Assert.Equal("玻璃", glassNative.GetProperty("name").GetString());
            Assert.Contains("衰减", glassNative.GetProperty("text").GetString()!, StringComparison.Ordinal);
            var glassMechText = glassNative.GetProperty("mechanisms")[0].GetProperty("text").GetString()!;
            Assert.Contains("Initial base Passive: 4", glassMechText, StringComparison.Ordinal);
            Assert.Contains("Evoke: 2× effective Passive", glassMechText, StringComparison.Ordinal);
        }
        finally
        {
            tables["powers"] = origPowersTable;
            tables["orbs"] = origOrbsTable;
        }
    }

    private static HoverTip CreateIdHoverTip(string id, string title, string description)
    {
        object boxed = new HoverTip();
        const BindingFlags flags = BindingFlags.Instance | BindingFlags.NonPublic;
        typeof(HoverTip).GetField("<Id>k__BackingField", flags)!.SetValue(boxed, id);
        typeof(HoverTip).GetField("<Title>k__BackingField", flags)!.SetValue(boxed, title);
        typeof(HoverTip).GetField("<Description>k__BackingField", flags)!.SetValue(boxed, description);
        return (HoverTip)boxed;
    }

    private static GameObserver CreateOfflineObserver()
    {
        var run = (RunState)RuntimeHelpers.GetUninitializedObject(typeof(RunState));
        typeof(RunState).GetField("_players", BindingFlags.Instance | BindingFlags.NonPublic)!
            .SetValue(run, new List<MegaCrit.Sts2.Core.Entities.Players.Player>());
        return new GameObserver(new NodeObjectRegistry(), run, combat: null, runInstanceId: 1, gameLanguage: "eng");
    }

    private sealed class SyntheticDecayingOrb : OrbModel
    {
        private decimal _passiveVal = 6m;

        public override Godot.Color DarkenedColor => default;

        public override decimal PassiveVal => ModifyOrbValue(_passiveVal);

        public override decimal EvokeVal => PassiveVal * 3m;

        public override Task BeforeTurnEndOrbTrigger(MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext choiceContext)
            => TriggerPassive(choiceContext, null);

        public override async Task Passive(MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext choiceContext, MegaCrit.Sts2.Core.Entities.Creatures.Creature? target)
        {
            var targets = CombatState.HittableEnemies.Where(e => e.IsHittable).ToList();
            var passiveVal = PassiveVal;
            if (!(passiveVal <= 0m))
            {
                _passiveVal = Math.Max(1m, _passiveVal - 2m);
                await MegaCrit.Sts2.Core.Commands.CreatureCmd.Damage(choiceContext, targets, passiveVal, MegaCrit.Sts2.Core.ValueProps.ValueProp.Unpowered, Owner.Creature);
            }
        }

        public override async Task<IEnumerable<MegaCrit.Sts2.Core.Entities.Creatures.Creature>> Evoke(MegaCrit.Sts2.Core.GameActions.Multiplayer.PlayerChoiceContext playerChoiceContext)
        {
            var enemies = CombatState.HittableEnemies.Where(e => e.IsHittable).ToList();
            if (EvokeVal <= 0m)
                return Array.Empty<MegaCrit.Sts2.Core.Entities.Creatures.Creature>();
            await MegaCrit.Sts2.Core.Commands.CreatureCmd.Damage(playerChoiceContext, enemies, EvokeVal, MegaCrit.Sts2.Core.ValueProps.ValueProp.Unpowered, Owner.Creature);
            return enemies;
        }
    }
}
