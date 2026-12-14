using System.Collections.Concurrent;
using System.Collections.Immutable;
using System.Globalization;
using System.Reflection;
using System.Reflection.Emit;
using System.Runtime.CompilerServices;
using System.Text;
using HarmonyLib;
using MegaCrit.Sts2.Core.Models;
using static Sts2Mod.Observation.NativeRuleBody;

namespace Sts2Mod.Observation;

internal static class MechanismCompatibility
{
    private const int MaxFallbackCallsPerMethod = 6;
    private const int MaxFallbackCallChars = 140;

    private static readonly ImmutableHashSet<string> IgnoredHarmonyOwners =
        ImmutableHashSet.Create(StringComparer.Ordinal, "sts2-harness.sts2agent", "sts2-harness.native-template");

    private static readonly ImmutableHashSet<Type> RootModelBaseTypes =
    [
        typeof(object),
        typeof(AbstractModel),
        typeof(PowerModel),
        typeof(RelicModel),
        typeof(CardModel),
        typeof(PotionModel),
        typeof(MonsterModel),
        typeof(EventModel),
        typeof(EncounterModel),
        typeof(EnchantmentModel),
        typeof(AfflictionModel),
        typeof(OrbModel),
    ];

    private static readonly Assembly GameModelAssembly = typeof(AbstractModel).Assembly;
    private static readonly ConcurrentDictionary<string, Type?> SoftTypeCache = new(StringComparer.Ordinal);
    private static readonly ConcurrentDictionary<Type, DeclaredMechanismAccessor?> DeclaredAccessorCache = new();
    private static readonly ConcurrentDictionary<Type, MethodInfo[]> InspectableMethodCache = new();
    private static readonly ConcurrentDictionary<MethodInfo, bool> ProvenThirdPartyPresentationCache = new();
    private static readonly ConcurrentDictionary<string, byte> LoggedErrors = new(StringComparer.Ordinal);

    private sealed record DeclaredMechanismAccessor(
        string? StaticAttributeText,
        PropertyInfo? InstanceProperty,
        PropertyInfo? StaticProperty,
        MethodInfo? InstanceLangMethod,
        MethodInfo? StaticLangMethod,
        MethodInfo? InstanceZeroArgMethod,
        MethodInfo? StaticZeroArgMethod);

    internal static bool IsVanillaModelAssembly(Assembly? assembly)
        => assembly is not null && assembly == GameModelAssembly;

    internal static string SafeModelId(Type type)
    {
        try
        {
            return ModelDb.GetId(type).ToString();
        }
        catch
        {
            return type.FullName ?? type.Name;
        }
    }

    internal static AbstractModel? TryGetCanonicalModel(Type type)
    {
        try
        {
            return ModelDb.GetByIdOrNull<AbstractModel>(ModelDb.GetId(type));
        }
        catch
        {
            return null;
        }
    }

    internal static Type? ResolveModelType(string fullTypeName)
    {
        return SoftTypeCache.GetOrAdd(fullTypeName, static name => GameModelAssembly.GetType(name, throwOnError: false));
    }

    internal static ImmutableHashSet<Type> ResolveModelTypeSet(
        IEnumerable<string> fullTypeNames,
        out ImmutableArray<string> unresolved)
    {
        var resolved = ImmutableHashSet.CreateBuilder<Type>();
        var missing = ImmutableArray.CreateBuilder<string>();
        foreach (var name in fullTypeNames)
        {
            if (ResolveModelType(name) is { } type)
                resolved.Add(type);
            else
                missing.Add(name);
        }
        unresolved = missing.ToImmutable();
        return resolved.ToImmutable();
    }

    internal static MethodInfo? FindMethodUpToBase(Type modelType, string methodName, Type stopBaseType)
    {
        const BindingFlags flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly;
        for (var current = modelType; current is not null && current != stopBaseType && current != typeof(object); current = current.BaseType)
        {
            if (current.GetMethod(methodName, flags) is { } method)
                return method;
        }
        return null;
    }

    internal static bool HasInstanceDeclaredMechanism(Type modelType)
    {
        var accessor = DeclaredAccessorCache.GetOrAdd(modelType, ResolveDeclaredAccessor);
        return accessor is not null
            && (accessor.InstanceLangMethod is not null
                || accessor.InstanceZeroArgMethod is not null
                || accessor.InstanceProperty is not null);
    }

    internal static string? TryReadDeclaredMechanism(
        Type modelType,
        object? instance,
        string language,
        bool allowCanonicalFallback = true)
    {
        var accessor = DeclaredAccessorCache.GetOrAdd(modelType, ResolveDeclaredAccessor);
        if (accessor is null)
            return null;

        var targetInstance = instance ?? (allowCanonicalFallback ? TryGetCanonicalModel(modelType) : null);
        try
        {
            if (targetInstance is not null)
            {
                if (TryInvokeDeclaredMethod(accessor.InstanceLangMethod, targetInstance, [language]) is { } instLang)
                    return instLang;
                if (TryInvokeDeclaredMethod(accessor.StaticLangMethod, null, [language]) is { } staticLang)
                    return staticLang;
                if (TryInvokeDeclaredMethod(accessor.InstanceZeroArgMethod, targetInstance, []) is { } instZero)
                    return instZero;
                if (TryInvokeDeclaredMethod(accessor.StaticZeroArgMethod, null, []) is { } staticZero)
                    return staticZero;
                if (TryReadDeclaredProperty(accessor.InstanceProperty, targetInstance) is { } instProp)
                    return instProp;
                if (TryReadDeclaredProperty(accessor.StaticProperty, null) is { } staticProp)
                    return staticProp;
            }
            else
            {
                if (TryInvokeDeclaredMethod(accessor.StaticLangMethod, null, [language]) is { } staticLang)
                    return staticLang;
                if (TryInvokeDeclaredMethod(accessor.StaticZeroArgMethod, null, []) is { } staticZero)
                    return staticZero;
                if (TryReadDeclaredProperty(accessor.StaticProperty, null) is { } staticProp)
                    return staticProp;
            }

            return accessor.StaticAttributeText;
        }
        catch (Exception error)
        {
            var key = $"declared:{modelType.FullName}";
            if (LoggedErrors.TryAdd(key, 0) && MegaCrit.Sts2.Core.Nodes.NGame.Instance is not null)
                Godot.GD.PushWarning($"[sts2agent] Declared mechanism accessor failed for {modelType.FullName}: {error.Message}");
            return accessor.StaticAttributeText;
        }
    }

