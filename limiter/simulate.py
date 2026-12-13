"""Replay timestamps through every algorithm and measure the worst window."""
from .limiters import FixedWindow, SlidingWindowCounter, SlidingWindowLog, TokenBucket

ALGORITHMS = {
    "Fixed Window": FixedWindow,
    "Sliding Window Counter": SlidingWindowCounter,
    "Token Bucket": TokenBucket,
    "Sliding Log (reference)": SlidingWindowLog,
}


def peak_in_any_window(times, window_ms):
    """Most timestamps inside any interval (t - window_ms, t]. Sorted input, two pointers: O(n)."""
    peak = lo = 0
    for hi, t in enumerate(times):
        while times[lo] <= t - window_ms:
            lo += 1
        peak = max(peak, hi - lo + 1)
    return peak


def simulate(timestamps, limit, window_ms):
    rows = []
    for name, algorithm in ALGORITHMS.items():
        limiter = algorithm(limit, window_ms)
        admitted = [t for t in timestamps if limiter.allow("merchant", t).allowed]
        peak = peak_in_any_window(admitted, window_ms)
        excess = max(0, peak - limit)
        rows.append({"name": name, "admitted": len(admitted), "peak": peak,
                     "excess": excess, "excess_pct": excess * 100 / limit})
    return rows


def spread(start, end, count):
    """`count` timestamps evenly spread over [start, end)."""
    return [start + i * (end - start) // count for i in range(count)]
