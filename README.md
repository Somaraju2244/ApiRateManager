# ApiRateManager

A live rate limiter for a payment gateway (Razorpay-style), in Python + Flask.
Every merchant request is allowed or blocked in real time. The **endpoint** picks
the algorithm, the merchant's **plan (tier)** picks the numbers, and a live dashboard
shows all three algorithms judging the same traffic side by side.

![Dashboard during a boundary attack](docs/dashboard.jpg)

*A boundary attack on the payments endpoint. On the same requests, Fixed Window
(running in shadow) would have allowed **10** inside one 10-second window against a
limit of 5. Sliding Window (enforced) and Token Bucket allowed **5**.*

## The problem

A payment gateway serves thousands of merchants. If one merchant floods the API,
it slows everyone down and can break the hard limits of the banks behind it. So for
every request we decide, instantly: **allow** it, or **block** it with
`429 Too Many Requests` and a `Retry-After` header.

The naive way, **Fixed Window**, counts requests in fixed blocks of time
(0-10 s, 10-20 s, ...). It has a flaw: 5 requests at 9.6 s and 5 more at 10.1 s are
in different blocks, so all 10 get through in half a second against a limit of
"5 per 10 s". **Sliding Window Counter** and **Token Bucket** close that gap.

**Headline result.** With 60 requests clustered around a window edge and a limit of
5 per 10 s, Fixed Window admitted **10, which is 100% over its stated limit**.
Sliding Window and Token Bucket admitted **0 over**. The same result holds through the
real server, over real HTTP, in all 5 live runs.

## How one request is decided

```
POST /v1/payments   X-Api-Key: key_chai_corner
   │
   ├─ 1. Who is it?      API key      → Chai Corner
   ├─ 2. Which tier?     Chai Corner  → free
   ├─ 3. Which policy?   (free, payments)
   │        algorithm from the endpoint → Sliding Window
   │        numbers from the tier       → 5 per 10 s
   ├─ 4. Decide          limiter.allow("chai_corner", now)   (atomic, under a lock)
   ├─ 5. Shadow          Fixed Window and Token Bucket judge the same request, only recorded
   ├─ 6. Record          event log → dashboard
   └─ 7. Reply           200 + RateLimit-Limit/Remaining   or   429 + Retry-After
```

## Which algorithm, and why

| Endpoint | Algorithm | Why this one | Trade-off we accept |
|---|---|---|---|
| `POST /v1/payments` (create a payment) | **Sliding Window Counter** | It moves money, and banks have hard limits, so it must not let 2x through at a window edge. Only two counters per merchant. | It estimates: it assumes last window's requests were evenly spread. |
| `GET /v1/payments/<id>` (payment status) | **Token Bucket** | Checkout pages honestly send several checks at once, then go quiet. A bucket lets the burst through, then holds the merchant to the average rate. | Over T seconds it allows up to `capacity + rate × T`, which is more than "N per window". |
| `POST /v1/reports` (settlement report) | **Fixed Window** | A quota ("N per day, resets at midnight") that people understand. The cheapest algorithm. | 2x at the edge. Acceptable: reports are queued, and the limit is about fairness. |

| Tier | Payments | Status checks | Reports |
|---|---|---|---|
| free | 5 per 10 s | bucket of 5, refills 1 per s | 3 per 60 s |
| growth | 20 per 10 s | bucket of 20, refills 5 per s | 10 per 60 s |
| enterprise | 100 per 10 s | bucket of 100, refills 25 per s | 50 per 60 s |

All numbers live in [data/policies.json](data/policies.json), and can be changed
while the server runs. "Per day" is shortened to 60 s so a demo can show the reset.

## Time and space complexity

| Algorithm | Time per request | Space per merchant | Measured time | Measured memory |
|---|---|---|---|---|
| Fixed Window | O(1) | O(1): window start + count | 0.73 µs | 110 bytes |
| Sliding Window Counter | O(1) | O(1): window start + 2 counts | 1.20 µs | 118 bytes |
| Token Bucket | O(1), lazy refill (no timer) | O(1): tokens + last time | 1.00 µs | 78 bytes |
| Sliding Log (reference only) | O(1) amortised | **O(limit)**: every timestamp | 0.88 µs | 830 bytes (limit 5), 1,886 bytes (limit 100) |

Sliding Log is exact, so we use it as the referee in benchmarks. We don't enforce
with it because its memory grows with the limit.

