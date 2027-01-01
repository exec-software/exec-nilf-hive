# Hivemind Revision 1

Hivemind is a binary source frontend for NIL. A module is a stream of
declarations in a `.hvb` file. A function can contain a graph of numbered
operations or a tree of source constructs. Both use the same checker,
import resolver, VM, debugger and native backend as Ny and Matrix.

The useful unit of work for an agent is often one value, call or diagnostic.
The graph preserves those identities. A client can ask who uses a value,
read a compact slice of a live frame, or insert a computation on one
input without reconstructing the surrounding source. The on-disk file
contains data and operations. The Python API is one optional producer.

`python3 -m hive --version` reports the language revision and graph encoding
as JSON. In Python use `hive.REVISION` and `hive.GRAPH_VERSION`. Revision 1
keeps the existing graph v1 format. The framework and the SDK build have
their own version identifiers.

## Author a graph from NIL

The [three authors](samples/authoring/README.md) produce identical binary
source on the VM and LLVM native. In Ny, the computation looks like this.

```ny
import nil.std.hive

@kernel(build_adjust)
fn adjust(x: i32, k: i32) -> i32
    return x * k + k
end fn

@kernel(build_cost)
fn cost(x: i32) -> i32
    return adjust(x, 2)
end fn

fn build() -> array<u8>
    let result = build_cost("relay")
    let k = hive_find_literal(result, 2)
    hive_edit(k, 7)
    return hive_bytes(result)
end fn
```

Calling `cost(5)` still gives 12. The exported graph returns 42 for the
same input. The builder expands `adjust` into the caller. Reusing `k`
makes one edit affect both operands. Two separate
literal nodes with the same number would make the lookup ambiguous.

In Matrix write `note kernel with build-cost`. A Hivemind graph author
uses `@fn(annotations=[annotation("kernel", "build_cost")])`, and a tree
author can attach the same annotation with `hvb.decorate`. Import
`nil.std.hive` in the generated module. The [kernel decision](docs/adr/0036-kernel-authors.md)
explains the restrictions on arithmetic, predicates and strict selection.
A direct positional call to another kernel in the same module expands
into the current graph. Use `hive_graph_of(result)` to add constants or
reuse inputs after a generated builder returns. Capture the original
bytes before extending it. The Python builder continues to cover the
full graph vocabulary.

### Author hooks and cleanup

These hooks run in the generated NIL program. The compiler calls
`observe(x)`, enters `cost`, calls `release` on exit, then applies
`adjust` to the successful result. All three hooks are ordinary NIL functions.

```python
from hive import annotation, fn, managed, ret, show, unit

@fn
def observe(x):
    show(x)

@fn
def release(item):
    show(item)

@fn
def adjust(result):
    return result + 1

@fn(annotations=[annotation("signature", "info"),
                 annotation("decorate", "adjust", "observe")])
def cost(x):
    with managed(x + 2, release) as item:
        ret(item * 3)

source = unit(observe, release, adjust, cost)
```

Use `ret` inside the protected region to return a computed guest value.
Nested blocks clean up in reverse order. The signature accessors are
`info()`, `info_names()`, `info_types()`, `info_arity()` and `info_result()`.
For record arithmetic attach `annotation("operator", "+")` to the typed
two-argument function in the left record's module.

In the tree builder, capture scalar or text locals explicitly. The local
callable can be called directly while its binding is in scope.

```python
from hive import hvb

x, bias = hvb.refs("x", "bias")
source = hvb.fn("main", [], "i32",
    hvb.let("bias", 40, "i32"),
    hvb.let("add", hvb.close_over(["bias"], [("x", "i32")], "i32", hvb.ret(x + bias))),
    hvb.log(hvb.call("add", 2)), hvb.ret(0))
```

Use `hvb.let("item", hvb.managed(value, "release"))` for tree cleanup.
See the [authoring decision](docs/adr/0035-nil-authoring.md) for trace rollback and compatibility.

## Author a function

In a checkout, run Python from the repository root. With an installed SDK,
set `PYTHONPATH` to the full path of its `hive.zip`. The archive contains
the Python API and the compiler's wire table. Python is optional when
compiling existing binary source.

```python
from pathlib import Path
from hive import fn, show, unit

@fn
def polynomial(x):
    return (7*x+3)*x+1

@fn
def main():
    show(polynomial(5))
    return 0

Path("demo.hvb").write_bytes(unit(polynomial, main))
```

With the SDK tools on PATH, the following commands print 191, then inspect
the coefficient and its consumer. The last command checks the edit and
creates a sibling file. Compiling that file gives 241.

```sh
nilcompiler --no-bundle demo.hvb -o demo.nil
nilinterpreter demo.nil
python3 -m hive demo.hvb polynomial 2
python3 -m hive demo.hvb polynomial 2 --int 9 -o changed.hvb
```

A decorated body executes once, at construction time, with symbolic
arguments. Subsequent calls emit NIL calls. Python runs the trusted
builder. NIL runs the resulting program. No Python interpreter, text source
or Python bytecode goes into the application. Unannotated arguments and
value-returning functions default to i32. A missing result defaults to void.
Write a NIL type as a string annotation, for example `x: "i64"` and
`-> "i64"`. Use `@fn(public=True)` for module exports.

Use `@fn(defer=True)` to declare a graph before its helpers. Define the
helpers before calling `unit(...)` or `bytes(...)`. A call to a graph
without a result annotation can trigger earlier tracing to infer its
result. Annotate recursive results explicitly, including `-> None` for
void. A successful trace is cached. On failure, inspect
`TraceError.diagnostic` for the graph, helper, operation, path and line,
fix the binding and try again. The original exception is its cause.

### Run a scratchpad

Keep an explicit `main` for normal applications. For a quick computation,
write graph statements directly in a `scratchpad` block. The simplest
program needs only `with scratchpad() as pad:` and an indented `show(42)`.
To use module globals or helpers, pass their declarations in source order.

```python
from pathlib import Path
from hive import fn, module, scratchpad, show, state

count = state("count", "i32", 20)

@fn
def add(n):
    return count.v + n

with scratchpad(module("demo"), count, add) as pad:
    count.v = count.v + 1
    show(add(21))

Path("demo.hvb").write_bytes(bytes(pad))
```

The first two shell commands above compile this file and print 42.
The block emits an ordinary zero-argument `main` returning `i32`. Falling through
returns zero. Use `ret(status)` for another exit code. Do not supply a
second `main`. Local values belong to that graph. Use `state` to share
a module variable with helpers. Python traces the block once and writing
the bytes does not execute the guest.

After the block succeeds, `bytes(pad)` returns the same complete source
on every call. Create another pad to author a new program. If the block
raises, no partial source is published. You can retry the same pad in a
fresh `with` block. Each entry restores the enclosing graph on exit.
Use ordinary `main` node IDs for editing, debugging and profiling.

On a live host, pass the completed pad directly to `LiveBuffer`.
With the example above, the first run prints 42 and the second prints
43 because `count` is module state. The frozen source includes the
initial value 20. A new process starts from that value.

```python
from hive import LiveBuffer

with LiveBuffer("demo.hvb", {"demo.hvb": pad}, sdk=sdk, stdout_limit=64) as live:
    assert live.wait()["stdout"] == b"42\n"
    assert live.vm.rerun()["stdout"] == b"43\n"
    live.freeze(Path("saved-demo"))
```

Here `sdk` is a path to the installed NIL SDK. Use a new destination
for each freeze. Use `live.push("demo.hvb", another_pad)` to replace
the code in the same VM. An unfinished block cannot enter the buffer.

### Counted loops

Use `span` inside a graph to run a counted loop in NIL. Both forms
trace the body once, even for an empty range. A Python `for` over
`range` instead emits a separate copy of its body per iteration.

```python
from hive import cell, fn, span

@fn(public=True)
def squares(rows):
    total = cell(0)

    @span(rows)
    def row(i):
        with span(i + 1, 0, -1) as j:
            total.v = total.v + (2 * j - 1)

    return total.v
```

Use `with span(stop) as i` for an inline body and `@span(start, stop)`
to give the profiler a named helper. The raw builder accepts
`with g.span(start, stop, step) as i`. Start defaults to zero and
step to one. Supply signed i32 bounds, as literals or graph values,
and a nonzero signed i32 literal step. Stop is exclusive in either
direction. Use `break_if(test)` for an early exit and `ret(value)`
to return from the NIL function.

The index belongs to its loop body. Keep a result in an outer cell.
Pass `hoist_literals=True` for the same literal placement as `@loop`.
Use `current()(limit)` for a separately editable bound. This also
retains the wrap check for multi-step loops whose limit may change.
Regenerate the graph to change the step or its direction.

Run [counted.py](samples/host/counted.py) with the SDK to call a
Hivemind loop from Ny, compute each term in Matrix, edit the bound
and restore it in one VM. See [the decision for NIL-0264](docs/adr/0034-counted-loops.md).

### Graph operations and control flow

Use `link("nil.std.core", glob=True)` to bring exported names into scope.
Set `public=True` separately to re-export the import. For an associated
function include its type, as in
`g.call("nil::std::core::Convert::i64_to_text", n)`. For an instance
method use `result.method("is_ok")` or `g.apply("get", 0, receiver=items)`.

You can pass a declaration directly as the target of `call`, `invoke` or
`apply`. Emit on the **caller**. A test has its own caller and node IDs.

```python
from hive import Graph, check, current, fn, test, unit

step = Graph("next_level", ["x"])
step.ret(step.args[0] + 1)

@fn(defer=True)
def twice(x):
    return x * 2

entry = Graph()
entry.print(entry.apply(twice, args=(entry.call(step, 20),)))
entry.ret(0)

@test("next level")
def level_test():
    check(current().call(step, 20) == 21)

program = unit(step, twice, entry, level_test)
```

The target contributes only its declared name. This keeps deferred bodies
untraced until needed. Include each local declaration in `unit` once.
For an imported function, use its qualified name and the matching import.
Use `invoke` for a discarded result. Only `apply` takes a list or tuple
through `args=`, as an alternative to positional arguments. For example,
`g.apply("get", receiver=lines, args=(i,))` reads the same element as
`g.apply("get", i, receiver=lines)`. On `g.call(f, args=x)`, the name
`args` belongs to the NIL function.

**Both inputs to `select` have already run.** Guard an unwrap inside a
`choose` callback. Creating the unwrapped value before the choice can
raise even on the path where you wanted a fallback.

```python
content = g.choose(result.method("is_ok"),
                   lambda: result.method("unwrap"), lambda: g(""))
```

Write `a == b` directly on graph values or use `g.binary(EQ, a, b)`
with `from hive.graph import EQ`. Named tokens also cover `NE`, `ADD`,
`SUB`, `MUL`, `DIV`, `REM`, `MOD`, shifts, comparisons and bitwise operators.
For a small fixture `g.array(0, 128, 255, kind="u8")` checks and casts
the literal bytes. Load larger assets through a bounded file read.
Use `python3 -m hive FILE FUNCTION ID --slice down` for consumers and
`python3 -m hive FILE --diff OTHER` for the edited sites.

Use `@fn(share_literals=True)`, `scratchpad(share_literals=True)` or
`Graph(..., share_literals=True)` to reuse implicit integer and Boolean
operands in a hot function. For
example, `(x + 7) * 7` can reference a single graph literal twice.
The first use creates a node. Later uses reuse it only where it remains
visible. Nothing moves out of a branch or loop. A shared literal has
one origin and editing it affects all consumers. Inspect `Source.users`
before editing. Use `current()(7)` for a separate tuning point. Explicit
literals, floats and text retain individual IDs. Sharing is off by default.

For a hot loop, use `@loop(hoist_literals=True)` or
`g.loop(body, hoist_literals=True)`. This option binds implicit integers
and Booleans once before entering the loop, including operands in nested
branches and loops. It works independently of function-wide sharing.
The outermost opted-in loop owns these bindings. Even a skipped branch
pays the one-time cost. Explicit literals such as `current()(7)` stay in
place. Regenerate source maps when changing either option.

```python
from hive import fn, layout, unit, writer

stroke = layout("i32", "i32", "i32", "rgb")

@fn(defer=True)
def draw(out: "array<i32>", at, color) -> int:
    rows = writer(out, stroke, start=at)
    dot(rows, color)
    return rows.used

def dot(rows, color):
    rows.emit(7, 12, 1, color)

graph = unit(draw)
```

Here `dot` is a Python helper that builds operations in `draw`. The
caller supplies a writable array. The default cursor is zero. Both
`start` and `used` count elements, including the prefix. The writer checks
alignment, remaining capacity and field ranges before storing any part
of each record. RGB is packed from 0 through 0xFFFFFF. Invalid literals
fail during authoring. An invalid cursor, runtime field or short buffer
sets `used` to -1 and all later emits leave the array alone.

For hot writers, try `writer(out, stroke, start=at, short_circuit=True)`.
It stops validation on the first failed check and writes only complete
records. Expressions supplied to `emit` are already evaluated. Each
attempt with a valid cursor checks the current buffer length. Signed
integers must still fit i32 exactly and RGB must fit 24 bits. This option
changes the generated graph and its IDs. Regenerate maps and compare the
two versions on your workload. The default keeps existing graph bytes.

Operations on host literals alone fold in Python. Use `current()(6) * 7`
to keep both literals independently editable. Runtime branch and loop
bodies are callbacks to `branch(test, yes, no)` and `loop(body)`.
A symbolic value cannot be a Python condition. `select` takes two already
computed values. Use `test.choose(yes_fn, no_fn)` or the equivalent
`choose(test, yes_fn, no_fn)` for lazy evaluation. Both callbacks are
traced, then NIL evaluates only the selected arm. Build the expensive
work inside the callbacks.

```python
from hive import fn, unit

@fn
def shade(x):
    return x * x

@fn
def pixel(x):
    return (x > 0).choose(lambda: shade(x), lambda: 0)

program = unit(shade, pixel)
```

Writing `(x > 0).select(shade(x), 0)` calls `shade` even when the
condition is false. This can matter for writes and faults as well as cost.

Combine already computed Booleans with `all_of_values` or `any_of_values`.
Both accept two or more conditions, including plain Boolean literals.
The same methods are available on `Graph`. Each additional binding costs
one strict selection. A call supplied as an argument runs even when the
first argument already determines the result.

```python
from hive import all_of_values, any_of_values, fn

@fn
def on_screen(x, y) -> bool:
    return all_of_values(x >= 0, x < 512, y >= 0, y < 288)

@fn
def outside(x, limit) -> bool:
    return any_of_values(x < 0, x >= limit)
```

Use `all_of` and `any_of` for short-circuit conditions. Pass the first
condition as a value and each later condition as a zero-argument builder.
Keep the work you want to skip inside that builder.

```python
from hive import all_of, any_of, fn

@fn
def in_range(x) -> bool:
    return all_of(x != 0, lambda: 100 // x > 1, lambda: x < 30)

@fn
def zero_or_negative_quotient(x) -> bool:
    return any_of(x == 0, lambda: 100 // x < 0)
```

