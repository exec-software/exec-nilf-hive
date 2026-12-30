module author
import nil.std.hive
import snapshots

@signature(layout)
@kernel(build_cost)
fn cost(x: i32) -> i32
    let k = 2
    return x * k + k
end fn

fn main() -> i32
    let result = build_cost("relay")
    let k = hive_find_literal(result, 2)
    println(layout())
    println(cost(5))
    return snapshots::save(result, k)
end fn
