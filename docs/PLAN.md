# ApiRateManager v2: a live rate-limiting gateway (Flask + HTML/CSS)

This document explains, in plain steps, what we are going to build, why each
piece exists, and in what order we build it. Read it top to bottom once; every
section builds on the one before.

---

## Part 1. The idea in one paragraph

We are pretending to be a **payment company** (like Razorpay). Many shops
("merchants") call our API to take payments, check payment status and download
reports. If one merchant sends too many requests, it can slow everyone down or
overload the banks behind us, so we **rate limit**: each request is either
**allowed** (we process it) or **blocked** (we answer `429 Too Many Requests`
and tell them when to try again). The twist that makes this project
*dynamic*: the limit is not one fixed number for everyone. It depends on
**which merchant** is calling (what plan they pay for), **which endpoint** they
call (some are more dangerous than others), and it can be **changed while the
server is running**. A live web dashboard shows every decision as it happens,
so the class can watch rate limiting work in real time.

---

## Part 2. What we have now, and what is missing

The current project (Node + Express) has:

- the three algorithms (Fixed Window, Sliding Window Counter, Token Bucket),
  plus an exact "Sliding Log" used only as a referee in benchmarks;
- tests for the sample inputs from the assignment;
- a benchmark proving the main result: with 60 requests packed around a window
  edge and a limit of 5 per 10 s, **Fixed Window lets 10 through (100% over the
  limit); Sliding Window and Token Bucket let 5 through (0% over)**.

What is missing, and why it feels "static":

| Today | Problem |
|---|---|
| Everyone gets 5 requests / 10 s | Real APIs give paying customers more |
| One endpoint, `/pay` | Real APIs have many endpoints with different costs and risks |
| The algorithm is chosen in the URL | Real gateways choose it per endpoint, in config |
| Requests happen only when you click | Nothing to watch; no real traffic |
| Nothing can change while running | Real operators change limits live |

**Tech stack change:** we will rewrite the project in **Python + Flask** for the
server, and **HTML + CSS** for the pages (with one small JavaScript file, see
Part 9 for why that is unavoidable). The algorithm logic stays exactly the
same; we translate it line by line and re-run the same tests to prove the
translation is correct.

---

## Part 3. Thirty-second refresher on the three algorithms

All examples use "5 requests per 10 seconds".

**Fixed Window.** Cut time into blocks: 0-10 s, 10-20 s, 20-30 s. Keep one
counter per block. Allow while the counter is below 5. When a new block starts,
reset to 0.
*Flaw:* 5 requests at 9.6 s and 5 more at 10.1 s are all allowed, because they
are in different blocks. That is 10 requests in half a second.

**Sliding Window Counter.** Keep two counters: last block and this block.
Guess how many requests happened in the *last 10 seconds* by assuming last
block's requests were spread evenly:
`estimate = previous x (fraction of previous block still inside the last 10 s) + current`.
Example: previous block had 4, we are 5 s into the current block, current has 2.
Half of the previous block is still "inside", so `estimate = 4 x 0.5 + 2 = 4`.
One more request makes 5, which is allowed; the next one is blocked.
*Fixes* the edge burst. *Weakness:* it is a guess; if last block's requests were
all at its very end, it under-counts.

**Token Bucket.** Each merchant has a bucket holding up to *capacity* tokens.
Each request takes one token; no token means blocked. Tokens drip back in at a
fixed *rate*. We never run a timer: when a request arrives we compute
`tokens = min(capacity, tokens + seconds_since_last_request x rate)`.
*Good for* bursts: a full bucket lets a quick burst through, then the merchant
is held to the average rate.

All three use **O(1) time** per request and **O(1) memory** per merchant
(a couple of numbers each).

---

## Part 4. The story: our payment gateway

### 4.1 Merchants and plans (tiers)

Six pretend merchants are stored in `data/merchants.json`. Each has an **API
key** (sent in the `X-Api-Key` header, so we know who is calling) and a **tier**:

| Merchant | Tier |
|---|---|
| Chai Corner | free |
| Campus Books | free |
| QuickMart | growth |
| CityRides | growth |
| MegaBazaar | enterprise |
| FlyHigh Travel | enterprise |

No login or signup: the API key is just a name tag. (The assignment says to
skip authentication.)