At zero neither division runs. NIL evaluates terms from left to right,
stopping at the first false term for `all_of` or true term for `any_of`.
Python traces all builders once. NIL checks every term, including skipped
ones. A value computed before the helper is already evaluated, even if a
later callback returns it. The same helpers work on `Graph` instances.
They emit ordinary graph v1 choices. Binary graph operators `&&` and `||`
remain invalid because both inputs would already have run.

Use `ret(value)` for an early return in a statement branch or as the last
operation of an `@fn` body. For example, `ret(42)` and `return 42` emit
the same graph. A function whose branches all return a value needs no
extra return. Declare other result types explicitly, such as `-> bool`.
Each arm of a choice must yield one result. Its local IDs stay inside that
arm. Tree builders can use `hive.hvb.forever(*statements)`, `break_()`
and `continue_()` for unconditional loops and loop control.

```python
from hive import alloc, cell, fn, free, ref, show, unit

@fn
def swap(a: ref, b: ref):
    a.v, b.v = b.v, a.v

@fn
def main():
    a, b = cell(3), cell(8)
    swap(a, b)
    p = alloc("i32", 2)
    p[0], p[1] = a.v, b.v
    show(p[0]*10+p[1])
    free(p)
    return 0

program = unit(swap, main)
```

Each `.v` access is a distinct read or write. Passing a cell forwards the
reference. `Graph` exposes the same primitives with explicit handles and
regions. Use `call` for a returned value and `invoke` to discard a result.
The checker rejects a binding of a void call before code generation.

## Structured values and tests

```python
from hive import array, check, choose, fn, record, struct, test, tuple_, unit

@fn
def area(i):
    rows = array(tuple_(3, 4), tuple_(6, 8))

    def product():
        a, b = rows[i].unpack(2)
        point = struct("Point", x=a, y=b)
        return point.field("x") * point.field("y")

    return choose(i == 1, product, lambda: 0)

@test("bounds")
def bounds():
    check(area(1) == 48)
    check(area(20) == 0)

source = unit(record("Point", x="i32", y="i32"), area, bounds)
```

Use `array(kind="i32")` to give an empty array an element type.
`format_text("x=", x, " y=", y)` combines raw spans with runtime values.
The compiler never scans a graph text field for interpolation delimiters.
Call a function by keyword, for example `delta(b=3, a=8)`, or pass type
arguments with `identity.of("i64")(x)` for a function declared with
`@fn(generics=["T"])`. See the points example in `samples/generate.py`.

Each `@test` has an independent ID space and is discoverable by `niltest`.
In the editor, the name of the test above is `test:bounds`. Duplicate
descriptions require disambiguation in source. Normal compilation skips
running tests. Use `niltest run --target all program.hvb` to exercise both
the VM and native routes with a native-capable SDK.

## Memory, faults and native code

```python
from hive import borrow, fn, move, owned, scope, show

@fn
def main():
    p = owned("i32", 1)
    p[0] = 40

    def update():
        view = borrow(p, mutable=True)
        view[0] = view[0] + 2

    scope(update)
    final = move(p)
    show(final[0])
    return 0
```

An owner releases its buffer at scope exit. The checker rejects use of
`p` after the move, reads of `p` during the exclusive borrow, or explicit
`free(final)`. Use `borrow(p)` for a shared read-only view. NIL currently
supports local owned buffers of i32, i64 and u8 elements. Raw pointers
from `alloc` still need `free`.

Use `attempt(body, [("Fault", handle), (None, fallback)], cleanup=finish)`.
The two handlers each receive one value. The catch-all binding is opaque.
`raise_(struct("Fault", code=19))` raises a typed fault, and `rethrow()`
forwards the innermost handled fault. Cleanup also runs across returns.
Use `asm(target, template, *inputs, output=cell_ref)` for the native-only
bounded inline assembly subset. Inputs and the output cell hold i64.
The NIL checker validates the target and instruction template.

## Inspect an asset as a graph

A `.hvd` snapshot stores rows of a BGR24 image or 4096-byte pages of
UTF-8 or opaque data. A span is its logical position. Equal spans can
share a payload. A source program remains a separate `.hvb` file.
Use `PYTHONPATH=/path/to/sdk/hive.zip` with an installed SDK.

```python
from hive.data import DataGraph

water = bytes.fromhex("332211c0b0a0")
snow = bytes.fromhex("ffffff000000")
a = DataGraph.bgr24(2, 3, water + snow + water)
b = a.replace(2, snow)
assert a.inspect(2)["users"] == [0, 2]
assert a.pixel(0, 2)["rgb"] == "112233"
assert a.locate(13)["wire_byte"] == 33
assert a.diff(b)["changed"] == [2]
a.save("a.hvd")
b.save("b.hvd")
print(a.sha256, b.sha256)
```

With the two trusted digests above in `A` and `B`, query the graph, export
a picture and watch one Hivemind reader use both images in a running VM.

```sh
python3 -m hive.data inspect a.hvd --expect "$A" --pixel 0 2
python3 -m hive.data inspect a.hvd --span 2 --limit 8
python3 -m hive.data diff a.hvd b.hvd
python3 -m hive.data export a.hvd --expect "$A" --format png -o a.png
python3 -m hive.data replay a.hvd b.hvd --expect "$A" --expect-other "$B" --pixel 0 2
```

Replay needs the matched POSIX SDK. It runs the original, checks that the
second image fails under the old pin, applies the new pin and restores the
original. All four receipts carry the same process and code generation.
Import `nil.std.hive.data` to call
`nil::std::hive::hive_data_pixel(blob, pin, x, y)` from your own program.
It verifies the entire encoded blob on each probe, then returns packed
RGB or −1. Keep the expected digest in a separately trusted place.
A digest in a writable neighboring file offers no publisher authentication.

Use `pack note.txt --kind utf8 -o note.hvd` and
`export note.hvd --format txt -o restored.txt` after `python3 -m hive.data`.
For an existing binary file use `--kind bytes` and `--format raw`.
For an image, pack a top-down BGR raster with `--kind bgr24 --width W --height H`.
Use `inspect --offset N` for a logical byte or `export --format raw --span N`
to retrieve just one span. Change it with
`replace a.hvd --expect "$A" --span 2 --from-file row.bin -o c.hvd`.
Outputs must be new files. Logical size is bounded at 8 MiB.
See the [wire layout and trust model](docs/adr/0040-data-graphs.md).

### Edit a frame and reconstruct it

Use `--kind tga` for a Stillwater frame or `--kind png` for an opaque,
noninterlaced RGB8 PNG with just IHDR, IDAT and IEND. The SDK validates
and decodes the image into the same row graph. The TGA round trip keeps
the original bytes. PNG preserves pixel values and may recompress them.
Use `--kind bytes` for exact preservation of any small file.

```sh
python3 -m hive.data pack frame.tga --kind tga -o frame.hvd
# Use the returned sha256 as A for this trusted capture.
python3 -m hive.data set-pixel frame.hvd --expect "$A" --pixel 0 0 --rgb ffc040 -o edit.hvd
python3 -m hive.data export frame.hvd --format tga --expect "$A" -o restored.tga
cmp frame.tga restored.tga
python3 -m hive.data export edit.hvd --format png -o edit.png
```

In Python, use `DataGraph.from_png(data)` or `DataGraph.from_tga(data)`.
`b = a.with_pixel(0, 0, "ffc040")` returns a snapshot. Other rows that
shared the old bytes stay intact. See [the image contract](docs/adr/0047-raster-roundtrip.md).

### Stream arbitrary files

For any file up to 64 GiB, use `hive.archive`. A `.hva` index points
to 1 MiB HVD1 segments. You can inspect a byte, copy a range or recover
the entire file. There is no file extension dispatch or media conversion.
In this example, use a trusted recording larger than 1 MiB and an empty
output directory. Set `PYTHONPATH` to the installed `hive.zip` first.

```sh
python3 -m hive.archive pack clip.wav -o clip.hva
# Use the printed root_sha256 as R for this trusted input.
python3 -m hive.archive inspect clip.hva --expect-root "$R" --offset 1048576
python3 -m hive.archive verify clip.hva --expect-root "$R"
python3 -m hive.archive export clip.hva --expect-root "$R" -o restored.wav
cmp clip.wav restored.wav
python3 -m hive.archive export clip.hva --expect-root "$R" --offset 1048574 --length 4 -o four.bin
```

```python
from hive.archive import DataArchive, pack

receipt = pack("clip.wav", "original.hva")
with DataArchive.open("original.hva", expected=receipt["root_sha256"]) as source:
    marker = source.read(1048574, 4)
    changed = bytes(byte ^ 1 for byte in marker)
    update = source.replace("revised.hva", 1048574, changed)
    with DataArchive.open("revised.hva", expected=update["root_sha256"]) as revised:
        assert source.diff(revised)["changed"] == [0, 1]
        assert revised.read(1048574, 4) == changed
        assert revised.replace("undo.hva", 1048574, marker)["root_sha256"] == source.root_sha256
```

`inspect` and `diff` compare or describe the index. An offset probe
checks one segment. `verify` reads everything and returns `content_sha256`,
the digest of the original file. Obtain `root_sha256` from a trusted
source before accepting an archive. An index alone cannot vouch for a
publisher. See the [wire format and limits](docs/adr/0048-binary-archives.md).

Use `python3 -m hive.archive replay original.hva revised.hva --expect-root "$R" --expect-other "$S" --offset 1048576`
with the two approved roots. The POSIX host stages just the changed segment
from each revision and checks acceptance, stale-pin refusal and restoration.
For a single opaque HVD1 graph, use `hive.data replay` with `--offset`.
In all three languages call `nil::std::hive::hive_data_byte(blob, pin, offset)`
through `nil.std.hive.data`. The pin covers the HVD1 bytes and the offset
is local to that graph. Success returns 0 through 255. Failure returns −1.

### Query a sample, pixel or record field

Use `hive.views` with an HVA1 archive. All coordinates are zero based.
The SDK follows the format headers and reports a logical value together
with each underlying segment, page and wire location. Read only trusted
archive roots when using a receipt to make a deployment decision.

```sh
python3 -m hive.views inspect sound.hva --sample 0 1
python3 -m hive.views inspect clip.hva --pixel 20 144 81
python3 -m hive.views frame clip.hva --expect-root "$R" --frame 20 --format png -o still.png
python3 -m hive.views inspect events.hva --layout tick:u32le,x:i16le,y:i16le --field 7 x
python3 -m hive.views replace sound.hva --expect-root "$A" --sample 0 1 --value -2048 -o edit.hva
python3 -m hive.views replay sound.hva edit.hva --expect-root "$A" --expect-other "$B" --sample 0 1
```

Here `A` and `B` are the approved roots for the original and edited
sound. `R` identifies the video archive. Use the same selector for
inspection, replacement and replay. Pixel values are six RGB hex digits.
WAV samples use the integer values on disk. A record schema is a list
of unique `name:type` pairs with no implicit padding. Use `u8`, `i8`,
`bgr24` or an integer width of 16, 24, 32 or 64 with explicit `le` or
`be` byte order. Use `--start N` to skip a fixed header.

```python
from hive.archive import DataArchive
from hive.views import AssetView, pack_video

with DataArchive.open("clip.hva", expected=video_root) as archive:
    view = AssetView(archive)
    pixel = view.pixel(20, 144, 81)
    print(pixel.value, pixel.describe()["locations"])
    view.frame(20).save("still.hvd")
    edit = pixel.replace("highlight.hva", "ffc040")
    with DataArchive.open("highlight.hva", expected=edit["root_sha256"]) as next_archive:
        print(pixel.replay(AssetView(next_archive).pixel(20, 144, 81))["runs"])
```

`pack_video(frames, "clip.hva", count=90, fps=12)` streams BGR24
image graphs directly to an archive. Use this for single-stream,
uncompressed BGR24 AVI. Replay requires the matched POSIX SDK.
See [the semantic views decision](docs/adr/0049-semantic-views.md) for the precise limits.

### Watch text, audio and video

Pack files with `python3 -m hive.archive pack input -o source.hva`.
Views use zero-based coordinates. Keep the archive open and stable.
Pin the original from a trusted source when accepting a change.

```python
from hive.archive import DataArchive
from hive.views import AssetView

with DataArchive.open("caption.hva", expected=original_root) as source:
    view = AssetView(source)
    word = view.text(0, 0, 5)
    next_root = word.replace("edited.hva", "湖")["root_sha256"]
    with DataArchive.open("edited.hva", expected=next_root) as edited:
        other = AssetView(edited)
        print(word.watch(other.text(0, 0)))
        print(word.replay(other.text(0, 0))["runs"])
```

Text uses UTF-8 with an optional BOM, or BOM-marked UTF-16 in
either byte order. Line endings stay intact. Columns count Unicode
scalars, so an emoji can occupy one column and four UTF-8 bytes.
Select 1–1024 scalars on one line. A replacement can change length.
`--value-file` accepts literal UTF-8, including NUL, without trimming.
Use `--other-count` if the second selection has a different length.

```sh
python3 -m hive.views inspect caption.hva --text 0 0 --count 5
python3 -m hive.views replace caption.hva --text 0 0 --count 5 --value '湖' --expect-root "$A" -o edited.hva
python3 -m hive.views watch caption.hva edited.hva --text 0 0 --count 5 --other-count 1 --expect-root "$A" --expect-other "$B"
python3 -m hive.views inspect audio.hva --sample 80000 1
python3 -m hive.views inspect picture.hva --plane 20 Y 144 81
python3 -m hive.views window picture.hva --frame 20 --audio audio.hva --expect-root "$V" --expect-audio "$S"
```

Supply the approved original and edited text roots as `A` and `B`.
A watch reports `changed` and `moved` separately. Compare it with
`replay` to see the original value, rejection under the old approval,
the approved change and restoration in a single live VM.

Use `sample` for integer PCM WAV, AIFF and supported AIFF-C. For
8-bit planar Y4M, `plane(frame, "U", x, y)` uses the U plane's own
coordinates. On paired tracks starting at zero, pass the video and
audio roots as `V` and `S`. The `window` command or
`video.audio_window(frame, audio)` returns a half-open range of audio
sample frames. At 12 fps and 48 kHz, frame 20 covers [80000, 84000).
Keep a compressed original and any externally decoded tracks separate.

To check a known write against a recorded probe, use
`from hive import visit_matches`, then
`visit_matches(reference, frame, hit, {"5": 170})`. Debugger frame
and hit numbers start at one. Verify the cursor and output too.
See [the media watch decision](docs/adr/0050-media-watches.md) for limits.

### Reopen a recorded writer after the VM exits

Use `from hive.provenance import Provenance` for portable, opt-in
captures. A host supplies the source bytes, observed visits, open
asset views and the ranges its writer emitted. For a live comparison,
`compare_visits(vm, baseline, retain=True)["reference"]` keeps the
current visits from that same run. Use `VisitIndex` to check many
observations against one validated reference.

