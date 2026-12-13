"""Excess over the stated limit, per algorithm, on a simulated clock (same input every run).
Run: python -m bench.benchmark"""
from bench.results import save
from limiter.limiters import FixedWindow, SlidingWindowCounter, TokenBucket
from limiter.simulate import simulate, spread

LIMIT, WINDOW_MS = 5, 10_000

SCENARIOS = {
    # The required test: 60 requests packed around the t=10s boundary
    "Boundary burst: 30 just before + 30 just after t=10s": spread(9_500, 10_000, 30) + spread(10_000, 10_500, 30),
    # Harder tests: where the "fixes" are not perfect
    "Burst at end of window, then steady flood": spread(9_900, 10_000, 20) + spread(10_000, 30_000, 200),
    "Steady flood from t=0 for 60s": spread(0, 60_000, 600),
}

print(f"Limit: {LIMIT} requests per {WINDOW_MS // 1000}s")
scenarios = {}
for title, times in SCENARIOS.items():
    rows = scenarios[title] = simulate(times, LIMIT, WINDOW_MS)
    print(f"\n{title} ({len(times)} requests)")
    print(f"{'':<25}{'admitted':>10}{'peak in any 10s':>17}{'excess':>8}{'excess %':>10}")
    for r in rows:
        print(f"{r['name']:<25}{r['admitted']:>10}{r['peak']:>17}{r['excess']:>8}{r['excess_pct']:>9.0f}%")

# Why the status endpoint uses Token Bucket: honest bursts.
# A checkout page checks 5 payments at once, every 10 s, for a minute: 0.5 checks per
# second on average, under the 1-per-second rate. Which limiter serves these customers?
bursts = [start + i for start in range(0, 60_000, 10_000) for i in range(5)]
limiters = {
    "Fixed Window, 1 per 1 s": FixedWindow(1, 1000),
    "Sliding Window, 1 per 1 s": SlidingWindowCounter(1, 1000),
    "Token Bucket, 1 per 1 s, burst 5": TokenBucket(1, 1000, capacity=5),
}
served = {name: sum(lim.allow("checkout", t).allowed for t in bursts) for name, lim in limiters.items()}
print(f"\nStatus checks: bursts of 5 every 10 s ({len(bursts)} honest requests)")
for name, n in served.items():
    print(f"{name:<35}served {n:>3} ({n * 100 // len(bursts)}%)")

save("simulated", {"limit": LIMIT, "window_ms": WINDOW_MS, "scenarios": scenarios,
                   "status_bursts": {"requests": len(bursts), "served": served}})