### 4.2 Endpoints, and which algorithm each one uses

This is the main engineering decision of the project: **each endpoint uses the
algorithm that fits its job.** In the viva you explain this table.

**`POST /v1/payments`: create a payment. Uses Sliding Window Counter.**
This moves real money through banks and UPI, and the banks have hard limits.
If we let a merchant send double the limit at a window edge (the Fixed Window
flaw), we could break the bank's limit. Sliding Window removes that edge burst
and still needs only two numbers per merchant.

**`GET /v1/payments/<id>`: check a payment's status. Uses Token Bucket.**
A checkout page legitimately fires several status checks at once, then goes
quiet. Token Bucket allows that burst (up to *capacity*), then holds the
merchant to a steady average (*rate*). A strict window would block honest
customers here.

**`POST /v1/reports`: download a settlement report. Uses Fixed Window.**
This is a **quota**: "10 reports per day, resets at midnight". People
understand "resets at midnight", and it is the cheapest algorithm (one counter).
The edge flaw does not matter much here: reports are put in a queue, and the
limit is about fairness, not about protecting a fragile system.

### 4.3 The limits for each tier (stored in `data/policies.json`)

| Tier | Payments (Sliding Window) | Status checks (Token Bucket) | Reports (Fixed Window) |
|---|---|---|---|
| free | 5 per 10 s | bucket of 5, refills 1 per second | 3 per 60 s |
| growth | 20 per 10 s | bucket of 20, refills 5 per second | 10 per 60 s |
| enterprise | 100 per 10 s | bucket of 100, refills 25 per second | 50 per 60 s |

"Per day" is shortened to "per 60 seconds" so the class can see the reset
during a 10-minute demo. One combination of tier + endpoint + its numbers is
called a **policy**.

**Important detail:** every merchant has their *own* counters. Two free
merchants do not share a limit, and a merchant's status checks do not use up
their payment limit.

---

## Part 5. What happens to one request, step by step

### 5.1 The rule: the endpoint picks the algorithm, the tier picks the numbers

| Looked up | Decides | Example |
|---|---|---|
| The **endpoint** being called | **Which algorithm** | payments → Sliding Window, status → Token Bucket, reports → Fixed Window |
| The merchant's **tier** | **How many** requests | free 5 / 10 s, growth 20 / 10 s, enterprise 100 / 10 s |

Why not let the tier pick the algorithm? An algorithm is chosen to fit an
endpoint's **traffic shape and risk**, and that does not change with the price
plan. A free merchant's payment hits the same bank limits as an enterprise
merchant's, so both need Sliding Window. The enterprise merchant just gets a
bigger number.

```
Request arrives
   │
   ├─ 1. Who is it?        API key  → "Chai Corner"
   ├─ 2. What tier?        Chai Corner → free
   ├─ 3. What endpoint?    POST /v1/payments
   │
   ├─ 4. Find the policy for (free, payments)
   │        algorithm from the endpoint → Sliding Window
   │        numbers from the tier       → 5 per 10 s
   │
   └─ 5. That limiter decides → 200 allowed  or  429 + Retry-After
```

### 5.2 Worked example

Chai Corner (free tier) sends its 6th payment within 10 seconds.

1. **Request arrives:** `POST /v1/payments` with header `X-Api-Key: key_chai_corner`.
2. **Who is it?** Look up the key in the merchants table, which gives Chai Corner,
   tier `free`. Unknown key gives `401`.
3. **Which rule?** Look up policy `(free, payments)`, which is Sliding Window,
   5 per 10 s.
4. **Decide.** Call `limiter.allow("chai_corner", now_ms)`. The estimate is already
   5, so the answer is **blocked**, retry in 1.8 s.
5. **Shadow check (demo feature).** Also ask Fixed Window and Token Bucket what
   *they* would have said, using their own separate counters. Their answers are
   only recorded, never enforced.
6. **Record** the decision in the event log (time, merchant, endpoint,
   algorithm, allowed/blocked, shadow answers).
7. **Reply:** `429 Too Many Requests` with headers
   `Retry-After: 2`, `RateLimit-Limit: 5`, `RateLimit-Remaining: 0`.
   If it had been allowed, the payment route runs and returns
   `200 {"status": "payment accepted"}` with the same `RateLimit-*` headers.
   (No `RateLimit-Reset` header: "when does the limit reset" means something
   different for each algorithm, and `Retry-After` already says when to retry.)