```python
book = Provenance()
book.asset("commands", commands)
book.asset("frame", frame)
book.visits("edited", reference, source=bytes(active_graph))
book.record("commands", 2656, 16, visits="edited", frame=2, hit=293,
            values={"3": 664, "5": 171}, following={"3": 668})
pixel = frame.pixel(0, 378, 171)
book.derive("frame", pixel.offset, 3, source="commands",
            source_offset=2656, source_length=16)
receipt = book.save("tick.hva")
```

This example uses the cursor and row from Stillwater. Assign ranges
only after checking the emitted bytes and resolving overdraw. Asset
coordinates and offsets start at zero. Visit frames and hits start at
one. Keep the borrowed input archives open through `save`.

After the application exits, reopen with the independently approved
capture root. A typed query accepts the same selectors as `hive.views`.
The reverse query lists the recorded effects of one visit.

```sh
python3 -m hive.provenance verify tick.hva --expect-root "$ROOT"
python3 -m hive.provenance trace tick.hva --expect-root "$ROOT" --asset frame --pixel 0 378 171
python3 -m hive.provenance outputs tick.hva --expect-root "$ROOT" --visits edited --frame 2 --hit 293
python3 -m hive.provenance source tick.hva --expect-root "$ROOT" --visits edited -o snapshot.hvb
```

Missing evidence remains unknown. A root checks the capture's bytes.
The host is responsible for linking an actual write to the correct
visit. **Keep captures private.** They contain exact source snapshots,
assets, fingerprints and selected observations. See the
[writer evidence decision](docs/adr/0051-persistent-writers.md).

### Find every output of a recorded writer

Start with one anchor, such as a sample in a diagnostic WAV. Use
`related` to trace that value and see all recorded output ranges of
its writers, including surviving pixels in a different asset.

```sh
python3 -m hive.provenance related tracks.hva --expect-root "$ROOT" \
  --asset edited-audio --sample 10624 1 \
  --as edited-cues text --as edited-frame pixel --as edited-audio sample \
  --as edited-commands x:i32le,y:i32le,width:i32le,rgb:i32le
```

```python
with Provenance.open("tracks.hva", expected=root) as book:
    sample = book.view("edited-audio").sample(10624, 1)
    kinds = {"edited-cues": "text", "edited-frame": "pixel", "edited-audio": "sample"}
    result = book.related("edited-audio", sample, coordinates=kinds)
    for effect in result["effects"]:
        print(effect["asset"], effect["offset"], effect.get("first"), effect.get("last"))
```

`trace` in this result retains all paths and gaps. `effects` is the
union for known writers. For one visit, use `outputs` with the same
optional formats. Each requested endpoint identifies the scalar
containing the first or last byte and the zero-based byte position
`within` that scalar. Endpoints can be null. The byte interval always
takes precedence, even for a partial write or an interval across rows.

For a standalone archive, `view.at(offset, "text")` returns a selection
or `None`. Other kinds are `sample`, `pixel`, `plane` and `field`.
For fields pass `layout=` and an optional prefix length with `start=`.
Use `python3 -m hive.views at cue.hva --expect-root "$CUE_ROOT" --offset 4324 --kind text`
for the same lookup in an HVA1 text asset.

To add a derived view offline, call `child = book.fork()`, then add
the asset and its mappings with `child.asset` and `child.derive`. Save
to a fresh destination before closing the parent or any input archive.
The result has its own root. See [the coordinate decision](docs/adr/0052-related-outputs.md).

### Recompute only dependent ranges

Given a saved capture with two command buffers and the original
derived tracks, preview which intervals may need rebuilding. The
planner uses the existing dependency edges and runs no transforms.

```sh
python3 -BS -m hive.incremental tracks.hva --expect-root "$ROOT" \
  --source before-commands edited-commands \
  --target before-cues --target before-audio
```

For a real update, supply the same trusted host functions used to
produce the old data. Each takes the exact input interval as bytes
and returns bytes of the original output length. The two encoders
below come from Stillwater's `tools/motion_tracks.py`. Use a capture
that has the original tracks but no assets named `next-*`.

```python
from hive.incremental import recompute
from hive.provenance import Provenance
from motion_tracks import render_cue, render_audio

with Provenance.open("tracks.hva", expected=root) as book:
    sources = {"before-commands": "edited-commands"}
    targets = {"before-cues": ("next-cues", render_cue),
               "before-audio": ("next-audio", render_audio)}
    with recompute(book, sources=sources, targets=targets) as (child, work):
        print(work["targets"])
        receipt = child.save("next.hva")
```

Each edited asset gets a fresh name. The child links even reused
output bytes to the replacement inputs. All original assets remain
available. A transform returning identical bytes stops downstream
work on those bytes. Include intermediate targets in a chain. Map a
constant source to itself. Use `DataArchive.replace_many(output, edits)`
for disjoint fixed-size `(offset, bytes)` patches with no transform.

**Use only fixed layouts and unchanged transforms.** Unmapped bytes are
constants. Changes to geometry, lengths, formats or dependencies need
a new mapping or full render. Saving still verifies and writes a complete
capture. See [the incremental decision](docs/adr/0053-incremental.md).

### Preview several edits before saving

Open the same original tracks once. A session addresses each slot by
its original name, even while its contents change. This example uses
Stillwater's 16-byte command records and a zero-based record number.

```python
from hive.data_session import DataSession
from hive.provenance import Provenance
from motion_tracks import RECORD, render_cue, render_audio

targets = {"before-cues": ("next-cues", render_cue),
           "before-audio": ("next-audio", render_audio)}
with Provenance.open("tracks.hva", expected=root) as book:
    with DataSession(book, sources={"before-commands": "draft-commands"},
                     targets=targets) as live:
        live.bind({"before-commands": "edited-commands"}, expected_revision=0)
        offset = 166 * RECORD.size
        record = live.view("before-commands").read(offset, RECORD.size)
        x, y, width, rgb = RECORD.unpack(record)
        edit = RECORD.pack(x, 172, width, rgb)
        work = live.patch({"before-commands": [(offset, edit)]}, expected_revision=1)
        cue = live.view("before-cues").text(166, 0, 24)
        print(cue.value, live.trace("before-cues", cue)["status"], work["targets"])
        live.undo(expected_revision=2)
        receipt = live.freeze("recorded.hva", expected_revision=3)
```

An edit that changes bytes marks the whole source slot as unobserved.
Undo or bind a recorded input to recover its writer. Use fresh selections
after each accepted change, including undo and redo. Stale requests fail
without updating the graph. Keep the parent open and serialize requests.
The session holds up to eight previous snapshots by default and writes
only on explicit freeze to a new path. A standalone
`archive.overlay([(offset, data)])` provides the same in-memory edits
without provenance. See [session limits and lifetimes](docs/adr/0054-data-sessions.md).

### Move an output to a different range

A source can change where it writes. Supply a terminal projection to
replace the visibility map on a fixed-size template. This example uses
Stillwater's host code and a tick recorded with `--with-background`.

```python
from hive.data_session import DataSession
from motion_tracks import open_tracks, track_targets
from motion_pixels import frame_projection

with open_tracks("tick.hva", expected=root, incremental=True) as (book, _):
    frame = ("preview-frame", "before-commands", frame_projection(book))
    with DataSession(book, sources={"before-commands": "draft-commands"},
                     targets=track_targets(), projections={"before-frame": frame}) as live:
        delta = live.bind({"before-commands": "edited-commands"}, expected_revision=0)
        pixel = live.view("before-frame").pixel(0, 378, 171)
        print(pixel.value, live.trace("before-frame", pixel)["status"])
        print(delta["targets"]["before-frame"])
```

The callback receives three views in order, the previous output,
previous input and next input. Return disjoint `(offset, bytes)` edits
and a **complete** list of current `(output_offset, output_length,
source_offset, source_length)` spans. At startup the inputs are the
same and the template bytes must stay unchanged. Include unchanged
visible owners in every map. Omitted ranges lose their writer. Undo
and redo restore bytes and ownership together.
See [moving projections](docs/adr/0055-moving-projections.md).

## Query a data graph from Matrix

The [hivepick tool](native/README.md) reads a byte, a byte window, a
BGR24 pixel or the visible writer of a pixel from a pinned HVD1 graph.
It emits one JSON record. For instance, a renderer can supply a graph
of horizontal spans, then ask which command last covered a point.

```sh
hivepick owner commands.hvd "$COMMAND_PIN" 512 288 378 171
```

The NIL SDK builds the native command on x86-64 Linux with LLVM.
Run `./djinn package --workload ai` in the framework checkout for the
native and VM forms, this Python library, and the same span query as
a [freestanding Matrix function](native/hivespan.matrix). See the
[decision record](docs/adr/0056-native-graph-probes.md) for the host
contract and limits.

## Bytes, markup and structured data

Pass bytes directly, for example `show(Path("message.txt").read_bytes())`.
An embedded quote, backslash or newline needs no source-language escape.
The wire, VM, hosted JIT and linked programs preserve arbitrary bytes,
including NUL. For binary I/O use the standard library's byte APIs.

The `hive.hvb` module constructs binary syntax trees. For example,
`markup("<p>", ref("message"), "</p>")` uses that module's identifier
constructor. NIL derives text, attribute and URL escaping from the document
structure. The source format stores literal spans separately from holes.
Tree constructors also include `fn`, `named`, `query`, `tuple_`, `unpack`,
`interpolate`, `asm`, `annotation`, and `ensures`. Structural matching has
`match` and `switch` as expressions, `match_stmt` and `switch_stmt` as
statements, and `case`, `pattern`, `guard` and `stop` for their parts
([NIL-0041](../docs/design/NIL-0041-tree-matching-constructors.md)). A match
or switch arm accepts an encoded node or an `Expr`; a host value still needs
`emit`, so a literal label is never guessed at. A switch expression yields
through `stop(value, switch=True)`, and a switch arm's `stop()` leaves the
switch while `break_` still leaves the enclosing loop. Graph v1 has no form
for either construct, so a graph body calls a tree declaration for one.
A single `unit` can contain both tree and graph declarations. See
`samples/generate.py` for a typed fault with a handler and cleanup, and a
complete grid traversal.

## Interoperate

A source import uses the standard NIL module path. For example,
`unit(module("client"), link("geometry"), main)` can call a public function
with `call("geometry::area", width, height)`. Ny and Matrix can import public
functions from Hivemind the same way. The `samples/interop` chain tests all
six directions through independently loaded modules.

For handwritten NIL, `step = nil_import("step", [("x", "i64")], "i64")`
declares a typed callable. Include the declaration in the unit. Supply its
definition at link time. A handwritten consumer imports the graph function
with a bare `@nil_import` and a matching empty signature. From a checkout,
with the tools on PATH, run the two-way example as follows.

```sh
nilcompiler --no-stdlib --no-bundle hive/samples/nil_interop/bridge.hvb -o bridge.nil
nillinker --bind-nil bridge.nil hive/samples/nil_interop/driver.nil.in -o driver.nil
nilinterpreter driver.nil
```

Expected output is 50 and 30000000008 on separate lines. The binder
accepts text or binary executable NIL. Use `--emit-binary-nil` for binary
output. Pass a bound module to `nilassembler` and the ordinary native
linker for native execution. Declare each cross-module call explicitly.
Only the first input can own schemas and test metadata. This is a typed
binding step. It does not promise machine-code inlining. An unbound
import cannot execute on the VM or pass native lowering. The binder verifies
declared signatures. Runtime-selected calls and the types of arbitrary raw
stack values remain backend checks.

## Inspect and change a program

```python
from hive import Binary, Call, Rejected, Source
from hive.debug import probe

src = Source("demo.hvb")
coefficient = src.node("polynomial", 2)
callers = src.users("polynomial", 2)
snapshot = probe("demo.hvb", "polynomial", 3)
try:
    candidate = src.edit("polynomial", {2: 9})
except Rejected as error:
    print(error.diagnostics)
else:
    candidate.save("variant.hvb")
```

`Source` indexes the actual bytes using `nilassembler --hvb-dump`.
A change set supports scalars, `Binary("+", left_id, right_id)` and
`Call("other_target")`. Replacements retain the node ID and may change
encoded length. Checking uses the compiler's raw stdin route and the original
import path. A failed check leaves the file untouched. Saving in place checks
the original snapshot and uses atomic replacement. This is not a lock against
a concurrent writer between the final check and rename. A new sibling name
is created exclusively. The CLI previews changes unless given `-o` or
`--apply`. Use `--raw FILE` for uninterpreted literal data.

When you know a constant but its ID may have changed during regeneration,
look it up in a single function. The following query returns
`{"function":"main","ids":[2],"total":1,"truncated":false}`.

```sh
python3 -m hive hive/samples/04-multiply.hvb main --find-int 7
```

`--find-int` is read-only. It returns the first 32 matches by default.
`--skip` and `--limit` count matches in wire order. Use `--limit 0` for
the total alone. In Python, query any supported scalar or prepare a
checked edit directly.

```python
from hive import Source

src = Source("hive/samples/04-multiply.hvb")
assert src.literal_ids("main", 7) == (2,)
candidate = src.edit_literal("main", 7, 12)
assert candidate.literal_ids("main", 12) == (2,)
```

`literal_ids` includes nested regions. It distinguishes `True`, `1` and
`1.0`, and preserves the sign of floating-point zero. Strings use UTF-8.
Pass bytes to match arbitrary text payloads. A query returns IDs only.
`edit_literal` raises `ValueError` if zero or multiple nodes match. In
that case inspect the IDs and use `edit` to choose an explicit target.
To publish a successful edit, use `candidate.save()` or pass the candidate
to a live session's `apply` method.

To [replace a complete graph](docs/adr/0037-graph-replacement.md), supply
one bare declaration with the same interface. For example, a NIL tool
can emit a replacement with `hive_inline` and a live client can try it
without saving over the source.

```python
from pathlib import Path

source = live.source("main.hvb")
original = source.graph_declaration("blend")
candidate = source.replace_graph("blend", Path("moon.hvb").read_bytes())
assert source.same_except(candidate, "blend")
live.push("main.hvb", candidate)
```

The SDK validates the new graph in the original module before returning
a candidate. Graph IDs belong to the replacement. Query them again before
using a probe or changing an operand. Restore the previous generation
through the live buffer or pass `original` to `replace_graph` again.

Use `source.replace_graphs({"blend": palette, "atmosphere": sky})` to
replace several declarations with one compiler check. The order of the
mapping does not matter. Each declaration keeps its original interface.

To prepare a profiling baseline from an older module, copy only the
functions under comparison. The command prints JSON. It performs a dry
run by default. Use `-o` for a new sibling source or `--apply` to replace
the target after checking for intervening edits.

```sh
PYTHONPATH="$NIL_SDK/hive.zip" python3 -m hive current.hvb \
  --copy-graphs previous.hvb motion stroke -o baseline.hvb
```

The first path supplies the module, imports and all other functions.
Supply any needed include directories with `-I`. Only the named graph
declarations come from the second path. Regenerate affected origin maps.

`probe` compiles a fresh debug artifact and reads the VM immediately before
the selected instruction. Probe a consumer to see a producer's result.
The same API accepts `source="imported.ny", line=12` or a Matrix path.
A probe runs the program up to the stop, so its earlier side effects happen.
Source mapping uses one-based byte positions for HVB and one-based lines
for Ny and Matrix. Diagnostics instead use zero-based byte offsets.

