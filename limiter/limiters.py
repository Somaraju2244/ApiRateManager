"""Rate-limiting algorithms behind one abstract base class.

Every limiter answers allow(client_id, now_ms) -> Decision.
Time is passed in as integer milliseconds, so tests and benchmarks never sleep,
and all maths stays in integers: no floating-point drift.
"""
from abc import ABC, abstractmethod
from collections import deque
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from threading import Lock
from typing import NamedTuple


class Decision(NamedTuple):
    allowed: bool
    retry_after_ms: int  # 0 when allowed
    remaining: int       # requests that would still be allowed right now


def _require_positive_ints(**values):
    for name, value in values.items():
        if type(value) is not int or value <= 0:  # not isinstance: True would pass as 1
            raise ValueError(f"{name} must be a positive integer, got {value!r}")


class RateLimiter(ABC):
    """Template method: this class owns per-client state, locking and the public API.
    Each algorithm only implements the four hooks at the bottom."""

    def __init__(self, limit: int, window_ms: int):
        _require_positive_ints(limit=limit, window_ms=window_ms)
        self.limit, self.window_ms = limit, window_ms
        self._clients = {}  # client id -> state. The one place a shared store (Redis) would plug in.
        self._lock = Lock()
        self._latest = 0  # latest time seen; time never moves backwards inside a limiter

    def _advance(self, now):  # call with the lock held
        # Threads read the clock before taking the lock, so a request can arrive stamped
        # a moment "in the past". Treat it as the latest time: going back across a window
        # edge would reset the counters and let extra requests through.
        self._latest = max(self._latest, now)
        return self._latest

    def allow(self, client_id, now: int) -> Decision:
        # Flask serves requests on several threads. Read, check and write must be one
        # step, or two simultaneous requests can both see "4 < 5" and both get through.
        with self._lock:
            now = self._advance(now)
            state = self._clients.get(client_id)
            if state is None:
                state = self._clients[client_id] = self._new_state(now)
            self._refresh(state, now)
            wait = self._take(state, now)
            return Decision(wait is None, wait or 0, self._remaining(state, now))

    def inspect(self, client_id, now: int) -> dict:
        """Internal numbers for the dashboard. Works on a copy, so it never changes real state."""
        with self._lock:
            now = max(now, self._latest)  # same rule as allow(), without moving the clock
            state = deepcopy(self._clients.get(client_id) or self._new_state(now))
        self._refresh(state, now)
        return {**asdict(state), "remaining": self._remaining(state, now)}

    def evict_idle(self, now: int) -> int:
        """Forget clients whose state is back to brand new (zero counts, full bucket).
        A forgotten client starts fresh, which is exactly its current state, so no
        future decision changes. Returns how many were forgotten."""
        with self._lock:
            now = self._advance(now)
            idle = [cid for cid, state in self._clients.items() if self._is_fresh(state, now)]
            for cid in idle:
                del self._clients[cid]
        return len(idle)

    def _is_fresh(self, state, now):
        self._refresh(state, now)
        return state == self._new_state(now)

    def _window_start(self, now):
        return now - now % self.window_ms  # windows are aligned: [0, W), [W, 2W), ...

    @abstractmethod
    def _new_state(self, now):
        """State for a client seen for the first time."""

    @abstractmethod
    def _refresh(self, state, now):
        """Bring state up to `now`: roll the window over, or refill tokens."""

    @abstractmethod
    def _take(self, state, now):
        """If allowed, record the request and return None. Otherwise return ms to wait."""

    @abstractmethod
    def _remaining(self, state, now) -> int:
        """How many more requests would be allowed at `now`."""


# --- Fixed Window: one counter per aligned window. O(1) time and space. ---------------

@dataclass(slots=True)
class _Window:
    start: int
    count: int = 0


class FixedWindow(RateLimiter):
    """Flaw: admits up to 2x the limit across a window edge."""

    def _new_state(self, now):
        return _Window(self._window_start(now))

    def _refresh(self, s, now):
        start = self._window_start(now)
        if s.start != start:
            s.start, s.count = start, 0

    def _take(self, s, now):
        if s.count < self.limit:
            s.count += 1
            return None
        return s.start + self.window_ms - now  # wait for the next window

    def _remaining(self, s, now):
        return self.limit - s.count


# --- Sliding Window Counter: two counters, weighted estimate. O(1) time and space. ----

@dataclass(slots=True)
class _TwoWindows:
    start: int
    prev: int = 0
    curr: int = 0


class SlidingWindowCounter(RateLimiter):
    """estimate = prev * (W - elapsed) / W + curr, assuming prev's requests were evenly
    spread. Everything below is multiplied through by W to stay in integers."""

    def _new_state(self, now):
        return _TwoWindows(self._window_start(now))

    def _refresh(self, s, now):
        start = self._window_start(now)
        if s.start != start:
            # The old window only counts as "previous" if it is the one right before.
            s.prev = s.curr if start - s.start == self.window_ms else 0
            s.start, s.curr = start, 0

    def _used(self, s, now):  # estimate * W
        return s.prev * (self.window_ms - (now - s.start)) + s.curr * self.window_ms

    def _take(self, s, now):
        W, elapsed = self.window_ms, now - s.start
        if self._used(s, now) + W <= self.limit * W:  # estimate + 1 <= limit
            s.curr += 1
            return None
        room = self.limit - s.curr - 1
        if room >= 0:  # prev's weight must decay until one more fits (prev > 0 here)
            return W - room * W // s.prev - elapsed
        return W - elapsed + -(-W // self.limit)  # this window is full: wait into the next

    def _remaining(self, s, now):
        return max(0, (self.limit * self.window_ms - self._used(s, now)) // self.window_ms)


# --- Token Bucket: lazy refill, no timer. O(1) time and space. ------------------------

@dataclass(slots=True)
class _Bucket:
    credits: int
    last: int


class TokenBucket(RateLimiter):
    """Refills `limit` tokens per `window_ms`, holds at most `capacity` (default `limit`).
    Integer "credits": 1 token = window_ms credits, refill = limit credits per ms."""

    def __init__(self, limit: int, window_ms: int, capacity: int | None = None):
        super().__init__(limit, window_ms)
        self.capacity = limit if capacity is None else capacity
        _require_positive_ints(capacity=self.capacity)
        self._full = self.capacity * window_ms

    def _new_state(self, now):
        return _Bucket(self._full, now)

    def _refresh(self, s, now):
        # Lazy refill: add whatever accrued since the last request, capped at full.
        s.credits = min(self._full, s.credits + max(0, now - s.last) * self.limit)
        s.last = max(s.last, now)

    def _take(self, s, now):
        if s.credits >= self.window_ms:
            s.credits -= self.window_ms
            return None
        return -(-(self.window_ms - s.credits) // self.limit)  # ceil: time to earn one token

    def _remaining(self, s, now):
        return s.credits // self.window_ms


# --- Sliding Log: exact reference for benchmarks. O(limit) space per client. ----------

@dataclass(slots=True)
class _Log:
    times: deque = field(default_factory=deque)


class SlidingWindowLog(RateLimiter):
    def _new_state(self, now):
        return _Log()

    def _refresh(self, s, now):
        while s.times and s.times[0] <= now - self.window_ms:
            s.times.popleft()

    def _take(self, s, now):
        if len(s.times) < self.limit:
            s.times.append(now)
            return None
        return s.times[0] + self.window_ms - now  # wait for the oldest to leave the window

    def _remaining(self, s, now):
        return self.limit - len(s.times)