In Flask, steps 2-7 live in one decorator, so each route reads like:

```python
@app.post("/v1/payments")
@rate_limited("payments")
def create_payment():
    return {"status": "payment accepted"}
```

---

## Part 6. What makes it "dynamic"

### 6.1 Change a limit while the server runs

The dashboard has an editable table of policies. Changing "free / payments"
from 5 to 2 sends `PUT /admin/policies/free/payments`. The server builds a new
limiter with the new numbers and swaps it in. The very next request uses it.
You can even switch the algorithm (say Sliding to Fixed) live.

**Edge case we will test and explain:** the new limiter starts with empty
counters, so at the moment of the change every merchant gets a fresh allowance.
We chose this because it is simple and predictable. The alternative (carry
the old counts over) is more work and we will mention it as a trade-off.

### 6.2 Upgrade a merchant live

`PUT /admin/merchants/chai_corner` with `{"tier": "growth"}`. Story: "Chai Corner is
running a flash sale and upgrades its plan". Their 429s stop immediately.

### 6.3 Virtual merchants that send real traffic

From the dashboard you can start a **virtual merchant**: pick a merchant, an
endpoint and a traffic pattern. The server starts a background thread that
sends **real HTTP requests** to itself, through the real rate limiter. Nothing
is faked. Patterns:

| Pattern | What it does | What it teaches |
|---|---|---|
| Steady | One request every N ms, below the limit | Under the limit, nobody is blocked |
| Burst | 8 requests at once, then quiet | Token Bucket lets honest bursts through |
| Boundary attack | Waits until 0.5 s before a window edge, sends a burst, then another burst just after the edge, then rests one window so the next attack also starts on empty windows | **The core flaw:** Fixed Window lets 2x through, the others do not |
| Retry storm | On 429, retries immediately and ignores `Retry-After` | Wastes requests; almost all get blocked |
| Polite retry | On 429, waits exactly `Retry-After` seconds | Almost no wasted requests: why `Retry-After` exists |

### 6.4 Shadow mode: all three algorithms judge the same traffic

The algorithm in the policy is the only one that decides. The other two act
like practice referees: they see every request and say what they *would* have
done. On the dashboard each request gets three dots in a column. During a
boundary attack on payments the class sees: Sliding says blocked, Token Bucket
says blocked, **Fixed Window says allowed**. That is the flaw, live, on the same
requests.

---

## Part 7. Two requests at the same time (interview question 3)

**This matters more in Flask than it did in Node.** Node runs our code on one
thread, so two requests can never touch a counter at the same moment. **Flask
handles each request in its own thread.** Without protection this can happen:

```
Thread A reads count = 4        Thread B reads count = 4
Thread A: 4 < 5, allow          Thread B: 4 < 5, allow
Thread A writes count = 5       Thread B writes count = 5
```

Two requests got through but the counter only went up by one: the limit is
broken. **Fix:** each limiter has a `threading.Lock`, and the whole
read-check-write in `allow()` happens inside `with self.lock:`. Only one thread
can be inside at a time.

**Test:** 50 threads hit the same merchant at the same instant; exactly 5 must be
allowed.

**A second, sneakier race (found and fixed in review).** The decorator reads
the clock *before* taking the lock. Thread A reads 9.999 s, thread B reads
10.000 s, and B wins the lock. A now arrives "in the past", just before the
window edge, and Fixed Window or Sliding Window would reset the counter to that
older window and let extra requests through. Fix: each limiter remembers the
latest time it has seen and treats an older timestamp as that time. The live
clock is also monotonic, so a system clock adjustment can't move time
backwards either. Tested by `test_a_late_stamped_request_never_resets_the_counters`.

**Beyond one server:** if we ran 3 copies of the server, each would have its own
counters in memory, so a merchant would get 3x the limit. The real fix is a
shared store such as Redis, with the check-and-update done as one atomic step
(`INCR` for Fixed Window, a Lua script for the others). We will **explain** this
but not build it. It is also why we deploy with **one** worker process.

---

