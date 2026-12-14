import http.server
import json
import threading
import time
import urllib.request

import pytest
from werkzeug.serving import make_server

from app import create_app
from limiter.events import EventLog
from limiter.traffic import (ENDPOINT_REQUESTS, MAX_COUNT, MAX_RUNS, MIN_GAP_MS, BoundaryAttack, Burst,
                             PoliteRetry, Reply, RetryStorm, Steady, http_sender)

FREE = {"X-Api-Key": "key_chai_corner"}
EDGE = 60_010_000  # a 10 s window edge


class Clock:
    now = EDGE - 400

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def client(clock):
    return create_app(clock=clock).test_client()


# --- Event log -------------------------------------------------------------------------------

def test_event_log_returns_only_newer_events_and_keeps_the_last_n():
    log = EventLog(size=3)
    for i in range(5):
        log.record(n=i)
    assert [e["n"] for e in log.since(0)] == [2, 3, 4]  # the oldest two fell off
    assert [e["id"] for e in log.since(4)] == [5]
    assert log.since(5) == []
    assert len(log.since(99)) == 3  # ids from before a restart: send everything


# --- Shadow mode: every algorithm judges the same live requests -----------------------------

def test_boundary_burst_events_show_fixed_window_would_have_let_it_through(client, clock):
    for _ in range(5):
        client.post("/v1/payments", headers=FREE)  # 400 ms before the edge
    clock.now = EDGE + 100
    for _ in range(5):
        client.post("/v1/payments", headers=FREE)  # 100 ms after it
    events = client.get("/api/events").json["events"]
    before, after = events[:5], events[5:]
    assert all(e["allowed"] and e["shadow"]["fixed_window"] for e in before)
    assert not any(e["allowed"] for e in after)                    # sliding window (enforced) blocks
    assert all(e["shadow"]["fixed_window"] for e in after)         # fixed window would allow all 5
    assert not any(e["shadow"]["token_bucket"] for e in after)     # token bucket blocks too
    assert after[0]["algorithm"] == "sliding_window" and after[0]["merchant"] == "chai_corner"


def test_events_endpoint_returns_only_new_events(client):
    client.post("/v1/payments", headers=FREE)
    first = client.get("/api/events").json["events"]
    client.post("/v1/payments", headers=FREE)
    newer = client.get(f"/api/events?after={first[-1]['id']}").json["events"]
    assert [e["id"] for e in newer] == [first[-1]["id"] + 1]


def test_shadow_mode_can_be_switched_off(client):
    assert client.put("/admin/shadow", json={"enabled": False}).json == {"enabled": False}
    client.post("/v1/payments", headers=FREE)
    assert client.get("/api/events").json["events"][-1]["shadow"] == {}
    assert client.put("/admin/shadow", json={"enabled": "yes"}).status_code == 400


def test_inspect_shows_every_algorithm_without_changing_anything(client):
    for _ in range(3):
        client.post("/v1/payments", headers=FREE)
    seen = client.get("/api/inspect/chai_corner/payments").json
    assert seen["policy"]["algorithm"] == "sliding_window"
    assert seen["state"]["sliding_window"]["curr"] == 3
    assert seen["state"]["fixed_window"]["count"] == 3
    assert seen["state"]["token_bucket"]["remaining"] == 2
    assert client.get("/api/inspect/chai_corner/payments").json == seen
    assert client.get("/api/inspect/nobody/payments").status_code == 404


# --- Traffic patterns: two variables, count and interval_ms ---------------------------------------

def delays(pattern, replies, now=0):
    out = []
    for reply in replies:
        out.append(pattern.next_delay_ms(now, reply))
        pattern.sent += 1
    return out


def test_steady_and_burst_timing():
    assert delays(Steady(4, 10_000), [None] * 3) == [2500] * 3
    assert delays(Burst(3, 5000), [None] * 7) == [0, 0, 0, 5000, 0, 0, 5000]


def test_polite_retry_waits_retry_after_and_retry_storm_does_not():
    blocked = Reply(429, 7000)
    assert delays(PoliteRetry(10, 10_000), [None, blocked]) == [1000, 7000]
    assert delays(RetryStorm(10, 10_000), [None, blocked]) == [1000, 100]