## Ask for the smallest useful context

With the SDK on PATH and `PYTHONPATH` set, run these from the example root.

```sh
python3 -m hive hive/samples/05-points.hvb main 36 --slice up --limit 8
python3 -m hive hive/samples/05-points.hvb main 9 --slice down --effects
python3 -m hive.debug hive/samples/05-points.hvb --function main --node 36 --slice 8
python3 -m hive hive/samples/04-multiply.hvb main 3 --rewire 1 1
```

The first query traces the operands of the final print. The second follows
consumers of the selected tuple. The third shows the visible live values,
including 48 for node 35. The final command previews a change from 6 × 7
to 6 × 6 by rewiring only the second input of the multiply.

To get oriented in an unfamiliar module, name no function for
`{"functions": [[name, node_count]]}`, or name one for its whole body as
`[id, op, optional_detail]` rows in wire order. A listing reports `total`
and `truncated`, and `--limit` bounds it. The rows carry the same detail a
slice does, so one query shows a function's operators, literals and call
targets without a query for each node.

```sh
python3 -m hive hive/samples/05-points.hvb
python3 -m hive hive/samples/05-points.hvb main --limit 12
python3 -m hive hive/samples/05-points.hvb main --skip 12 --limit 12
```

Page through a module's functions or a function's nodes with `--skip N` and
`--limit N`. Both take nonnegative row counts. Pass `--limit 0` to ask for
just the total. In Python use `source.listing(limit=4)` for the module or
`source.listing("main", skip=12, limit=12)` for a function. On the same
snapshot, advance by the number of rows returned while `truncated` is true.
Node IDs can arrive out of order. Start over after editing the source.

A slice returns `[id, op, optional_detail]` rows and `[from, to, slot]`
edges. Numeric slots index the encoded, nonzero data operands from zero.
Only these slots are editable. The edges `y0` and `y1` connect both arm
yields to a choice. With effects enabled, `e` marks the previous effect.
The label `rN` connects region N's last direct effect to the enclosing
control. Region numbering starts at zero in wire order. Empty regions
reserve an index. The node limit also caps the number of edges separately.
Check `truncated` before assuming a path is complete.

`probe(path, function, key, slice_limit=8, effects=True)` returns this
static neighborhood plus only values visible at the VM stop. Values of
out-of-scope branches can be absent. The probe omits individual values
whose compact escaped JSON exceeds 256 bytes and reports sizes in
`omitted`. This reduces the reply to the caller. The VM still supplies its
frame to the probe. Full debugging remains available without a slice.

For a runtime error at HVB position N, run
`python3 -m hive FILE --line N --slice up --limit 8`. Use `--offset N` for
a zero-based compiler offset. `Source.locate(offset)` returns the innermost
graph instruction, or None for non-graph bytes. The location must refer
to the same source revision.

### Find graph calls by target

```sh
python3 -m hive hive/samples/05-points.hvb --calls
python3 -m hive hive/samples/05-points.hvb main --calls --target delta
python3 -m hive hive/samples/05-points.hvb main 22 --slice up
```

The second command finds `delta` at node 22. The third follows its inputs.
Use `source.calls("main", target="delta")` in Python. Omit the function
to search the module, including graph tests. The `nil.calls.v1` response
lists each site's `function`, `call` ID, `op`, `target`, `receiver` ID
(`null` for direct calls) and `discard` flag. Use the exact target shown
by a node query, including any module qualifiers. Filtering precedes
`--skip` and `--limit`. The default page holds 32 sites in wire order.

Both arms of a choice count, even if one never runs. Method names identify
the requested member. Dynamic dispatch can select different implementations
at runtime. Tree expressions have no graph ID and are outside this query.

### Find calls evaluated before a choice

```sh
python3 -m hive landscape.hvb motion --eager-calls --limit 4
```

`Source.eager_calls("motion", limit=4)` returns the same
`nil.eager-calls.v1` JSON data. Omit the function to scan the module.
Rows identify the call and target, select, predicate, arm and immediate
arm input by function-local IDs. The default page holds 32 matches in
wire order. Use `skip` to page or `limit=0` to count.

The query follows data through scalar arithmetic, unary operations
and casts within a region. It excludes values also needed by another
consumer, both arms or the predicate. It never runs the guest. Review
effects, possible faults and dependencies before making a call lazy.
An eager result can be intentional. Measure actual calls with
`vm.profile(group="target")`.

### Insert code without replacing a function

```python
from hive import Source, format_text

src = Source("hive/samples/04-multiply.hvb")
patched = src.splice("main", 4, 0, lambda x: format_text("value=", x + 1))
patched.save("hive/samples/labelled.hvb")
```

This inserts a computed label before print 4, which now prints `value=43`.
The callback receives the old producer, then any extra IDs supplied after
the callback as symbolic values. `splice` allocates fresh IDs above the
existing maximum. It rebuilds the affected effect links, including nested
region entries. The ordinary decoder and type checker verify the result.
All earlier IDs survive. To redirect an existing edge without inserting
operations, use `src.rewire("main", 3, 1, 1)`.
The Stillwater experiment in `samples/island.py` uses the renderer's
existing distance function to change a single edge shared by terrain
and reflections.

## Find the builder behind a node

Wrap a trusted Python builder in `trace_origins` and serialize its graphs
inside the block. The emitted HVB stays byte-for-byte identical. This
example runs from the project directory as a Python file.

```python
from pathlib import Path
from hive import OriginMap, Source, fn, trace_origins, unit

root = Path(__file__).resolve().parent
with trace_origins(root=root) as trace:
    @fn
    def brighten(x):
        return x + 7

    data = unit(brighten)

path = root / "light.hvb"
path.write_bytes(data)
src = Source(path)
points = trace.bind(src)
points.save(root / "light.origins.json")
key = src.literal_ids("brighten", 7)[0]
where = points.locate("brighten", key)
print(where)
print(points.find(where["path"], where["line"], callers=True, limit=3))
```

`locate` returns a project-relative path, one-based line, helper name
and a `via` list of enclosing calls. Parameters, implicit returns and
untraced nodes may return `None`. Use `depth=1` through `8` to control
how many locations to retain. The default is four. Reverse lookup accepts
`function`, `helper`, `skip` and `limit`. It matches the innermost frame
unless `callers=True`. To cover only selected graphs in a mixed file,
use `trace.bind(src, functions=["brighten"])`. A deferred function must
first materialize inside the trace. Start a fresh trace for each build.

```sh
python3 -m hive light.hvb brighten 2 --origins light.origins.json
python3 -m hive light.hvb brighten 3 --slice up --origins light.origins.json
```

Use the same flag with `--offset`, `--line`, `--calls` or `--eager-calls`. The CLI
and `OriginMap.load(path, src)` check the exact graph bytes without
opening any Python paths in the map. The map contains names and relative
paths. Keep it private if those are sensitive. Saving requires a new file.
A digest cannot tell whether a trusted builder has moved lines without
changing the graph. Refresh maps whenever the builder changes.

Pass `origins={"light.hvb": points}` to a profiled `LiveBuffer`,
`LiveSession` or a `FrameWindow` reading full saved frame reports.
Use the filenames as displayed in the profile. Supply a tuple of maps
for different graph digests under one name. In a running VM, query
`vm.profile(group="origin", sort="instructions")` to rank individual
lines. Use `group="helper"` to compare work across edits that move
lines. This combines same-named helpers within a generator path and
graph function. Each cost is charged once. Unmapped work is included in
`unattributed`. A missing or stale digest on a requested graph prevents
these two views while ordinary function and target queries remain usable.

### Rank the operations on one line

A line may expand to several branches or repeated writes. Use
`OriginMap.find` for every generated ID and `NodeCosts` for the ones
that contributed to a measured cost. For a profiled VM paused after
warmup, supply the same `maps` used to start its session.

```python
from hive import NodeCosts

costs = NodeCosts(origins=maps, sort="instructions")
for _ in range(24):
    vm.rerun()
    costs.record(vm.profile)
window = vm.profile(frames=24, group="origin", sort="instructions")
for row in window["hotspots"]:
    print(row["path"], row["line"], costs.at(row, limit=3))
    print(costs.operations(row, limit=3))
```

Each returned node includes the operation, ID, total and per-frame mean.
The highest costs come first. Add `remainder` to the listed totals to
recover the line total. A node skipped for part of the window contributes
zero on those runs. The collector keeps one sum per contributing node
for up to 120 consecutive frames and 16,384 nodes. It accepts saved full
receipts too. Use a new collector on reload and query it with rows from
the matching window. The total and mean are checked, but two executions
could have the same costs.

Use `operations` to see the cost of a repeated operation across all IDs
on the line, including ones omitted by `at`. Each group has `op`, an
optional `operator`, the count of contributing IDs in `nodes`, `total`
and the mean per frame. The limit applies after grouping. Add the
grouped report's own `remainder` to its totals to recover the line cost.
These are two views of the same work. Counting both would double it.

## Profile graph nodes

`nilprofile` runs one trusted program in a separate NIL VM and writes a
ranked JSON report to standard output. It uses the SDK's `hive.zip` and
Python 3.8 or later on PATH. Use a new name for the full capture.

```sh
nilprofile demo.hvb --limit 5 --save run.json
nilprofile --read run.json --sort allocated --limit 5
nilprofile --read run.json --sort errors
nilprofile --read run.json --sort calls
nilprofile --read run.json --by-target
nilprofile --read run.json --function polynomial --sort instructions
```

Capture takes one runnable source entry. Supply dependencies through imports.
Compiled `.nil` images cannot serve as entries. The other commands only read
the saved report and need no sources or running VM. Pass `-I DIR` for imports,
`--timeout 60` for a deadline in seconds per compile or run (default 180),
and program arguments after `--`. Programs read EOF on standard input.
Their output is discarded, and other effects such as file writes still
occur. Use a private folder for saved profiles. They include file paths,
function names and call targets. They omit application output, arguments,
literal payloads, local values and fault messages. Capture files are
limited to 64 MiB. The tool refuses to overwrite an existing report.

A Hivemind location is `file`, `function`, `id` and `op`. Use the same
function and ID with `python3 -m hive FILE FUNCTION ID --slice up` to
inspect its inputs. Ny and Matrix locations retain their source file and
line. Inline Hivemind keeps the graph file and node ID. Generated work
without a source file appears as `<vm>`. Check `unresolved_graphs` for
graphs that changed during capture or could not be indexed. Use
`--graph-only` to show just resolved nodes.

| Sort key | What the profiler counts |
| --- | --- |
| `time` | Elapsed nanoseconds between VM instruction boundaries. Includes blocking calls, scheduling and instrumentation. Excludes compilation. |
| `instructions` | Executed VM instructions attributed to the site. One graph operation can lower to several instructions. |
| `calls` | VM dispatches of `CALL`, `CALL_METHOD` and `INTEROP_CALL` at the caller, including attempts that fail. Dedicated intrinsics have separate instructions. |
| `allocated`, `objects` | Cumulative logical allocation bytes or object count at the allocating site. |
| `live`, `peak` | Logical bytes still held before teardown or the maximum held. A retained allocation alone does not establish a leak. |
| `errors` | Raise events plus explicit rethrows plus terminal VM errors. One fault can produce several events. |
| `raises`, `rethrows` | Source raises or rethrows separately, including handled faults. |

The default limit is 10 rows. Choose 1 through 128. Memory and error
rankings omit sites with zero activity. `total` counts matching locations,
`truncated` signals more matches and `totals` covers the entire run.
In timed mode, `untimed_instructions` counts the last dispatch when its interval would
also include teardown and writing the memory report. Times are exclusive
to the VM location being executed, so callees get their own time.

Aperture tracks typed arrays, raw buffers and iterator payloads in the
first opted-in VM. Runtime metadata, strings, allocator overhead, parallel
workers and external libraries fall outside that measurement. Check
`memory.site_limit_reached` at 4,096 distinct allocation sites and
`memory.excluded_sessions` for other sessions. When several allocation
kinds share a site and peak at different times, `peak_bytes` is the lower
bound and `peak_upper_bytes` is the upper bound. The overall peak comes
directly from Aperture.

The CLI exits 0 for a successful program and 1 for a nonzero guest exit,
an unhandled fault or a terminal VM error. Either produces a report.
`status` is `completed`, `fault` or `error`, and `exit_code` records the
guest result. Invalid options, compilation failures and capture errors
exit 2 with a diagnostic on standard error. Offline reads preserve the
reported program status.

The Python API returns the complete capture for reuse in memory.

```python
from hive.profile import capture, rank

run = capture("demo.hvb")
slowest = rank(run, sort="time", graph_only=True, limit=3)
allocations = rank(run, sort="allocated", limit=3)
faults = rank(run, sort="errors", limit=3)
```

### Measure work without a clock at every instruction

Use counts-only profiling for repeated edits or CI checks on instruction,
call, allocation and fault counts. The default timed mode remains useful
when a few expensive calls dominate the run.

```sh
nilprofile demo.hvb --counts-only --save work.json
nilprofile --read work.json --sort calls
python3 -m hive.live demo.hvb --counts-only
```

Use `capture("demo.hvb", counts_only=True)` in Python. For live work, set
`profile="counts"` on `LiveBuffer` or `LiveSession`, including Djinn sessions.
Counts-only reports have `timing: false`, omit `ns` everywhere and count
all recorded instructions as untimed. They rank by instruction count by
default. Time rankings and time comparisons require timing in every input.
You can still compare counts with existing timed captures.

### Share aggregate measurements

```sh
nilprofile --read work.json --summary --save totals.json
nilprofile demo.hvb --counts-only --summary
```

The first command works offline. Both commands print a
`nil.profile-summary.v1` object. With `--summary`, the saved JSON contains
the same object. It includes the capture format, completion status, timing
and truncation flags, untimed instruction count and measured totals. It
omits source sites, names, paths, process and run identifiers, guest exit
code and unknown fields. The CLI still exits 1 for a failed guest.
Truncation means the live site limit or an incomplete measurement was
reported, or the standalone memory site limit was reached.

In Python, use `hive.profile.summary(vm.profile)` or
`hive.profile.save_summary("totals.json", vm.profile)`. Keep the full
capture private for analysis. A summary cannot be ranked, filtered or
compared as a full capture. Measurements can still reveal workload size
and behavior. Review them before sharing. Running a program with
`--summary` gives it the same file access as a regular capture.

### Find the cost of a whole graph function

A hot loop may spread its work over many sites. Group by file and function
before deciding which nodes to inspect. Compare two full captures even if
regenerating the graph has changed the IDs inside a function.

```sh
nilprofile --read before.json --by-function --sort instructions --limit 5
nilprofile --read after.json --compare before.json --by-function
```

Use `hive.profile.by_function(after, before=before)` in Python. Omit
`before` for a single ranking. The `nil.profile-functions.v1` report
includes the whole capture total and an `unattributed` subtotal for work
outside graph nodes. Each function receives its own sites' costs. Work
inside a callee belongs to that callee. A diff orders changed functions
by absolute delta. Peak bytes cannot be summed across sites.

