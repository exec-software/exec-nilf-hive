# hivepick

Read a pinned Hivemind data graph from a shell, a CI job or an agent.
The command is written in Matrix and built with NIL. It reads one
regular HVD1 file per request and emits one line of JSON. The Linux
executable needs no Python installation, VM or running application.

In the extracted AI workload, run `./hivepick --version`. The same
Matrix program is available as NIL bytecode. For example, compare
these from the workload directory with a trusted graph and pin.

```sh
./hivepick pixel frame.hvd "$FRAME_PIN" 378 171
./nilinterpreter --no-ai hivepick.nil -- pixel frame.hvd "$FRAME_PIN" 378 171
```

For graph authoring, archive inspection, editing, profiling and replay,
use the Python library via `PYTHONPATH="$PWD/hive.zip" python3 -m hive --version`.
The workload includes `nilprofile` and, on experimental-tools builds,
`nilagent`. Compilation and live debugging need the corresponding
tools from the full SDK. See `workload.json` for the installed inventory.

## Queries

Pass the trusted lowercase SHA-256 of the exact HVD1 wire file as the
second operand. This is the leaf digest for an extracted archive segment.
A logical content hash or an enclosing archive root identifies different
bytes. Keep the approved pin separate from the input being checked.

```sh
hivepick byte commands.hvd "$COMMAND_PIN" 2656
hivepick bytes commands.hvd "$COMMAND_PIN" 2656 16
hivepick pixel frame.hvd "$FRAME_PIN" 378 171
hivepick owner commands.hvd "$COMMAND_PIN" 512 288 378 171
```

Use zero-based unsigned decimal coordinates and offsets. A byte query
returns an integer, a byte window returns lowercase hex, and a BGR24
pixel returns an integer in RGB order. Read 1 through 4,096 bytes per
window, including across a logical page boundary. The reader verifies
the whole graph against the supplied pin and checks the complete span
table. Byte operations require an opaque bytes graph. Pixel operations
require a BGR24 graph. The HVD1 limit is 8 MiB of logical data.

## Which command owns a point?

`owner` accepts an opaque bytes graph containing 1 through 2,048 records,
each four signed little-endian 32-bit integers in submission order.

| Field | Meaning |
| --- | --- |
| x | First column |
| y | Row |
| length | Positive horizontal span contained in the row |
| tag | Opaque signed value, such as the stroke color in Stillwater |

Supply width and height in 1 through 16,384, then X and Y. All records
must fit, including hidden ones. The last covering record wins. Its
zero-based index, tag and logical byte range are returned even if an
earlier record painted the same color.

```json
{"schema":"hive.pick.v1","op":"owner","record":166,"value":12425360,"offset":2656,"length":16}
```

A gap returns null for record, value and offset, with length zero.
An owner identifies the command that covers the coordinate. Only a
recorded provenance capture can establish a VM visit. Use the offset
and length to look up that evidence when available.

Exit code 0 means success, including a gap. Exit code 64 indicates
usage or argument errors. Exit code 1 indicates a file, graph or span
error. A rejected request emits an error code without returning data.
`--version` prints the tool name and framework version as plain text.

## Embedding on a freestanding target

The AI workload includes `hivespan.h`, `hivespan.matrix` and the
x86-64 ELF object `hivespan.o`. Link it into a host that owns its
storage and startup. Call `hivespan__owner` with the decoded 32-bit
words, record count, width, height, X and Y. Keep at least four readable
words per record alive and stable during the call. The function returns
the last covering index, −1 for a gap or −2 for invalid geometry or
count. Zero records are allowed here and require no storage.

The function allocates nothing, makes no calls and imports no symbols.
It has no filesystem or digest service. The host verifies its graph
and supplies decoded words. The object uses the large code model with
the red zone disabled. The host supplies the entry point and its own
authority to read data when linking this relocatable module.

## Build from the installed workload

The configured Matrix sources in the workload can be rebuilt with a
matched installed NIL SDK on `PATH`. Set `NIL_SDK` to the SDK directory.
Building through the unbundled program keeps local source locations
out of the shipped executable. For raw sources from the repository or `hive.zip`,
substitute the framework version for `@NIL_VERSION@` as CMake does.

```sh
nilcompiler --no-bundle --emit-binary-nil -I . -o local-pick.nil hivepick.matrix
nilassembler -o local-pick.o local-pick.nil
lib="$NIL_SDK/nillib/native/libnil.a"
test -f "$lib" || lib="$NIL_SDK/libnil.a"
c++ -no-pie -o local-pick local-pick.o "$lib" -ldl
nilcompiler --unmanaged --no-stdlib --no-bundle -o hivespan.nil hivespan.matrix
nilassembler --unmanaged --freestanding --no-red-zone --code-model large \
  --target x86_64-unknown-none-elf --export hivespan__owner -o local-span.o hivespan.nil
```
