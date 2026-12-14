using Xunit;

namespace Sts2Mod.Native.Tests;

[CollectionDefinition(Name, DisableParallelization = true)]
public sealed class HarmonyPatchCollection
{
    public const string Name = "HarmonyPatch";
}