### Compare an edit saved under a different name

A graph site is identified by its recorded file, function and node ID. When
you know a file moved, pair it explicitly to keep the edit visible. Use the
exact names in the captures, including any directories.

```sh
nilprofile --read after.json --compare before.json --rename shore.hvb coast.hvb
nilprofile --read after.json --compare before.json --rename shore.hvb coast.hvb --by-function
```

Python's `compare(before, after, renames={"shore.hvb": "coast.hvb"})`
and `by_function(after, before=before, renames=...)` accept the same mapping.
Each old name must occur only in the earlier graph sites and each new name
only in the later ones. Pair up to 128 files with repeated `--rename`.
The report records the mapping once in `renames` and uses the new file names
for changes. It never opens the named sources. Use the function view if the
edit also regenerated node IDs.

### Count calls after regenerating a graph

Use `--sort calls` to find hot call sites across languages. Use
`--by-target` to group calls at named Hivemind sites even when regenerating
a function changes its node IDs. The grouping key is the normalized target
spelling in the source. Identically named methods and overloads share a
bucket. Use `--function` to restrict the callers. Group totals include only
named graph calls within the filter. Operations without a target label,
such as a print that lowers to a VM call, appear only in site rankings.

```sh
nilprofile --read after.json --compare before.json --by-target
nilprofile --read after.json --compare before.json --by-target --include-unchanged
python3 -m hive main.hvb --calls --target blend
```

The first command shows changed counts, including local and qualified
standard library targets. If both runs call the same targets equally often,
`targets` is empty and `unchanged` counts how many names matched. The second
command also lists those names, busiest first after all changed rows. The
third locates every static site spelling `blend`, including unexecuted ones.

In Python, use `hive.profile.call_targets(after, before=before, include_unchanged=True)`
or omit both keywords to rank a single capture. Differences are ordered by magnitude.
The target view requires complete captures with resolved graphs. Older
v1 captures remain readable for the metrics they recorded. Requesting
call counts on such a capture asks for a new measurement.

### Compare live frames

Pass `profile=True` to `LiveBuffer` or `LiveSession` on POSIX, including a
Djinn project session. The VM measures one run at a time. At each
`waiting` event, `vm.profile` holds the complete report for that process,
generation and run. Saving an invalid edit leaves the last report intact.
A new accepted image discards any unfinished interval. A frame that terminates
before reaching a waiting point has no report. Use a standalone capture to
investigate terminal errors, per-site retained memory or peak allocation.

This example assumes the `demo.hvb` from the first section. It warms up
the VM, changes one coefficient and compares the two runs. The result
changes but the number of instructions should remain the same.

```python
from pathlib import Path
from hive import LiveBuffer
from hive.profile import compare, rank, save

with LiveBuffer("demo.hvb", {"demo.hvb": Path("demo.hvb").read_bytes()},
                profile=True) as live:
    live.wait()
    live.vm.rerun()
    before = live.vm.profile
    candidate = live.source("demo.hvb").edit("polynomial", {2: 9})
    live.push("demo.hvb", candidate)
    after = live.vm.profile
    print(rank(after, sort="time", graph_only=True, limit=3))
    print(compare(before, after, sort="instructions"))
    save("before.json", before)
    save("after.json", after)
```

```sh
nilprofile --read after.json --compare before.json --sort instructions --limit 5
nilprofile --read after.json --compare before.json --sort allocated
python3 -m hive.live demo.hvb --profile --limit 5
```

The last command starts a watcher. Its waiting events include a bounded
time ranking. In the Python API, use `rank(vm.profile, sort="errors")` to
find handled raises and rethrows. Live allocation counts include new
logical heap blocks and positive array growth. Retained blocks from an
earlier run incur no new charge. Timing excludes host waits, probes and
control traffic. The last instruction of a normal return is counted but
untimed. A cold start can also include VM entry work and initialization.
Treat timing as instrumented elapsed time. For repeatable comparisons
prefer warm frames and instruction counts.

### Measure a window of runs

The completed mapping is also callable. A query reads a snapshot and
executes no guest code. For example, inside a profiled session after
`live.wait()`, measure 24 warm runs.

```python
vm = live.vm
for _ in range(24):
    vm.rerun()
window = vm.profile(frames=24, group="function", budget_ms=1000/24,
                    sort="instructions")
print(window["metrics"]["elapsed_ns"], window["missed"])
print(window["missed_hotspots"])
print(window.get("changes", []))
```

`vm.profile_frames(...)` is equivalent and raises before the first
completed profile. A saved reference keeps its original window. To query
full JSON captures offline, create `hive.FrameWindow()`, call its
`record(report)` in run order and query the window with the same options.
Keep captures from one VM together. Run numbers must be consecutive
within each generation. Rejected edits add no frames.

The `nil.frame-window.v1` result reports the actual frame count, run
range, mean, maximum and nearest-rank p50, p95 and p99 per metric.
Up to 120 recent frames are available in each of the current and prior
generations. Large graphs can shorten the window. The default comparison
uses per-frame means for the same file and function across consecutive
generations. A renamed function appears as removal and addition.
Use `compare=False` for only the current generation.

When replaying identical inputs across a reload, use
`vm.profile(frames=120, paired=True, budget_ms=1000/24)`. The selected
windows must have identical run numbers. Exclude warmup and check
`report["paired"]["frames"]` against your expected count. Run numbers
alone cannot establish equivalent inputs or state.
`report["paired"]["metrics"]["instructions"]` gives lower, equal and
higher counts, the runs with extreme changes and percentiles of the
individual signed differences (current minus previous). With a budget,
`report["paired"]["budget"]` also counts newly missed and recovered
deadlines. The same query works on a saved `FrameWindow`.

Two functions can exchange work on alternating ticks while every frame
total and both function means stay flat. For the selected metric and
grouping, check each direction separately.

```python
report = vm.profile(frames=120, group="function", sort="instructions", paired=True)
groups = report["paired"]["groups"]
for side in ("added", "saved"):
    for row in groups[side]["hotspots"]:
        print(side, row["function"], row["total"], row["runs"], row["max_run"])
```

Within each pair, work is first combined by the requested identity.
For instance, moving a line inside a helper can change the origin
ranking while the helper totals stay level. A missing group costs zero.
Each side counts positive magnitudes. Its `hotspots` give the sum, the
number of affected runs, the largest change (`max`) and the earliest
run with that change (`max_run`). A group can appear on both sides.
The query's `limit` applies independently to each side. Add its
`remainder` to the listed totals to recover `total`. Include
`groups["unattributed"][side]` separately when reconciling to the frame
delta. Changing attribution can move cost between these buckets.

To inspect a spike, keep the completed receipt and select the same run
in both generations. This example also retrieves the four preceding
ticks when they are available.

```python
receipt = vm.profile
window = receipt(frames=120, paired=True, sort="instructions")
run = window["paired"]["metrics"]["instructions"]["max_run"]
tick = receipt(frames=1, end_run=run, paired=True, sort="instructions")
lead_in = receipt(frames=5, end_run=run, compare=False, sort="instructions")
print(run, tick["changes"], lead_in["first_run"])
```

`end_run` is inclusive. It also accepts a group's `max_run` or the
window's `slowest_run`. Each compared generation must retain the exact
endpoint. A missing run raises `ValueError` with the available range.
Use `compare=False` if only the current generation matters. The start
can be shorter than requested after eviction. Check `first_run` and
`frames`, especially when excluding warmup. The paired query still
requires identical selected runs. Omitting `end_run` keeps the usual
latest windows. No query advances the VM or replays a frame.

Rank by `time`, `instructions`, `allocated`, `objects`, `calls`, `raises`,
`rethrows` or `errors`. The default is instruction time for timed
profiles and instructions for `profile="counts"`. Function rankings
put unlabelled work into `unattributed`. Use `group="file"` to include
Ny and Matrix sources by path. The default limit is 10 groups, up to 128.
Missed hotspots rank work during runs strictly over budget. They show
where work happened, without assigning cause.

Both the active window and `previous` include their own rankings, even
when no cost changed. `total` is the exact sum for the selected metric.
`remainder` counts groups below the ranking limit. `unattributed` is
work outside the grouping, such as VM instructions without a source.
With a budget, `missed_total` and `missed_remainder` refer only to late
runs. For example, after measuring matching runs on either side of an edit:

```python
report = vm.profile_frames(group="file", sort="instructions", paired=True,
                           frames=1, end_run=2, limit=3)
for view in (report["previous"], report):
    shown = sum(row["total"] for row in view["hotspots"])
    assert shown + view["remainder"] + view["unattributed"] == view["total"]
    print(view["generation"], view["total"], view["hotspots"])
```

Use `vm.profile(frames=120, group="target")` to rank measured calls by
file, caller function and target spelling. For a call that moves to a
different node in the next generation, `changes` still reports the
before and after means. The only sort for this group is `calls`.
Unlabelled dispatches remain in `unattributed`. A target name can refer
to multiple runtime implementations. Use function profiles to measure
work inside the callee.

The optional `boundary` fields measure elapsed VM wall time in nanoseconds,
logical heap bytes and blocks at completion, and collections during the
run. Elapsed time includes acknowledgment and probes, excluding parked
time, the heap scan and publication. Both timing modes record it. Heap
readings include blocks awaiting collection and exclude host overhead.
Older profiles without these fields support rankings without a budget.
An incomplete, truncated or unresolved capture remains readable, but
cannot participate in a window.

The live meter tracks at most 16,384 source locations and 1 MiB of distinct
source paths. When `truncated` is true in a full frame, its totals describe
only recorded sites. Comparison requires two complete, resolved captures of
the same kind. It pairs graph nodes by relative file, function and ID,
ignoring byte positions. Use related revisions that preserve IDs. Newly
executed or absent sites count as zero on the missing side. The change
list omits equal costs and sorts by absolute difference. A positive
`delta` means the newer run used more. Top-level values include the whole
run, even with a function filter. Ny, Matrix and generated line locations
contribute to those totals only. Peak comparisons require exact site peaks.

The [Stillwater example](samples/profile_stillwater.py) applies this loop
to a real scene. It writes horizontal spans eight pixels at a time, verifies
the image digest and freezes the edited sources only after the work drops
without additional allocations.

The [Stillwater benchmark](samples/benchmark_stillwater.py) compares the
overhead of timed and counts-only profiling. Pass the bundled Stillwater
`code/terrain` directory and `--repetitions 4`. It warms two live VMs,
alternates their order and checks the rendered image, probe and per-site
counters before reporting wall time and, on Linux, VM CPU time.

## Wire contract

The authoritative opcode list is `nilcompiler/src/hive_opcodes.def` in
the checkout and `hive/hive_opcodes.def` in the SDK archive. IDs are stable.
The root is a sequence of declarations. A short field has tag 01, one byte
of length and the payload. Tag 04 uses a little-endian u32 length. Composite
tree nodes end in 00. Leaves end at the end of their payload. Nested blocks
always have their own opcode. An attempt contains its body, zero or more
distinct handler nodes and an optional cleanup block.

Graph bodies start with 43 01. Each instruction has an opcode, a nonzero
function-local u32 ID and fixed or counted operands. Integers use canonical
unsigned LEB128, with ZigZag for signed i64 constants. F64 is little-endian.
Arguments take IDs 1 through N. Effect 0 denotes entry. Every effectful
operation names its immediate predecessor. `g_binary` accepts the tree
operator bytes except 28 and 30, the short-circuiting `&&` and `||`, which
cannot hold in a graph; `g_select` is the strict form and `g_choose` the
guarding one. Tag `binary` keeps both bytes and its tree semantics. A child
region receives the incoming effect and the enclosing control node becomes
the next effect. Sibling regions cannot use each other's locals. Mutable
cells explicitly carry values across iterations. Each computation lowers to
a single binding.
IDs survive checked edits. Rebuilding a function from scratch can renumber it.
Graph test bodies use the same envelope. In `g_apply` the low flag bits
mean discard result (1), receiver present (2) and per-argument labels (4).
An empty label marks a positional argument. All other bits are reserved.
The new operations extend v1 with unused tags. Older readers reject tags
they do not recognize.

`nilassembler --hvb-check` checks structure. `nilcompiler --analyze` performs
semantic checks. `nilassembler --hvb-roundtrip INPUT -o OUTPUT` canonicalizes
tree forms, including byte literals and short declaration wrappers. It keeps
validated graph bytes intact. Binary source and compiled binary NIL are
different formats.

## Inline graph functions

Ny and Matrix accept the same top-level directive.

```text
inline hive "trail.hvb"
```

The file contains binary function definitions with no module header. The
host owns the names, so Ny can call `centerline(depth)` and Matrix can use
`centerline with depth being depth`. The compiler tracks the fragment as
a source dependency and records its own byte positions in debug information.
Keep the path relative to the host file. Give each included function a fresh
name. Use an import for an independent module. A single file cannot be both
a standalone module and an inline fragment in the same compilation.

## Live edits and probes

For a constrained editing session, give the host a reviewed project
and pass `integer_limits={("palette.hvb", "shade", 3): (0, 255)}` to
`LiveBuffer`. Only that integer operand may change. All other project
bytes stay fixed. An empty mapping locks every file. A denied batch
raises `PermissionError` before staging, compilation or journaling.
Ordinary sessions omit the option. The [edit policy](docs/adr/0041-limited-live-edits.md)
controls submissions through the buffer. Keep the host, SDK and project
directory trusted and give a proposer only the submission interface.

Run a development session once on a POSIX host with Python 3 and a matching
NIL SDK. Set `NIL_SDK` to the framework checkout or extracted SDK directory.
For an extracted SDK also set `PYTHONPATH="$NIL_SDK/hive.zip"`. Try the
`demo.hvb` from the first example in two terminals.

```sh
# Terminal 1
python3 -m hive.live demo.hvb --probe polynomial 2 --events session.ndjson

# Terminal 2, after the first waiting event
python3 -m hive demo.hvb polynomial 2 --int 9 --apply
```

The program prints 191, then 241. The watcher checks the entry and its
compiler-reported dependencies, including Ny, Matrix and inline Hivemind.
Each accepted save replaces the checked binary NIL image in the same VM.
If the source fails to compile, the current generation stays active. Save
the repair to try again. By default, an invalid initial program
exits with a diagnostic. Add `--wait-for-fix` to wait for the first valid save. Press Ctrl+C to stop.

For a preview that runs tests separately, use
`python3 -m hive.live demo.hvb --production` or pass `production=True` to
`LiveSession` or `LiveBuffer`. The watcher gets the debug image and all
consumed file digests from one checked production compile per successful
build. It verifies the files before applying the image. A compiler error
still triggers analysis for source diagnostics and repair watches.

Production builds omit test bodies from type checking. Leave this option
off to check tests during each edit. The setting applies to Ny, Matrix
and Hivemind and works with `LiveSession(project=".", production=True)`
through Djinn. Use a matching compiler and SDK. The watcher rejects an
incomplete report. Individual graph editors still check their candidates.

