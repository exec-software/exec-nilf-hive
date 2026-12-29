import accumulator

let mut total: i64 = 0

fn main() -> i32
    let mut i = 0
    while i < 5 do
        let bias: i64 = if total == 24 then 7 else 0 end if
        total = accumulator::advance(total + bias, 1) - bias
        i = i + 1
    end while
    println(total)
    return 0
end fn
