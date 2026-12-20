"""Server-Sent Events: push changes to the dashboard only when they happen.

Like an interrupt instead of polling. The thread serving a dashboard sleeps on the
event log's condition variable (no CPU) and wakes only when a decision is recorded,
a setting changes, or a virtual merchant's counts move. Then it sends just what's
new and goes back to sleep.
"""
import json
import time

HEARTBEAT_S = 15.0  # when nothing happens: one tiny comment line, so dead connections get noticed
BATCH_S = 0.1       # after waking, wait this long so a burst arrives as one message (<= 10 per second)


def _message(kind: str, data, event_id=None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {kind}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def stream(gateway, traffic, after_id: int = 0, heartbeat: float = HEARTBEAT_S, batch: float = BATCH_S):
    """Yield SSE messages forever. `after_id` resumes after a reconnect (the browser
    sends the last event id it saw)."""
    yield "retry: 2000\n\n"  # if the connection drops, the browser reconnects after 2 s
    log, last_id, config_sent, runs_sent = None, after_id, None, None
    while True:
        if gateway.events is not log:  # first time, or the demo was reset
            if log is not None:
                yield _message("reset", {})
                last_id = 0
            log = gateway.events
        seen = log.changes  # read before looking, so a change during sending is not missed
        new = log.since(last_id)
        if new:
            last_id = new[-1]["id"]
            yield _message("events", new, event_id=last_id)
        config = {"version": gateway.version, "shadow_mode": gateway.shadow_mode}
        if config != config_sent:
            config_sent = config
            yield _message("config", config)
        runs = traffic.runs()
        if runs != runs_sent:
            runs_sent = runs
            yield _message("runs", runs)
        if len(new) == 1000:  # a big backlog: keep sending without sleeping
            continue
        if not log.wait(seen, heartbeat):
            yield ": ping\n\n"
        else:
            time.sleep(batch)