    internal static bool HasDeclaredMechanism(Type modelType, object? instance = null)
    {
        var accessor = DeclaredAccessorCache.GetOrAdd(modelType, ResolveDeclaredAccessor);
        if (accessor is null)
            return false;
        if (accessor.StaticAttributeText is not null
            || accessor.StaticLangMethod is not null
            || accessor.StaticZeroArgMethod is not null
            || accessor.StaticProperty is not null)
        {
            return true;
        }

        return (instance ?? TryGetCanonicalModel(modelType)) is not null
            && (accessor.InstanceLangMethod is not null
                || accessor.InstanceZeroArgMethod is not null
                || accessor.InstanceProperty is not null);
    }

    internal static string HumanizeHookTiming(string methodName)
    {
        if (string.IsNullOrWhiteSpace(methodName))
            return "Hook";

        var stripped = methodName;
        string? prefix = null;
        if (stripped.StartsWith("TryModify", StringComparison.Ordinal) && stripped.Length > "TryModify".Length)
        {
            prefix = "Modify ";
            stripped = stripped["TryModify".Length..];
        }
        else if (stripped.StartsWith("Modify", StringComparison.Ordinal) && stripped.Length > "Modify".Length)
        {
            prefix = "Modify ";
            stripped = stripped["Modify".Length..];
        }
        else if (stripped.StartsWith("After", StringComparison.Ordinal) && stripped.Length > "After".Length)
        {
            prefix = "After ";
            stripped = stripped["After".Length..];
        }
        else if (stripped.StartsWith("Before", StringComparison.Ordinal) && stripped.Length > "Before".Length)
        {
            prefix = "Before ";
            stripped = stripped["Before".Length..];
        }
        else if (stripped.StartsWith("Should", StringComparison.Ordinal) && stripped.Length > "Should".Length)
        {
            prefix = "Whether ";
            stripped = stripped["Should".Length..];
        }
        else if (stripped.StartsWith("On", StringComparison.Ordinal) && stripped.Length > "On".Length && char.IsUpper(stripped[2]))
        {
            prefix = "On ";
            stripped = stripped["On".Length..];
        }

        var words = SplitCamelCase(stripped);
        if (words.Length == 0)
            return methodName;
        if (prefix is not null)
            return prefix + words;
        return char.ToUpperInvariant(words[0]) + words[1..];
    }

    internal static string? FormatFallbackCall(Call call, Func<Value?, string?>? valueFormatter = null)
    {
        if (!IsMeaningfulFallbackCall(call.Method, call.Receiver))
            return null;

        var declaring = call.Method.DeclaringType;
        var methodName = call.Method.Name;
        var receiverPrefix = FormatReceiverPrefix(call, valueFormatter);

        string target;
        if (methodName.StartsWith("set_", StringComparison.Ordinal) && call.Method.IsSpecialName)
        {
            var prop = methodName[4..];
            var ownerName = receiverPrefix ?? FormatSimpleTypeName(declaring) ?? "obj";
            var parameters = call.Method.GetParameters();
            var valueParam = parameters.Length > 0 ? parameters[^1] : null;
            var rhs = call.Arguments.Length > 0
                ? (IsSensitiveUnverifiedMoveIdArgument(call.Method, valueParam, call.Arguments[^1])
                    ? "?"
                    : FormatFallbackArgument(call.Arguments[^1], valueParam, valueFormatter))
                : "?";
            target = $"set {ownerName}.{prop} = {rhs}";
        }
        else
        {
            var ownerName = receiverPrefix ?? FormatSimpleTypeName(declaring) ?? "";
            var genericSuffix = "";
            if (call.Method.IsGenericMethod)
            {
                var typeArgs = call.Method.GetGenericArguments()
                    .Select(FormatTypeShortName)
                    .ToArray();
                if (typeArgs.Length > 0)
                    genericSuffix = $"<{string.Join(", ", typeArgs)}>";
            }

            var formattedArgs = new List<string>(call.Arguments.Length);
            var parameters = call.Method.GetParameters();
            for (var i = 0; i < call.Arguments.Length; i++)
            {
                var arg = call.Arguments[i];
                var param = i < parameters.Length ? parameters[i] : null;
                if (IsNoiseArgument(arg, param))
                    continue;
                if (IsSensitiveUnverifiedMoveIdArgument(call.Method, param, arg))
                {
                    formattedArgs.Add("?");
                    continue;
                }
                formattedArgs.Add(FormatFallbackArgument(arg, param, valueFormatter));
            }

            var callName = string.IsNullOrEmpty(ownerName)
                ? $"{methodName}{genericSuffix}"
                : $"{ownerName}.{methodName}{genericSuffix}";
            target = $"{callName}({string.Join(", ", formattedArgs)})";
        }

        if (target.Length > MaxFallbackCallChars)
            target = target[..(MaxFallbackCallChars - 3)] + "...";
        return target;
    }

    private static bool IsSensitiveUnverifiedMoveIdArgument(
        MethodBase method,
        ParameterInfo? param,
        Value arg)
    {
        // Never leak unverified enemy move/state IDs (which may target HiddenIntent/Unknown moves) in [approx] fallbacks,
        // including through wrapper helper methods or constructors that forward a string argument into Stun/SetMoveImmediate/ForceCurrentState/NextMoveId.
        if (param?.ParameterType != typeof(string) && arg is not Constant { Data: string })
            return false;

        if (IsDirectSensitiveMoveTarget(method, param))
            return true;

        if (TransitivelyTargetsMoveTransition(method, [], depth: 0))
            return true;

        return false;
    }

    private static bool IsDirectSensitiveMoveTarget(MethodBase method, ParameterInfo? specificParam = null)
    {
        var declaring = method.DeclaringType;
        var methodName = method.Name;
        var isCoreAssembly = declaring?.Assembly == typeof(MonsterModel).Assembly;

        if (isCoreAssembly && declaring?.Name == "CreatureCmd" && methodName == "Stun")
            return true;

        if (isCoreAssembly
            && (declaring == typeof(MonsterModel) || declaring?.Name == "MonsterMoveStateMachine")
            && (methodName is "SetMoveImmediate" or "ForceCurrentState"
                || specificParam?.Name is "nextMoveId" or "stateId" or "moveId"))
        {
            return true;
        }

        if (isCoreAssembly && method is ConstructorInfo && declaring?.Name == "MoveState")
            return true;

        if (HasSensitiveMoveName(methodName))
            return true;

        if (specificParam is not null)
        {
            if (HasSensitiveMoveName(specificParam.Name))
                return true;
        }
        else
        {
            foreach (var p in method.GetParameters())
            {
                if (HasSensitiveMoveName(p.Name))
                    return true;
            }
        }

        return false;
    }

    private static bool HasSensitiveMoveName(string? name) =>
        !string.IsNullOrEmpty(name)
        && (name.Contains("move", StringComparison.OrdinalIgnoreCase)
            || name.Contains("stateId", StringComparison.OrdinalIgnoreCase)
            || name.Contains("nextState", StringComparison.OrdinalIgnoreCase));