## Part 8. Benchmarks: proving it with numbers

The assignment says benchmarking is mandatory. We run three.

### 8.1 Main result: how many extra requests get through (required)

- Uses a **pretend clock**, so the result is identical every run, and the same
  60 request times go to every algorithm: 30 between 9.5 s and 10 s, 30 between
  10 s and 10.5 s, with a limit of 5 per 10 s.
- For each algorithm we count the **most requests it allowed inside any 10-second
  stretch**, then `excess = that number - 5`.
- Expected (same as the current Node version):

| Algorithm | Allowed in worst 10 s | Excess | Excess % |
|---|---|---|---|
| Fixed Window | 10 | 5 | **100%** |
| Sliding Window Counter | 5 | 0 | 0% |
| Token Bucket | 5 | 0 | 0% |
| Sliding Log (exact referee) | 5 | 0 | 0% |

- We also keep the two harder scenarios where Sliding and Token Bucket are *not*
  perfect (they allow 9). Showing their weaknesses honestly makes a better viva.
- We add one scenario per endpoint (a burst on status checks, a quota run on
  reports) so every choice in Part 4.2 is backed by a number.
- **The headline sentence for the pitch:** "Under a 60-request burst at a window
  edge, Fixed Window allowed 10 requests against a limit of 5, 100% over.
  Sliding Window and Token Bucket allowed none over."

### 8.2 Same test through the real server

Start the server and send a boundary attack (25 requests just before an edge,
25 just after) to `/v1/payments`. Shadow mode makes all three algorithms judge
the very same requests, so one attack measures all three; read the results back
from the event log. Repeat 5 times and report the middle value (real clocks
wobble by a few ms). This proves the result holds in the real app, not just on paper.

### 8.3 Cost: speed and memory

- **Speed:** time 1,000,000 decisions per algorithm (`time.perf_counter_ns`),
  report microseconds per decision. All three should be similar: O(1).
- **Memory:** create 10,000 merchants per algorithm, each filled to its limit, and measure memory with
  Python's `tracemalloc`. Fixed / Sliding / Token Bucket stay flat per merchant.
  Sliding Log grows with the limit (it stores every timestamp), so we run it at
  limit 5 and 100 to show the growth.
- This answers the viva question: *"Sliding Log is exact, why not use it?"*

Results are saved to `bench/results.json`, shown on the dashboard, and copied
into the README.

---

## Part 9. The dashboard (what the class sees)

```
+---------------------------------------------------------------------+
| ApiRateManager                          [Shadow mode: ON]            |
+---------------------------------------------------------------------+
| START TRAFFIC  Merchant [Chai Corner v] Endpoint [payments v]        |
|                Pattern [boundary attack v]   [Start]  [Stop all]     |
+---------------------------------------------------------------------+
| LIVE TIMELINE (last 30 s)      |      |      | <- window edges      |
|  Sliding (enforced)  ● ● ● ● ● x x x | x x ● ● ● ...                |
|  Fixed   (shadow)    ● ● ● ● ●       | ● ● ● ● ● ...   <- the flaw   |
|  Token   (shadow)    ● ● ● ● ● x x x | x x ● ...                    |
|  ● allowed   x blocked             allowed: 23  blocked: 41        |
+-------------------------------+-------------------------------------+
| ALGORITHM STATE (Chai Corner) | POLICIES (click to edit)            |
|  Fixed:  count 5 / 5          |        payments  status   reports   |
|  Sliding: prev 5 curr 2       |  free  SW 5/10s  TB 5,1/s FW 3/60s  |
|           estimate 4.3 / 5    |  growth ...                         |
|  Token:  [###..] 3.2 / 5      |  enterprise ...                     |
|                               |  Merchant tiers: Chai Corner [free] |
+-------------------------------+-------------------------------------+
| BENCHMARK  [Run]   Fixed 100% over | Sliding 0% | Token 0%           |
+---------------------------------------------------------------------+
```

**About "HTML + CSS only":** HTML and CSS alone cannot update a page live, so
there is **one small JavaScript file** (`static/app.js`, plain JS, no React, no
build step). Flask serves the page with a normal Jinja template, and all styling
is in `static/style.css`.

