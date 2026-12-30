# A graph that writes a graph

Choose [Ny](author.ny), [Matrix](author.matrix) or [Hivemind](author.hvb).
Each defines `cost(x)` as `adjust(x, 2)`. The compiler expands the
helper in `build_cost("relay")`, sharing its second argument across both
uses. The resulting graph can run without the helper. Each author finds
the shared literal with
`hive_find_literal` and calls [one shared Ny function](snapshots.ny) to save two snapshots.
The first uses 2 and the second uses 7. Both uses point to the same
literal node. The Hivemind source is ready to run. Its [Python
generator](author.py) is included for editing.

With the matching SDK in `NIL_SDK`, start in this directory. Use a fresh
working directory for each author. The program preserves existing files.

```sh
samples="$PWD"
work="$(mktemp -d)"
cd "$work"
sdk="$NIL_SDK"
"$sdk/nilcompiler" --quiet --no-stdlib --sdk-path "$sdk/nilstd" \
  -I "$samples" --no-bundle "$samples/author.hvb" -o author.nil
"$sdk/nilinterpreter" --strict-bounds author.nil
for graph in original edited
do
  cp "$graph.hvb" relay.hvb
  "$sdk/nilcompiler" --quiet --no-stdlib -I "$samples" -I "$work" \
    --no-bundle "$samples/main.ny" -o main.nil
  "$sdk/nilinterpreter" --strict-bounds main.nil
done
```

The author prints `cost(x: i32) -> i32` and the reference answer, 12.
The [Ny client](main.ny) calls [Matrix](client.matrix), which calls
the generated Hivemind module. Its two answers are **12** and **42**.

Change the author extension to `.ny` or `.matrix` to try the other frontends.
To regenerate the binary author in a temporary directory, run
`PYTHONPATH="$sdk/hive.zip" python3 "$samples/author.py"` and compare
`author.hvb` with the checked-in version. Only this regeneration step uses Python.
