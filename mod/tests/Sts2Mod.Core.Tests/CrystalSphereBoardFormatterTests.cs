using System.Collections.Generic;
using Sts2Mod.Core.Observation;
using Xunit;

namespace Sts2Mod.Core.Tests;

public sealed class CrystalSphereBoardFormatterTests
{
    [Fact]
    public void InitialBoard_RendersPreClearedCornersAndHidesUnrevealedItems()
    {
        var cells = new List<CrystalSphereCellSnapshot>(121);
        var hiddenRelic = new CrystalSphereVisibleItemInfo(1, CrystalSphereVisibleItemKind.Relic, 4, 4);
        for (var y = 0; y < 11; y++)
        {
            for (var x = 0; x < 11; x++)
            {
                var corner = CrystalSphereBoardFormatter.IsCornerCell(x, y, 11, 11);
                // Even if a hidden cell carries item metadata, the formatter must never leak it.
                var leaked = !corner && x == 5 && y == 5 ? hiddenRelic : null;
                cells.Add(new CrystalSphereCellSnapshot(x, y, IsHidden: !corner, VisibleItem: leaked));
            }
        }

        var text = CrystalSphereBoardFormatter.Format(11, 11, 3, CrystalSphereToolKind.Big, cells);

        Assert.Contains("divinations_left=3, active_tool=big(3x3), hidden_cells=97", text);
        Assert.Contains("y0:___?????___", text);
        Assert.Contains("y1:__???????__", text);
        Assert.Contains("y2:_?????????_", text);
        Assert.Contains("y5:???????????", text);
        Assert.Contains("y10:___?????___", text);
        Assert.Contains("Visible items: none", text);
        Assert.DoesNotContain("Relic(4x4) partial", text);
        Assert.DoesNotContain("Relic(4x4) revealed", text);
    }

    [Fact]
    public void ClearedCells_ReportPartialClaimedAndDistinctInstancesAccurately()
    {
        var cells = new List<CrystalSphereCellSnapshot>(121);
        var curse = new CrystalSphereVisibleItemInfo(1, CrystalSphereVisibleItemKind.CurseDoubt, 2, 2);
        var bigGold = new CrystalSphereVisibleItemInfo(2, CrystalSphereVisibleItemKind.BigGold, 2, 1);
        var goldA = new CrystalSphereVisibleItemInfo(3, CrystalSphereVisibleItemKind.SmallGold, 1, 1);
        var goldB = new CrystalSphereVisibleItemInfo(4, CrystalSphereVisibleItemKind.SmallGold, 1, 1);

        for (var y = 0; y < 11; y++)
        {
            for (var x = 0; x < 11; x++)
            {
                var corner = CrystalSphereBoardFormatter.IsCornerCell(x, y, 11, 11);
                var clearedInCenter = x is >= 4 and <= 6 && y is >= 4 and <= 6;
                var isHidden = !corner && !clearedInCenter;
                CrystalSphereVisibleItemInfo? item = (x, y) switch
                {
                    (6, 4) or (6, 5) => curse,
                    (4, 4) or (5, 4) => bigGold,
                    (4, 6) => goldA,
                    (5, 6) => goldB,
                    _ => null,
                };
                cells.Add(new CrystalSphereCellSnapshot(x, y, isHidden, isHidden ? null : item));
            }
        }

        var text = CrystalSphereBoardFormatter.Format(11, 11, 2, CrystalSphereToolKind.Small, cells);

        Assert.Contains("divinations_left=2, active_tool=small(1x1), hidden_cells=88", text);
        Assert.Contains("y4:????GGC????", text);
        Assert.Contains("y5:????..C????", text);
        Assert.Contains("y6:????gg.????", text);
        Assert.Contains("BigGold30(2x1) revealed at (4,4),(5,4)", text);
        Assert.Contains("Curse(CARD.DOUBT)(2x2) partial(2/4) at (6,4),(6,5)", text);
        Assert.Contains("Gold10(1x1) revealed at (4,6)", text);
        Assert.Contains("Gold10(1x1) revealed at (5,6)", text);
    }
}