    internal static bool IsTrustedBclType(Type? dt)
    {
        if (dt is null)
            return false;
        var ns = dt.Namespace ?? string.Empty;
        if (ns != "System"
            && !ns.StartsWith("System.", StringComparison.Ordinal)
            && ns != "Microsoft"
            && !ns.StartsWith("Microsoft.", StringComparison.Ordinal))
        {
            return false;
        }
        var asm = dt.Assembly;
        if (asm == typeof(object).Assembly || asm == typeof(Enumerable).Assembly)
            return true;
        var asmName = asm.GetName();
        var name = asmName.Name ?? string.Empty;
        return (name == "System.Private.CoreLib"
                || name == "netstandard"
                || name == "mscorlib"
                || name.StartsWith("System.", StringComparison.Ordinal)
                || name.StartsWith("Microsoft.", StringComparison.Ordinal))
            && asmName.GetPublicKeyToken() is { Length: > 0 };
    }

    private static bool TransitivelyTargetsMoveTransition(MethodBase method, HashSet<MethodBase> visiting, int depth)
    {
        if (IsDirectSensitiveMoveTarget(method))
            return true;

        var dt = method.DeclaringType;
        // Interface virtual calls (e.g. IProgress<string>.Report), overridable virtual calls on unsealed
        // classes (e.g. TextWriter.WriteLine), delegate invocations, and reflection invocations can forward
        // a string argument to an arbitrary implementation; always fail closed before BCL trust checks.
        if (dt is not null
            && (dt.IsInterface
                || (method.IsVirtual && !method.IsFinal && !dt.IsSealed)
                || typeof(Delegate).IsAssignableFrom(dt)
                || typeof(MethodBase).IsAssignableFrom(dt)))
        {
            return true;
        }
        if (IsTrustedBclType(dt))
        {
            return false;
        }
        // Only the native STS2 Core command classes are trusted not to accept enemy move/state IDs
        // (prevents third-party Mods defining a namesake CardCmd wrapper or System.Custom.* namespace from bypassing redaction).
        if (dt?.Assembly == typeof(MonsterModel).Assembly
            && string.Equals(dt.Namespace, "MegaCrit.Sts2.Core.Commands", StringComparison.Ordinal)
            && dt.Name is "CardCmd" or "PlayerCmd" or "PowerCmd" or "RelicCmd" or "OrbCmd" or "PotionCmd" or "SfxCmd" or "VfxCmd")
        {
            return false;
        }

        // Fail closed when recursion limit is exceeded, method is virtual/unreadable, or body is incomplete
        // so deep neutral-named wrapper chains cannot smuggle unverified move IDs into [approx] output.
        if (depth > 3 || method.IsVirtual || method.GetMethodBody() is null)
            return true;
        if (!visiting.Add(method))
            return true;

        try
        {
            var execMethod = NativeRuleBody.ResolveExecutionMethod(method);
            if (execMethod is null)
                return true;
            var instructions = PatchProcessor.GetOriginalInstructions(execMethod);
            if (instructions is null)
                return true;
            var stateMachineType = execMethod.DeclaringType is { } edt && typeof(IAsyncStateMachine).IsAssignableFrom(edt)
                ? edt
                : null;
            foreach (var inst in instructions)
            {
                if (inst.opcode == OpCodes.Stelem_Ref || inst.opcode == OpCodes.Stind_Ref)
                    return true;
                if ((inst.opcode == OpCodes.Stfld || inst.opcode == OpCodes.Stsfld)
                    && inst.operand is FieldInfo fi
                    && fi.DeclaringType != stateMachineType
                    && (fi.FieldType == typeof(string) || fi.FieldType == typeof(object)))
                {
                    return true;
                }
                // Inspect EVERY raw-IL call (including calls inside catch/finally/fault handlers that
                // NativeRuleBody skips) so delegate/move forwarding cannot hide inside exception handlers.
                if ((inst.opcode == OpCodes.Call || inst.opcode == OpCodes.Callvirt || inst.opcode == OpCodes.Newobj)
                    && inst.operand is MethodBase rawCallee)
                {
                    if (rawCallee is ConstructorInfo && rawCallee.DeclaringType == typeof(object))
                        continue;
                    if (rawCallee.DeclaringType == stateMachineType)
                        continue;
                    if (IsDirectSensitiveMoveTarget(rawCallee))
                        return true;
                    if (TransitivelyTargetsMoveTransition(rawCallee, visiting, depth + 1))
                        return true;
                }
            }

            var body = NativeRuleBody.Read(method);
            if (body.Incomplete)
                return true;
            foreach (var step in body.Calls)
            {
                var callee = step.Call.Method;
                if (IsDirectSensitiveMoveTarget(callee))
                    return true;
                if (TransitivelyTargetsMoveTransition(callee, visiting, depth + 1))
                    return true;
            }
            return false;
        }
        catch
        {
            return true;
        }
        finally
        {
            visiting.Remove(method);
        }
    }

