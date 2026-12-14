using System.Globalization;
using System.Reflection;
using System.Reflection.Emit;
using System.Runtime.CompilerServices;
using HarmonyLib;
using MegaCrit.Sts2.Core.Combat;
using MegaCrit.Sts2.Core.Helpers;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.TestSupport;

namespace Sts2Mod.Observation;

// Read the ordinary continuation of a method without invoking game code. Recorded paths
// carry the branch tests that govern each call, including tests before an await.
internal sealed class NativeRuleBody
{
    internal abstract record Value;
    internal sealed record Constant(object? Data) : Value;
    internal sealed record Input(string Name, Type? Type = null) : Value;
    internal sealed record LocalAddress(int Slot) : Value;
    internal sealed record StateFieldAddress(FieldInfo Member) : Value;
    internal sealed record ArrayElementAddress(Value Array, Value Index) : Value;
    internal sealed record Field(FieldInfo Member, Value? Receiver) : Value;
    internal sealed record Call(MethodBase Method, Value? Receiver, Value[] Arguments) : Value;
    internal sealed record Operation(string Operator, Value Left, Value? Right = null) : Value;
    internal sealed record Assignment(Field Target, Value Assigned) : Value;
    internal sealed record ArrayInit(Type? ElementType, Value Length, int Id) : Value;
    internal sealed record ArrayValue(Type? ElementType, Value Length, Value[] Elements) : Value;
    internal sealed record Test(Value Value, bool Expected, int Offset = -1);
    internal sealed record Step(int Index, Call Call, Test[] Conditions, int Epoch = 0, int Order = 0);
    internal sealed record FieldStep(int Index, Assignment Assignment, Test[] Conditions, int Epoch = 0, int Order = 0);
    internal sealed record OutStore(Input Parameter, Value Assigned, Test[] Conditions);
    internal sealed record Result(Value Value, Test[] Conditions);
    // A completed path with the instructions it executed. Paths that miss an instruction
    // bound the conditions under which that instruction runs.
    internal sealed record Terminal(Test[] Conditions, IReadOnlySet<(int Epoch, int Index)> Visited, bool Returned);
    // A counted loop runs the instructions from Start up to its back branch at End Count times.
    internal sealed record Loop(int Start, int End, Value Count);
    internal sealed record ForeachLoop(int Start, int End, Value? Collection, Call Enumerator);

    private sealed class Path
    {
        public int Index;
        public int StepOrder;
        public List<Value> Stack { get; } = [];
        public Dictionary<int, Value> Locals { get; } = [];
        public Dictionary<string, Value> OutValues { get; } = new(StringComparer.Ordinal);
        public HashSet<string> InvalidatedInputs { get; } = new(StringComparer.Ordinal);
        public Dictionary<FieldInfo, Value> StateFields { get; } = [];
        public Dictionary<int, int> Visits { get; } = [];
        public HashSet<(int Epoch, int Index)> CumulativeVisited { get; } = [];
        public Dictionary<(int Start, int End), int> ActiveUnrolledLoops { get; } = [];
        public Dictionary<int, Dictionary<int, Value>> ArrayElements { get; } = [];
        public HashSet<int> InvalidatedArrays { get; } = [];
        public int NextArrayId;
        public List<Test> Conditions { get; } = [];

        public int EpochAt(int instructionIndex)
        {
            var epoch = 0;
            foreach (var ((start, end), iteration) in ActiveUnrolledLoops)
                if (instructionIndex >= start && instructionIndex <= end)
                    epoch = epoch * 31 + iteration + 1;
            return epoch;
        }

        public Path Fork(int index)
        {
            var copy = new Path { Index = index, StepOrder = StepOrder, NextArrayId = NextArrayId };
            copy.Stack.AddRange(Stack);
            copy.Conditions.AddRange(Conditions);
            foreach (var (key, value) in Locals)
                copy.Locals.Add(key, value);
            foreach (var (key, value) in OutValues)
                copy.OutValues.Add(key, value);
            foreach (var inv in InvalidatedInputs)
                copy.InvalidatedInputs.Add(inv);
            foreach (var (key, value) in StateFields)
                copy.StateFields.Add(key, value);
            foreach (var (key, value) in Visits)
                copy.Visits.Add(key, value);
            foreach (var item in CumulativeVisited)
                copy.CumulativeVisited.Add(item);
            foreach (var (key, value) in ActiveUnrolledLoops)
                copy.ActiveUnrolledLoops.Add(key, value);
            foreach (var (arrayId, elems) in ArrayElements)
                copy.ArrayElements.Add(arrayId, new Dictionary<int, Value>(elems));
            foreach (var invalidated in InvalidatedArrays)
                copy.InvalidatedArrays.Add(invalidated);
            return copy;
        }

        public Value Materialize(Value value)
            => Materialize(value, [], 0);

        private Value Materialize(Value value, HashSet<int> visiting, int depth) => value switch
        {
            ArrayInit init => MaterializeArray(init, visiting, depth),
            LocalAddress addr => depth >= 4 ? Missing : Materialize(Locals.GetValueOrDefault(addr.Slot, Missing), visiting, depth + 1),
            StateFieldAddress smAddr => depth >= 4 ? Missing : Materialize(StateFields.GetValueOrDefault(smAddr.Member, new Field(smAddr.Member, StateMachine)), visiting, depth + 1),
            _ => value,
        };

        private Value MaterializeArray(ArrayInit init, HashSet<int> visiting, int depth)
        {
            if (depth >= 4
                || InvalidatedArrays.Contains(init.Id)
                || !visiting.Add(init.Id))
            {
                return new Operation("newarr", init.Length, new Constant(init.ElementType));
            }
            try
            {
                if (init.Length is not Constant { Data: int len } || len < 0 || len > 16
                    || !ArrayElements.TryGetValue(init.Id, out var elems)
                    || elems.Count == 0)
                {
                    return new Operation("newarr", init.Length, new Constant(init.ElementType));
                }
                var values = new Value[len];
                for (var i = 0; i < len; i++)
                    values[i] = elems.TryGetValue(i, out var item) ? Materialize(item, visiting, depth + 1) : Missing;
                return new ArrayValue(init.ElementType, init.Length, values);
            }
            finally
            {
                visiting.Remove(init.Id);
            }
        }

        public Value Pop()
        {
            if (Stack.Count == 0)
                return Missing;
            var value = Stack[^1];
            Stack.RemoveAt(Stack.Count - 1);
            return value;
        }

        public Value Deref(Value value) => value switch
        {
            LocalAddress addr => Locals.GetValueOrDefault(addr.Slot, Missing),
            StateFieldAddress smAddr => StateFields.GetValueOrDefault(smAddr.Member, new Field(smAddr.Member, StateMachine)),
            _ => value,
        };
    }

    private static readonly Input Missing = new("?");
    private static readonly Input StateMachine = new("async_state");
    internal static readonly Input Self = new("this");
    // Harmony's MonoMod ILGeneratorProxy initialization is not thread-safe under concurrent first-time IL reads.
    internal static readonly object IlReadGate = new();

    public List<Step> Calls { get; } = [];
    public List<FieldStep> FieldSteps { get; } = [];
    public List<OutStore> OutStores { get; } = [];
    public List<Result> Returns { get; } = [];
    public List<Terminal> Terminals { get; } = [];
    public HashSet<FieldInfo> Writes { get; } = [];
    public HashSet<Loop> Loops { get; } = [];
    public HashSet<ForeachLoop> ForeachRanges { get; } = [];
    public bool Incomplete { get; private set; }
    public bool ReadsParameters { get; private set; }

    internal static List<CodeInstruction> ReadOriginalInstructions(MethodBase method, ILGenerator? generator = null)
    {
        lock (IlReadGate)
        {
            return generator is null
                ? PatchProcessor.GetOriginalInstructions(method)
                : PatchProcessor.GetOriginalInstructions(method, generator);
        }
    }

    public static NativeRuleBody Read(MethodBase method, bool assumeCombatInProgress = true)
    {
        var body = new NativeRuleBody();
        body.ReadMethod(method, assumeCombatInProgress);
        return body;
    }

