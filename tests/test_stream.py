"""The push stream: the dashboard is told about changes instead of asking every 300 ms."""
import json
import threading
import time
from pathlib import Path

from app import MAX_STREAMS, create_app
from limiter.policies import Gateway
from limiter.stream import stream
from limiter.traffic import Traffic

DATA = Path(__file__).parent.parent / "data"


def parse(chunk):
    """One SSE message -> (kind, data). Comments (": ping") -> ("ping", None)."""
    if chunk.startswith(":"):
        return "ping", None
    fields = dict(line.split(": ", 1) for line in chunk.strip().splitlines())
    return fields.get("event"), json.loads(fields["data"]) if "data" in fields else None


def setup(heartbeat=5.0):
    gateway = Gateway.from_dir(DATA)
    traffic = Traffic(on_change=lambda: gateway.events.poke())
    messages = stream(gateway, traffic, heartbeat=heartbeat, batch=0)
    assert next(messages).startswith("retry:")
    first = [parse(next(messages)), parse(next(messages))]  # the current config and runs
    assert [kind for kind, _ in first] == ["config", "runs"]
    return gateway, traffic, messages


def later(seconds, action):
    threading.Timer(seconds, action).start()


def timed_next(messages):
    start = time.monotonic()
    kind, data = parse(next(messages))
    return kind, data, time.monotonic() - start


def test_an_idle_stream_sends_nothing_but_a_rare_heartbeat():
    _, _, messages = setup(heartbeat=0.3)
    kind, _, waited = timed_next(messages)
    assert kind == "ping" and waited >= 0.25  # it slept the whole time; nothing to send


def test_a_decision_wakes_the_stream_at_once_like_an_interrupt():
    gateway, _, messages = setup(heartbeat=30)
    merchant = gateway.merchant("key_chai_corner")
    later(0.2, lambda: gateway.decide(merchant, "payments"))
    kind, events, waited = timed_next(messages)
    assert kind == "events" and events[0]["merchant"] == "chai_corner"
    assert waited < 2  # woken by the decision, not by the 30 s heartbeat


def test_a_setting_change_pushes_the_new_config_version():
    gateway, _, messages = setup(heartbeat=30)
    later(0.1, lambda: gateway.set_tier("chai_corner", "growth"))
    kind, config, waited = timed_next(messages)
    assert kind == "config" and config["version"] == gateway.version and waited < 2


def test_virtual_merchant_changes_are_pushed():
    _, traffic, messages = setup(heartbeat=30)
    merchant = {"id": "chai_corner", "api_key": "key_chai_corner"}
    later(0.1, lambda: traffic.start("http://127.0.0.1:9", merchant, "payments", "steady", 1, 60_000))
    kind, runs, _ = timed_next(messages)
    traffic.stop()
    assert kind == "runs" and runs[0]["merchant"] == "chai_corner"


def test_reset_tells_the_dashboard_to_start_over():
    gateway, _, messages = setup(heartbeat=30)
    later(0.1, gateway.reset)
    assert parse(next(messages))[0] == "reset"
    gateway.decide(gateway.merchant("key_chai_corner"), "payments")
    kinds = {}
    while "events" not in kinds:
        kind, data = parse(next(messages))
        kinds[kind] = data
    assert kinds["events"][0]["id"] == 1  # the new log's ids start again


def test_a_reconnect_resumes_after_the_last_event_seen():
    gateway = Gateway.from_dir(DATA)
    merchant = gateway.merchant("key_chai_corner")
    for _ in range(3):
        gateway.decide(merchant, "payments")
    messages = stream(gateway, Traffic(), after_id=2, heartbeat=5, batch=0)
    next(messages)  # retry line
    kind, events = parse(next(messages))
    assert kind == "events" and [e["id"] for e in events] == [3]


def test_stream_endpoint_speaks_sse_and_caps_open_dashboards():
    client = create_app().test_client()
    opened = [client.get("/api/stream", buffered=False) for _ in range(MAX_STREAMS)]
    assert all(r.status_code == 200 and r.mimetype == "text/event-stream" for r in opened)
    assert client.get("/api/stream", buffered=False).status_code == 503  # one too many
    opened.pop().close()  # a dashboard closes: its slot is freed
    again = client.get("/api/stream", buffered=False)
    assert again.status_code == 200
    for r in opened + [again]:
        r.close()
