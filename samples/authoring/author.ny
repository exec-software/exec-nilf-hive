module author
import nil.std.hive
import snapshots

@signature(layout)
fn cost(x: i32) -> i32
    return x * 2 + 2
end fn

fn main() -> i32
    let graph = hive_graph("relay", "cost", layout_names())
    let x = hive_param(graph, 0)
    let k = hive_int(graph, 2)
    let result = x * k + k
    println(layout())
    println(cost(5))
    return snapshots::save(result, k)
end fn