    internal static MethodBase? ResolveExecutionMethod(MethodBase original)
    {
        if (original.ContainsGenericParameters || original.IsGenericMethodDefinition)
            return null;

        var stateMachine = original.GetCustomAttribute<AsyncStateMachineAttribute>()?.StateMachineType;
        if (stateMachine is { IsGenericTypeDefinition: true })
        {
            var typeArgs = (original.DeclaringType?.IsGenericType == true
                    ? original.DeclaringType.GetGenericArguments()
                    : Type.EmptyTypes)
                .Concat(original.IsGenericMethod ? original.GetGenericArguments() : Type.EmptyTypes)
                .ToArray();
            if (typeArgs.Length != stateMachine.GetGenericArguments().Length
                || typeArgs.Any(t => t.ContainsGenericParameters))
            {
                return null;
            }
            stateMachine = stateMachine.MakeGenericType(typeArgs);
        }

        var method = stateMachine is null ? original : AccessTools.Method(stateMachine, "MoveNext");
        return method?.GetMethodBody() is null ? null : method;
    }

    private void ReadMethod(MethodBase original, bool assumeCombatInProgress)
    {
        var stateMachine = original.GetCustomAttribute<AsyncStateMachineAttribute>()?.StateMachineType;
        var method = ResolveExecutionMethod(original);
        if (method is null)
        {
            Incomplete = true;
            return;
        }

        var instructions = ReadOriginalInstructions(method);
        var labels = new Dictionary<Label, int>();
        for (var index = 0; index < instructions.Count; index++)
        {
            foreach (var label in instructions[index].labels)
                labels[label] = index;
        }

        var arguments = original.GetParameters().Select(p => new Input(p.Name ?? "?", p.ParameterType)).ToArray();
        var isMonsterMove = typeof(MonsterModel).IsAssignableFrom(original.DeclaringType)
            && original.GetParameters() is [{ Name: "targets", ParameterType: var moveTargetsType }]
            && moveTargetsType == typeof(IReadOnlyList<MegaCrit.Sts2.Core.Entities.Creatures.Creature>);
        var pending = new Stack<Path>();
        pending.Push(new Path());
        var remainingInstructions = 24000;
        while (pending.TryPop(out var path))
        {
            while (path.Index < instructions.Count)
            {
                if (--remainingInstructions == 0)
                {
                    Incomplete = true;
                    return;
                }

                var index = path.Index++;
                var epoch = path.EpochAt(index);
                var instruction = instructions[index];
                var code = instruction.opcode;
                var operand = instruction.operand;
                var visits = path.Visits.GetValueOrDefault(index);
                path.Visits[index] = visits + 1;
                path.CumulativeVisited.Add((epoch, index));
                if (visits >= 2)
                {
                    Incomplete = true;
                    break;
                }

                if (TryLoad(path, code, operand, arguments, original.IsStatic, stateMachine))
                    continue;
                if (code == OpCodes.Call || code == OpCodes.Callvirt || code == OpCodes.Newobj)
                {
                    if (operand is not MethodBase target)
                    {
                        Incomplete = true;
                        break;
                    }
                    var args = new Value[target.GetParameters().Length];
                    for (var i = args.Length - 1; i >= 0; i--)
                        args[i] = path.Pop();
                    var rawReceiver = code != OpCodes.Newobj && !target.IsStatic ? path.Pop() : null;
                    var receiver = rawReceiver is not null ? path.Deref(rawReceiver) : null;
                    if (code == OpCodes.Call && target is ConstructorInfo
                        && rawReceiver is LocalAddress or StateFieldAddress or ArrayElementAddress)
                    {
                        var hasWritableByRef = target.GetParameters().Any(IsWritableByRef);
                        InvalidateByRefArguments(path, target, args, skipIndex: -1, outStores: hasWritableByRef ? OutStores : null);
                        if (rawReceiver is LocalAddress ctorSlot)
                        {
                            if (!hasWritableByRef)
                            {
                                var constructed = new Call(target, null, args.Select(path.Materialize).ToArray());
                                path.Locals[ctorSlot.Slot] = constructed;
                                continue;
                            }
                            path.Locals.Remove(ctorSlot.Slot);
                        }
                        else if (rawReceiver is StateFieldAddress ctorSmSlot)
                        {
                            if (!hasWritableByRef)
                            {
                                var constructed = new Call(target, null, args.Select(path.Materialize).ToArray());
                                path.StateFields[ctorSmSlot.Member] = constructed;
                                continue;
                            }
                            path.StateFields[ctorSmSlot.Member] = Missing;
                        }
                        else if (rawReceiver is ArrayElementAddress { Array: ArrayInit ctorArr })
                        {
                            path.InvalidatedArrays.Add(ctorArr.Id);
                            path.ArrayElements.Remove(ctorArr.Id);
                        }
                    }
                    var isDictRemoveOut = false;
                    if (target.Name == "Remove" && target.DeclaringType is { IsGenericType: true } dictType
                        && dictType.GetGenericTypeDefinition() == typeof(Dictionary<,>)
                        && receiver is not null && args.Length == 2)
                    {
                        if (args[1] is LocalAddress removedValSlot)
                        {
                            path.Locals[removedValSlot.Slot] = new Operation("dict_removed_value", receiver);
                            isDictRemoveOut = true;
                        }
                        else if (args[1] is StateFieldAddress { Member: var smAddrField })
                        {
                            path.StateFields[smAddrField] = new Operation("dict_removed_value", receiver);
                            isDictRemoveOut = true;
                        }
                        else if (args[1] is Field { Receiver: var smRec, Member: var smField } && smRec == StateMachine)
                        {
                            path.StateFields[smField] = new Operation("dict_removed_value", receiver);
                            isDictRemoveOut = true;
                        }
                    }
                    if (target.Name == "Deconstruct" && target.DeclaringType is { IsGenericType: true } pair
                        && pair.GetGenericTypeDefinition() == typeof(KeyValuePair<,>)
                        && receiver is not null && args is [LocalAddress keySlot, LocalAddress valueSlot])
                    {
                        path.Locals[keySlot.Slot] = new Operation("kvp_key", receiver);
                        path.Locals[valueSlot.Slot] = new Operation("kvp_value", receiver);
                        continue;
                    }
                    var hasWritableByRefCall = target.GetParameters().Any(IsWritableByRef);
                    InvalidateByRefArguments(path, target, args, skipIndex: isDictRemoveOut ? 1 : -1, outStores: hasWritableByRefCall ? OutStores : null);
                    for (var i = 0; i < args.Length; i++)
                        args[i] = path.Materialize(path.Deref(args[i]));
                    var call = new Call(target, receiver is not null ? path.Materialize(receiver) : null, args);
                    Calls.Add(new Step(index, call, [.. path.Conditions], epoch, path.StepOrder++));
                    if ((code != OpCodes.Newobj && target is ConstructorInfo)
                        || (target is MethodInfo { ReturnType: var type } && type == typeof(void)))
                        continue;
                    path.Stack.Add(IsAwaitCompletion(target) ? new Constant(true) : call);
                    continue;
                }

                if (code.FlowControl is FlowControl.Branch or FlowControl.Cond_Branch)
                {
                    if (code == OpCodes.Switch)
                    {
                        var selector = path.Pop();
                        if (operand is not Label[] choices)
                        {
                            Incomplete = true;
                            break;
                        }
                        if ((selector as Constant ?? Fold(selector)) is { Data: int selection })
                        {
                            if (selection >= 0 && selection < choices.Length)
                                path.Index = labels[choices[selection]];
                            continue;
                        }
                        if (choices.Length > 8)
                        {
                            Incomplete = true;
                            break;
                        }
                        for (var arm = 0; arm < choices.Length; arm++)
                        {
                            var match = CaseMatch(selector, arm);
                            var fork = path.Fork(labels[choices[arm]]);
                            fork.Conditions.Add(new Test(match, true, index));
                            pending.Push(fork);
                            path.Conditions.Add(new Test(match, false, index));
                        }
                        continue;
                    }
                    if (operand is not Label label || !labels.TryGetValue(label, out var destination))
                    {
                        Incomplete = true;
                        break;
                    }
                    if (code.FlowControl == FlowControl.Branch)
                    {
                        if (code == OpCodes.Leave || code == OpCodes.Leave_S)
                            path.Stack.Clear();
                        path.Index = destination;
                        continue;
                    }

                    var branchName = code.Name!;
                    if (branchName.EndsWith(".s", StringComparison.Ordinal))
                        branchName = branchName[..^2];
                    var expected = branchName != "brfalse";
                    var condition = branchName is "brtrue" or "brfalse"
                        ? path.Pop()
                        : ReadComparison(path, branchName);
                    if (condition is Call { Method.Name: "MoveNext", Receiver: Call { Method.Name: "GetEnumerator", Receiver: var enumerated } enumerator })
                    {
                        var bodyStart = expected ? destination : path.Index;
                        var afterLoop = expected ? path.Index : destination;
                        if (enumerated is Call { Method.Name: "Empty" })
                        {
                            path.Index = afterLoop;
                            continue;
                        }
                        if (bodyStart < index)
                            ForeachRanges.Add(new ForeachLoop(bodyStart, index, enumerated, enumerator));
                        // Quantify the body over the enumerator's elements. The second visit
                        // leaves the representative iteration and proceeds after the loop.
                        if (visits == 0)
                            pending.Push(path.Fork(afterLoop));
                        path.Index = visits == 0 ? bodyStart : afterLoop;
                        continue;
                    }
                    if (destination < index
                        && condition is Call { Method.DeclaringType: var decType, Method.Name: "op_LessThan", Arguments: [var decLeft, var decRight] }
                        && decType == typeof(decimal))
                    {
                        var isDecZero = IsDecimalConstant(decLeft, 0);
                        var isDecIncrementedFromZero =
                            (decLeft is Call { Method.Name: "op_Increment", Arguments: [var incArg] } && IsDecimalConstant(incArg, 0))
                            || (decLeft is Call { Method.Name: "op_Addition", Arguments: [var decAddL, var decAddR] }
                                && IsDecimalConstant(decAddL, 0) && IsDecimalConstant(decAddR, 1))
                            || (decLeft is Call { Method.Name: "op_Implicit", Arguments: [Operation { Operator: "add", Left: var addL, Right: Constant { Data: 1 } }] }
                                && (addL as Constant ?? Fold(addL)) is { Data: 0 });
                        if (visits == 0 && expected && isDecZero && IsCountedLoopBound(decRight)
                            && !LoopBodyDependsOnIteration(method, instructions, destination, index, path))
                        {
                            Loops.Add(new Loop(destination, index, decRight));
                            path.Index = destination;
                            continue;
                        }
                        if (visits == 1 && Loops.Any(loop => loop.Start == destination && loop.End == index)
                            && isDecIncrementedFromZero)
                        {
                            InvalidateLoopCounter(path, instructions, destination, index);
                            continue;
                        }
                    }
                    if (destination < index && condition is Operation { Right: var rawLimit } counter)
                    {
                        var limit = rawLimit is Operation { Operator: "conv.i4" or "conv.i8", Left: var unwrappedLimit }
                            ? unwrappedLimit
                            : rawLimit;
                        if (expected && counter.Operator is "blt" or "ble"
                            && (counter.Left as Constant ?? Fold(counter.Left)) is { Data: int current }
                            && limit is Constant { Data: int bound }
                            && BodyBranchesOnLoopCounter(instructions, destination, index))
                        {
                            var total = bound + (counter.Operator == "ble" ? 1 : 0);
                            var loopRange = (destination, index);
                            var taken = path.ActiveUnrolledLoops.GetValueOrDefault(loopRange);
                            var active = counter.Operator == "ble" ? current <= bound : current < bound;
                            if (total is > 0 and <= 8 && taken <= total)
                            {
                                if (active)
                                {
                                    path.ActiveUnrolledLoops[loopRange] = taken + 1;
                                    for (var inner = destination; inner <= index; inner++)
                                        path.Visits.Remove(inner);
                                    path.Index = destination;
                                }
                                else
                                {
                                    path.ActiveUnrolledLoops.Remove(loopRange);
                                }
                                continue;
                            }
                            Incomplete = true;
                            break;
                        }
                        // Compound counted loop: counter exit guard (`i >= constBound`) followed by `list.Count > 0` back-edge.
                        if (expected && counter is { Operator: "bgt" or "bne.un", Left: Call { Method.Name: "get_Count" }, Right: Constant { Data: 0 } }
                            && TryMatchCompoundCountedLoop(instructions, labels, destination, index, path, out var compoundBound, out var counterValue))
                        {
                            var currentCounter = (counterValue as Constant ?? Fold(counterValue)) is { Data: int cv } ? cv : (int?)null;
                            if (visits == 0 && currentCounter == 0
                                && !LoopBodyDependsOnIteration(method, instructions, destination, index, path))
                            {
                                Loops.Add(new Loop(destination, index, new Constant(compoundBound)));
                                path.Index = destination;
                                continue;
                            }
                            if (visits == 1 && currentCounter == 1
                                && counterValue is Operation { Operator: "add", Right: Constant { Data: 1 } }
                                && Loops.Any(loop => loop.Start == destination && loop.End == index))
                            {
                                InvalidateLoopCounter(path, instructions, destination, index);
                                continue;
                            }
                        }
                        // A counter loop also runs one representative iteration and records its count.
                        if (visits == 0 && expected && counter is { Operator: "blt" or "ble" }
                            && (counter.Left as Constant ?? Fold(counter.Left)) is { Data: int start })
                        {
                            var alreadyIncremented = counter.Left is Operation { Operator: "add", Right: Constant { Data: 1 } };
                            if (limit is Constant { Data: int fixedBound })
                            {
                                var count = fixedBound - (alreadyIncremented ? start - 1 : start) + (counter.Operator == "ble" ? 1 : 0);
                                if (count > 0 && !LoopBodyDependsOnIteration(method, instructions, destination, index, path))
                                {
                                    Loops.Add(new Loop(destination, index, new Constant(count)));
                                    if (!alreadyIncremented)
                                        path.Index = destination;
                                    else
                                        InvalidateLoopCounter(path, instructions, destination, index);
                                    continue;
                                }
                                if (count <= 0)
                                    continue;
                            }
                            else if ((start == 0 || (alreadyIncremented && start == 1)) && counter.Operator == "blt"
                                && limit is not null && IsCountedLoopBound(limit)
                                && !LoopBodyDependsOnIteration(
                                    method,
                                    instructions,
                                    destination,
                                    index,
                                    path,
                                    allowReadOnlyIndexLoad: IsCollectionCountBound(limit)))
                            {
                                Loops.Add(new Loop(destination, index, limit));
                                if (!alreadyIncremented)
                                    path.Index = destination;
                                else
                                    InvalidateLoopCounter(path, instructions, destination, index);
                                continue;
                            }
                            else if ((start == 0 || (alreadyIncremented && start == 1)) && counter.Operator == "blt"
                                && limit is Operation { Operator: "ldlen" }
                                && IsReadOnlyArrayScanLoop(instructions, destination, index))
                            {
                                // Pure read-only array scan loop (e.g. searching static priority predicates): run one representative iteration.
                                if (!alreadyIncremented)
                                {
                                    pending.Push(path.Fork(path.Index));
                                    path.Index = destination;
                                }
                                continue;
                            }
                        }
                        if (visits == 1 && counter.Left is Operation { Operator: "add", Right: Constant { Data: 1 } }
                            && (Loops.Any(loop => loop.Start == destination && loop.End == index)
                                || (limit is Operation { Operator: "ldlen" } && IsReadOnlyArrayScanLoop(instructions, destination, index))))
                        {
                            if (Loops.Any(loop => loop.Start == destination && loop.End == index))
                                InvalidateLoopCounter(path, instructions, destination, index);
                            continue;
                        }
                    }
                    if (TryTruth(condition, out var truth, isMonsterMove, assumeCombatInProgress))
                    {
                        if (truth == expected)
                            path.Index = destination;
                        continue;
                    }
                    // A value stored in a local and tested again keeps the outcome of its first test.
                    if (path.Conditions.FirstOrDefault(test => ReferenceEquals(test.Value, condition)) is { } decided)
                    {
                        if (decided.Expected == expected)
                            path.Index = destination;
                        continue;
                    }

                    var branch = path.Fork(destination);
                    branch.Conditions.Add(new Test(condition, expected, index));
                    pending.Push(branch);
                    path.Conditions.Add(new Test(condition, !expected, index));
                    continue;
                }

                if (code == OpCodes.Ret)
                {
                    if (stateMachine is null && original is MethodInfo retMi && retMi.ReturnType != typeof(void))
                        Returns.Add(new Result(path.Materialize(path.Pop()), [.. path.Conditions]));
                    Terminals.Add(new Terminal([.. path.Conditions], path.CumulativeVisited.ToHashSet(), true));
                    break;
                }
                if (code.FlowControl == FlowControl.Throw || code == OpCodes.Endfinally)
                {
                    Terminals.Add(new Terminal([.. path.Conditions], path.CumulativeVisited.ToHashSet(), false));
                    break;
                }

                if (code == OpCodes.Pop)
                    _ = path.Pop();
                else if (code == OpCodes.Initobj)
                {
                    var targetAddr = path.Pop();
                    if (targetAddr is LocalAddress initSlot)
                        path.Locals[initSlot.Slot] = new Constant(0);
                    else if (targetAddr is StateFieldAddress initSmField)
                        path.StateFields[initSmField.Member] = new Constant(0);
                    else if (targetAddr is ArrayElementAddress { Array: ArrayInit initArr })
                    {
                        path.InvalidatedArrays.Add(initArr.Id);
                        path.ArrayElements.Remove(initArr.Id);
                    }
                    else if (targetAddr is Input initParam)
                    {
                        path.OutValues[initParam.Name] = new Constant(0m);
                        if (initParam.Type?.IsByRef == true)
                            OutStores.Add(new OutStore(initParam, new Constant(0m), [.. path.Conditions]));
                        else
                            path.InvalidatedInputs.Add(initParam.Name);
                    }
                    else if (targetAddr is Field initField && initField.Receiver != StateMachine)
                        FieldSteps.Add(new FieldStep(index, new Assignment(initField, new Constant(0m)), [.. path.Conditions], epoch, path.StepOrder++));
                }
                else if (code == OpCodes.Ldobj || code.Name?.StartsWith("ldind", StringComparison.Ordinal) == true)
                {
                    var address = path.Pop();
                    if (address is LocalAddress loadSlot)
                        path.Stack.Add(path.Locals.GetValueOrDefault(loadSlot.Slot, Missing));
                    else if (address is StateFieldAddress loadSmField)
                    {
                        if (path.StateFields.TryGetValue(loadSmField.Member, out var smStored))
                            path.Stack.Add(smStored);
                        else if (arguments.FirstOrDefault(arg => arg.Name == loadSmField.Member.Name) is { } smArg)
                        {
                            ReadsParameters = true;
                            path.Stack.Add(smArg);
                        }
                        else
                            path.Stack.Add(new Field(loadSmField.Member, StateMachine));
                    }
                    else if (address is ArrayElementAddress loadElem)
                    {
                        if (loadElem.Array is ArrayInit init && !path.InvalidatedArrays.Contains(init.Id)
                            && loadElem.Index is Constant { Data: int idx }
                            && path.ArrayElements.TryGetValue(init.Id, out var slots)
                            && slots.TryGetValue(idx, out var stored))
                            path.Stack.Add(stored);
                        else
                            path.Stack.Add(new Operation("ldelem", loadElem.Array, loadElem.Index));
                    }
                    else if (address is Input loadParam)
                        path.Stack.Add(path.OutValues.GetValueOrDefault(loadParam.Name, loadParam));
                    else
                        path.Stack.Add(address);
                }
                else if (code == OpCodes.Stobj || code.Name?.StartsWith("stind", StringComparison.Ordinal) == true)
                {
                    var storedValue = path.Pop();
                    var address = path.Pop();
                    if (address is LocalAddress storeSlot)
                        path.Locals[storeSlot.Slot] = storedValue;
                    else if (address is StateFieldAddress storeSmField)
                        path.StateFields[storeSmField.Member] = storedValue;
                    else if (address is ArrayElementAddress { Array: ArrayInit storeArr })
                    {
                        path.InvalidatedArrays.Add(storeArr.Id);
                        path.ArrayElements.Remove(storeArr.Id);
                    }
                    else if (address is Input storeParam)
                    {
                        path.OutValues[storeParam.Name] = storedValue;
                        if (storeParam.Type?.IsByRef == true)
                            OutStores.Add(new OutStore(storeParam, storedValue, [.. path.Conditions]));
                        else
                            path.InvalidatedInputs.Add(storeParam.Name);
                    }
                    else if (address is Field storeField && storeField.Receiver != StateMachine)
                        FieldSteps.Add(new FieldStep(index, new Assignment(storeField, storedValue), [.. path.Conditions], epoch, path.StepOrder++));
                }
                else if (code == OpCodes.Dup)
                    path.Stack.Add(path.Stack.Count == 0 ? Missing : path.Stack[^1]);
                else if (code == OpCodes.Stfld && operand is FieldInfo field)
                {
                    var value = path.Pop();
                    var receiver = path.Deref(path.Pop());
                    if (receiver == StateMachine)
                        path.StateFields[field] = value;
                    else
                        FieldSteps.Add(new FieldStep(index, new Assignment(new Field(field, receiver), value), [.. path.Conditions], epoch, path.StepOrder++));
                }
                else if (code == OpCodes.Stsfld && operand is FieldInfo staticField)
                {
                    _ = path.Pop();
                    if (!IsCompilerDelegateCache(staticField))
                        Writes.Add(staticField);
                }
                else if (code == OpCodes.Isinst || code == OpCodes.Castclass || code == OpCodes.Box
                    || code == OpCodes.Unbox_Any)
                {
                    var value = path.Pop();
                    // A monster reaching itself through its creature is the same receiver.
                    if (code == OpCodes.Castclass && operand is Type cast && typeof(MonsterModel).IsAssignableFrom(cast)
                        && value is Call { Method.Name: "get_Monster", Receiver: Call { Method.Name: "get_Creature", Receiver: var owner } }
                        && owner == Self)
                        path.Stack.Add(Self);
                    else
                        path.Stack.Add(code == OpCodes.Isinst || code == OpCodes.Castclass
                            ? new Operation(code.Name!, value, new Constant(operand))
                            : value);
                }
                else if (code == OpCodes.Neg || code == OpCodes.Not)
                    path.Stack.Add(new Operation(code.Name!, path.Pop()));
                else if (code == OpCodes.Ceq || code == OpCodes.Cgt || code == OpCodes.Cgt_Un
                    || code == OpCodes.Clt || code == OpCodes.Clt_Un || code == OpCodes.Add
                    || code == OpCodes.Sub || code == OpCodes.Mul || code == OpCodes.Div
                    || code == OpCodes.Rem || code == OpCodes.And || code == OpCodes.Or)
                {
                    var right = path.Pop();
                    path.Stack.Add(new Operation(code.Name!, path.Pop(), right));
                }
                else if (code.Name?.StartsWith("conv.", StringComparison.Ordinal) == true)
                    path.Stack.Add(new Operation(code.Name, path.Pop()));
                else if (code == OpCodes.Newarr)
                {
                    var len = path.Pop();
                    var arrId = ++path.NextArrayId;
                    path.ArrayElements[arrId] = [];
                    path.Stack.Add(new ArrayInit(operand as Type, len, arrId));
                }
                else if (code == OpCodes.Ldlen)
                {
                    var arr = path.Pop();
                    path.Stack.Add(arr switch
                    {
                        ArrayInit { Length: var initLen } => initLen,
                        ArrayValue { Length: var valLen } => valLen,
                        Operation { Operator: "newarr", Left: var len } => len,
                        _ => new Operation("ldlen", arr),
                    });
                }
                else if (code.Name?.StartsWith("stelem", StringComparison.Ordinal) == true)
                {
                    var elemVal = path.Pop();
                    var elemIdx = path.Pop();
                    var arr = path.Pop();
                    if (arr is ArrayInit init)
                    {
                        if (elemIdx is Constant { Data: int idx } && idx >= 0
                            && init.Length is Constant { Data: int arrLen } && idx < arrLen
                            && !path.InvalidatedArrays.Contains(init.Id)
                            && path.ArrayElements.TryGetValue(init.Id, out var slots))
                        {
                            slots[idx] = elemVal;
                        }
                        else
                        {
                            // Dynamic or out-of-range index write invalidates constant element tracking for this array.
                            path.InvalidatedArrays.Add(init.Id);
                            path.ArrayElements.Remove(init.Id);
                        }
                    }
                }
                else if (code == OpCodes.Ldelema)
                {
                    var elemIdx = path.Pop();
                    var arr = path.Pop();
                    path.Stack.Add(new ArrayElementAddress(arr, elemIdx));
                }
                else if (code.Name?.StartsWith("ldelem", StringComparison.Ordinal) == true)
                {
                    var element = path.Pop();
                    var arr = path.Pop();
                    if (arr is ArrayInit init && !path.InvalidatedArrays.Contains(init.Id)
                        && element is Constant { Data: int idx }
                        && path.ArrayElements.TryGetValue(init.Id, out var slots)
                        && slots.TryGetValue(idx, out var stored))
                    {
                        path.Stack.Add(stored);
                    }
                    else
                    {
                        path.Stack.Add(new Operation(code.Name, arr, element));
                    }
                }
                else if (code != OpCodes.Nop && code.OpCodeType != OpCodeType.Prefix)
                {
                    Incomplete = true;
                    break;
                }
            }
        }
    }

