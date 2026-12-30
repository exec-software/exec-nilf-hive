module snapshots

import nil.std.core
import nil.std.io
import nil.std.hive

# One handle can be used in multiple operations. Edit it after taking
# the first snapshot to change both uses without renumbering the graph.
pub fn save(result: HiveValue, factor: HiveValue) -> i32
    let original = hive_bytes(result)
    hive_edit(factor, 7)
    let edited = hive_bytes(result)
    if write_bytes_atomic("original.hvb", original, false).is_error() then return 1 end if
    if write_bytes_atomic("edited.hvb", edited, false).is_error() then return 2 end if
    return 0
end fn
