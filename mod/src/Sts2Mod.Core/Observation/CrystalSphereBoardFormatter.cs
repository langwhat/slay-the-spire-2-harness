using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;

namespace Sts2Mod.Core.Observation;

public enum CrystalSphereToolKind
{
    None,
    Small,
    Big,
}

public enum CrystalSphereVisibleItemKind
{
    Relic,
    CurseDoubt,
    RareCard,
    UncommonCard,
    CommonCard,
    RarePotion,
    CommonPotion,
    BigGold,
    SmallGold,
    Other,
}

public sealed record CrystalSphereVisibleItemInfo(
    int InstanceId,
    CrystalSphereVisibleItemKind Kind,
    int Width,
    int Height);

public readonly record struct CrystalSphereCellSnapshot(
    int X,
    int Y,
    bool IsHidden,
    CrystalSphereVisibleItemInfo? VisibleItem);

/// <summary>
/// Formats a compact, strictly fog-of-war-fair Crystal Sphere board summary from cleared cells only.
/// Hidden cells never expose item identity or coordinates.
/// </summary>
public static class CrystalSphereBoardFormatter
{
    public static bool IsCornerCell(int x, int y, int width, int height)
    {
        if (width < 5 || height < 5)
            return false;
        var dxRight = width - 1 - x;
        var dyBottom = height - 1 - y;
        return x + y <= 2
               || dxRight + y <= 2
               || x + dyBottom <= 2
               || dxRight + dyBottom <= 2;
    }

    public static string Format(
        int width,
        int height,
        int divinationsLeft,
        CrystalSphereToolKind activeTool,
        IReadOnlyList<CrystalSphereCellSnapshot> cells)
    {
        if (width <= 0 || height <= 0)
            return $"Crystal Sphere: divinations_left={divinationsLeft}, active_tool={FormatTool(activeTool)}";

        var grid = new char[height, width];
        for (var y = 0; y < height; y++)
        {
            for (var x = 0; x < width; x++)
                grid[y, x] = '?';
        }

        var hiddenCount = 0;
        var itemOrder = new List<CrystalSphereVisibleItemInfo>();
        var itemCells = new Dictionary<int, List<(int X, int Y)>>();

        foreach (var cell in cells)
        {
            if (cell.X < 0 || cell.X >= width || cell.Y < 0 || cell.Y >= height)
                continue;

            if (cell.IsHidden)
            {
                grid[cell.Y, cell.X] = '?';
                hiddenCount++;
                continue;
            }

            if (cell.VisibleItem is { } item)
            {
                grid[cell.Y, cell.X] = ItemSymbol(item.Kind);
                if (!itemCells.TryGetValue(item.InstanceId, out var coords))
                {
                    coords = [];
                    itemCells[item.InstanceId] = coords;
                    itemOrder.Add(item);
                }
                coords.Add((cell.X, cell.Y));
            }
            else
            {
                grid[cell.Y, cell.X] = IsCornerCell(cell.X, cell.Y, width, height) ? '_' : '.';
            }
        }

        var sb = new StringBuilder(512);
        sb.Append($"Crystal Sphere ({width}x{height}, x=0..{width - 1}, y=0..{height - 1}): ");
        sb.Append($"divinations_left={divinationsLeft}, active_tool={FormatTool(activeTool)}, hidden_cells={hiddenCount}");
        sb.Append(" | Legend: ?=hidden .=empty _=edge R=Relic(4x4) A=RareCard(2x2) U=UncommonCard(2x2) N=CommonCard(2x2) P=RarePotion(2x2) p=CommonPotion(1x3) G=BigGold30(2x1) g=Gold10(1x1) C=Curse(CARD.DOUBT,2x2)");
        sb.Append(" | Board:");
        for (var y = 0; y < height; y++)
        {
            sb.Append($" y{y}:");
            for (var x = 0; x < width; x++)
                sb.Append(grid[y, x]);
        }

        sb.Append(" | Visible items: ");
        if (itemOrder.Count == 0)
        {
            sb.Append("none");
        }
        else
        {
            for (var i = 0; i < itemOrder.Count; i++)
            {
                if (i > 0)
                    sb.Append("; ");
                var item = itemOrder[i];
                var coords = itemCells[item.InstanceId]
                    .OrderBy(c => c.Y)
                    .ThenBy(c => c.X)
                    .ToList();
                var total = Math.Max(1, item.Width * item.Height);
                var status = coords.Count >= total ? "revealed" : $"partial({coords.Count}/{total})";
                sb.Append($"{ItemLabel(item.Kind)}({item.Width}x{item.Height}) {status} at ");
                sb.Append(string.Join(",", coords.Select(c => $"({c.X},{c.Y})")));
            }
        }

        return sb.ToString();
    }

    private static string FormatTool(CrystalSphereToolKind tool) => tool switch
    {
        CrystalSphereToolKind.Big => "big(3x3)",
        CrystalSphereToolKind.Small => "small(1x1)",
        _ => "none",
    };

    private static char ItemSymbol(CrystalSphereVisibleItemKind kind) => kind switch
    {
        CrystalSphereVisibleItemKind.Relic => 'R',
        CrystalSphereVisibleItemKind.CurseDoubt => 'C',
        CrystalSphereVisibleItemKind.RareCard => 'A',
        CrystalSphereVisibleItemKind.UncommonCard => 'U',
        CrystalSphereVisibleItemKind.CommonCard => 'N',
        CrystalSphereVisibleItemKind.RarePotion => 'P',
        CrystalSphereVisibleItemKind.CommonPotion => 'p',
        CrystalSphereVisibleItemKind.BigGold => 'G',
        CrystalSphereVisibleItemKind.SmallGold => 'g',
        _ => 'I',
    };

    private static string ItemLabel(CrystalSphereVisibleItemKind kind) => kind switch
    {
        CrystalSphereVisibleItemKind.Relic => "Relic",
        CrystalSphereVisibleItemKind.CurseDoubt => "Curse(CARD.DOUBT)",
        CrystalSphereVisibleItemKind.RareCard => "RareCard",
        CrystalSphereVisibleItemKind.UncommonCard => "UncommonCard",
        CrystalSphereVisibleItemKind.CommonCard => "CommonCard",
        CrystalSphereVisibleItemKind.RarePotion => "RarePotion",
        CrystalSphereVisibleItemKind.CommonPotion => "CommonPotion",
        CrystalSphereVisibleItemKind.BigGold => "BigGold30",
        CrystalSphereVisibleItemKind.SmallGold => "Gold10",
        _ => "Item",
    };
}