    private static bool IsWritableByRef(ParameterInfo param)
        => param.ParameterType.IsByRef
            && !param.IsDefined(typeof(System.Runtime.CompilerServices.IsReadOnlyAttribute), inherit: false);

    private static void InvalidateLoopCounter(Path path, List<CodeInstruction> instructions, int start, int end)
    {
        var (counterField, counterSlot, _) = FindLoopCounter(instructions, start, end);
        if (counterField is not null)
            path.StateFields[counterField] = Missing;
        if (counterSlot is { } slot)
            path.Locals.Remove(slot);
    }

    private static void InvalidateByRefArguments(Path path, MethodBase target, Value[] args, int skipIndex, List<OutStore>? outStores = null)
    {
        var parameters = target.GetParameters();
        for (var i = 0; i < args.Length && i < parameters.Length; i++)
        {
            if (i == skipIndex)
                continue;
            if (!IsWritableByRef(parameters[i]))
                continue;
            if (args[i] is Input byRefParam)
            {
                path.OutValues.Remove(byRefParam.Name);
                if (byRefParam.Type?.IsByRef == true)
                    outStores?.Add(new OutStore(byRefParam, Missing, [.. path.Conditions]));
                else
                    path.InvalidatedInputs.Add(byRefParam.Name);
            }
            else if (args[i] is LocalAddress byRefLocal)
                path.Locals.Remove(byRefLocal.Slot);
            else if (args[i] is StateFieldAddress byRefSmField)
                path.StateFields[byRefSmField.Member] = Missing;
            else if (args[i] is ArrayElementAddress { Array: ArrayInit byRefArr })
            {
                path.InvalidatedArrays.Add(byRefArr.Id);
                path.ArrayElements.Remove(byRefArr.Id);
            }
        }
    }