    internal static string? DescribeFallbackMethod(
        MethodInfo method,
        NativeRuleText? ruleText = null,
        int maxCalls = MaxFallbackCallsPerMethod,
        IReadOnlySet<(int Epoch, int Index, string ActionKey)>? coveredSteps = null)
    {
        // Skip purely cosmetic/UI-text hooks.
        if (method.Name is "ModifyExtraRestSiteHealText")
            return null;

        try
        {
            var assumeCombatInProgress = !string.Equals(method.Name, "AfterObtained", StringComparison.Ordinal);
            var body = NativeRuleBody.Read(method, assumeCombatInProgress: assumeCombatInProgress);
            Func<Value?, string?>? formatter = ruleText is not null ? ruleText.TryFormatValueForFallback : null;
            var liveTerminals = ruleText is not null
                ? body.Terminals.Where(t => ruleText.AreConditionsLiveForCurrentRun(t.Conditions)).ToArray()
                : body.Terminals.ToArray();

            var snippets = new List<string>();

            // Group live steps by IL site so divergent branch arguments at the same instruction
            // never collapse into unconditional calls, while preserving multiple independent call sites.
            foreach (var siteGroup in body.Calls.GroupBy(step => (step.Epoch, step.Index))
                .OrderBy(g => (g.Key.Epoch, g.Max(s => s.Order), g.Key.Index)))
            {
                if (snippets.Count >= maxCalls)
                    break;

                var liveCandidates = new List<(Step Step, string Snippet, string CallKey)>();
                foreach (var step in siteGroup)
                {
                    if (ruleText is not null && !ruleText.AreConditionsLiveForCurrentRun(step.Conditions))
                        continue;
                    if (FormatFallbackCall(step.Call, formatter) is not { } callSnippet)
                        continue;
                    liveCandidates.Add((step, callSnippet, NativeRuleText.CallKey(step.Call)));
                }

                if (liveCandidates.Count == 0)
                    continue;

                var distinctSiteKeys = liveCandidates
                    .Select(c => c.CallKey)
                    .Distinct(StringComparer.Ordinal)
                    .Count();
                var totalLiveAtSite = siteGroup.Count(s => ruleText is null || ruleText.AreConditionsLiveForCurrentRun(s.Conditions));
                var allStepsSameSemantics = distinctSiteKeys == 1 && liveCandidates.Count == totalLiveAtSite;

                var siteSeen = new HashSet<string>(StringComparer.Ordinal);
                foreach (var (step, callSnippet, callKey) in liveCandidates)
                {
                    if (snippets.Count >= maxCalls)
                        break;
                    if (coveredSteps is not null
                        && coveredSteps.Contains((step.Epoch, step.Index, callKey)))
                    {
                        continue;
                    }

                    var entry = DecorateWithGuard(callSnippet, step, liveTerminals, body.Incomplete, allStepsSameSemantics, ruleText, method.Name);
                    if (entry is null)
                        continue;
                    if (siteSeen.Add(entry))
                        snippets.Add(entry);
                }
            }

            if (snippets.Count == 0
                && method.ReturnType != typeof(void)
                && method.ReturnType != typeof(Task)
                && method.ReturnType != typeof(bool))
            {
                var liveReturns = new List<(Result Ret, string ValueText, string ValueKey)>();
                var totalLiveReturns = 0;
                foreach (var ret in body.Returns)
                {
                    if (ruleText is not null && !ruleText.AreConditionsLiveForCurrentRun(ret.Conditions))
                        continue;
                    totalLiveReturns++;
                    var val = FormatFallbackValue(ret.Value, formatter);
                    if (val == "?" || val.Contains("..ctor", StringComparison.Ordinal) || val.Contains('<', StringComparison.Ordinal))
                        continue;
                    liveReturns.Add((ret, val, NativeRuleText.ValueKey(ret.Value)));
                }

                if (liveReturns.Count > 0)
                {
                    var distinctValueKeys = liveReturns.Select(r => r.ValueKey).Distinct(StringComparer.Ordinal).Count();
                    var allReturnedSame = !body.Incomplete
                        && liveReturns.Count == totalLiveReturns
                        && distinctValueKeys == 1
                        && liveTerminals.Length > 0
                        && liveTerminals.All(t => t.Returned);
                    if (allReturnedSame)
                        return $"returns {liveReturns[0].ValueText}";

                    var returnClauses = new List<string>();
                    foreach (var (ret, val, _) in liveReturns)
                    {
                        var clause = DecorateReturnWithGuard($"returns {val}", ret.Conditions, ruleText, method.Name);
                        if (clause is null)
                            continue;
                        if (!returnClauses.Contains(clause, StringComparer.Ordinal))
                            returnClauses.Add(clause);
                        if (returnClauses.Count >= 3)
                            break;
                    }
                    if (returnClauses.Count > 0)
                        return string.Join("; ", returnClauses);
                }
            }

            return snippets.Count > 0 ? string.Join("; ", snippets) : null;
        }
        catch
        {
            return null;
        }
    }

    internal static (IReadOnlyList<string> Lines, bool HasExternalPatches) ReadExternalHarmonyPatches(
        IEnumerable<MethodBase> methods,
        NativeRuleText? ruleText = null)
    {
        List<string>? lines = null;
        var seenMethods = new HashSet<MethodBase>();
        var seenLines = new HashSet<string>(StringComparer.Ordinal);

        foreach (var rawMethod in methods)
        {
            foreach (var (method, label) in ExpandWithAsyncMoveNext(rawMethod))
            {
                if (!seenMethods.Add(method))
                    continue;

                Patches? patchInfo;
                try
                {
                    lock (NativeRuleBody.IlReadGate)
                        patchInfo = Harmony.GetPatchInfo(method);
                }
                catch
                {
                    continue;
                }

                if (patchInfo is null)
                    continue;

                CollectPatchGroup(patchInfo.Prefixes, "before", label, isPrefix: true, ruleText, ref lines, seenLines);
                CollectPatchGroup(patchInfo.Postfixes, "after", label, isPrefix: false, ruleText, ref lines, seenLines);
                CollectOpaquePatchGroup(patchInfo.Transpilers, "transpiler", label, ref lines, seenLines);
                CollectOpaquePatchGroup(patchInfo.Finalizers, "finalizer", label, ref lines, seenLines);
            }
        }

        return lines is { Count: > 0 } ? (lines, true) : ([], false);
    }

    internal static IReadOnlyList<string> FindExternalHarmonyPatchOwners(IEnumerable<MethodBase> methods)
    {
        HashSet<string>? owners = null;
        var seenMethods = new HashSet<MethodBase>();
        foreach (var rawMethod in methods)
        {
            foreach (var (method, _) in ExpandWithAsyncMoveNext(rawMethod))
            {
                if (!seenMethods.Add(method))
                    continue;
                Patches? patchInfo;
                try
                {
                    lock (NativeRuleBody.IlReadGate)
                        patchInfo = Harmony.GetPatchInfo(method);
                }
                catch
                {
                    continue;
                }
                if (patchInfo is null)
                    continue;

                AddExternalOwners(patchInfo.Prefixes, ref owners);
                AddExternalOwners(patchInfo.Postfixes, ref owners);
                AddExternalOwners(patchInfo.Transpilers, ref owners);
                AddExternalOwners(patchInfo.Finalizers, ref owners);
            }
        }

        return owners is { Count: > 0 } ? owners.Order(StringComparer.Ordinal).ToArray() : [];
    }

    internal static IReadOnlyList<MethodInfo> CollectInspectableMethods(Type modelType)
    {
        return InspectableMethodCache.GetOrAdd(modelType, static type =>
        {
            const BindingFlags flags = BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly;
            var methods = new List<MethodInfo>();
            var seen = new HashSet<MethodInfo>();
            for (var current = type; current is not null && !RootModelBaseTypes.Contains(current); current = current.BaseType)
            {
                foreach (var method in current.GetMethods(flags))
                {
                    if (method.IsAbstract || method.ContainsGenericParameters)
                        continue;
                    if (method.IsSpecialName && !method.Name.StartsWith("get_", StringComparison.Ordinal))
                        continue;
                    if (method.GetMethodBody() is null)
                        continue;
                    if (seen.Add(method))
                        methods.Add(method);
                }
            }
            return methods.ToArray();
        });
    }

    internal static string AppendExternalPatchLines(string? existing, IReadOnlyList<string> patchLines)
    {
        var patchBlock = string.Join("\n", patchLines);
        return string.IsNullOrWhiteSpace(existing) ? patchBlock : $"{existing}\n{patchBlock}";
    }

