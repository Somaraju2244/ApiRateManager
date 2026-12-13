# ApiRateManager

Per-merchant rate limiting for a payment API (5 requests per 10 s), in Python.
Being rebuilt as a live Flask gateway: see `docs/PLAN.md`.

## Run
    pip install -r requirements.txt
    pytest
    python -m bench.benchmark

## Layout
- `limiter/limiters.py`: the algorithms behind one abstract `RateLimiter` class (read this first)
- `limiter/simulate.py`: replays timestamps and measures the peak in any window
- `bench/benchmark.py`, `tests/test_limiters.py`

## Results (limit 5 per 10 s; peak = most admitted in any 10 s interval)

| Scenario | Fixed | Sliding Counter | Token Bucket | Sliding Log |
|---|---|---|---|---|
| Boundary burst (60 req) | 10 | 5 | 5 | 5 |
| End-of-window burst, then flood (220 req) | 10 | 9 | 9 | 5 |
| Steady flood (600 req) | 5 | 5 | 9 | 5 |

Primary metric: in the boundary burst, Fixed Window admits 5 extra requests (100% over).
Sliding Window Counter and Token Bucket admit 0 extra.

They do not remove the problem for every traffic pattern:
- **Sliding Window Counter is an estimate.** It assumes the previous window's requests
  were evenly spread. If they were bunched at the end, it lets too many through.
- **Token Bucket guarantees something different:** at most `capacity + rate x T`
  requests in T seconds. A full bucket plus refill gives 9 here.
- **Sliding Window Log** is exact (added as a reference) but uses O(limit) space per client.

## Exercise (try it yourself before reading)
Limit 4 per 10 s, t = [8, 9, 10, 11, 18, 19]

- Fixed Window: allow x6. Window [0,10) has 2 requests, [10,20) has 4.
- Sliding Counter: allow x5, then **block t=19**.
  estimate = previous x (1 - elapsed/10) + current = 2 x 0.1 + 3 = 3.2, and 3.2 + 1 > 4.
- The exact log would *allow* t=19: (9, 19] holds only 10, 11, 18.
  The counter over-blocks here because it assumes 8 and 9 were spread over [0,10).