    private static (FieldInfo? Field, int? Slot, int IncLoadCursor) FindLoopCounter(List<CodeInstruction> instructions, int start, int end)
    {
        // Locate the counter increment store right before the back-branch comparison.
        FieldInfo? counterField = null;
        int? counterSlot = null;
        var incCursor = -1;
        for (var cursor = end - 1; cursor >= start; cursor--)
        {
            var code = instructions[cursor].opcode;
            if (code == OpCodes.Stfld && instructions[cursor].operand is FieldInfo field
                && (field.FieldType == typeof(int) || field.FieldType == typeof(decimal))
                && HasPrecedingIncrementOp(instructions, start, cursor, field, null))
            {
                counterField = field;
                incCursor = cursor;
                break;
            }
            if (code.Name?.StartsWith("stloc", StringComparison.Ordinal) == true)
            {
                // Verify this stloc is an increment (`ldloc s; ...; add/op_Increment; stloc s`), not a bound temp.
                var slot = Slot(code.Name, instructions[cursor].operand);
                if (HasPrecedingIncrementOp(instructions, start, cursor, null, slot))
                {
                    counterSlot = slot;
                    incCursor = cursor;
                    break;
                }
            }
        }
        if (incCursor < 0)
            return (null, null, -1);
        // Find the single load of that counter feeding `i++` right before `incCursor` (in async state machines
        // Roslyn compiles `i++` via a temp local: `ldfld i; stloc tmp; ldarg.0; ldloc tmp; ldc.i4.1; add; stfld i`).
        var incLoadCursor = incCursor;
        for (var cursor = incCursor - 1; cursor >= Math.Max(start, incCursor - 8); cursor--)
        {
            var code = instructions[cursor].opcode;
            if ((counterField is not null && code == OpCodes.Ldfld && Equals(instructions[cursor].operand, counterField))
                || (counterSlot is not null && code.Name?.StartsWith("ldloc", StringComparison.Ordinal) == true
                    && !code.Name.StartsWith("ldloca", StringComparison.Ordinal)
                    && Slot(code.Name, instructions[cursor].operand) == counterSlot.Value))
            {
                incLoadCursor = cursor;
                break;
            }
        }
        return (counterField, counterSlot, incLoadCursor);
    }