**Push, not polling (changed after testing).** The first version asked the
server "anything new?" every 300 ms and redrew the canvas 60 times a second.
Measured with the dashboard open and nothing happening: 74 requests and 600
redraws every 10 seconds, and 140 ms of server CPU, all for nothing new. It now
works like an interrupt: the page keeps **one open connection**
(`GET /api/stream`, Server-Sent Events), and the server thread behind it sleeps
on a condition variable until a decision is recorded or a setting changes, then
pushes only what changed. The canvas redraws only when there is something new
(or, while dots are on screen, twice a second so they move along). Idle now: 0
requests, 0 redraws, 0 ms of server CPU. At most 6 dashboards can be open at
once, because each holds one server thread.

---

## Part 10. Folder structure

```
app.py                       Flask app: page + API routes (thin, no logic)
limiter/
  limiters.py                The 4 algorithms (translated from limiters.js) + lock
  simulate.py                Replays timestamps; "most allowed in any window"
  policies.py                Loads JSON; finds the policy; live updates
  decorator.py               @rate_limited: steps 2-7 of Part 5
  events.py                  Event log (last 2,000 decisions) + counters
  traffic.py                 Traffic patterns + virtual merchant threads
data/
  merchants.json             The 6 merchants and their tiers
  policies.json              The table from Part 4.3
templates/index.html         Dashboard page
static/style.css             Styling
static/app.js                Live updates + drawing (the only JS)
bench/
  benchmark.py               8.1: excess over limit
  live.py                    8.2: same test through the real server
  perf.py                    8.3: speed and memory
  results.py                 Each script saves its section of results.json
  results.json               Output of the three
tests/                       pytest tests
requirements.txt             flask, gunicorn, pytest (virtual merchants use Python's own urllib)
render.yaml                  Render deploy: one gunicorn worker
docs/dashboard.jpg           screenshot for the README
pyproject.toml               pytest settings (so tests can import limiter/)
README.md
```

The Node files (`src/`, `bench/benchmark.js`, `test/`, `public/`,
`package.json`) are deleted once the Python translation passes the same tests.
They stay in git history.

### 10.1 How the code is designed (abstract classes)

Rule: **an abstract class where there are several implementations of one idea;
plain functions everywhere else.** An abstract class with only one subclass is
extra code for nothing.

**`RateLimiter` (abstract), with 4 subclasses.** The base class does everything
that is the same for every algorithm, written once:

- the per-merchant state table (`dict`: merchant id → small state object);
- the **lock** that makes read-check-write atomic (Part 7);
- `allow(id, now)` returns a `Decision(allowed, retry_after_ms, remaining)`;
- `inspect(id, now)` returns the internal numbers for the dashboard, working on a
  copy so it never changes real state;
- `evict_idle(now)` deletes merchants whose state is back to "brand new" (full
  bucket, zero counts). Deleting those cannot change any future decision, so
  memory stays bounded at no cost in accuracy.

Each algorithm only fills in four small hooks (this is the *template method*
pattern):

| Hook | Meaning | Fixed Window example |
|---|---|---|
| `_new_state(now)` | State for a merchant seen for the first time | window start, count 0 |
| `_refresh(state, now)` | Bring state up to "now" (roll window, refill tokens) | new window, so count = 0 |
| `_take(state, now)` | Allow and record it (return `None`), or return the ms to wait | count < limit, so count += 1 |
| `_remaining(state, now)` | How many more would be allowed right now | limit - count |

Each state is a `dataclass(slots=True)`: a couple of integers, no per-object
dictionary, so 100,000 merchants stay small.

**`TrafficPattern` (abstract), with 5 subclasses (milestone 3).** The base class
runs the thread loop, sends the HTTP request and handles stop. Each pattern only
answers "how long until the next request, given the last response?"

**Not abstract:** policies, the event log, the decorator. Each has exactly one
implementation. The merchant state `dict` inside `RateLimiter` is the single
place a Redis store would plug in later.

---

## Part 11. Build order (milestones)

The assignment says: algorithm first, then API, then benchmark, then UI.
**Do not start a milestone until the previous one passes its check.**
Commit after each one: the assignment grades the commit history.

