"""Cost of each algorithm: time per decision and memory per client.
Run: python -m bench.perf"""
import time
import tracemalloc

from bench.results import save
from limiter.simulate import ALGORITHMS

CALLS, CLIENTS = 1_000_000, 10_000
NOW = 1_797_000_000_000  # a real epoch-ms timestamp: small ints like 0 are free in Python and would hide the cost


def ns_per_decision(algorithm):
    limiter, ids = algorithm(5, 10_000), [f"m{i}" for i in range(CLIENTS)]
    start = time.perf_counter_ns()
    for i in range(CALLS):
        limiter.allow(ids[i % CLIENTS], i)  # clients take turns; time moves 1 ms per call
    return (time.perf_counter_ns() - start) / CALLS


def bytes_per_client(algorithm, limit):
    ids = list(range(10**6, 10**6 + CLIENTS))  # made before tracing, so ids are not counted
    tracemalloc.start()
    limiter = algorithm(limit, 3_600_000)
    for cid in ids:
        for _ in range(limit):  # fill every client up to its limit
            limiter.allow(cid, NOW)
    used, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return used / CLIENTS


speed = {name: round(ns_per_decision(cls)) for name, cls in ALGORITHMS.items()}
memory = {f"{name}, limit {limit}": round(bytes_per_client(cls, limit))
          for name, cls in ALGORITHMS.items() for limit in (5, 100)}

print(f"Time per decision ({CALLS:,} decisions over {CLIENTS:,} clients)")
for name, ns in speed.items():
    print(f"  {name:<25}{ns / 1000:>6.2f} µs")
print(f"\nMemory per client ({CLIENTS:,} clients, each filled to its limit)")
for name, b in memory.items():
    print(f"  {name:<35}{b:>7,} bytes")

save("perf", {"calls": CALLS, "clients": CLIENTS, "ns_per_decision": speed, "bytes_per_client": memory})