For a short program, a normal return parks the VM. The next accepted update
re-enters `main` with fresh locals and the existing globals. Initializers run
once. Normal return still closes invocation resources. A program without
explicit points can also accept compatible edits while running. For a
renderer or service, choose a safe boundary between frames or requests.
Here is a complete cooperative Hivemind program.

```python
from pathlib import Path
from hive import branch, cell, fn, loop, reload_point, ret, show, unit

@fn
def score(frame):
    return frame + 40

@fn
def main():
    count = cell(0)
    def tick():
        generation = reload_point()
        branch(generation == 0, lambda: ret(0))
        count.v = count.v + 1
        show(score(count.v))
    loop(tick)
    return 0

Path("counter.hvb").write_bytes(unit(score, main))
```

Run `python3 -m hive.live counter.hvb --probe score 4`. In a second
terminal run `python3 -m hive counter.hvb score 2 --int 60 --apply`.
The output advances from 41 to 62. The probe shows the inputs available
before the return. The counter lives in the suspended caller.

| Graph API | Ny | Matrix expression |
| --- | --- | --- |
| `reload_point()` | `hotreload.point()` | `hotreload.point with nothing` |
| `reload_version()` | `hotreload.version()` | `hotreload.version with nothing` |
| `live_enabled()` | `hotreload.is_enabled()` | `hotreload.is-enabled with nothing` |
| `reload_run()` | `hotreload.run()` | `hotreload.run with nothing` |

The first point delivers generation 1. Subsequent points wait for a
code update or an explicit rerun. Process one frame per nonzero return,
including consecutive returns with the same generation. A point returns
0 at shutdown. Version and run reads never wait. Both counters are i32.
Ordinary VM and native builds return 0 or false for these operations.
The graph uses effectful opcode `g_live` (0x74) with selectors 0 through 3
in table order. A program containing explicit points must reach one to
apply a mid-run change. Keep them outside critical sections and avoid
blocking calls between a save and the next point.

### Machine interface

The launcher inherits the application's standard streams. It emits JSON
lines to stderr. Use `--events NEW_FILE` for a separate, exclusive mode
0600 log. A session reports `ready`, `waiting`, `applied`, `rejected`,
`probe` and `stopped` with PID and generation. Analysis failures include
up to eight structured diagnostics with byte offsets and, when resolvable,
graph function and node IDs. A probe samples the first execution of the
location in each run. Unreached nodes produce no sample. Use
`--source FILE --probe FUNCTION ID` for an imported graph or inline fragment.
Use `--source FILE --line N` for a one-based Ny or Matrix line. Graph probes
re-resolve the ID on each edit, even if its byte offset changes. `--effects`
includes effect edges and `--limit N` bounds the slice from 1 to 128.
Values are bounded summaries. A probe or event log can contain sensitive
locals, so choose its destination accordingly.

Djinn's `live` command obtains the project's entry and include paths from
`nilbuild describe`. The following example samples a Hivemind function
included in Stillwater's Matrix terrain module.

```sh
.execute/djinn.an live --live-source code/terrain/trail.hvb \
  --live-probe centerline 6 --live-events artifacts/session.ndjson \
  -- --live artifacts/live.tga 37 0 1
```

For text files use `--live-line N`. Use `--live-args` before the separator
when the first application arguments could be mistaken for Djinn options.
The VM API `nil.std.system.process::run_foreground` launches a program with
an argument array, inherits standard streams and returns its exit status.
Djinn uses it to keep the session in the foreground.

### Use a session from Python

`LiveSession` owns one foreground launcher. The same interface runs a source
entry directly or uses the project's own Djinn driver. A private socket
pair carries events and bounded rerun requests. Application output stays
on its own streams. No polling of a log file is required.

From a fresh copy of `hive/samples/host`, run this once with the SDK on
your Python path. The checked-in operation multiplies the delta by 2.

```python
from hive import LiveSession, Source

with LiveSession("main.ny", source="accumulator.hvb", probe=("advance", 6)) as vm:
    vm.wait()
    first = vm.probe
    source = Source("accumulator.hvb")
    frame = vm.apply(source.edit("advance", {3: 100}))
    assert first["pid"] == frame["pid"]
    assert first["values"]["5"] == vm.probe["values"]["1"] == 6
    assert vm.probe["values"]["5"] == 306
    print(frame["generation"], frame["elapsed_ms"])
```

For Stillwater, launch from the application directory. The probe is in the
Hivemind graph included by Matrix. This example leaves the source untouched.

```python
from hive import LiveSession

with LiveSession(project=".", source="code/terrain/trail.hvb",
                 probe=("centerline", 6),
                 args=["--live", "artifacts/live.tga", "37", "0", "1"]) as vm:
    frame = vm.wait()
    print(frame["pid"], vm.probe["nodes"][0])
    # Change only the camera, then inspect the Matrix caller on the next run.
    pan = vm.rerun(args=["--live", "artifacts/live.tga", "37", "-42", "1"])
    assert pan["pid"] == frame["pid"] and pan["generation"] == frame["generation"]
    assert pan["run"] == 2 and vm.probe["root"] == 6
    vm.rerun(source="code/terrain/erosion.matrix", line=17)
    print(vm.run, vm.probe["locals"])
```

### Inspect a longer chain of values

Pass `probe_limit=32` to `LiveSession` or `LiveBuffer`, including a
Djinn project. The default is 8. Choose an integer from 1 through 128.
The limit applies separately to upstream nodes and edges and stays in
effect across edits, reruns and checkpoint replay. You can set it before
choosing the first probe. The profiler still collects the same sites.

This example replays a scratchpad and checks every input to the last
negation. Run it with the packaged `hive.zip` on the Python path.

```python
from hive import LiveBuffer, scratchpad, show, state

x = state("x", "i32", 1)
with scratchpad(x) as pad:
    value = x.v
    for _ in range(10):
        value = -value
    show(value)
    x.v = value + 1

with LiveBuffer("step.hvb", {"step.hvb": bytes(pad)},
                probe_limit=32, stdout_limit=16) as live:
    live.wait()
    mark = live.vm.checkpoint("x")
    live.vm.replay(mark, probe=("main", value.id))
    hit = live.vm.probe
    if hit is None:
        raise RuntimeError("The run never reached this operation")
    if hit["truncated"] or hit.get("locals_truncated"):
        raise RuntimeError("Incomplete debugger sample")
    assert len(hit["nodes"]) == 11 and len(hit["values"]) == 10
    print(hit["values"])
```

`truncated` means the graph exceeded the node or edge limit. Increase
`probe_limit` when opening the session or inspect a closer producer.
`locals_truncated` means the VM clipped the available locals. A larger
graph limit cannot restore them. The stop occurs before the root executes.
Values include only visible producers.

The command-line host retains its existing `--limit` behavior for both
graph probes and the printed profile ranking.

### Compare graph probes

To check a compiler or VM change, run the same workload with two
SDKs. In [samples/host](samples/host), the Ny caller warms up to six.
The checker restores `total` to six before each replay. The graph
returns 12 at the end of every replay.

```sh
work="$(mktemp -d)"
"$NIL_SDK/nilprofile" --regress main.ny --state total --save "$work/before.json"
# Set NIL_SDK to the build under test.
"$NIL_SDK/nilprofile" --regress main.ny --state total --against "$work/before.json"
```

The summary counts four probes and eleven visible values. A match adds
`"matched":true`. A difference exits with status 1 and names the field
and site when available. A usage error exits with status 2.
`--save` writes a new private file. `--details` prints the same detailed
report to stdout. Both include guest output, graph data and debugger
values. Keep them out of shared logs. The default summary omits them.

Use a Ny, Matrix or Hivemind entry that executes Hivemind graph nodes.
For a Djinn project, replace the entry with `--project DIR`. Pass
guest arguments after `--`. Repeat `--state NAME` for each mutable
scalar to reset, or omit it for stateless runs. To focus on one graph
function, use the same `--function NAME` on both commands. File digests
and total instruction counts still cover entire files and runs respectively.
With `hive.zip` on `PYTHONPATH`, `python3 -m hive.regress` accepts
the same options as `nilprofile --regress`.

For a parked session, reuse the same checkpoint across live edits.
[check_inputs.py](samples/host/check_inputs.py) changes two arguments
while preserving the printed answer. The first difference is
`accumulator.hvb/advance/4`. Restoring the caller matches again.

```python
from hive import LiveSession, capture_probes, compare_probes

with LiveSession("main.ny", profile="counts", stdout_limit=65536, probe_limit=32) as vm:
    vm.wait()
    mark = vm.checkpoint("total")
    before = capture_probes(vm, mark)
    compare_probes(capture_probes(vm, mark), before)
```

Each capture runs once to discover executed nodes, then once per
selected site, sampling its first hit. Budget for all those runs.
Only checkpointed globals reset. Other state advances, external
effects repeat and the last probe stays selected. Use deterministic
test inputs. The checker rejects inconsistent execution counts within
one capture. Across builds it compares graph identity, locations,
typed debugger observations, stdout and exit code. Instruction costs,
run numbers, generations, timings and VM addresses may change.

The CLI accepts up to 128 executed sites by default (`--max-sites`,
maximum 16384), 32 nodes and 32 edges per stop (`--probe-limit`,
maximum 128), 64 KiB of output and 64 MiB per report. Incomplete
profiles, clipped output, clipped slices and clipped locals fail.
An untaken branch can legitimately have no value. Use `--require-all`
when every upstream input should be visible.

### Compare Ny and Matrix source lines

Use `--lines` for a program written entirely in Ny or Matrix, or to
check the text part of a mixed program. The default graph check still
requires graph stops. From [samples/lines](samples/lines), use these
two standalone applications to try both scopes.

```sh
work="$(mktemp -d)"
"$NIL_SDK/nilprofile" --regress main.ny --lines --state total --save "$work/ny.json"
"$NIL_SDK/nilprofile" --regress main.ny --lines --state total --against "$work/ny.json"
"$NIL_SDK/nilprofile" --regress main.matrix --line main.matrix:6 --state main::total
```

The Ny example visits four lines and observes `bias` twice. The Matrix
example inspects just the line that prints the answer. In both programs
the warmup leaves `total` at one. Each replay increments it to two.
Change both threes in a copy of `main.ny` to fours and repeat the
comparison. The answer stays two. The diagnostic identifies `bias` on
line five without printing either value.

`--lines` discovers executed Ny and Matrix lines, including project
imports. It skips VM bookkeeping and the SDK's `nilstd/` namespace.
Alternatively, repeat `--line FILE:N` to require particular stops.
Paths are relative to the entry's directory, including for Djinn
projects. Line numbers start at one. The comparison requires the same
selection and checkpoint names. An unexecuted selection fails.

```python
from hive import LiveSession, capture_lines, compare_probes

with LiveSession("main.ny", profile="counts", stdout_limit=256) as vm:
    vm.wait()
    mark = vm.checkpoint("total")
    lines = [("main.ny", 5)]
    before = capture_lines(vm, mark, lines=lines)
    assert before["state"]["total"] == {"type": "i32", "before": 1, "after": 2}
    compare_probes(capture_lines(vm, mark, lines=lines), before)
```

The `nil.lines.v1` reference compares first-hit local previews,
checkpoint values before and after execution, stdout and exit status.
Checkpoint text uses hexadecimal bytes. An empty local table is valid,
especially for scratchpads with globals. The debugger bounds aggregate
previews and summarizes pointers and large or binary strings. A match
covers those visible observations only. Source edits can move lines.
Update selectors deliberately when that happens.

Use the same limits and precautions as for graph replay. Each selected
line costs one additional run. Only checkpointed globals reset.
References contain private data. If Djinn closes before sending an
event, check `djinn audit` in the project directory and the build log.
Use a fresh project setup when moving the sources to another directory.

### Follow a loop across frames

Choose one line or graph operation and record consecutive runs after
warmup. In [samples/host](samples/host), `loop.ny` calls the accumulator
five times a frame. The third call of the second measured frame temporarily
adds seven to its input and subtracts the same amount from the result.

```sh
work="$(mktemp -d)"
"$NIL_SDK/nilprofile" --regress loop.ny --state total --frames 3 --hits 3 \
  --probe accumulator.hvb advance 6 --save "$work/loop.json"
"$NIL_SDK/nilprofile" --regress loop.ny --state total --frames 3 --hits 3 \
  --probe accumulator.hvb advance 6 --against "$work/loop.json"
"$NIL_SDK/nilprofile" --regress loop.ny --state total --frames 3 --hits 3 --line loop.ny:9
```

The summary counts 15 visits, nine retained hits and six omitted hits.
In a copy, change `then 7` to `then 9` and compare again. The output
still reads 20, 30 and 40. The graph diagnostic identifies input `1`
at frame 2, hit 3. A line comparison identifies `bias` at the same
point. All indices are one-based. The default summary omits guest data.

For one graph operation, use `--probe FILE FUNCTION ID`. For a Ny or
Matrix line, use `--line FILE:N` with `--hits` or `--frames`. Paths
are entry-relative. A trace defaults to one frame and eight hits.
Choose 1–120 frames and 2–128 hits per frame. Ordinary sweeps still
sample one hit per site.

```python
from hive import LiveSession, capture_trace, compare_probes

with LiveSession("loop.ny", profile="counts", stdout_limit=256, probe_hits=3) as vm:
    vm.wait()
    mark = vm.checkpoint("total")
    def record():
        return capture_trace(vm, mark, source="loop.ny", line=9, frames=3)
    before = record()
    assert before["frames"][1]["hits"][2]["locals"]["bias"] == 7
    compare_probes(record(), before)
```

`capture_trace` restores the checkpoint once at the start. Each next
run advances from the preceding state. There is no discovery run.
For a cooperative application, each frame ends at its next live
boundary. For a command-line application, each frame runs the entry
again. A checkpoint cannot rewind external effects, run numbers or
suspended locals. To compare an animation driven by run number, start
at the same warm boundary in each revision.

In each run, the VM takes the first instruction reached at the target
and counts visits to that instruction. Other instructions sharing a
line do not add hits. `vm.probe` stays the first observation and
`vm.probes` holds the ordered previews. With `probe_hits` above one,
the waiting event includes the full `probe_count`. Individual frames
may have zero visits. A trace with no visits fails.

Comparisons check retained previews, total visits, output, exit codes,
selected state and the observed graph slice. Changes confined to
omitted values can go unseen. Detailed trace files include guest data.
Use `ProbeMismatch.frame`, `.hit` and `.local` for the first differing
observation. A graph input uses its node ID as the local name.

### Compare every visit

Use `--all-visits` for an edit that might land anywhere in a long loop.
It works with `--probe` or a single `--line`, including in a Djinn project.
In [samples/host](samples/host), try the same five-call loop.

```sh
work="$(mktemp -d)"
"$NIL_SDK/nilprofile" --regress loop.ny --state total --frames 3 --all-visits \
  --line loop.ny:9 --save "$work/visits.json"
"$NIL_SDK/nilprofile" --regress loop.ny --state total --frames 3 --all-visits \
  --line loop.ny:9 --against "$work/visits.json" --max-differences 1
```

