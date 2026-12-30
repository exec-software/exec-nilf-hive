# A typed operation with host-owned state

The Ny host imports one public graph function,
`accumulator::advance(total: i64, delta: i64) -> i64`. It stores the
returned value in its own `total` slot. A host managing several instances
can keep one total per instance and reuse the same graph. The function
needs no context pointer, global state, callbacks or view.

For a self-contained check, run `python3 replay.py` here with the SDK
environment set. It writes only a temporary copy and emits four JSON lines.
The first two runs return 6 and 12. Changing the multiplier to 100 starts
generation 2 with the previous total of 12. The next two runs return 312 and
612. All four observations share one PID.

Run `python3 extend.py` in the same directory to attach a new Hivemind
counter while the Ny host is parked. The first call returns 6. One edit
declares `accumulator::visits` and rewires the input of return node 6
from node 5 to node 12. The edited call returns 13. A rerun returns 21.
The JSON records include the host total, return input and state receipt.
The host retains its own total. All calls to this module in one VM share
the new counter. For independent instances, pass each instance's values
through the typed ports or give each instance its own VM.

Run `python3 check_inputs.py` to see a change that an output test misses.
Starting from a checkpoint of six, the Ny caller sends `(6, 3)` and
then `(4, 4)` to the same graph. Both calls print 12. The debugger
identifies the first changed stop. Restoring the caller matches the
original report in the third generation. All edits stay in a live buffer.
See [the regression commands](../../README.md#compare-graph-probes).

[loop.ny](loop.ny) calls the same function five times per run. Follow
the [trace example](../../README.md#follow-a-loop-across-frames) to
catch a changed argument on the third call of the second measured
frame. The printed totals stay the same.

For a manual edit, run in a disposable copy of this folder with the SDK environment set.
The checked-in binary is the input. `author.py` regenerates the original.

```sh
# Start once
python3 -m hive.live main.ny --source accumulator.hvb --probe advance 6

# In another terminal after the first waiting event
python3 -m hive accumulator.hvb advance 3 --int 100 --apply
```

The first call returns 6. The next call receives 6 and 3, multiplies 3
by 100 and returns 306. The checker preserved graph IDs while the wider
integer shifted the byte position of the return. Press Ctrl+C to stop.
Launching another VM starts the host's total at zero again.

| ID | Meaning |
| --- | --- |
| 1, 2 | Input ports `total`, `delta` |
| 3 | Multiplier |
| 4 | Weighted delta |
| 5 | Result |
| 6 | Return, probed just before it executes |

Use `Source.functions()`, `parameters("advance")`, `node("advance", 3)`
and `slice("advance", 6)` for discovery. Use the compiler's analyzed
signature for the ABI. An ID is local to a function in a particular source.
Carry the session, generation and run number with observations. Checked edits preserve
existing IDs. Rebuilding a graph from scratch can assign new ones.
A normal return discards local bindings. Globals live for the VM session.
Keep per-instance state in the host for persistence across process restarts.

## Follow a forwarded parameter

Run `python3 forward.py` with the SDK environment set. This places
a Hivemind wrapper between the Ny loop and the accumulator in memory.
Both revisions forward parameter 1 at call 3 in `step`. On frame two,
visit three, the outer Ny line in `upstream` identifies the call that
supplied the changed value. The program prints the same totals and
the example checks all 15 visits again after restoring the loop.
See [nested callers](../../README.md#follow-a-forwarded-argument).

Run `python3 forward.py --arithmetic` to use an addition in the
wrapper. Its two inputs are visible at the same call. Only parameter
2 changes on the differing visit. Look for `path` equal to `[2, 4]`
inside `operands`, then follow `upstream` to line 9 in the Ny loop.
See [arithmetic tracing](../../README.md#trace-arithmetic-in-a-caller).

Run `python3 forward.py --returns` to call `combine` twice in the
wrapper. The first result supplies the accumulator and the second
supplies its increment. Check call 4 in `step`, then return 4 in
`combine`. The path `[2, 3]` follows the changed bias through the
addition. See [completed calls](../../README.md#trace-a-completed-call).

Run `python3 forward.py --chain` to pass the bias from slot 1 of
`combine` to slot 0 of `sum_pair`. Follow the two nested `returned`
records to the path `[1, 3]`. Then follow `upstream` back through
call 4 in `step` to line 9 in the Ny loop. The example restores all
15 visits in the same VM. See [completed call chains](../../README.md#trace-completed-call-chains).

Run `python3 counted.py` to hot-edit a counted loop. Ny calls a
Hivemind graph whose inner loop calls Matrix for consecutive odd
numbers in descending order. Three squares sum to 14. Changing the
outer bound to four gives 30. Restoring the original graph gives
14 again with the same VM PID. See [counted loops](../../README.md#counted-loops).
