"""Excess over the stated limit, per algorithm. Run: python -m bench.benchmark"""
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
for title, times in SCENARIOS.items():
    print(f"\n{title} ({len(times)} requests)")
    print(f"{'':<25}{'admitted':>10}{'peak in any 10s':>17}{'excess':>8}{'excess %':>10}")
    for r in simulate(times, LIMIT, WINDOW_MS):
        print(f"{r['name']:<25}{r['admitted']:>10}{r['peak']:>17}{r['excess']:>8}{r['excess_pct']:>9.0f}%")