All 15 visits should match. Change `then 7` to `then 9` in a disposable
copy and repeat the second command. A mismatch exits 1 and writes JSON
to stderr. Look for `frame` 2, `hit` 3 and `locals` containing `bias`.
Add `--details` to see the new value 9. A match exits 0 and writes JSON
to stdout. A launch or coverage failure has an `error` and no match verdict.

```python
from hive import LiveSession, capture_visits, compare_visits

with LiveSession("loop.ny", profile="counts", stdout_limit=256, probe_stream=True) as vm:
    vm.wait()
    mark = vm.checkpoint("total")
    before = capture_visits(vm, mark, source="accumulator.hvb", probe=("advance", 6), frames=3)
    result = compare_visits(vm, before, mark, max_differences=1)
    assert result["matched"] and result["visits"] == 15
    assert vm.probe is None and vm.probes == ()
```

The reference stores names, counters, exit codes and SHA-256 fingerprints
of visible fields, graph structure, selected state and stdout. It cannot
recover the old value. Keep references private because small values are
guessable. Each comparison checks one candidate in flight, with the same
checkpoint and frame rules as a sampled trace. `difference_count` counts
changed visits, added or removed visits, and separate changes to graph,
output, exit status or checkpoint state. `differences` retains the first
eight by default. Set `--max-differences` to 0–128 to change this limit.
`omitted_differences` counts everything beyond it. Only `--details` on a
comparison includes changed current inputs. With no reference, `--details`
prints the fingerprint record.

Visits align by frame and position. An insertion can shift later inputs.
Only debugger-visible previews are compared. The VM must confirm streaming
and report every visit in order, up to 65,536 per frame. Exceeding that
limit, truncating a slice, local list or stdout, or exceeding the 64 MiB
reference budget fails the check. For a custom inspector use
`with vm.consume_probes(callback):` around a rerun. Process each event
synchronously and wait for the completed boundary before accepting results.
Streaming costs extra debugger traffic. Use sampled probes for quick checks.

### Explain a changed graph input

Add `--explain` when recording and comparing a graph visit reference.
In a disposable copy of [samples/host](samples/host), run the first
command, change `then 7` to `then 9` in `loop.ny`, then run the second.

```sh
work="$(mktemp -d)"
"$NIL_SDK/nilprofile" --regress loop.ny --state total --frames 3 --all-visits --explain \
  --probe accumulator.hvb advance 6 --save "$work/calls.json"
"$NIL_SDK/nilprofile" --regress loop.ny --state total --frames 3 --all-visits --explain \
  --probe accumulator.hvb advance 6 --against "$work/calls.json"
```

The diagnostic identifies hit 3 of frame 2. Two visible values changed,
at nodes 1 and 5. The explanation follows one path from parameter 1
through addition 5 to the probed return at 6. The VM observed the direct
call at `loop.ny:9`. No extra run or caller-local dump is required.

```python
from hive import LiveBuffer, capture_visits, compare_visits
from pathlib import Path

files = {name: Path(name).read_bytes() for name in ("loop.ny", "accumulator.hvb")}
with LiveBuffer("loop.ny", files, profile="counts", stdout_limit=256,
                probe_stream=True, probe_caller=True) as live:
    live.wait()
    vm = live.vm
    mark = vm.checkpoint("total")
    ref = capture_visits(vm, mark, source="accumulator.hvb", probe=("advance", 6), frames=3)
    live.push("loop.ny", files["loop.ny"].replace(b"then 7", b"then 9"))
    result = compare_visits(vm, ref, mark)
    print(result["differences"][0]["explanation"])
```

Start the Python example from the original files. For a direct Hivemind
caller, `caller` identifies the function and call node. An origin at a
parameter may have an `argument` with a zero-based slot and the before
and after producer IDs. A `rewired` slot changed producer. A
`definition_changed` producer kept its ID and changed its instruction
bytes. `same_source` means the direct producer's own bytes agree.
Earlier dependencies and state can still differ. A Ny or Matrix caller
is identified by its entry-relative file and one-based line.

`traced` means the checker found an observed dependency path. It follows
changed, visible values toward the probe and reports one shortest path
per origin. Several inputs may contribute. This evidence cannot establish
which input alone caused the result. `partial` indicates a gap such as
an invisible arm or missing value. `graph_changed` suppresses paths across
incompatible topologies. `caller_changed` and `caller_unavailable` prevent
a positional argument comparison. Only retained value differences get
explanations. Changing only the caller does not change the match verdict.

Use matching `probe_caller` settings for capture and comparison. Direct caller
references use `nil.visits.v2`. Ordinary references remain `nil.visits.v1`.
Caller IDs, source names and fingerprints belong in private files. See
[the design decision](docs/adr/0029-visit-causes.md) for bounds.

### Follow a forwarded argument

Run `python3 forward.py` in [samples/host](samples/host) with the SDK
environment set. The Ny loop calls a Hivemind wrapper that passes its
arguments to `advance`. On frame two, visit three, the value of the
first argument changes. Call 3 in `step` still forwards parameter 1.
The origin's `upstream` list gives the outer call at `loop.ny:9`.

Use `probe_caller=True, caller_depth=2` with the streaming options
above, or add `--caller-depth 2` to both `--explain` commands. Depth
counts the direct caller and ranges from 1 through 8. Depth above 1
requires a new `nil.visits.v3` reference. Use the same depth on replay.
A raw probe keeps `caller` and adds `ancestors`, nearest first.

For a positional graph call, each `upstream` step has a `caller` and
the corresponding `argument`. An unchanged forwarded parameter can
select a different slot in the next caller. A computed argument,
rewire or source line ends the trace. A line has no graph slot.
If evidence ends early, the origin's `stop` is `depth_limit`,
`caller_changed`, `caller_unavailable` or `argument_unavailable`.
The explanation remains `partial` and keeps verified links. The
[reference format](docs/adr/0030-forwarded-arguments.md) stores
each distinct path once and uses two bytes per visit before Base64.

### Trace arithmetic in a caller

Run `python3 forward.py --arithmetic` in [samples/host](samples/host).
The helper now adds a bias before it calls the accumulator. On the
third visit of frame two, the addition at node 4 is unchanged. Its
second operand changed. The report follows just that operand to
`loop.ny:9`. The example restores the source and checks all 15 visits
in the same VM.

Add `--arithmetic` to both nested `--explain --caller-depth 2`
commands, or use `probe_arithmetic=True` with the streaming caller
options above. Save a fresh `nil.visits.v4` reference. Depth 2 measures
the direct caller. Each extra level measures one more helper, up to
depth 8. The outermost caller supplies a location.

Read `operands` on an origin or upstream step. Each path runs from a
changed parameter or edited definition to the calculated argument.
A parameter can have its own `upstream` list. Missing observations,
opaque operations, value mismatches and exhausted limits can leave a
partial trace. This uses the original visits and needs no extra ticks.
Keep references private. See [the decision](docs/adr/0031-arithmetic-operands.md)
for supported operations, storage and limits.

### Trace a completed call

Run `python3 forward.py --returns` in [samples/host](samples/host).
The wrapper calls `combine` twice before reaching the probe. On
frame two, visit three, the earlier result changes. The second call
has the same return instruction and a different purpose.

Add `--returns` to both `nilprofile --regress --all-visits --explain`
graph probe commands at `--caller-depth 2` or deeper. It enables
arithmetic. With the SDK, set `probe_returns=True` alongside
`probe_arithmetic=True` and the streaming caller options. Capture a
new private `nil.visits.v5` reference and replay in the same mode.

Read `argument.after` for the producing call in the wrapper. Then
look at `returned.site` for the RET in the helper, `returned.root`
for its expression and `returned.operands` for the changed inputs.
Each parameter can identify its argument back in the wrapper and
continue through `upstream`. Node IDs are local to each function.

The VM observes up to eight recent direct numeric graph call sites
per activation. It never runs the helper again to explain a visit.
A missing result, a different return path or inconsistent evidence
can leave a partial trace with `return_unavailable`, `return_changed`
or `value_mismatch`. See [the decision](docs/adr/0032-completed-calls.md)
for limits and storage.

### Trace completed call chains

Run `python3 forward.py --chain` in [samples/host](samples/host).
Now `combine` calls `sum_pair` with its arguments reversed. The
changed bias enters `combine` in slot 1 and `sum_pair` in slot 0.
Follow the nested `returned` records to path `[1, 3]`, then read
`upstream` back to the earlier call in `step` and line 9 in Ny.

Use `--returns --return-depth 2` on **both** the save and comparison
commands above. In Python add `return_depth=2` to the same live
session options. The default of one keeps v5. Depths 2 through 8
use a private `nil.visits.v6` reference. Capture it again when you
change the depth. Caller depth counts suspended callers independently.

The VM keeps up to 32 completed calls per suspended activation,
favoring shallow, recent observations. A partial explanation retains
the verified prefix. Look for `return_depth_limit` before increasing
the depth. A missing observation can instead yield
`return_unavailable`. See [the decision](docs/adr/0033-completed-call-chains.md)
for the limits and reference layout.

### Read output at a live boundary

Pass `stdout_limit=N` to `LiveSession` or `LiveBuffer` on POSIX, including
sessions started through Djinn. Choose 1 to 65,536 bytes. The watcher
drains the interpreter as it runs and retains the first N bytes since
the previous completed boundary. Keep the default for inherited stdout,
or pass `stdout=` for an existing file or stream. Stderr is independent.

```python
from hive import LiveBuffer

name = "counter.matrix"
code = "variable n is 40\nset n to n plus 1\nsay n\n"
with LiveBuffer(name, {name: code}, stdout_limit=64) as live:
    first = live.wait()
    assert first["stdout"] == b"41\n"
    second = live.vm.rerun()
    assert not second["stdout_truncated"]
    assert second["stdout_bytes"] == 3
    assert int(second["stdout"]) == 42
```

Only completed `waiting` events carry captured output. The same fields
come back from `push`, `restore` and `rerun`. `stdout` is raw bytes and can
end inside a character or line. `stdout_bytes` counts everything written,
including the discarded suffix. Check `stdout_truncated` before parsing.
A silent run returns `b""`. A rejected edit, inspection or repeated read
of the same boundary does not consume another run's bytes.

When an edit interrupts an active program before it reaches a boundary,
`stdout_from` gives the starting `generation` and `run`. The output can
span both revisions. To measure each edit separately, wait for the
previous run before publishing the next. Startup output belongs to the
first completed interval. Shutdown without another boundary has no
output receipt. Raw output stays out of event logs and source journals.
Keep both the client and watcher on a matching SDK.

### Code generations and reruns

Use the session identity and `(generation, run)` to identify an observation.
A successful code change increments the generation and resets the run to 1.
A rerun executes the loaded code with no compiler call, advances only the
run and rearms the probe. The VM and its globals persist. A parked ordinary
program enters `main` with fresh locals. A cooperative program resumes at
its point with its existing stack, local state and owned resources. Read
arguments **after** the point to see new values. Every rerun executes real
code and may perform I/O or advance state.

* Call `vm.rerun()` after `waiting` to repeat the current invocation.
  Pass `args=[...]` to replace the entire argument vector or `args=[]`
  to clear it. Arguments survive subsequent edits. The limit is 256 values
  and 65,536 bytes including one terminator per value. Strings, path-like
  values and raw bytes are accepted. NUL is reserved. There is no shell.
* To move a probe, pass `source=...` and either `probe=(function, node)`
  or `line=N`. Paths are relative to the launched program's working
  directory and must name a checked dependency. Omitting the source keeps
  the last probe file. Omitting both location options keeps the probe.
  Use `probe=None` to disable sampling. Moving to a different graph position
  can invoke the SDK assembler to index its current source bytes.
* `vm.request_rerun(...)` submits without waiting for the render. Consume
  `rerun`, an optional `probe`, then `waiting`. There is one outstanding
  request per session. Invalid locations or an intervening save can produce
  `rerun_rejected`. The refused request leaves the arguments, probe and
  counters intact. Wait for any competing edit to settle before retrying.
  A timeout stops waiting only. Drain pending events before another request.
* `vm.rerun(..., timeout=120)` is the synchronous version. It returns the
  completed frame and raises `LiveError` on a failed request or if another
  code generation supersedes the requested run.

### Session events and code edits

* `read(0)` is nonblocking. A positive timeout waits for one complete event.
  `wait()` waits for the next completed frame or normal return. Pass a kind
  such as `"probe"` or `"rejected"` to wait for that event. `wait` raises
  `LiveError` on unexpected rejections and exits. Inspect `error.event` for
  the original structured diagnostic. An elapsed deadline raises `TimeoutError`.
* `apply(candidate)` publishes an edited `Source` after a frame boundary.
  It waits for a new frame and checks that the watcher read the exact saved
  bytes. It refuses no-op edits and stale snapshots. Rejected runtime layouts
  leave the proposed file on disk for repair and keep the VM at its previous
  generation. Concurrent edits to many files can exceed the receipt limit.
* `ready` and `applied` report `compile_ms` and `image_bytes`. Changes
  against the accepted revision are listed in `changes`. `digests` records
  SHA-256 receipts for up to 64 paths. `waiting.elapsed_ms` is wall time
  from acknowledgement to the boundary, including application I/O. A normal
  return also supplies `exitCode`. A save with unchanged bytes does not
  re-run an already accepted program.
* `vm.probe` holds the last sample of the current run, or `None`.
  Scalar values are direct. Typed arrays, owned buffers and records expose
  their shape and at most four items or fields. Previews stop at two levels
  and 96 nested values across the probe. Enums report variant and arity,
  and boxed values report type. Look for `truncated` or `unavailable`.
  Moved owners cannot be read. Raw pointer bindings are masked.
* An initial source error is reported as a rejection at generation zero
  before a VM exists. Repair the source normally and wait for `ready`.
  Set `wait_for_fix=False` for an immediate failure. On the command line,
  opt in with `--wait-for-fix` or Djinn's `--live-wait-for-fix`.
* `stop()` requests shutdown. The context manager drains the remaining
  events, waits for the process and closes the channel. `vm.status` holds
  the VM's final exit status. The session has a single event reader.
  Pass file handles, inherited streams or `subprocess.DEVNULL` for I/O.

### Adding live state

Use `state(name, kind, initial)` for a mutable module variable shared by
calls in the same VM. Each read and write participates in the graph's
effect order. For example, this program prints 1, then 2 on a live rerun.

```python
from hive import fn, module, show, state, unit

frames = state("frames", "i64", 0)

@fn
def main():
    frames.v = frames.v + 1
    show(frames.v)
    return 0

program = unit(module("counter"), frames, main)
```

The declaration accepts `i32`, `i64`, `u8`, `f64`, `bool` and `text`.
Hosted execution preserves the entire text value, including bytes after
a NUL. Freestanding text still excludes NUL. Graph instructions `get_global` (0x76) and
`set_global` (0x77) refer to a declaration in the same module by its
unqualified name. `Source.node()` reports that name in `target`.

To change a running computation, build a new source snapshot and apply it
once. This example uses the host sample's `advance` function. The return
keeps ID 6 when its first input is replaced with a computation.