    private static bool HasPrecedingIncrementOp(List<CodeInstruction> instructions, int start, int storeCursor, FieldInfo? field, int? slot)
    {
        var sawAdd = false;
        for (var cursor = storeCursor - 1; cursor >= Math.Max(start, storeCursor - 8); cursor--)
        {
            var code = instructions[cursor].opcode;
            if (code == OpCodes.Add
                || ((code == OpCodes.Call || code == OpCodes.Callvirt)
                    && instructions[cursor].operand is MethodInfo { Name: "op_Increment" or "op_Addition" }))
                sawAdd = true;
            if (sawAdd && ((field is not null && code == OpCodes.Ldfld && Equals(instructions[cursor].operand, field))
                || (slot is not null && code.Name?.StartsWith("ldloc", StringComparison.Ordinal) == true
                    && !code.Name.StartsWith("ldloca", StringComparison.Ordinal)
                    && Slot(code.Name, instructions[cursor].operand) == slot.Value)))
                return true;
        }
        return false;
    }

    private static bool LoopBodyDependsOnIteration(
        MethodBase method,
        List<CodeInstruction> instructions,
        int start,
        int end,
        Path path,
        bool allowReadOnlyIndexLoad = false)
    {
        var (counterField, counterSlot, incLoadCursor) = FindLoopCounter(instructions, start, end);
        if (incLoadCursor < 0)
            return true;

        var localVars = method.GetMethodBody()?.LocalVariables;
        var seenLocalWrite = new HashSet<int>();
        var unconditionalLocalWrite = new HashSet<int>();
        var readLocals = new HashSet<int>();
        var readBeforeWriteLocals = new HashSet<int>();
        var writtenLocals = new HashSet<int>();
        var seenFieldWrite = new HashSet<FieldInfo>();
        var unconditionalFieldWrite = new HashSet<FieldInfo>();
        var readFields = new HashSet<FieldInfo>();
        var readBeforeWriteFields = new HashSet<FieldInfo>();
        var writtenFields = new HashSet<FieldInfo>();
        var sawControlFlow = false;

        for (var cursor = start; cursor < incLoadCursor; cursor++)
        {
            if (cursor > start && instructions[cursor].labels.Count > 0)
                sawControlFlow = true;
            var code = instructions[cursor].opcode;
            var operand = instructions[cursor].operand;
            // Reject any read or address-of on the loop counter inside the loop body,
            // except when it only indexes a write-only output array (`array[i] = ...`) with no reads from arrays,
            // or a read-only indexed collection (`list[i]`) in a `0..list.Count` loop.
            if (counterField is not null && (code == OpCodes.Ldfld || code == OpCodes.Ldflda)
                && Equals(operand, counterField))
            {
                if (code == OpCodes.Ldflda
                    || (!IsWriteOnlyArrayIndexLoad(instructions, start, cursor, incLoadCursor)
                        && !(allowReadOnlyIndexLoad && IsReadOnlyListIndexLoad(instructions, cursor, incLoadCursor))))
                {
                    return true;
                }
                continue;
            }
            if (counterSlot is not null && code.Name?.StartsWith("ldloc", StringComparison.Ordinal) == true
                && Slot(code.Name, operand) == counterSlot.Value)
            {
                if (code.Name.StartsWith("ldloca", StringComparison.Ordinal)
                    || (!IsWriteOnlyArrayIndexLoad(instructions, start, cursor, incLoadCursor)
                        && !(allowReadOnlyIndexLoad && IsReadOnlyListIndexLoad(instructions, cursor, incLoadCursor))))
                {
                    return true;
                }
                continue;
            }

            // Track locals and state-machine fields mutated in the body to reject loop-carried state (e.g. `reward++`).
            if (code.Name?.StartsWith("ldloc", StringComparison.Ordinal) == true)
            {
                var slot = Slot(code.Name, operand);
                if (slot != counterSlot && !IsCompilerPlumbingLocal(localVars, slot))
                {
                    if (code.Name.StartsWith("ldloca", StringComparison.Ordinal)
                        && cursor + 1 < incLoadCursor && instructions[cursor + 1].opcode == OpCodes.Initobj)
                    {
                        if (!sawControlFlow && !readBeforeWriteLocals.Contains(slot))
                            unconditionalLocalWrite.Add(slot);
                        seenLocalWrite.Add(slot);
                        writtenLocals.Add(slot);
                    }
                    else
                    {
                        readLocals.Add(slot);
                        if (code.Name.StartsWith("ldloca", StringComparison.Ordinal))
                        {
                            writtenLocals.Add(slot);
                            if (!seenLocalWrite.Contains(slot))
                                readBeforeWriteLocals.Add(slot);
                        }
                        else if (!seenLocalWrite.Contains(slot))
                        {
                            readBeforeWriteLocals.Add(slot);
                        }
                    }
                }
            }
            else if (code.Name?.StartsWith("stloc", StringComparison.Ordinal) == true)
            {
                var slot = Slot(code.Name, operand);
                if (slot != counterSlot && !IsCompilerPlumbingLocal(localVars, slot))
                {
                    if (!sawControlFlow && !readBeforeWriteLocals.Contains(slot))
                        unconditionalLocalWrite.Add(slot);
                    seenLocalWrite.Add(slot);
                    writtenLocals.Add(slot);
                }
            }
            else if ((code == OpCodes.Ldfld || code == OpCodes.Ldflda) && operand is FieldInfo lf
                && lf != counterField && IsUserStateField(lf))
            {
                readFields.Add(lf);
                if (code == OpCodes.Ldflda)
                {
                    writtenFields.Add(lf);
                    if (!seenFieldWrite.Contains(lf))
                        readBeforeWriteFields.Add(lf);
                }
                else if (!seenFieldWrite.Contains(lf))
                {
                    readBeforeWriteFields.Add(lf);
                }
            }
            else if (code == OpCodes.Stfld && operand is FieldInfo sf
                && sf != counterField && IsUserStateField(sf))
            {
                if (!sawControlFlow && !readBeforeWriteFields.Contains(sf))
                    unconditionalFieldWrite.Add(sf);
                seenFieldWrite.Add(sf);
                writtenFields.Add(sf);
            }

            if (code.FlowControl is FlowControl.Branch or FlowControl.Cond_Branch)
                sawControlFlow = true;
        }

        // Any local or lifted state-machine field written in the loop body that is also read before its first
        // write (or initialized before the loop and not unconditionally overwritten before read) can vary across iterations.
        foreach (var slot in writtenLocals)
        {
            if (readBeforeWriteLocals.Contains(slot)
                || (readLocals.Contains(slot) && path.Locals.ContainsKey(slot) && !unconditionalLocalWrite.Contains(slot)))
            {
                return true;
            }
        }
        foreach (var field in writtenFields)
        {
            if (readBeforeWriteFields.Contains(field)
                || (readFields.Contains(field) && path.StateFields.ContainsKey(field) && !unconditionalFieldWrite.Contains(field)))
            {
                return true;
            }
        }
        return false;
    }

