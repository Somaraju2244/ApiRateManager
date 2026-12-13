"""Who is calling (merchants) and which limiter applies to them (policies).

Rule: the endpoint picks the algorithm, the merchant's tier picks the numbers.
"""
import json
import time
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

from .limiters import FixedWindow, RateLimiter, SlidingWindowCounter, TokenBucket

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


class Gateway:
    def __init__(self, merchants: list[dict], policies: dict, clock=now_ms):
        self.clock = clock
        self._by_key = {m["api_key"]: dict(m) for m in merchants}
        self._by_id = {m["id"]: m for m in self._by_key.values()}
        if not len(merchants) == len(self._by_key) == len(self._by_id):
            raise ValueError("merchants must have unique ids and api keys")
        self._policies = {}  # (tier, endpoint) -> (Policy, its limiter)
        endpoint_algorithm = policies["endpoints"]
        for tier, numbers in policies["tiers"].items():
            if numbers.keys() != endpoint_algorithm.keys():  # fail at startup, not mid-request
                raise ValueError(f"tier {tier!r} must set limits for exactly {sorted(endpoint_algorithm)}")
            for endpoint, n in numbers.items():
                self._install(tier, endpoint, Policy(endpoint_algorithm[endpoint], **n))
        self.tiers = set(policies["tiers"])
        for m in self._by_id.values():
            if m["tier"] not in self.tiers:
                raise ValueError(f"merchant {m['id']!r} has unknown tier {m['tier']!r}")

    @classmethod
    def from_dir(cls, data_dir: Path, clock=now_ms):
        load = lambda name: json.loads((data_dir / name).read_text())
        return cls(load("merchants.json"), load("policies.json"), clock)

    def _install(self, tier, endpoint, policy: Policy):
        # One dict assignment, so a request sees either the whole old or the whole new
        # policy, never half of each. No lock needed.
        self._policies[tier, endpoint] = (policy, policy.build())

    def merchant(self, api_key) -> dict | None:
        return self._by_key.get(api_key)

    def limiter(self, tier, endpoint) -> tuple[Policy, RateLimiter]:
        try:
            return self._policies[tier, endpoint]
        except KeyError:
            raise UnknownName(f"no policy for tier {tier!r} and endpoint {endpoint!r}") from None

    def policies(self) -> list[dict]:
        return [{"tier": t, "endpoint": e, **asdict(p)} for (t, e), (p, _) in self._policies.items()]

    def merchants(self) -> list[dict]:
        return list(self._by_id.values())

    def set_policy(self, tier, endpoint, changes: dict) -> Policy:
        """Change some fields of a policy while the server runs.

        The new limiter starts with empty counters, so every merchant on this policy
        gets a fresh allowance at the moment of the change. Simple and predictable;
        carrying counts over would need a conversion for every pair of algorithms."""
        old, _ = self.limiter(tier, endpoint)
        unknown = changes.keys() - {f.name for f in fields(Policy)}
        if unknown:
            raise ValueError(f"unknown fields {sorted(unknown)}")
        if changes.get("algorithm", old.algorithm) != old.algorithm and "capacity" not in changes:
            changes = {**changes, "capacity": None}  # capacity belonged to the old algorithm
        new = replace(old, **changes)
        self._install(tier, endpoint, new)
        return new

    def set_tier(self, merchant_id, tier) -> dict:
        merchant = self._by_id.get(merchant_id)
        if merchant is None:
            raise UnknownName(f"no merchant {merchant_id!r}")
        if not isinstance(tier, str) or tier not in self.tiers:
            raise ValueError(f"unknown tier {tier!r}, use one of {sorted(self.tiers)}")
        merchant["tier"] = tier  # their counters on the new tier's limiters start fresh
        return merchant
