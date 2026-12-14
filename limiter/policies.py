"""Who is calling (merchants) and which limiter applies to them (policies).

Rule: the endpoint picks the algorithm, the merchant's tier picks the numbers.
"""
import json
import time
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import NamedTuple

from .events import EventLog
from .limiters import Decision, FixedWindow, RateLimiter, SlidingWindowCounter, TokenBucket

ALGORITHMS = {"fixed_window": FixedWindow, "sliding_window": SlidingWindowCounter, "token_bucket": TokenBucket}


_EPOCH_OFFSET_NS = time.time_ns() - time.monotonic_ns()


def now_ms() -> int:
    # Monotonic: never jumps back when the system clock is adjusted. The offset keeps it
    # in step with real time, so windows still start on round wall-clock seconds.
    return (time.monotonic_ns() + _EPOCH_OFFSET_NS) // 1_000_000


class UnknownName(LookupError):
    """A tier, endpoint or merchant that does not exist (the API answers 404)."""


@dataclass(frozen=True)
class Policy:
    algorithm: str
    limit: int
    window_ms: int
    capacity: int | None = None  # token_bucket only

    def build(self) -> RateLimiter:
        """A fresh limiter for this policy. The limiter's constructor validates the numbers."""
        if not isinstance(self.algorithm, str) or self.algorithm not in ALGORITHMS:
            raise ValueError(f"unknown algorithm {self.algorithm!r}, use one of {sorted(ALGORITHMS)}")
        if self.algorithm == "token_bucket":
            return TokenBucket(self.limit, self.window_ms, self.capacity)
        if self.capacity is not None:
            raise ValueError("capacity only applies to token_bucket")
        return ALGORITHMS[self.algorithm](self.limit, self.window_ms)

    def build_shadows(self) -> dict[str, RateLimiter]:
        """The other algorithms, with the same stated limit ("limit per window_ms"), so
        their answers can be compared request by request. Capacity is not copied: it
        has no meaning for the window algorithms."""
        return {name: Policy(name, self.limit, self.window_ms).build()
                for name in ALGORITHMS if name != self.algorithm}


class Installed(NamedTuple):
    policy: Policy
    limiter: RateLimiter                # decides
    shadows: dict[str, RateLimiter]     # only record what they would have decided


def _installed(policy: Policy) -> Installed:
    return Installed(policy, policy.build(), policy.build_shadows())


class Gateway:
    def __init__(self, merchants: list[dict], policies: dict, clock=now_ms):
        self.clock = clock
        self._seed = (merchants, policies)  # kept so reset() can return to it
        self.version = 0  # goes up whenever a policy, tier or switch changes
        self.events = None
        self.reset()

    def reset(self):
        """Back to the seeded merchants and policies: fresh counters, empty event log."""
        merchants, policies = self._seed
        by_key = {m["api_key"]: dict(m) for m in merchants}
        by_id = {m["id"]: m for m in by_key.values()}
        if not len(merchants) == len(by_key) == len(by_id):
            raise ValueError("merchants must have unique ids and api keys")
        endpoint_algorithm, tiers = policies["endpoints"], set(policies["tiers"])
        installed = {}  # (tier, endpoint) -> Installed
        for tier, numbers in policies["tiers"].items():
            if numbers.keys() != endpoint_algorithm.keys():  # fail at startup, not mid-request
                raise ValueError(f"tier {tier!r} must set limits for exactly {sorted(endpoint_algorithm)}")
            for endpoint, n in numbers.items():
                installed[tier, endpoint] = _installed(Policy(endpoint_algorithm[endpoint], **n))
        for m in by_id.values():
            if m["tier"] not in tiers:
                raise ValueError(f"merchant {m['id']!r} has unknown tier {m['tier']!r}")
        # Built aside and swapped in whole, so a request during a reset never sees a
        # half-filled table.
        self._by_key, self._by_id, self._policies, self.tiers = by_key, by_id, installed, tiers
        old_log, self.events, self.shadow_mode = self.events, EventLog(), True
        self.version += 1
        if old_log:
            old_log.poke()  # wake anyone waiting on the old log, so they switch to the new one

    def notify(self):
        """A setting changed: bump the version and wake everyone waiting for changes."""
        self.version += 1
        self.events.poke()

    def set_shadow_mode(self, enabled: bool):
        self.shadow_mode = enabled
        self.notify()

    @classmethod
    def from_dir(cls, data_dir: Path, clock=now_ms):
        load = lambda name: json.loads((data_dir / name).read_text())
        return cls(load("merchants.json"), load("policies.json"), clock)

    def _install(self, tier, endpoint, policy: Policy):
        # One dict assignment, so a request sees either the whole old or the whole new
        # policy, never half of each. No lock needed.
        self._policies[tier, endpoint] = _installed(policy)

    def merchant(self, api_key) -> dict | None:
        return self._by_key.get(api_key)

    def merchant_by_id(self, merchant_id) -> dict:
        merchant = self._by_id.get(merchant_id) if isinstance(merchant_id, str) else None
        if merchant is None:
            raise UnknownName(f"no merchant {merchant_id!r}")
        return merchant

    def limiter(self, tier, endpoint) -> Installed:
        try:
            return self._policies[tier, endpoint]
        except KeyError:
            raise UnknownName(f"no policy for tier {tier!r} and endpoint {endpoint!r}") from None

    def policies(self) -> list[dict]:
        return [{"tier": t, "endpoint": e, **asdict(i.policy)} for (t, e), i in self._policies.items()]

    def decide(self, merchant: dict, endpoint: str) -> tuple[Policy, Decision]:
        """Allow or block one request, run the shadows, and record the event."""
        tier = merchant["tier"]
        policy, limiter, shadows = self.limiter(tier, endpoint)
        now = self.clock()
        decision = limiter.allow(merchant["id"], now)
        shadow = {name: s.allow(merchant["id"], now).allowed for name, s in shadows.items()} if self.shadow_mode else {}
        self.events.record(t=now, merchant=merchant["id"], tier=tier, endpoint=endpoint,
                           algorithm=policy.algorithm, window_ms=policy.window_ms,
                           allowed=decision.allowed, retry_after_ms=decision.retry_after_ms, shadow=shadow)
        return policy, decision

    def merchants(self) -> list[dict]:
        return list(self._by_id.values())

    def set_policy(self, tier, endpoint, changes: dict) -> Policy:
        """Change some fields of a policy while the server runs.

        The new limiter starts with empty counters, so every merchant on this policy
        gets a fresh allowance at the moment of the change. Simple and predictable;
        carrying counts over would need a conversion for every pair of algorithms."""
        old = self.limiter(tier, endpoint).policy
        unknown = changes.keys() - {f.name for f in fields(Policy)}
        if unknown:
            raise ValueError(f"unknown fields {sorted(unknown)}")
        if changes.get("algorithm", old.algorithm) != old.algorithm and "capacity" not in changes:
            changes = {**changes, "capacity": None}  # capacity belonged to the old algorithm
        new = replace(old, **changes)
        self._install(tier, endpoint, new)
        self.notify()
        return new

    def set_tier(self, merchant_id, tier) -> dict:
        merchant = self.merchant_by_id(merchant_id)
        if not isinstance(tier, str) or tier not in self.tiers:
            raise ValueError(f"unknown tier {tier!r}, use one of {sorted(self.tiers)}")
        merchant["tier"] = tier  # their counters on the new tier's limiters start fresh
        self.notify()
        return merchant