    private static bool IsWriteOnlyArrayIndexLoad(List<CodeInstruction> instructions, int start, int loadCursor, int end)
    {
        if (loadCursor + 1 >= end)
            return false;
        // Require that the loop body does not read from any array element (`ldelem*`).
        for (var c = start; c < end; c++)
        {
            if (instructions[c].opcode.Name?.StartsWith("ldelem", StringComparison.Ordinal) == true
                && instructions[c].opcode != OpCodes.Ldelema)
                return false;
        }
        var next = instructions[loadCursor + 1];
        if (next.opcode == OpCodes.Ldelema && next.operand is Type elemType
            && elemType == typeof(MegaCrit.Sts2.Core.Entities.Cards.CardPileAddResult))
            return true;
        // Direct write into an output array: `ldloc arr; ldloc i; <compute item>; stelem.ref` (e.g. CallOfTheVoidPower).
        var sawStoreElem = false;
        for (var c = loadCursor + 1; c < Math.Min(end, loadCursor + 24); c++)
        {
            var op = instructions[c].opcode;
            if (op == OpCodes.Stelem_Ref)
            {
                sawStoreElem = true;
                break;
            }
            if (op.FlowControl is FlowControl.Branch or FlowControl.Cond_Branch or FlowControl.Return or FlowControl.Throw)
                break;
            if (op == OpCodes.Add || op == OpCodes.Sub || op == OpCodes.Mul || op == OpCodes.Div || op == OpCodes.Rem)
                break;
        }
        if (sawStoreElem)
            return true;
        // Async lifted index temp: `ldfld i; stfld <>7__wrap; ...; ldfld <>7__wrap; [ldloc val;] stelem/ldelema CardPileAddResult` (PersonalHivePower).
        if (next.opcode == OpCodes.Stfld && next.operand is FieldInfo tempField
            && tempField.DeclaringType?.IsDefined(typeof(CompilerGeneratedAttribute), inherit: false) == true)
        {
            var foundWrite = false;
            for (var c = loadCursor + 2; c < end; c++)
            {
                if ((instructions[c].opcode == OpCodes.Ldfld || instructions[c].opcode == OpCodes.Ldflda)
                    && Equals(instructions[c].operand, tempField))
                {
                    if (c + 1 < end && instructions[c + 1].opcode == OpCodes.Ldelema
                        && instructions[c + 1].operand is Type et
                        && et == typeof(MegaCrit.Sts2.Core.Entities.Cards.CardPileAddResult))
                    {
                        foundWrite = true;
                        continue;
                    }
                    if (c + 2 < end
                        && instructions[c + 1].opcode.Name?.StartsWith("ldloc", StringComparison.Ordinal) == true
                        && instructions[c + 2].opcode == OpCodes.Stelem
                        && instructions[c + 2].operand is Type et2
                        && et2 == typeof(MegaCrit.Sts2.Core.Entities.Cards.CardPileAddResult))
                    {
                        foundWrite = true;
                        continue;
                    }
                    return false;
                }
            }
            return foundWrite;
        }
        if (next.opcode.Name?.StartsWith("stloc", StringComparison.Ordinal) == true)
        {
            var tempSlot = Slot(next.opcode.Name, next.operand);
            var foundWriteIdx = false;
            for (var c = loadCursor + 2; c < end; c++)
            {
                if (instructions[c].opcode.Name?.StartsWith("ldloc", StringComparison.Ordinal) == true
                    && Slot(instructions[c].opcode.Name!, instructions[c].operand) == tempSlot)
                {
                    if (c + 1 < end && instructions[c + 1].opcode == OpCodes.Stfld
                        && instructions[c + 1].operand is FieldInfo liftedField
                        && liftedField.DeclaringType?.IsDefined(typeof(CompilerGeneratedAttribute), inherit: false) == true)
                    {
                        foundWriteIdx = true;
                        continue;
                    }
                    if (c + 1 < end && instructions[c + 1].opcode == OpCodes.Ldelema
                        && instructions[c + 1].operand is Type et
                        && et == typeof(MegaCrit.Sts2.Core.Entities.Cards.CardPileAddResult))
                    {
                        foundWriteIdx = true;
                        continue;
                    }
                    return false;
                }
            }
            return foundWriteIdx;
        }
        return false;
    }

    private static bool IsCompilerPlumbingLocal(IList<LocalVariableInfo>? localVars, int slot)
        => localVars is not null && slot >= 0 && slot < localVars.Count
            && localVars[slot].LocalType.Namespace == "System.Runtime.CompilerServices";

    private static bool IsUserStateField(FieldInfo field)
        => field.DeclaringType?.IsDefined(typeof(CompilerGeneratedAttribute), inherit: false) == true
            && !field.Name.StartsWith("<>", StringComparison.Ordinal);

