"""The required boundary burst again, but through the real Flask server, over real HTTP,
on the real clock. Shadow mode lets all three algorithms judge the very same requests.
Takes about a minute (it waits for window edges). Run: python -m bench.live"""
import logging
import statistics
import threading
import time

from werkzeug.serving import make_server

from app import create_app
from bench.results import save
from limiter.policies import now_ms
from limiter.simulate import peak_in_any_window
from limiter.traffic import BoundaryAttack, http_sender

LIMIT, WINDOW_MS, PER_SIDE, RUNS = 5, 10_000, 25, 5  # 50 requests per run around one edge

logging.getLogger("werkzeug").setLevel(logging.ERROR)  # no line per request
app = create_app()
gateway = app.extensions["gateway"]
server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
send = http_sender(f"http://127.0.0.1:{server.server_port}", "POST", "/v1/payments", "key_chai_corner")

excess = {"sliding_window": [], "fixed_window": [], "token_bucket": []}
for run in range(1, RUNS + 1):
    gateway.set_policy("free", "payments", {"limit": LIMIT, "window_ms": WINDOW_MS})  # fresh counters
    first_id = gateway.events.last_id
    attack = BoundaryAttack(PER_SIDE, WINDOW_MS)
    while attack.sent < 2 * PER_SIDE:
        time.sleep(attack.next_delay_ms(now_ms(), None) / 1000)
        send()
        attack.sent += 1
    events = gateway.events.since(first_id)
    for algorithm, found in excess.items():
        # The enforced algorithm's answer is "allowed"; the others are in "shadow".
        admitted = [e["t"] for e in events if (e["allowed"] if algorithm == e["algorithm"] else e["shadow"][algorithm])]
        found.append(max(0, peak_in_any_window(admitted, WINDOW_MS) - LIMIT))
    print(f"run {run}: {len(events)} requests, excess over limit {({a: f[-1] for a, f in excess.items()})}")
server.shutdown()

median = {algorithm: statistics.median(found) for algorithm, found in excess.items()}
print(f"\nMedian excess over {RUNS} runs (limit {LIMIT} per {WINDOW_MS // 1000} s):")
for algorithm, m in median.items():
    print(f"  {algorithm:<16}{m:>3} ({m * 100 / LIMIT:.0f}% over)")
save("live", {"limit": LIMIT, "window_ms": WINDOW_MS, "requests_per_run": 2 * PER_SIDE,
              "runs": RUNS, "excess_per_run": excess, "median_excess": median})
