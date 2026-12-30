module author
import nil.std.hive
import snapshots

@kernel(build_adjust)
fn adjust(x: i32, k: i32) -> i32
    return x * k + k
end fn

@signature(layout)
@kernel(build_cost)
fn cost(x: i32) -> i32
    return adjust(x, 2)
end fn

fn main() -> i32
    let result = build_cost("relay")
    let k = hive_find_literal(result, 2)
    println(layout())
    println(cost(5))
    return snapshots::save(result, k)
end fn