    private static bool IsDecimalConstant(Value value, int expected)
        => (value is Call { Method.Name: "op_Implicit", Arguments: [var arg] } && (arg as Constant ?? Fold(arg)) is { Data: int n } && n == expected)
            || (expected == 0 && value is Field { Member.Name: "Zero", Member.DeclaringType: var zt } && zt == typeof(decimal))
            || (expected == 1 && value is Field { Member.Name: "One", Member.DeclaringType: var ot } && ot == typeof(decimal));

    private static bool IsReadOnlyArrayScanLoop(List<CodeInstruction> instructions, int start, int end)
    {
        var arithmeticCount = 0;
        for (var cursor = start; cursor < end; cursor++)
        {
            var code = instructions[cursor].opcode;
            if (code == OpCodes.Stfld || code == OpCodes.Stsfld || code.Name?.StartsWith("stelem", StringComparison.Ordinal) == true)
                return false;
            if (code == OpCodes.Add || code == OpCodes.Sub || code == OpCodes.Mul || code == OpCodes.Div)
            {
                if (++arithmeticCount > 1)
                    return false;
            }
            if ((code == OpCodes.Call || code == OpCodes.Callvirt) && instructions[cursor].operand is MethodBase called)
            {
                var declaring = called.DeclaringType;
                if (declaring != typeof(Enumerable) && declaring?.Namespace != "System.Linq" && !called.Name.StartsWith("get_", StringComparison.Ordinal))
                    return false;
            }
        }
        return true;
    }

    private static bool TryMatchCompoundCountedLoop(
        List<CodeInstruction> instructions,
        Dictionary<Label, int> labels,
        int start,
        int end,
        Path path,
        out int constBound,
        out Value counterValue)
    {
        constBound = 0;
        counterValue = Missing;
        var (counterField, counterSlot, incLoadCursor) = FindLoopCounter(instructions, start, end);
        if (incLoadCursor < 0)
            return false;

        counterValue = counterField is not null
            ? path.StateFields.GetValueOrDefault(counterField, Missing)
            : counterSlot is { } slot
                ? path.Locals.GetValueOrDefault(slot, Missing)
                : Missing;

        // Look between the increment and the back-edge for `ldfld/ldloc counter; ldc.i4 <bound>; bge(.s) -> end + 1`.
        for (var cursor = incLoadCursor + 1; cursor < end; cursor++)
        {
            var code = instructions[cursor].opcode;
            if ((code != OpCodes.Bge && code != OpCodes.Bge_S)
                || instructions[cursor].operand is not Label exitLabel
                || !labels.TryGetValue(exitLabel, out var exitTarget)
                || exitTarget != end + 1
                || cursor < 2)
            {
                continue;
            }

            var boundInstr = instructions[cursor - 1];
            var boundName = boundInstr.opcode.Name;
            if (boundName is null || !boundName.StartsWith("ldc.i4", StringComparison.Ordinal))
                continue;
            var bound = boundInstr.opcode == OpCodes.Ldc_I4_M1 ? -1 : Slot(boundName, boundInstr.operand);
            if (bound <= 0)
                continue;

            var loadInstr = instructions[cursor - 2];
            var loadsCounter =
                (counterField is not null && loadInstr.opcode == OpCodes.Ldfld && Equals(loadInstr.operand, counterField))
                || (counterSlot is not null && loadInstr.opcode.Name?.StartsWith("ldloc", StringComparison.Ordinal) == true
                    && !loadInstr.opcode.Name.StartsWith("ldloca", StringComparison.Ordinal)
                    && Slot(loadInstr.opcode.Name, loadInstr.operand) == counterSlot.Value);
            if (!loadsCounter)
                continue;

            constBound = bound;
            return true;
        }
        return false;
    }

    private static bool IsCollectionCountBound(Value limit)
        => limit is Call { Method.Name: "get_Count", Method.DeclaringType: { } dt }
            && (dt == typeof(System.Collections.ICollection)
                || (dt.IsGenericType && dt.GetGenericTypeDefinition() is var gtd
                    && (gtd == typeof(IReadOnlyCollection<>)
                        || gtd == typeof(ICollection<>)
                        || gtd == typeof(IReadOnlyList<>)
                        || gtd == typeof(IList<>)
                        || gtd == typeof(List<>))));

    private static bool IsReadOnlyListIndexLoad(List<CodeInstruction> instructions, int loadCursor, int end)
    {
        if (loadCursor + 1 >= end)
            return false;
        var next = instructions[loadCursor + 1];
        if ((next.opcode != OpCodes.Call && next.opcode != OpCodes.Callvirt)
            || next.operand is not MethodInfo { Name: "get_Item" } getter
            || getter.GetParameters() is not [{ ParameterType: var indexType }]
            || indexType != typeof(int)
            || getter.DeclaringType is not { IsGenericType: true } dt)
        {
            return false;
        }
        var gtd = dt.GetGenericTypeDefinition();
        return gtd == typeof(IReadOnlyList<>) || gtd == typeof(IList<>) || gtd == typeof(List<>);
    }

    private static bool IsCountedLoopBound(Value? limit) => limit switch
    {
        Call { Method.Name: "op_Implicit", Arguments: [var inner] } => IsCountedLoopBound(inner),
        Call { Method.DeclaringType: var owner, Method.Name: "get_Amount", Receiver: Input { Name: "this" } }
            when owner == typeof(PowerModel) => true,
        Call { Method: MethodInfo getter, Receiver: Input { Name: "this" }, Arguments.Length: 0 }
            when getter.ReturnType == typeof(int) && typeof(AbstractModel).IsAssignableFrom(getter.DeclaringType) => true,
        Call { Method.Name: "get_IntValue" or "get_BaseValue", Method.DeclaringType: var dvType }
            when typeof(MegaCrit.Sts2.Core.Localization.DynamicVars.DynamicVar).IsAssignableFrom(dvType) => true,
        Call { Method.Name: "get_Count" } => true,
        Operation { Operator: "kvp_value" or "dict_removed_value" } => true,
        _ => false,
    };

    private static bool BodyBranchesOnLoopCounter(List<CodeInstruction> instructions, int start, int end)
    {
        var (counterField, counterSlot, incLoadCursor) = FindLoopCounter(instructions, start, end);
        if (incLoadCursor < 0)
            return false;
        for (var cursor = start; cursor < incLoadCursor; cursor++)
        {
            var code = instructions[cursor].opcode;
            if (counterField is not null && (code == OpCodes.Ldfld || code == OpCodes.Ldflda)
                && Equals(instructions[cursor].operand, counterField))
                return true;
            if (counterSlot is not null && code.Name?.StartsWith("ldloc", StringComparison.Ordinal) == true
                && Slot(code.Name, instructions[cursor].operand) == counterSlot.Value)
                return true;
        }
        return false;
    }

    private static Operation CaseMatch(Value selector, int arm)
        => selector is Operation { Operator: "sub", Left: var inner, Right: Constant { Data: int offset } }
            ? new Operation("ceq", inner, new Constant(arm + offset))
            : new Operation("ceq", selector, new Constant(arm));

    private static bool IsCompilerDelegateCache(FieldInfo field)
        => typeof(Delegate).IsAssignableFrom(field.FieldType)
            && (field.Name.StartsWith("<>9__", StringComparison.Ordinal)
                || field.DeclaringType?.Name == "<>O"
                || field.DeclaringType?.IsDefined(typeof(CompilerGeneratedAttribute), inherit: false) == true
                    && field.Name.StartsWith("<", StringComparison.Ordinal));

