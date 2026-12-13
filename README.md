# ApiRateManager

Per-merchant rate limiting for a payment API (5 requests per 10 s), in Node/Express.

## Run
    npm install
    npm start        # dashboard at http://localhost:3000
    npm test
    npm run bench

## Layout
- `src/limiters.js`: the algorithms (read this first)
- `src/simulate.js`: replays timestamps and measures the peak in any window
- `src/server.js`: Express middleware, returns 429 + Retry-After
- `public/index.html`: demo dashboard
- `bench/benchmark.js`, `test/limiters.test.js`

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

## Interview answers

**Why can Fixed Window allow 2x?** The counter resets at fixed boundaries and forgets
the past. With limit 5 / 10 s: 5 requests at t=9.9 and 5 at t=10.0 are all allowed,
which is 10 requests in 0.1 s.

**How does Token Bucket refill without a timer?** It stores the token count and last
refill time. On each request:
`tokens = min(capacity, tokens + elapsed x rate)`.

**Two requests in the same millisecond?** The risk is read-check-write interleaving:
both read count=4, both pass, both write 5. Here one Node process runs JavaScript on
one thread and `allow()` has no `await`, so each call finishes before the next starts.
With several servers sharing Redis this protection is gone: do the check and update
atomically in a Lua script (or `INCR` for fixed window).

**Follow-ups to prepare**
- Restart: state is in memory, so all limits reset.
- Many clients: the Map grows forever; expire idle entries.
- Multiple instances: each enforces its own limit; share state in Redis.
- Security: the demo trusts `X-Merchant-Id`; derive it from an authenticated API key.

## Resume bullet
Built a per-merchant API rate-limiting gateway in Node/Express with Fixed Window,
Sliding Window Counter and Token Bucket; showed Fixed Window admits 100% over its limit
under a 60-request boundary burst, reduced to 0% in that test by Sliding Window Counter.