**Milestone 1: algorithms in Python. (DONE: 34 tests pass; decisions and retry
times identical to the Node version on 80,688 random requests.)**
Translate the four limiters and `simulate` to Python. Add: a lock in every
`allow()`; `inspect()`, which shows the internal numbers without changing them
(for the dashboard gauges); a separate `capacity` for Token Bucket; removal of
merchants idle for a long time. Translate the existing tests, plus a 50-thread
test.
*Done when:* `pytest` passes, and `python -m bench.benchmark` prints the same
numbers as today's README (10 / 5 / 5 / 5).

**Milestone 2: the API. (DONE: 20 API tests pass; checked with curl on a live server.)**
`merchants.json`, `policies.json`, `policies.py`, the `@rate_limited`
decorator, the three `/v1` routes, the two `/admin` routes.
*Done when:* using `curl`, a free merchant is blocked on the 6th payment with a
`Retry-After` header; an enterprise merchant is not; after changing a policy, the
next request follows the new rule. Tests cover: unknown key gives 401, headers
present, a policy change resets counters.

**Milestone 3: live features. (DONE: 21 new tests; live run: Fixed Window's shadow allowed 10
around one window edge where Sliding Window allowed 5.)**
Event log + `GET /api/events`, traffic patterns + virtual merchant threads,
shadow mode.
*Done when:* while a virtual merchant runs, `curl /api/events` returns new
decisions with shadow answers. A test checks that the boundary attack really
sends on both sides of the window edge.

**Milestone 4: benchmarks. (DONE: simulated and live both show Fixed Window 100% over the
limit, Sliding Window and Token Bucket 0%; Token Bucket served 100% of honest status bursts vs 20%.)**
`benchmark.py`, `live.py`, `perf.py` write `results.json`.
*Done when:* all three print their tables and the headline number is recorded.

**Milestone 5: dashboard. (DONE: checked in a browser; the boundary attack shows 10 allowed for Fixed Window and 5 for the others on the same requests.)**
*Done when:* a boundary attack with shadow mode visibly shows Fixed Window
allowing about 10 inside one 10-second stretch, while Sliding blocks.

**Milestone 6: README, deploy, recording. (README and render.yaml DONE; the start command was
tested under gunicorn. Still to do by hand: deploy on Render and record the backup video.)**
README per the assignment (problem, algorithm choice and why, complexity,
trade-offs, setup, benchmark results, screenshot). Deploy on **Render** (free
tier) with `gunicorn -w 1 --threads 8 app:app`. That is one process, so there is one
set of counters (Part 7). **Not Vercel:** it runs Python as short-lived functions
that forget memory between requests. Record a backup screen video of the demo.

---

## Part 12. The 10-minute expo with 3 speakers

| Time | Speaker | What they do |
|---|---|---|
| 0:00-1:00 | A | **Pitch (STAR).** Situation: a payment gateway serving thousands of shops. Task: stop any shop from flooding the banks behind us without blocking honest bursts. Action: per-plan, per-endpoint limits, each endpoint on the algorithm that fits. Result: "Fixed Window let through 100% over the limit at a window edge; our payments endpoint let through 0." |
| 1:00-4:00 | B | **Live demo.** (1) Chai Corner, steady traffic: all green. (2) Boundary attack on payments with shadow mode: Sliding blocks, Fixed's row shows 10 green. (3) Switch the payments policy to Fixed live: the real breach happens. (4) Upgrade Chai Corner to growth: blocks stop. |
| 4:00-6:00 | C | **Algorithms.** Why each endpoint got its algorithm (Part 4.2), O(1) time and memory, the refill formula, the sliding estimate formula, the lock (Part 7). |
| 6:00-8:00 | A | **Benchmarks.** One slide: excess-over-limit chart + memory table. One tested edge case: the policy-change reset, or Sliding's 9-vs-5 estimate error. |
| 8:00-10:00 | All | **Q&A.** Everyone must be able to answer the 3 interview questions. |

---

## Part 13. What we are deliberately NOT building

- Login, signup, roles (assignment says skip).
- React or any frontend framework / build step.
- A database: JSON files + memory are enough.
- Redis / multiple servers: explained in Part 7, not built.
- **Stretch goal, only if everything else is done:** a "server health" switch
  (healthy / struggling / overloaded) that cuts every limit to 100% / 50% / 20%,
  the way real gateways protect themselves during an outage.