```python
visits = state("visits", "i64", 0)

def reward(value):
    visits.v = visits.v + 1
    return value + visits.v

edit = source.with_state(visits).splice("advance", 6, 0, reward)
frame = vm.apply(edit)
```

Run `python3 hive/samples/host/extend.py` with the SDK environment set
to exercise the full example. The first call returns 6. The updated call
returns 13 and a rerun returns 21. Both the host total and the new counter
survive the rerun. Use explicit inputs and outputs for per-instance state
when several instances share a VM. A fresh VM initializes its own globals.

The VM matches storage by qualified name and type across all three frontends.
It stages only new scalar literals, with up to 16 MiB of new text per edit.
It never replays an existing initializer. Changing a default affects future
sessions. The new bindings become visible only after the continuation,
signature and layout checks pass. A compatible new record or enum definition
may accompany an edit. Adding a live aggregate or running a function to
initialize new storage requires a fresh session.

The `applied` event reports state changes when there are globals. The SDK
keeps this receipt in `vm.state` through reruns and rejected edits. Before
the first migration it is `None`. For the host sample the receipt is

```json
{"preserved":1,"added":[{"name":"accumulator::visits","type":"i64"}]}
```

This reports names and types only. The list holds at most 64 descriptors
and omits names longer than 256 bytes. If shortened, `truncated` is true
and `added_count` gives the full count. A rejected storage edit reports
`reason` and, when available, `slot`. Repair the proposed source on disk
to resume from the last accepted state.

### Stream and freeze a project

`LiveBuffer` starts one VM in a disposable project. Supply relative names
and source text, raw bytes or a checked `Source`. The first `wait()` verifies
the compiler's dependency digests and records the first completed frame.
Send a full replacement for one file with `push`, or a group with `push_many`.
The watcher holds off compilation until the whole batch is available. A
changed program still goes through NIL analysis and compilation. The buffer
skips editor debounce, keeps the VM running and leaves the original project
alone. Repeating identical bytes returns the existing frame.

```python
from hive import LiveBuffer

code = "fn main() -> i32\n    return 6\nend fn\n"
with LiveBuffer("main.ny", {"main.ny": code}) as live:
    first = live.wait()
    second = live.push("main.ny", code.replace("6", "42"))
    assert first["pid"] == second["pid"] and second["exitCode"] == 42
    live.restore(first["generation"])
    live.freeze("chosen", snapshot=second["generation"])
```

History consists of immutable **sources** keyed by generation. Only completed
revisions qualify. `live.history` lists the retained IDs, oldest first.
`restore(id)` submits those sources to the same compatibility checks as any
other edit. It retains compatible VM values and cannot undo I/O or roll back
the heap. For example, an older revision that drops a newly added variable
can be frozen even if the VM rejects its restoration. A rejected draft raises
`LiveError`. Repair it with another push or restore a compatible snapshot.

Use `live.source("caption.hvb")` for checked edits and pass the result to
`live.push` without calling `save`. `live.vm` exposes the session. Wait for
an application boundary before pushing. End a one-shot program normally or
use an explicit point in the event loop. A continuously running loop with no
point can still be driven with `LiveSession.ui` after `ready`.

To [edit several graphs together](docs/adr/0038-graph-batches.md), supply
a mapping per module. In a live scene with two renderers, this changes
the sky and palette together, then restores just the earlier palette.
Here `sky` and `palette` are bare declarations or graph builders.

```python
before = live.wait()["generation"]
files = ("main.hvb", "landscape.hvb")
both = {"blend": palette, "atmosphere": sky}
night = live.replace_graphs({name: both for name in files})
warm = live.restore_graphs(before, {name: ["blend"] for name in files})
live.freeze("warm-sky", snapshot=warm["generation"])
```

Only retained generations can supply declarations. Each changed body
replaces the complete function body. All other edits and compatible VM
state survive. A check failure in any file prevents the entire submission.
A VM rejection still requires repairing the draft or calling `restore`.
If the result is byte-identical, the current receipt is returned.

The project file list is fixed at creation. Include any assets and project
manifest to be exported. A batch must change a watched source. SDK files
and external include directories remain external. The default limits are
4,096 files, 32 accepted generations and 64 MiB for source data, sharing
unchanged bytes. Use `history_limit` and `byte_limit` to tune retention.
The newest accepted version must fit alongside the proposed draft.
History is in memory by default. Call `freeze(new_directory, snapshot=id)` for a durable
copy, or omit the ID for the latest accepted version. The destination parent
must exist. Freeze creates a new directory atomically and refuses to overwrite
an existing one. Linux supports this through renameat2. The macOS exclusive
rename path has not been tested.

### Recover a checked source revision

Pass a new path as `journal=` when opening a buffer. Each completed revision
is committed before the waiting call returns. The journal stays in place
when the temporary project goes away. A rerun, repeated bytes or a rejected
draft adds no revision. Here the same edit is used after closing the VM.

```python
from hive import LiveBuffer, LiveJournal

program = "fn main() -> i32\n    return 6\nend fn\n"
path = "trial.hivejournal"
with LiveBuffer("main.ny", {"main.ny": program}, journal=path) as live:
    live.wait()
    live.push("main.ny", program.replace("6", "42"))
    assert live.revision == 2
    live.restore(1)
    assert live.revision == 3

saved = LiveJournal(path)
assert saved.history == (1, 2, 3)
assert saved.files(2)["main.ny"] == program.replace("6", "42").encode()
saved.freeze("answer", snapshot=2)
with saved.resume(snapshot=2) as live:
    first = live.wait()
    assert first["generation"] == 1 and first["exitCode"] == 42
    assert live.revision == 4
```

For an offline inspection, run the following in the same folder. It shows
file names and byte counts for changes since the previous retained revision.
The oldest retained revision lists all its files. Add `--freeze NEW_DIRECTORY`
to export a complete project. Neither operation launches a compiler or VM.

```sh
python3 -m hive.recover trial.hivejournal --snapshot 2
```

* `live.history` and `live.restore()` use this VM's generation numbers.
  `live.revision` is the most recent durable ID and starts as `None`.
  `LiveJournal(path)` reads a consistent, detached view. Its `history`,
  `files`, `freeze` and `resume` use durable IDs. Reopen to see newer edits.
* `resume()` starts a fresh VM, checks the chosen sources again and
  initializes globals from their declarations. Opening the latest revision
  reuses its ID. Reopening an older one appends a new ID after a successful
  frame. A stale reader or a second writer must wait for the current owner
  to close and open a fresh view. Supply SDK, include paths, arguments and
  probe options again if needed.
* The journal uses the buffer's retention limits, counting identical content
  once. The journal supports up to 256 revisions, 256 MiB of retained file
  contents and 1 MiB of project metadata. SQLite storage and temporary
  transaction files need additional disk space. The reader checks source
  digests and revision metadata before exposing any files. If storage fails
  after the VM accepted an edit, fix the storage issue and call `live.wait()`
  to retry that save without another run.
* Use a private local folder with file locking and Python's `sqlite3` module.
  The journal is created with owner-only permissions. It contains the **full
  project mapping** in plaintext, including any assets you supply. Keep it
  out of source control. It records no VM memory, UI events, launch options
  or external files. Keep SQLite companion files alongside it after a crash
  so SQLite can recover an interrupted transaction. Only resume trusted code.

### Compare graph revisions

Compare two files, or select one graph in a saved project. These commands
index the sources with `nilassembler` without compiling or starting a VM.

```sh
python3 -m hive before.hvb --diff after.hvb --limit 8
python3 -m hive.recover trial.hivejournal --snapshot 2 --graph caption.hvb
```

The journal command compares the selected revision (default latest) with
its previous retained revision. Pass `--compare ID` to choose a different
baseline. Both revisions must contain the requested project path. Omit
`--graph` to get just the file summary without needing the assembler.

In Python, call `before.diff(after, limit=8)` on two `Source` objects or
`journal.diff("caption.hvb", before=1, after=2)` on a `LiveJournal`. Omitting
`after` selects the latest revision. The journal CLI puts the report under
`graph`. Each entry in `changes` identifies a function and node ID. A missing
side is `null` for an insertion or removal. Changing the length of a literal
does not mark the enclosing branches or later nodes as edited.

* `changed` compares the complete sources. Check `outside_graph` and
  `reordered` even when `total` is zero. Declarations or sibling order can
  change without changing a node's own operands.
* `total` counts changed nodes. A positive `limit` bounds returned records
  (default 32). Check `truncated` before treating the list as complete.
  Each side shows up to 16 input IDs and adds `input_count` for longer lists.
* Reports show text byte counts and omit literal text and raw assembly.
  `payload_changed` flags a difference when both displayed summaries look
  identical. Names, numeric values and graph connections remain visible.

When only a few graph bodies may change, use
`before.same_except(after, "motion", "stroke")`. It compares the two
snapshots byte for byte outside the named bodies, including module
declarations, parameter names, signatures, graph versions and ordering.
Each name must identify one nonempty graph on both sides. This check
also succeeds for identical inputs. It makes no claim about behavioral
equivalence or files outside these two snapshots.

### Inspect and tune state

At a completed frame request up to 64 exact names with
`vm.inspect_state("stillwater::frames", "relief::ridge_offset")`. The result
maps each name to `type`, `mutable` and `value`. A read leaves the probe,
generation, run and state receipt untouched. Text returns as bytes, including
NUL and non-UTF-8 data. The snapshot has a 64 KiB text budget. Regular
migration receipts and automatic logs do not contain these snapshots.

```python
slot = "relief::ridge_offset"
before = vm.inspect_state(slot)
frame = vm.rerun(updates={slot: 9})
after = vm.inspect_state(slot)
```

Updates apply together before the next run. They can travel with replacement
arguments and a probe change. Only mutable, initialized scalar storage is
writable. Use Python integers in range for `i32`, `i64` and `u8`, finite
floats for `f64`, booleans for `bool`, and bytes or UTF-8 strings for `text`.
The update body fits in 65,536 bytes including names and framing. Use exact
names of at most 256 UTF-8 bytes. A rejected batch changes no values, probe,
arguments or run counter. A new run executes ordinary application code and
can change the values again. The asynchronous equivalents are
`request_inspect_state(*names)` and `request_rerun(updates=...)`. Wait for
`state_snapshot` or `rerun` respectively. Only one request can be outstanding.

### Replay selected inputs after an edit

When each run advances a cursor, save the cursor **before** measuring
the next run. A source push also runs the guest. Replay restores the
saved inputs together and executes the current code once.

```python
from hive import LiveBuffer

source = "let mut x = 40\nprintln(x + 1)\nx = x + 1\n"
with LiveBuffer("step.ny", {"step.ny": source}, stdout_limit=32) as live:
    live.wait()
    vm = live.vm
    mark = vm.checkpoint("x")
    assert mark["x"] == 41
    before = vm.rerun()
    live.push("step.ny", source.replace("println(x + 1)", "println(x + 3)"))
    after = vm.replay(mark)
    assert (before["stdout"], after["stdout"]) == (b"42\n", b"44\n")
    assert before["run"] == after["run"] == 2
```

`checkpoint(*names)` reads 1–64 mutable globals at a waiting boundary.
It checks the complete 64 KiB update budget at capture. `LiveCheckpoint`
exposes `pid`, `generation`, `run` and `names` in request order. Look up
values by exact name. The printed representation omits values. The SDK
keeps no checkpoint history and writes none to the source journal.

Reuse a checkpoint only in the session that made it, including after
compatible edits. `replay` accepts the same arguments and probe options
as `rerun` except for `updates`, which come from the checkpoint. Other
globals and suspended locals continue. Files, UI, time and other effects
are outside the checkpoint. Each replay performs real work and can
repeat side effects. For matching profiler runs, exclude the initial run
of each generation and compare an equal number of subsequent runs.

### Test a live desktop

On Linux with GTK4 and a display, the attached VM exposes its own
`nil.std.ui` controls. Start the supplied example with
`python3 hive/samples/panel/drive.py --freeze Windfall` from the package root.
The Matrix event loop, Hivemind caption, text field and checkbox all stay
alive while the formatter changes and the previous graph returns.

```python
ui = live.vm.ui
entry = ui.find("entry")
ui.fill(entry, "Zoë")
ui.type(entry, " 雪")
ui.click(ui.find("checkbox", "At sunset"))
ui.click(ui.find("button", "Apply"))
card = ui.wait_for("label", "Greetings from Stillwater at sunset, Zoë 雪!", advance=True)
```

`tree()` returns immutable widget snapshots with parent IDs. Use `find(kind,
text=None)` to require a unique match. Use `read(widget)` for the current
value. Text previews stop at 1,024 bytes in a tree and 65,536 bytes in a
direct read. Truncated views say so. Password text is redacted. Input targets
must be live, visible, enabled controls in the attached session. `fill`
replaces text, `type` appends, `focus` requests focus, `select` picks a list
or drop-down index and `slide` changes a slider. The provider delivers
events through the application's own queue. Ordinary loops keep running.
For a cooperative program, `advance=True` allows `wait_for` to release more
frames. It defaults to false. There is no system-wide input or screen capture.

### Compatibility and trust

An update can change inactive function bodies and compatible continuations.
The VM checks active frames, local bindings, fault dispatch, global storage,
type layouts and existing callable signatures before publishing. An edit
that removes a function or global, changes an ABI or existing storage type,
or switches between implicit and explicit reload points requires a new
session. Incompatible active frames reject the
revision. An ordinary return allows a retry with fresh entry locals. A runtime
error in accepted code can end the session. External side effects cannot be
rolled back.

The launcher and interpreter share an inherited local socket pair. There
is no listening endpoint. Replacement packets carry binary NIL with a
128 MiB image limit. Use trusted projects and SDKs. Live execution has the
same rights as the application. This host is separate from `nilagent`,
`--ai` checkpoints, native code patching and legacy watcher callbacks.

## Verification and scope

Run `ctest --test-dir build -R hive --output-on-failure`. The regression
suite covers raw payloads, malformed input, references, pointers, loops,
functions, generics, tuples, typed faults, classes, traits, dispatch, pattern
matching, switches, queries, markup, properties, inline assembly, debugging,
edits, operator restrictions and interoperation. Target restrictions follow
NIL. In particular, inline assembly requires native execution and properties
require a solver.
The VM and LLVM both accept numeric casts to u16, u32 and u64. Plain
println can display a high-bit u64 as negative. Cast support alone does
not imply general wide unsigned arithmetic, formatting or aggregate layouts.

Graph v1 exposes a subset of the tree operations. Use tree declarations for
constructs such as structural pattern matching, queries and markup. No general-purpose
CFG or arbitrary physical register allocator is exposed. Opaque annotation
payloads, custom property generators,
editor completions for binary documents and exhaustive parity with every
Ny and Matrix feature combination remain outside the verified coverage.

The optional `tests/hive/authoring_cost.py` measures user-authored snippets
with a supplied offline tokenizer and executes both versions. Wire bytes,
authoring tokens, debugging effort and model reasoning are separate costs.
