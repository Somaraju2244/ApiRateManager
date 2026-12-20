from collections import deque
from itertools import islice
from threading import Condition, Lock


class EventLog:
    """The last `size` decisions. Each gets the next id, so a reader can ask
    "what happened after id N?" and receive only the new ones.

    Readers that want to be told about changes, like an interrupt instead of asking
    again and again, sleep in wait() and are woken by record() or poke()."""

    def __init__(self, size: int = 2000):
        self._events = deque(maxlen=size)  # the oldest falls off automatically
        self._lock = Lock()
        self._changed = Condition(self._lock)
        self.last_id = 0
        self.changes = 0  # goes up on every new event and every poke()

    def record(self, **event) -> dict:
        with self._lock:
            self.last_id += 1
            event["id"] = self.last_id
            self._events.append(event)
            self.changes += 1
            self._changed.notify_all()
        return event

    def poke(self):
        """Something other than a decision changed (a setting, a virtual merchant): wake readers."""
        with self._lock:
            self.changes += 1
            self._changed.notify_all()

    def wait(self, seen: int, timeout: float) -> bool:
        """Sleep until `changes` moves past `seen`, or `timeout` seconds pass.
        Uses no CPU while asleep. Returns True if something changed."""
        with self._lock:
            return self._changed.wait_for(lambda: self.changes != seen, timeout)

    def since(self, after_id: int, limit: int = 1000) -> list[dict]:
        with self._lock:
            if not self._events:
                return []
            if after_id > self.last_id:  # the server restarted and ids began again: send all
                after_id = 0
            # Ids are consecutive, so the position of id N is N - first id: no search needed.
            start = max(0, after_id - self._events[0]["id"] + 1)
            return list(islice(self._events, start, start + limit))
