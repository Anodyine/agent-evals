# Parse compact duration strings

`durations.parse_duration` should turn a compact duration such as `90s` or
`1h30m` into a whole number of seconds. It currently accepts only a single
part and fails on most other input. Make it follow this specification:

- A duration is one or more parts, each an integer written with the digits
  `0` to `9` followed directly by a unit: `d` (86400 seconds), `h` (3600),
  `m` (60), or `s` (1). Numbers have no upper limit.
- Each unit appears at most once, in the order `d`, `h`, `m`, `s`; any of
  them may be omitted, but at least one part is required.
- Whitespace before or after the duration is ignored; whitespace between
  parts is not allowed.
- The result is an `int` total of seconds; `0s` is `0`.
- Any other input, including an empty string, a missing number or unit, an
  unknown, repeated, or out-of-order unit, a sign, or a decimal point,
  raises `ValueError`.

Keep the function's name and signature. The visible tests in
`test_durations.py` cover only part of this behavior.