    /// <summary>
    /// Returns true only when a third-party method's IL body can be proven to contain
    /// exclusively pure presentation/logging/benign operations with zero gameplay writes.
    /// Never guesses by CLR type name alone.
    /// </summary>
    internal static bool IsThirdPartyPresentationCall(MethodBase method)
    {
        if (method is not MethodInfo info)
            return false;
        var type = info.DeclaringType;
        if (type is null || IsVanillaModelAssembly(type.Assembly))
            return false;
        var ns = type.Namespace ?? "";
        if (ns == "System" || ns.StartsWith("System.", StringComparison.Ordinal)
            || ns == "Microsoft" || ns.StartsWith("Microsoft.", StringComparison.Ordinal))
        {
            return false;
        }
        if (info.ReturnType != typeof(void) && info.ReturnType != typeof(Task))
            return false;
        if (info.IsAbstract || info.IsVirtual || info.ContainsGenericParameters || info.GetMethodBody() is null)
            return false;

        return ProvenThirdPartyPresentationCache.GetOrAdd(info, static m => IsProvenPurePresentation(m, [], 0));
    }

    private static readonly ConcurrentDictionary<MethodInfo, bool> SideEffectingGetterCache = new();

    internal static bool IsSideEffectingThirdPartyGetter(MethodBase method)
    {
        if (method is not MethodInfo getter
            || !getter.IsSpecialName
            || !getter.Name.StartsWith("get_", StringComparison.Ordinal)
            || getter.GetParameters().Length != 0)
        {
            return false;
        }
        var type = getter.DeclaringType;
        if (type is null || IsVanillaModelAssembly(type.Assembly))
            return false;
        var ns = type.Namespace ?? "";
        if (ns == "System" || ns.StartsWith("System.", StringComparison.Ordinal)
            || ns == "Microsoft" || ns.StartsWith("Microsoft.", StringComparison.Ordinal))
        {
            return false;
        }
        if (getter.ContainsGenericParameters)
            return false;
        if (getter.IsAbstract || getter.IsVirtual || getter.GetMethodBody() is null)
        {
            // Conservatively flag unresolvable/virtual third-party getters unless they override a vanilla base getter.
            return !IsVanillaModelAssembly(getter.GetBaseDefinition().DeclaringType?.Assembly);
        }
        return SideEffectingGetterCache.GetOrAdd(getter, static m => HasGetterSideEffects(m, [], 0));
    }

    private static bool ContainsExternalArrayStore(MethodInfo method)
    {
        try
        {
            foreach (var (target, _) in ExpandWithAsyncMoveNext(method))
            {
                foreach (var inst in NativeRuleBody.ReadOriginalInstructions(target))
                {
                    var name = inst.opcode.Name;
                    if (name is not null && name.StartsWith("stelem", StringComparison.Ordinal))
                        return true;
                }
            }
        }
        catch
        {
            return true;
        }
        return false;
    }

