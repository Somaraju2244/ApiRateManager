"""Virtual merchants: background threads that send real HTTP requests to this server,
through the real rate limiter. Nothing is simulated."""
import itertools
from abc import ABC, abstractmethod
from http.client import HTTPException
from threading import Event, Lock, Thread
from typing import NamedTuple
from urllib import error, request as http

from .limiters import require_positive_ints
from .policies import UnknownName, now_ms

MAX_RUNS = 10       # each run is a thread sending real requests; keep the laptop alive
MAX_COUNT = 100     # requests per burst or per interval, for the same reason
MIN_GAP_MS = 10     # steady traffic never sends faster than 100 requests per second
ENDPOINT_REQUESTS = {
    "payments": ("POST", "/v1/payments"),
    "status": ("GET", "/v1/payments/pay_demo"),
    "reports": ("POST", "/v1/reports"),
}


class Reply(NamedTuple):
    status: int               # 0 means the server could not be reached
    retry_after_ms: int = 0


class TrafficPattern(ABC):
    """Template method: this class runs the loop, sends, and stops.
    Each pattern only answers "how long until the next request?"."""

    defaults = (1, 1000)  # (count, interval_ms) used when the caller gives none

    def __init__(self, count: int, interval_ms: int):
        require_positive_ints(count=count, interval_ms=interval_ms)
        self.count, self.interval_ms = count, interval_ms  # max requests, and the time they refer to
        self.sent = self.blocked = 0  # blocked: replies that were 429
        self._stop = Event()

    @abstractmethod
    def next_delay_ms(self, now: int, last: Reply | None) -> int:
        """Milliseconds to wait before the next request. `last` is the previous reply (None at first)."""

    def run(self, send, clock=now_ms, on_reply=lambda: None):
        last = None
        # Event.wait doubles as an interruptible sleep: stop() wakes it up at once.
        while not self._stop.wait(max(0, self.next_delay_ms(clock(), last)) / 1000):
            last = send()
            self.sent += 1
            self.blocked += last.status == 429
            on_reply()  # the counts changed: let watchers know, instead of them asking

    def stop(self):
        self._stop.set()


class Steady(TrafficPattern):
    """`count` requests evenly spread over each `interval_ms`."""
    defaults = (4, 10_000)

    def next_delay_ms(self, now, last):
        return max(MIN_GAP_MS, self.interval_ms // self.count)


class Burst(TrafficPattern):
    """`count` requests back to back, then quiet for one `interval_ms`."""
    defaults = (8, 5_000)

    def next_delay_ms(self, now, last):
        return self.interval_ms if self.sent and self.sent % self.count == 0 else 0


class BoundaryAttack(TrafficPattern):
    """`count` requests just before a window edge and `count` just after it, then a rest
    of one full window so both windows of the next attack start empty.
    The `interval_ms` is the window being attacked: windows start at multiples of their
    length, so the edges are predictable."""
    defaults = (8, 10_000)

    def __init__(self, count, interval_ms):
        super().__init__(count, interval_ms)
        self._edge = 0

    def next_delay_ms(self, now, last):
        step = self.sent % (2 * self.count)
        if step == 0:  # new attack: aim `lead` ms before the next edge that is far enough away
            lead = min(500, self.interval_ms // 4)
            edge = (now // self.interval_ms + 1) * self.interval_ms
            if edge - lead <= now:
                edge += self.interval_ms
            if self._edge:  # skip the window the last "after" burst used
                edge = max(edge, self._edge + 2 * self.interval_ms)
            self._edge = edge
            return self._edge - lead - now
        if step == self.count:  # second burst: just after the same edge
            return max(0, self._edge + 20 - now)
        return 0


class PoliteRetry(Steady):
    """Steady traffic; after a 429 it waits exactly what Retry-After says."""
    defaults = (10, 10_000)

    def next_delay_ms(self, now, last):
        if last and last.status == 429:
            return max(MIN_GAP_MS, last.retry_after_ms)  # no Retry-After header must not mean "spin"
        return super().next_delay_ms(now, last)


class RetryStorm(Steady):
    """Steady traffic; after a 429 it ignores Retry-After and retries every 100 ms."""
    defaults = (10, 10_000)
    RETRY_MS = 100

    def next_delay_ms(self, now, last):
        return self.RETRY_MS if last and last.status == 429 else super().next_delay_ms(now, last)


PATTERNS = {"steady": Steady, "burst": Burst, "boundary_attack": BoundaryAttack,
            "polite_retry": PoliteRetry, "retry_storm": RetryStorm}


# Never use a proxy: an http_proxy setting (common on campus networks) would otherwise
# send our requests to 127.0.0.1 through the proxy, and they would never arrive.
_direct = http.build_opener(http.ProxyHandler({}))


def _retry_after_ms(header) -> int:
    return int(header) * 1000 if header and header.isdigit() else 0  # seconds; ignore HTTP dates


def http_sender(base_url, method, path, api_key):
    def send() -> Reply:
        req = http.Request(base_url + path, method=method, headers={"X-Api-Key": api_key},
                           data=b"" if method == "POST" else None)
        try:
            with _direct.open(req, timeout=5) as response:
                return Reply(response.status)
        except error.HTTPError as e:  # 4xx / 5xx: still a real reply
            e.close()
            return Reply(e.code, _retry_after_ms(e.headers.get("Retry-After")))
        except (OSError, HTTPException):  # unreachable, or not a valid HTTP reply
            return Reply(0)
    return send


class Traffic:
    """Starts, lists and stops virtual merchants."""

    def __init__(self, on_change=lambda: None):
        self._runs = {}  # run id -> (info, pattern)
        self._ids = itertools.count(1)
        self._lock = Lock()
        self._on_change = on_change  # called when a run starts, stops, or its counts move

    def start(self, base_url, merchant, endpoint, pattern, count=None, interval_ms=None, clock=now_ms) -> dict:
        if not isinstance(endpoint, str) or endpoint not in ENDPOINT_REQUESTS:
            raise UnknownName(f"no endpoint {endpoint!r}")
        if not isinstance(pattern, str) or pattern not in PATTERNS:
            raise ValueError(f"unknown pattern {pattern!r}, use one of {sorted(PATTERNS)}")
        cls = PATTERNS[pattern]
        p = cls(cls.defaults[0] if count is None else count, cls.defaults[1] if interval_ms is None else interval_ms)
        if p.count > MAX_COUNT:
            raise ValueError(f"count must be at most {MAX_COUNT}")
        send = http_sender(base_url, *ENDPOINT_REQUESTS[endpoint], merchant["api_key"])
        with self._lock:
            if len(self._runs) >= MAX_RUNS:
                raise ValueError(f"at most {MAX_RUNS} virtual merchants at once")
            info = {"id": next(self._ids), "merchant": merchant["id"], "endpoint": endpoint,
                    "pattern": pattern, "count": p.count, "interval_ms": p.interval_ms}
            self._runs[info["id"]] = (info, p)
        Thread(target=p.run, args=(send, clock, self._on_change), daemon=True).start()
        self._on_change()
        return info

    def stop(self, run_id=None) -> int:
        with self._lock:
            if run_id is not None and run_id not in self._runs:
                raise UnknownName(f"no traffic run {run_id}")
            ids = list(self._runs) if run_id is None else [run_id]
            for i in ids:
                self._runs.pop(i)[1].stop()
        self._on_change()
        return len(ids)

    def runs(self) -> list[dict]:
        with self._lock:
            return [{**info, "sent": p.sent, "blocked": p.blocked} for info, p in self._runs.values()]