**Token Bucket without a timer:** on each request,
`tokens = min(capacity, tokens + seconds_since_last × rate)`. Nothing runs between requests.

**Sliding Window estimate:** `previous × (fraction of previous window still inside the last W) + current`.

## Benchmarks

All numbers come from [bench/results.json](bench/results.json). Rerun them with the commands under
[Run it](#run-it).

**1. Required: excess over the stated limit (simulated clock, same input to every algorithm; limit 5 per 10 s)**

| Scenario | Fixed | Sliding Counter | Token Bucket | Sliding Log (exact) |
|---|---|---|---|---|
| Boundary burst: 30 just before + 30 just after t=10 s (60 requests) | **10 (100% over)** | 5 (0%) | 5 (0%) | 5 (0%) |
| Burst at end of window, then steady flood (220 requests) | 10 (100%) | 9 (80%) | 9 (80%) | 5 (0%) |
| Steady flood for 60 s (600 requests) | 5 (0%) | 5 (0%) | 9 (80%) | 5 (0%) |

Numbers are the most requests admitted in any 10-second stretch. The last two rows
show, honestly, that the fixes are not perfect for every traffic shape.

**2. The same boundary burst through the real server** ([bench/live.py](bench/live.py)): 50 requests
around a real window edge, over HTTP, 5 runs. Shadow mode lets all three judge the very same requests.

| Algorithm | Excess per run | Median |
|---|---|---|
| Fixed Window | 5, 5, 5, 5, 5 | **5 (100% over)** |
| Sliding Window | 0, 0, 0, 0, 0 | 0 |
| Token Bucket | 0, 0, 0, 0, 0 | 0 |

**3. Why status checks use Token Bucket:** bursts of 5 checks every 10 s for a minute
(30 honest requests, under the 1-per-second rate).

| Limiter | Served |
|---|---|
| Fixed Window, 1 per 1 s | 6 (20%) |
| Sliding Window, 1 per 1 s | 6 (20%) |
| Token Bucket, 1 per 1 s, burst 5 | **30 (100%)** |

**4. Cost** ([bench/perf.py](bench/perf.py)): see the complexity table above
(1,000,000 decisions over 10,000 clients; memory with each client filled to its limit).

## Trade-offs and edge cases we tested

- **Two requests in the same instant.** Flask serves requests on several threads.
  Without protection, two threads can both read "count = 4", both allow, and break the
  limit. Every limiter does its read-check-write under a lock.
  Test: 50 threads at once, exactly 5 allowed.
- **A request stamped "in the past".** The clock is read before the lock, so a thread
  can arrive 1 ms late, just before a window edge. Fixed Window and Sliding Window used to
  reset to the older window (5 of 5 allowed against a limit of 2). Each limiter now
  remembers the latest time it has seen, and the live clock is monotonic.
  Test: `test_a_late_stamped_request_never_resets_the_counters`.
- **Changing a policy resets its counters.** The new limiter starts empty, so every
  merchant gets a fresh allowance at that moment. That's simple and predictable;
  carrying counts across algorithms would need a conversion for every pair.
- **Sliding Window is an estimate.** It can admit 9 against 5 when the previous window's
  requests were bunched at its end (benchmark 1, row 2). In the assignment exercise below it
  over-blocks instead.
- **Forgetting idle merchants** (`evict_idle`) only removes merchants whose state is back
  to brand new, so it cannot change any future decision. Tested on 2,000 random requests.
- **One process only.** Counters live in memory, so we deploy one worker. Three copies of
  the server would each count separately and give every merchant 3x the limit. The real
  fix is a shared store (Redis) with the check-and-update done atomically: `INCR` for
  Fixed Window, a Lua script for the others.

## Run it

```bash
pip install -r requirements.txt
flask --app app run --with-threads      # dashboard at http://127.0.0.1:5000
pytest                                  # 104 tests
python -m bench.benchmark               # 1. simulated (instant)
python -m bench.perf                    # 4. cost (~10 s)
python -m bench.live                    # 2. through the real server (~1 min)
```

Try it from a terminal (free tier: the 6th payment within 10 s gets 429):

```bash
curl -i -X POST localhost:5000/v1/payments -H 'X-Api-Key: key_chai_corner'
curl -X PUT localhost:5000/admin/policies/free/payments -H 'Content-Type: application/json' -d '{"limit": 2}'
curl -X PUT localhost:5000/admin/merchants/chai_corner -H 'Content-Type: application/json' -d '{"tier": "growth"}'
```

**Presenting:** the one slide is served at `/slide` (`?theme=light` for a projector)
and saved as [docs/slide.png](docs/slide.png). Click **Reset demo** on the dashboard
before presenting.

**Demo on the dashboard:**
1. Pick Chai Corner, payments, pattern **steady**, then Start: every request is green.
2. Stop all, pick **boundary attack**, then Start. At the next window edge, the Fixed Window row shows 10 allowed and the others 5.
3. In Policies, switch free/payments to Fixed Window and Save: now the breach is real.
4. In Merchants, move Chai Corner to growth: the blocks stop.
5. Start **retry storm** and **polite retry** on two merchants: compare how many requests each wastes.

## API

| Method and path | What it does |
|---|---|
| `POST /v1/payments` | Create a payment (Sliding Window) |
| `GET /v1/payments/<id>` | Payment status (Token Bucket) |
| `POST /v1/reports` | Settlement report (Fixed Window) |
| `GET /admin/policies`, `PUT /admin/policies/<tier>/<endpoint>` | Read or change a policy live (`algorithm`, `limit`, `window_ms`, `capacity`) |
| `GET /admin/merchants`, `PUT /admin/merchants/<id>` | Read merchants, change a tier live |
| `PUT /admin/shadow` | Shadow mode on or off |
| `POST /admin/reset` | Before a demo: stop all traffic, restore default policies and tiers, clear counters and events |
| `GET /api/stream` | Live updates for the dashboard (Server-Sent Events): pushed only when a decision is recorded or a setting changes |
| `GET /api/events?after=<id>` | Decisions recorded after an id (for scripts and `curl`) |
| `GET /api/inspect/<merchant>/<endpoint>` | Live internal state of all three algorithms |
| `GET`, `POST`, `DELETE /api/traffic[/<id>]` | List, start, stop virtual merchants |
| `GET /api/benchmark` | Runs the boundary burst now, plus the saved results |
| `GET /slide` | The one expo slide, built from the benchmark results |

Rate-limited routes need an `X-Api-Key` header (seeded in [data/merchants.json](data/merchants.json)).
No login or signup: the key is only a name tag.

## Project layout

```
app.py                  Flask routes (thin: no logic)
limiter/limiters.py     abstract RateLimiter + the 4 algorithms (read this first)
limiter/policies.py     merchants, policies, shadow limiters, decide()
limiter/decorator.py    @rate_limited(endpoint): 401 / 429 + headers
limiter/events.py       bounded event log with consecutive ids
limiter/traffic.py      abstract TrafficPattern + 5 patterns; virtual merchants
limiter/simulate.py     replay timestamps, "most admitted in any window"
data/                   merchants.json, policies.json
templates/, static/     dashboard: HTML, CSS, one plain JS file
bench/                  benchmark.py, live.py, perf.py -> results.json
tests/                  104 pytest tests
```

**Design:** abstract base classes only where there are several versions of one idea.
`RateLimiter` holds the limit, the window, the per-merchant state, the lock, and
`allow` / `inspect` / `evict_idle`; each algorithm fills in four small methods.
`TrafficPattern` holds the request count and the interval, plus the send loop; each
pattern only answers "how long until the next request?". Everything else is a plain
class or function.

## Deploy

On **Render** (free tier): New → Blueprint → this repository. [render.yaml](render.yaml)
runs:

```bash
gunicorn --workers 1 --threads 16 --bind 0.0.0.0:$PORT app:app
```

Use **one worker** (see "One process only" above). On Railway, use the same start command.
**Not Vercel:** it runs Python as short-lived functions that forget memory between requests,
and the virtual merchants need a long-running process.

## Exercise (try it yourself before reading)
Limit 4 per 10 s, t = [8, 9, 10, 11, 18, 19]

- Fixed Window: allow x6. Window [0,10) has 2 requests, [10,20) has 4.
- Sliding Counter: allow x5, then **block t=19**.
  estimate = previous x (1 - elapsed/10) + current = 2 x 0.1 + 3 = 3.2, and 3.2 + 1 > 4.
- The exact log would *allow* t=19: (9, 19] holds only 10, 11, 18.
  The counter over-blocks here because it assumes 8 and 9 were spread over [0,10).