    private bool TryLoad(Path path, OpCode code, object? operand, Input[] arguments, bool isStatic, Type? stateMachine)
    {
        var name = code.Name!;
        if (name.StartsWith("ldarg", StringComparison.Ordinal))
        {
            var index = Slot(name, operand);
            // MoveNext has a state-machine receiver even when the original method is static.
            if (index == 0 && (!isStatic || stateMachine is not null))
                path.Stack.Add(stateMachine is null ? Self : StateMachine);
            else
            {
                ReadsParameters = true;
                var arg = arguments[isStatic ? index : index - 1];
                if (!name.StartsWith("ldarga", StringComparison.Ordinal) && path.InvalidatedInputs.Contains(arg.Name))
                    path.Stack.Add(Missing);
                else
                    path.Stack.Add(arg);
            }
        }
        else if (name.StartsWith("ldloca", StringComparison.Ordinal))
            path.Stack.Add(new LocalAddress(Slot(name, operand)));
        else if (name.StartsWith("ldloc", StringComparison.Ordinal))
            path.Stack.Add(path.Locals.GetValueOrDefault(Slot(name, operand), Missing));
        else if (name.StartsWith("stloc", StringComparison.Ordinal))
            path.Locals[Slot(name, operand)] = path.Pop();
        else if ((code == OpCodes.Ldfld || code == OpCodes.Ldflda) && operand is FieldInfo field)
        {
            var receiver = path.Deref(path.Pop());
            Value value = new Field(field, receiver);
            if (receiver == StateMachine)
            {
                if (code == OpCodes.Ldflda && field.Name != "<>4__this")
                    value = new StateFieldAddress(field);
                else if (field.Name == "<>4__this")
                    value = Self;
                else if (path.StateFields.TryGetValue(field, out var stored))
                    value = stored;
                else if (field.Name == "<>1__state")
                    value = new Constant(-1);
                else if (arguments.FirstOrDefault(arg => arg.Name == field.Name) is { } argument)
                {
                    ReadsParameters = true;
                    value = argument;
                }
            }
            path.Stack.Add(value);
        }
        else if ((code == OpCodes.Ldsfld || code == OpCodes.Ldsflda) && operand is FieldInfo staticField)
            path.Stack.Add(IsCompilerDelegateCache(staticField)
                ? new Constant(null)
                : new Field(staticField, null));
        else if (code == OpCodes.Ldnull)
            path.Stack.Add(new Constant(null));
        else if (code == OpCodes.Ldstr || code == OpCodes.Ldftn || code == OpCodes.Ldtoken
            || code == OpCodes.Ldc_R4 || code == OpCodes.Ldc_R8 || code == OpCodes.Ldc_I8)
            path.Stack.Add(new Constant(operand));
        else if (code == OpCodes.Ldvirtftn)
        {
            _ = path.Pop();
            path.Stack.Add(new Constant(operand));
        }
        else if (name.StartsWith("ldc.i4", StringComparison.Ordinal))
            path.Stack.Add(new Constant(code == OpCodes.Ldc_I4_M1 ? -1 : Slot(name, operand)));
        else
            return false;
        return true;
    }

    private static int Slot(string opcode, object? operand) => operand switch
    {
        LocalVariableInfo local => local.LocalIndex,
        ParameterInfo argument => argument.Position + (argument.Member is MethodBase { IsStatic: true } ? 0 : 1),
        not null => Convert.ToInt32(operand, CultureInfo.InvariantCulture),
        _ => int.Parse(opcode.AsSpan(opcode.LastIndexOf('.') + 1), CultureInfo.InvariantCulture),
    };

    private static Value ReadComparison(Path path, string branch)
    {
        var right = path.Pop();
        return new Operation(branch, path.Pop(), right);
    }

    internal static bool TryTruth(Value value, out bool truth, bool allowMoveTargetsPlayer = false, bool assumeCombatInProgress = true)
    {
        // Async dispatch compares arithmetic over the constant initial state.
        if (value is Operation { Right: { } comparedRight } compared)
            value = compared with { Left = Fold(compared.Left) ?? compared.Left, Right = Fold(comparedRight) ?? comparedRight };
        switch (value)
        {
            case Constant { Data: null }:
                truth = false;
                return true;
            case Constant { Data: bool flag }:
                truth = flag;
                return true;
            case Constant { Data: int number }:
                truth = number != 0;
                return true;
            case Constant { Data: MemberInfo or string }:
                truth = true;
                return true;
            case Call { Method: ConstructorInfo }:
                truth = true;
                return true;
            // Godot scene nodes only guard visual and audio presentation; combat rules run without them.
            case Call { Method: MethodInfo nodeLookup }
                when nodeLookup.ReturnType.Namespace?.StartsWith("MegaCrit.Sts2.Core.Nodes", StringComparison.Ordinal) == true
                    || nodeLookup.ReturnType.Namespace?.StartsWith("Godot", StringComparison.Ordinal) == true:
                truth = false;
                return true;
            // Test-runner switches bypass presentation code while preserving exact combat semantics.
            case Call { Method: { Name: "get_IsOff" or "get_IsOn" } testMode, Receiver: null }
                when testMode.DeclaringType == typeof(TestMode):
                truth = testMode.Name == "get_IsOn";
                return true;
            case Call { Method: { Name: "IsDread" } dread, Receiver: null }
                when dread.DeclaringType == typeof(AscensionHelper):
                truth = AscensionHelper.IsDread();
                return true;
            // Combat hooks run during an active combat; acquisition hooks (AfterObtained) may run either in or out of combat.
            case Call { Method: { Name: "IsLiveCombat" or "get_IsInProgress" } live } when assumeCombatInProgress && live.DeclaringType is { } combat
                && (typeof(ICombatState).IsAssignableFrom(combat) || combat == typeof(CombatManager)):
                truth = true;
                return true;
            case Call { Method: { Name: "get_PlayerCombatState" } pcs, Arguments.Length: 0 }
                when assumeCombatInProgress && pcs.DeclaringType == typeof(MegaCrit.Sts2.Core.Entities.Players.Player):
                truth = true;
                return true;
            case Call { Method: { Name: "get_AllCards" } allCards, Arguments.Length: 0 }
                when assumeCombatInProgress && allCards.DeclaringType == typeof(MegaCrit.Sts2.Core.Entities.Players.PlayerCombatState):
                truth = true;
                return true;
            case Call { Method: { Name: "get_Player" } gp, Arguments.Length: 0,
                Receiver: Call { Method.Name: "get_Current", Receiver: Call { Method.Name: "GetEnumerator", Receiver: Input { Name: "targets" } } } }
                when allowMoveTargetsPlayer && gp.DeclaringType == typeof(MegaCrit.Sts2.Core.Entities.Creatures.Creature):
                truth = true;
                return true;
            // The model's own creature is in that combat, and the combat has an encounter.
            case Call { Method.Name: "get_CombatState" or "get_Encounter" } member when assumeCombatInProgress && RootedAtSelf(member):
                truth = true;
                return true;
            case Operation { Left: Constant left, Right: Constant right } operation:
                if (left.Data is int a && right.Data is int b)
                {
                    truth = operation.Operator switch
                    {
                        "beq" or "ceq" => a == b,
                        "bne.un" => a != b,
                        "bgt" or "cgt" => a > b,
                        "bge" => a >= b,
                        "blt" or "clt" => a < b,
                        "ble" => a <= b,
                        "bgt.un" => (uint)a > (uint)b,
                        "bge.un" => (uint)a >= (uint)b,
                        "blt.un" => (uint)a < (uint)b,
                        "ble.un" => (uint)a <= (uint)b,
                        "cgt.un" => (uint)a > (uint)b,
                        "clt.un" => (uint)a < (uint)b,
                        _ => false,
                    };
                    return operation.Operator is "beq" or "ceq" or "bne.un" or "bgt" or "cgt"
                        or "bge" or "blt" or "clt" or "ble" or "cgt.un" or "clt.un"
                        or "bgt.un" or "bge.un" or "blt.un" or "ble.un";
                }
                if (operation.Operator is "beq" or "ceq" or "bne.un")
                {
                    truth = Equals(left.Data, right.Data) == (operation.Operator != "bne.un");
                    return true;
                }
                break;
        }
        truth = false;
        return false;
    }

    private static Constant? Fold(Value value)
        => value is Operation { Operator: "add" or "sub", Left: var left, Right: { } right } operation
            && (left as Constant ?? Fold(left)) is { Data: int a } && (right as Constant ?? Fold(right)) is { Data: int b }
            ? new Constant(operation.Operator == "add" ? a + b : a - b)
            : null;

    private static bool RootedAtSelf(Value value) => value switch
    {
        _ when value == Self => true,
        Call { Method.Name: "get_Owner" or "get_Creature" or "get_CombatState", Arguments.Length: 0, Receiver: { } receiver }
            => RootedAtSelf(receiver),
        Call { Method.Name: "get_Encounter", Receiver: { } receiver } => RootedAtSelf(receiver),
        _ => false,
    };

    private static bool IsAwaitCompletion(MethodBase method)
        => method.Name == "get_IsCompleted"
            && method.DeclaringType?.Namespace == "System.Runtime.CompilerServices"
            && method.DeclaringType.Name.StartsWith("TaskAwaiter", StringComparison.Ordinal);
}
