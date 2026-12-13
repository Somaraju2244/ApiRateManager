from collections import deque
from itertools import islice
from threading import Lock


class EventLog:
    """The last `size` decisions. Each gets the next id, so the dashboard can ask
    "what happened after id N?" and receive only the new ones."""

    def __init__(self, size: int = 2000):
        self._events = deque(maxlen=size)  # the oldest falls off automatically
        self._lock = Lock()
        self.last_id = 0

    def record(self, **event) -> dict:
        with self._lock:
            self.last_id += 1
            event["id"] = self.last_id
            self._events.append(event)
        return event

    def since(self, after_id: int, limit: int = 1000) -> list[dict]:
        with self._lock:
            if not self._events:
                return []
            if after_id > self.last_id:  # the server restarted and ids began again: send all
                after_id = 0
            # Ids are consecutive, so the position of id N is N - first id: no search needed.
            start = max(0, after_id - self._events[0]["id"] + 1)
            return list(islice(self._events, start, start + limit))