    private static bool HasGetterSideEffects(MethodInfo getter, HashSet<MethodInfo> visiting, int depth)
    {
        if (depth > 2 || !visiting.Add(getter))
            return true;
        try
        {
            var body = NativeRuleBody.Read(getter);
            if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0 || body.OutStores.Count > 0
                || ContainsExternalArrayStore(getter))
                return true;
            foreach (var step in body.Calls)
            {
                var callee = step.Call.Method;
                if (callee is MethodInfo nestedGetter
                    && nestedGetter.IsSpecialName
                    && nestedGetter.Name.StartsWith("get_", StringComparison.Ordinal)
                    && nestedGetter.GetParameters().Length == 0
                    && nestedGetter.DeclaringType is { } ngt
                    && !IsVanillaModelAssembly(ngt.Assembly)
                    && !(ngt.Namespace is "System" || ngt.Namespace?.StartsWith("System.", StringComparison.Ordinal) == true))
                {
                    if (nestedGetter.IsAbstract || nestedGetter.IsVirtual || nestedGetter.ContainsGenericParameters
                        || nestedGetter.GetMethodBody() is null
                        || HasGetterSideEffects(nestedGetter, visiting, depth + 1))
                    {
                        return true;
                    }
                    continue;
                }
                if (IsMeaningfulFallbackCall(callee, step.Call.Receiver))
                    return true;
            }
            return false;
        }
        catch
        {
            return true;
        }
        finally
        {
            visiting.Remove(getter);
        }
    }

    internal static bool IsMeaningfulFallbackCall(MethodBase method, Value? receiver = null)
    {
        if (method is ConstructorInfo)
            return false;
        if (method is not MethodInfo info)
            return false;

        var type = info.DeclaringType;
        if (type is null)
            return false;
        if (info.Name.Contains('<', StringComparison.Ordinal) || type.Name.Contains('<', StringComparison.Ordinal))
            return false;

        var ns = type.Namespace ?? "";
        if (ns == "System.Collections.Generic"
            && receiver is Input
            && info.Name is "Add" or "AddRange" or "Remove" or "RemoveAll" or "Insert" or "Clear")
        {
            return true;
        }
        if (ns == "System" || ns.StartsWith("System.", StringComparison.Ordinal))
            return false;
        if (ns == "Microsoft" || ns.StartsWith("Microsoft.", StringComparison.Ordinal))
            return false;
        if (ns == "HarmonyLib" || ns.StartsWith("HarmonyLib.", StringComparison.Ordinal))
            return false;
        if (NativeRuleText.IsPresentationCall(info) || IsThirdPartyPresentationCall(info))
            return false;

        // Filter out logging, telemetry, run-history bookkeeping, internal target wiring, and visual preview helpers.
        if (type.Name is "Log" or "SentryService" or "TaskHelper" or "PlayerMapPointHistoryEntry"
            || type.Name.EndsWith("Logger", StringComparison.Ordinal)
            || type.Name.EndsWith("Telemetry", StringComparison.Ordinal)
            || type.Name.EndsWith("Analytics", StringComparison.Ordinal))
        {
            return false;
        }
        if ((type.Name == "CardCmd" && info.Name is "Preview" or "PreviewCardPileAdd")
            || (type == typeof(PowerModel) && info.Name == "set_Target")
            || info.Name is "DoActivateVisuals")
        {
            return false;
        }
        if (info.Name == "set_BaseValue"
            && type.Name.EndsWith("Var", StringComparison.Ordinal)
            && receiver is Call { Method.Name: "get_Item", Arguments: [Constant { Data: "DisplayAmount" }] })
        {
            return false;
        }

        if (info.IsSpecialName)
        {
            if (info.Name.StartsWith("set_", StringComparison.Ordinal))
                return !info.Name.Equals("set_Status", StringComparison.Ordinal);
            return IsSideEffectingThirdPartyGetter(info);
        }

        if (info.Name is "GetEnumerator" or "MoveNext" or "Dispose" or "ToString" or "Equals" or "GetHashCode"
            or "AssertMutable" or "GetInternalData" or "ToMutable" or "GetCanonicalModel")
        {
            return false;
        }

        // Only surface void/Task side-effecting calls or explicit *Cmd / Hook methods.
        if (info.ReturnType == typeof(void) || info.ReturnType == typeof(Task)
            || (info.ReturnType.IsGenericType && info.ReturnType.GetGenericTypeDefinition() == typeof(Task<>)))
        {
            return true;
        }

        return type.Name.EndsWith("Cmd", StringComparison.Ordinal)
            || type.Name.EndsWith("Command", StringComparison.Ordinal)
            || type.Name == "Hook";
    }

    private static bool IsProvenPurePresentation(MethodInfo method, HashSet<MethodInfo> visiting, int depth)
    {
        if (depth > 2 || !visiting.Add(method))
            return false;

        try
        {
            var execMethod = NativeRuleBody.ResolveExecutionMethod(method);
            var ehClauses = execMethod?.GetMethodBody()?.ExceptionHandlingClauses;
            if (ehClauses is { Count: > 0 })
            {
                var isAsyncStateMachine = execMethod?.DeclaringType is { } edt
                    && typeof(IAsyncStateMachine).IsAssignableFrom(edt);
                // Async state machines emit a single outer catch(Exception) wrapper; any other
                // catch/finally/fault clause may hide non-presentation side effects skipped by NativeRuleBody.
                if (!isAsyncStateMachine
                    || ehClauses.Count > 1
                    || ehClauses[0].Flags != ExceptionHandlingClauseOptions.Clause)
                {
                    return false;
                }
            }

            var assumeCombatInProgress = !string.Equals(method.Name, "AfterObtained", StringComparison.Ordinal);
            var body = NativeRuleBody.Read(method, assumeCombatInProgress: assumeCombatInProgress);
            if (body.Incomplete || body.Writes.Count > 0 || body.FieldSteps.Count > 0 || body.OutStores.Count > 0
                || ContainsExternalArrayStore(method))
                return false;

            foreach (var step in body.Calls)
            {
                var callee = step.Call.Method;
                if (NativeRuleText.IsCorePresentationCall(callee))
                    continue;
                var ct = callee.DeclaringType;
                var cns = ct?.Namespace ?? "";
                if (cns is "System.Runtime.CompilerServices" or "System.Threading.Tasks"
                    || ct == typeof(IDisposable) || ct == typeof(Math) || ct == typeof(string) || ct == typeof(object)
                    || ct == typeof(Console) || ct == typeof(System.Diagnostics.Debug) || ct == typeof(System.Diagnostics.Trace))
                {
                    continue;
                }
                if (callee is MethodInfo getter && getter.IsSpecialName && getter.Name.StartsWith("get_", StringComparison.Ordinal)
                    && getter.GetParameters().Length == 0)
                {
                    if (cns == "System" || cns.StartsWith("System.", StringComparison.Ordinal)
                        || IsVanillaModelAssembly(ct?.Assembly))
                    {
                        continue;
                    }
                    if (!getter.IsAbstract && !getter.IsVirtual && !getter.ContainsGenericParameters
                        && getter.GetMethodBody() is not null
                        && IsProvenPurePresentation(getter, visiting, depth + 1))
                    {
                        continue;
                    }
                    return false;
                }
                if (callee is MethodInfo nested
                    && !nested.IsAbstract && !nested.IsVirtual && !nested.ContainsGenericParameters
                    && nested.GetMethodBody() is not null
                    && nested.DeclaringType is { } nt && !IsVanillaModelAssembly(nt.Assembly)
                    && (nested.ReturnType == typeof(void) || nested.ReturnType == typeof(Task))
                    && IsProvenPurePresentation(nested, visiting, depth + 1))
                {
                    continue;
                }
                return false;
            }
            return true;
        }
        catch
        {
            return false;
        }
        finally
        {
            visiting.Remove(method);
        }
    }

    private static IEnumerable<(MethodBase Method, string Label)> ExpandWithAsyncMoveNext(MethodBase? method)
    {
        if (method is null)
            yield break;
        yield return (method, method.Name);
        if (method is MethodInfo info)
        {
            MethodInfo? moveNext = null;
            try
            {
                if (info.GetCustomAttribute<AsyncStateMachineAttribute>() is { StateMachineType: { } smType })
                    moveNext = smType.GetMethod("MoveNext", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            }
            catch
            {
                moveNext = null;
            }
            if (moveNext is not null)
                yield return (moveNext, info.Name);
        }
    }

    private static void AddExternalOwners(IReadOnlyCollection<Patch>? patches, ref HashSet<string>? owners)
    {
        if (patches is null || patches.Count == 0)
            return;
        foreach (var patch in patches)
        {
            if (!IgnoredHarmonyOwners.Contains(patch.owner))
                (owners ??= new HashSet<string>(StringComparer.Ordinal)).Add(patch.owner);
        }
    }

    private static string? DecorateWithGuard(
        string callSnippet,
        Step step,
        Terminal[] liveTerminals,
        bool bodyIncomplete,
        bool allStepsSameSemantics,
        NativeRuleText? ruleText,
        string? hookName = null)
    {
        if (step.Conditions.Length == 0)
            return callSnippet;

        var key = (step.Epoch, step.Index);
        var unconditional = !bodyIncomplete
            && allStepsSameSemantics
            && liveTerminals.Length > 0
            && liveTerminals.All(t => t.Visited.Contains(key));
        if (unconditional)
            return callSnippet;

        if (ruleText is not null)
        {
            var (guardText, isNever) = ruleText.TryFormatGuardForFallback(step.Conditions, hookName);
            if (isNever)
                return null;
            if (!string.IsNullOrWhiteSpace(guardText))
                return $"if {guardText}: {callSnippet}";
        }

        return $"conditional: {callSnippet}";
    }

    private static string? DecorateReturnWithGuard(string returnSnippet, Test[] conditions, NativeRuleText? ruleText, string? hookName = null)
    {
        if (conditions.Length == 0)
            return returnSnippet;
        if (ruleText is not null)
        {
            var (guardText, isNever) = ruleText.TryFormatGuardForFallback(conditions, hookName);
            if (isNever)
                return null;
            if (!string.IsNullOrWhiteSpace(guardText))
                return $"if {guardText}: {returnSnippet}";
        }
        return $"conditional: {returnSnippet}";
    }

    private static string? FormatReceiverPrefix(Call call, Func<Value?, string?>? valueFormatter)
    {
        if (call.Method.IsStatic || call.Receiver is null || call.Receiver is Input { Name: "this" })
            return null;
        var formatted = FormatFallbackValue(call.Receiver, valueFormatter);
        if (formatted is "?" or "self" or "null")
            return null;
        return formatted;
    }

    private static string? TryInvokeDeclaredMethod(MethodInfo? method, object? instance, object?[] args)
    {
        if (method is null)
            return null;
        return method.Invoke(instance, args) is string text && !string.IsNullOrWhiteSpace(text)
            ? text.Trim()
            : null;
    }

    private static string? TryReadDeclaredProperty(PropertyInfo? prop, object? instance)
    {
        if (prop is null)
            return null;
        return prop.GetValue(instance) is string text && !string.IsNullOrWhiteSpace(text)
            ? text.Trim()
            : null;
    }

    private static void CollectPatchGroup(
        IReadOnlyCollection<Patch>? patches,
        string timing,
        string targetLabel,
        bool isPrefix,
        NativeRuleText? ruleText,
        ref List<string>? lines,
        HashSet<string> seenLines)
    {
        if (patches is null || patches.Count == 0)
            return;

        foreach (var patch in patches)
        {
            if (IgnoredHarmonyOwners.Contains(patch.owner))
                continue;

            var qualifiers = new List<string>();
            string? summary = null;
            try
            {
                if (patch.PatchMethod is { } patchMethod)
                {
                    if (isPrefix && patchMethod.ReturnType == typeof(bool))
                        qualifiers.Add("may skip original");
                    if (patchMethod.GetParameters().Any(p => p.Name == "__result" && p.ParameterType.IsByRef))
                        qualifiers.Add("may modify result");

                    var reader = ruleText ?? new NativeRuleText();
                    var (effects, incomplete, covered) = reader.ReadEffectsForCompatibility(patchMethod);
                    if (!incomplete && effects.Count > 0)
                    {
                        summary = string.Join("; ", effects);
                    }
                    else
                    {
                        var fallback = DescribeFallbackMethod(patchMethod, reader, coveredSteps: covered);
                        if (effects.Count > 0 && fallback is not null)
                            summary = $"{string.Join("; ", effects)}; [approx, order unconfirmed] {fallback}";
                        else if (effects.Count > 0)
                            summary = string.Join("; ", effects);
                        else if (fallback is not null)
                            summary = $"[approx] {fallback}";
                    }
                }
            }
            catch
            {
                // Isolate per-patch extraction failures; preserve base text and emit an opaque patch note.
                summary = null;
            }

            var qualifierText = qualifiers.Count > 0 ? $" ({string.Join(", ", qualifiers)})" : "";
            var body = summary ?? "modifies behavior";
            var line = $"Mod patch ({patch.owner}, {timing} {targetLabel}){qualifierText}: {body}";
            if (seenLines.Add(line))
                (lines ??= []).Add(line);
        }
    }

    private static void CollectOpaquePatchGroup(
        IReadOnlyCollection<Patch>? patches,
        string kind,
        string targetLabel,
        ref List<string>? lines,
        HashSet<string> seenLines)
    {
        if (patches is null || patches.Count == 0)
            return;

        foreach (var patch in patches)
        {
            if (IgnoredHarmonyOwners.Contains(patch.owner))
                continue;
            var line = $"Mod patch ({patch.owner}, {kind} on {targetLabel}): runtime behavior modified";
            if (seenLines.Add(line))
                (lines ??= []).Add(line);
        }
    }

    private static DeclaredMechanismAccessor? ResolveDeclaredAccessor(Type modelType)
    {
        if (IsVanillaModelAssembly(modelType.Assembly))
            return null;

        string? attrText = null;
        PropertyInfo? instanceProp = null;
        PropertyInfo? staticProp = null;
        MethodInfo? instanceLangMethod = null;
        MethodInfo? staticLangMethod = null;
        MethodInfo? instanceZeroArgMethod = null;
        MethodInfo? staticZeroArgMethod = null;

        const BindingFlags declaredFlags = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static | BindingFlags.DeclaredOnly;

        // Walk subclass-first across non-vanilla ancestors to honor inheritance without AmbiguousMatchException.
        for (var current = modelType; current is not null && !IsVanillaModelAssembly(current.Assembly) && current != typeof(object); current = current.BaseType)
        {
            if (attrText is null)
            {
                try
                {
                    foreach (var data in current.GetCustomAttributesData())
                    {
                        var attrName = data.AttributeType.Name;
                        if (!string.Equals(attrName, "Sts2AgentMechanismAttribute", StringComparison.Ordinal)
                            && !string.Equals(attrName, "AgentMechanismAttribute", StringComparison.Ordinal))
                        {
                            continue;
                        }

                        foreach (var named in data.NamedArguments)
                        {
                            if (named.MemberName is "Text" or "Mechanism" or "Description" or "Rule"
                                && named.TypedValue.Value is string namedText
                                && !string.IsNullOrWhiteSpace(namedText))
                            {
                                attrText = namedText.Trim();
                                break;
                            }
                        }

                        if (attrText is null && data.ConstructorArguments.Count == 1
                            && data.ConstructorArguments[0].Value is string ctorText
                            && !string.IsNullOrWhiteSpace(ctorText))
                        {
                            attrText = ctorText.Trim();
                        }

                        if (attrText is not null)
                            break;
                    }
                }
                catch
                {
                    // Ignore unreadable custom attribute metadata on third-party types.
                }
            }

            try
            {
                foreach (var method in current.GetMethods(declaredFlags))
                {
                    if (method.Name != "GetAgentMechanismText" || method.ReturnType != typeof(string) || method.ContainsGenericParameters)
                        continue;
                    var parameters = method.GetParameters();
                    if (parameters.Length == 1 && parameters[0].ParameterType == typeof(string))
                    {
                        if (method.IsStatic)
                            staticLangMethod ??= method;
                        else
                            instanceLangMethod ??= method;
                    }
                    else if (parameters.Length == 0)
                    {
                        if (method.IsStatic)
                            staticZeroArgMethod ??= method;
                        else
                            instanceZeroArgMethod ??= method;
                    }
                }
            }
            catch
            {
                // Ignore reflection errors on custom methods.
            }

            try
            {
                foreach (var prop in current.GetProperties(declaredFlags))
                {
                    if (prop.Name != "AgentMechanismText" || prop.PropertyType != typeof(string) || !prop.CanRead || prop.GetIndexParameters().Length != 0)
                        continue;
                    if (prop.GetMethod?.IsStatic == true)
                        staticProp ??= prop;
                    else
                        instanceProp ??= prop;
                }
            }
            catch
            {
                // Ignore reflection errors on custom properties.
            }
        }

        if (attrText is null
            && instanceProp is null && staticProp is null
            && instanceLangMethod is null && staticLangMethod is null
            && instanceZeroArgMethod is null && staticZeroArgMethod is null)
        {
            return null;
        }

        return new DeclaredMechanismAccessor(
            attrText,
            instanceProp,
            staticProp,
            instanceLangMethod,
            staticLangMethod,
            instanceZeroArgMethod,
            staticZeroArgMethod);
    }

    private static bool IsNoiseArgument(Value arg, ParameterInfo? parameter)
    {
        var paramName = parameter?.Name ?? "";
        var paramTypeName = parameter?.ParameterType.Name ?? "";
        if (paramTypeName.Contains("ChoiceContext", StringComparison.Ordinal)
            || paramTypeName == "CancellationToken"
            || paramName is "choiceContext" or "cancellationToken" or "previewStyle" or "cardPreviewStyle")
        {
            return true;
        }
        if (arg is Constant { Data: null })
        {
            if (paramName.Contains("vfx", StringComparison.OrdinalIgnoreCase)
                || paramName.Contains("sfx", StringComparison.OrdinalIgnoreCase)
                || paramName.Contains("anim", StringComparison.OrdinalIgnoreCase)
                || paramName.Contains("cardSource", StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
        }
        if (arg is Call { Method: ConstructorInfo { DeclaringType.Name: var ctorName } }
            && ctorName.Contains("ChoiceContext", StringComparison.Ordinal))
        {
            return true;
        }
        return false;
    }

    private static string FormatFallbackArgument(Value value, ParameterInfo? parameter, Func<Value?, string?>? valueFormatter)
    {
        if (parameter is not null)
        {
            var paramType = Nullable.GetUnderlyingType(parameter.ParameterType) ?? parameter.ParameterType;
            if (paramType == typeof(bool) && value is Constant { Data: int intBool })
                return intBool == 0 ? "false" : "true";
            if (paramType.IsEnum && value is Constant { Data: int or byte or sbyte or short or ushort or uint or long or ulong } c)
            {
                try
                {
                    var enumValue = Enum.ToObject(paramType, c.Data!);
                    return enumValue.ToString() ?? FormatFallbackValue(value, valueFormatter);
                }
                catch
                {
                    // Fall back to default formatting.
                }
            }
        }
        return FormatFallbackValue(value, valueFormatter);
    }

    private static string? FormatSimpleTypeName(Type? type)
    {
        if (type is null)
            return null;
        var name = type.Name;
        var tick = name.IndexOf('`');
        return tick >= 0 ? name[..tick] : name;
    }

    private static string FormatFallbackValue(Value? value, Func<Value?, string?>? valueFormatter, int depth = 0)
    {
        if (value is null || depth > 2)
            return "?";

        if (depth == 0 && valueFormatter is not null)
        {
            try
            {
                if (valueFormatter(value) is { Length: > 0 } formatted && formatted.Length <= 48)
                    return formatted;
            }
            catch
            {
                // Fall back to structural formatting below.
            }
        }

        return value switch
        {
            Constant { Data: null } => "null",
            Constant { Data: bool b } => b ? "true" : "false",
            Constant { Data: string s } => s.Length <= 24 ? $"\"{s}\"" : $"\"{s[..21]}...\"",
            Constant { Data: Type t } => FormatTypeShortName(t),
            Constant { Data: IFormattable num } => num.ToString(null, CultureInfo.InvariantCulture),
            Constant { Data: var other } => other.ToString() ?? "?",
            Input { Name: "this" } => "self",
            Input { Name: var name } => name,
            Field { Member.Name: var name } => name.TrimStart('_'),
            Call { Method: { Name: "GetResult", DeclaringType.Name: var awaiterName } }
                when awaiterName.StartsWith("TaskAwaiter", StringComparison.Ordinal) => "result",
            Call { Method: { Name: "get_Current" }, Receiver: Call { Method.Name: "GetEnumerator" } } => "item",
            Call { Method: { Name: "op_Multiply", DeclaringType.Name: "Decimal" }, Arguments: [var lhs, var rhs] } =>
                $"({FormatFallbackValue(lhs, valueFormatter, depth + 1)} × {FormatFallbackValue(rhs, valueFormatter, depth + 1)})",
            Call { Method: { Name: "op_Addition", DeclaringType.Name: "Decimal" }, Arguments: [var lhs, var rhs] } =>
                $"({FormatFallbackValue(lhs, valueFormatter, depth + 1)} + {FormatFallbackValue(rhs, valueFormatter, depth + 1)})",
            Call { Method: { Name: "op_Subtraction", DeclaringType.Name: "Decimal" }, Arguments: [var lhs, var rhs] } =>
                $"({FormatFallbackValue(lhs, valueFormatter, depth + 1)} - {FormatFallbackValue(rhs, valueFormatter, depth + 1)})",
            Call { Method: { Name: "ToList", DeclaringType.Name: "Enumerable" }, Arguments: [var seq] } =>
                FormatFallbackValue(seq, valueFormatter, depth + 1),
            Call { Method: ConstructorInfo { DeclaringType: var ctorType } } =>
                $"new {FormatSimpleTypeName(ctorType) ?? "object"}(...)",
            Call { Method: var m, Receiver: var recv } when m.IsSpecialName && m.Name.StartsWith("get_", StringComparison.Ordinal) =>
                recv is null || recv is Input { Name: "this" }
                    ? m.Name[4..]
                    : $"{FormatFallbackValue(recv, valueFormatter, depth + 1)}.{m.Name[4..]}",
            Call { Method: var m } => m.DeclaringType is { } dt
                ? $"{FormatSimpleTypeName(dt)}.{m.Name}(...)"
                : $"{m.Name}(...)",
            Operation { Operator: "castclass" or "isinst", Left: var left } => FormatFallbackValue(left, valueFormatter, depth + 1),
            Operation { Operator: var op, Left: var left, Right: var right } when right is not null =>
                $"{FormatFallbackValue(left, valueFormatter, depth + 1)} {op} {FormatFallbackValue(right, valueFormatter, depth + 1)}",
            _ => "?",
        };
    }

    private static string FormatTypeShortName(Type type)
    {
        if (typeof(AbstractModel).IsAssignableFrom(type) && !type.IsAbstract)
        {
            try
            {
                return NativeRuleText.ModelLabel(type);
            }
            catch
            {
                // Fall back to CLR type name when a synthetic/unregistered model is not in ModelDb.
            }
        }
        return FormatSimpleTypeName(type) ?? type.Name;
    }

    private static string SplitCamelCase(string value)
    {
        var sb = new StringBuilder(value.Length + 8);
        for (var i = 0; i < value.Length; i++)
        {
            var c = value[i];
            if (c == '_')
            {
                if (sb.Length > 0 && sb[^1] != ' ')
                    sb.Append(' ');
                continue;
            }
            if (i > 0 && char.IsUpper(c) && (char.IsLower(value[i - 1]) || (i + 1 < value.Length && char.IsLower(value[i + 1]))))
                sb.Append(' ');
            sb.Append(char.ToLowerInvariant(c));
        }
        return sb.ToString().Trim();
    }
}