def test_boundary_attack_sends_on_both_sides_of_the_window_edge():
    attack, now, sent_at = BoundaryAttack(5, 10_000), 12_345, []
    for _ in range(11):
        now += attack.next_delay_ms(now, None)
        sent_at.append(now)
        attack.sent += 1
        now += 3  # each request takes 3 ms
    assert all(19_500 <= t < 20_000 for t in sent_at[:5])   # just before the edge at 20 s
    assert all(20_000 <= t < 20_100 for t in sent_at[5:10])  # just after it
    assert sent_at[10] == 39_500  # next attack skips a window: before the 40 s edge, not 30 s


def test_patterns_never_spin_or_flood():
    assert PoliteRetry(10, 10_000).next_delay_ms(0, Reply(429, 0)) == MIN_GAP_MS  # 429 without Retry-After
    assert Steady(50, 20).next_delay_ms(0, None) == MIN_GAP_MS                    # 50 per 20 ms


@pytest.fixture
def odd_server():
    """A server that answers in ways ours never does."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/ok":
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/date":
                self.send_response(429)
                self.send_header("Retry-After", "Wed, 21 Oct 2026 07:28:00 GMT")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.wfile.write(b"not http at all\r\n\r\n")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_odd_replies_never_crash_a_virtual_merchant(odd_server):
    assert http_sender(odd_server, "GET", "/date", "k")() == Reply(429, 0)  # HTTP-date Retry-After
    assert http_sender(odd_server, "GET", "/bad", "k")() == Reply(0)        # not a valid reply
    assert http_sender("http://127.0.0.1:9", "GET", "/", "k")() == Reply(0)  # nothing listening


def test_virtual_merchants_ignore_proxy_settings(odd_server, monkeypatch):
    # What an http_proxy setting does at startup: urllib's default opener routes every
    # request, even to 127.0.0.1, through the proxy. Here: a dead one, as on some campus networks.
    dead = urllib.request.build_opener(urllib.request.ProxyHandler({"http": "http://10.255.255.1:9"}))
    monkeypatch.setattr(urllib.request, "_opener", dead)
    assert http_sender(odd_server, "GET", "/ok", "k")() == Reply(200)


@pytest.mark.parametrize("cls", [Steady, Burst, BoundaryAttack, PoliteRetry, RetryStorm])
def test_patterns_reject_bad_numbers(cls):
    for count, interval in [(0, 1000), (5, 0), (True, 1000), (5, "1000")]:
        with pytest.raises(ValueError):
            cls(count, interval)


# --- Traffic API ------------------------------------------------------------------------------------

def test_every_rate_limited_endpoint_can_get_traffic(client):
    assert set(ENDPOINT_REQUESTS) == {p["endpoint"] for p in client.get("/admin/policies").json}


@pytest.mark.parametrize("body, code", [
    ({"merchant": "nobody", "endpoint": "payments", "pattern": "steady"}, 404),
    ({"merchant": "chai_corner", "endpoint": "refunds", "pattern": "steady"}, 404),
    ({"merchant": "chai_corner", "endpoint": "payments", "pattern": "flood"}, 400),
    ({"merchant": "chai_corner", "endpoint": "payments", "pattern": "steady", "count": 0}, 400),
    ({"merchant": "chai_corner", "endpoint": "payments", "pattern": "burst", "count": MAX_COUNT + 1}, 400),
    ({"merchant": ["x"], "endpoint": "payments", "pattern": "steady"}, 404),
])
def test_bad_traffic_requests_are_rejected(client, body, code):
    assert client.post("/api/traffic", json=body).status_code == code
    assert client.get("/api/traffic").json["runs"] == []


def test_traffic_runs_are_capped_listed_and_stopped(client):
    slow = {"merchant": "chai_corner", "endpoint": "payments", "pattern": "steady", "count": 1, "interval_ms": 60_000}
    ids = [client.post("/api/traffic", json=slow).json["id"] for _ in range(MAX_RUNS)]
    assert client.post("/api/traffic", json=slow).status_code == 400
    assert [r["id"] for r in client.get("/api/traffic").json["runs"]] == ids
    assert client.delete(f"/api/traffic/{ids[0]}").json == {"stopped": 1}
    assert client.delete(f"/api/traffic/{ids[0]}").status_code == 404
    assert client.delete("/api/traffic").json == {"stopped": MAX_RUNS - 1}


# --- End to end: a virtual merchant sends real HTTP requests to a real server ---------------------

def test_virtual_merchant_sends_real_requests_through_the_limiter(monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    app = create_app()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        c = app.test_client()
        c.put("/admin/policies/free/payments", json={"limit": 3})
        # test_client reports port 80, so start the run over real HTTP to get the real port
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/traffic", method="POST",
            data=json.dumps({"merchant": "chai_corner", "endpoint": "payments", "pattern": "steady",
                             "count": 1, "interval_ms": 20}).encode())
        urllib.request.urlopen(req)
        deadline = time.time() + 5
        while len(c.get("/api/events").json["events"]) < 8 and time.time() < deadline:
            time.sleep(0.05)
        run = c.get("/api/traffic").json["runs"][0]
        # The runner counts its own 429s (read while it runs, so allow one in flight).
        assert run["sent"] >= 8 and run["sent"] - 4 <= run["blocked"] <= run["sent"] - 3
        c.delete("/api/traffic")
        events = c.get("/api/events").json["events"]
        assert len(events) >= 8
        assert sum(e["allowed"] for e in events) == 3  # limit 3 per 10 s, the rest blocked
        assert all(e["merchant"] == "chai_corner" and e["shadow"] for e in events)
    finally:
        server.shutdown()


# --- Dashboard ---------------------------------------------------------------------------------------

def test_dashboard_page_and_its_files_are_served(client):
    page = client.get("/")
    assert page.status_code == 200 and b"ApiRateManager" in page.data
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def test_benchmark_endpoint_runs_the_required_boundary_burst(client):
    result = client.get("/api/benchmark").json["boundary"]
    by_name = {r["name"]: r for r in result["rows"]}
    assert result["requests"] >= 50
    assert by_name["Fixed Window"]["excess_pct"] == 100
    assert by_name["Sliding Window Counter"]["excess"] == by_name["Token Bucket"]["excess"] == 0


def test_traffic_listing_tells_the_dashboard_every_pattern_and_endpoint(client):
    listing = client.get("/api/traffic").json
    assert set(listing["patterns"]) == {"steady", "burst", "boundary_attack", "polite_retry", "retry_storm"}
    assert listing["endpoints"]["payments"] == ["POST", "/v1/payments"]


# --- Expo: reset before a demo, and the one slide ---------------------------------------------

def test_reset_restores_policies_and_tiers_stops_traffic_and_clears_counters(client):
    before = client.get("/admin/policies").json
    for _ in range(6):
        client.post("/v1/payments", headers=FREE)
    client.put("/admin/policies/free/payments", json={"algorithm": "fixed_window", "limit": 1})
    client.put("/admin/merchants/chai_corner", json={"tier": "growth"})
    client.put("/admin/shadow", json={"enabled": False})
    client.post("/api/traffic", json={"merchant": "chai_corner", "endpoint": "payments",
                                      "pattern": "steady", "count": 1, "interval_ms": 60_000})

    assert client.post("/admin/reset").json == {"reset": True, "stopped_runs": 1}
    assert client.get("/admin/policies").json == before
    assert next(m for m in client.get("/admin/merchants").json if m["id"] == "chai_corner")["tier"] == "free"
    assert client.get("/api/traffic").json["runs"] == []
    assert client.get("/api/events").json == {"events": [], "shadow_mode": True}
    assert all(client.post("/v1/payments", headers=FREE).status_code == 200 for _ in range(5))


def test_slide_shows_the_measured_headline(client):
    page = client.get("/slide")
    assert page.status_code == 200
    assert b"100%" in page.data and b"Fixed Window" in page.data and b"O(1) time" in page.data
