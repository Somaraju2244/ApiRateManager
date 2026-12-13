import pytest

from app import create_app
from limiter.policies import Gateway

FREE, GROWTH, ENTERPRISE = "key_chai_corner", "key_quickmart", "key_megabazaar"


class Clock:
    now = 60_000_000  # a multiple of every window, so tests start at a window edge

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def client(clock):
    return create_app(clock=clock).test_client()


def pay(client, key=FREE):
    return client.post("/v1/payments", headers={"X-Api-Key": key})


def status(client, key=FREE):
    return client.get("/v1/payments/pay_1", headers={"X-Api-Key": key})


def codes(responses):
    return [r.status_code for r in responses]


# --- Who is calling ---------------------------------------------------------------------

def test_missing_or_unknown_api_key_is_401(client):
    assert client.post("/v1/payments").status_code == 401
    assert pay(client, "nope").status_code == 401


# --- Tier picks the numbers, endpoint picks the algorithm --------------------------------

def test_free_merchant_is_blocked_on_the_6th_payment_with_headers(client):
    ok = [pay(client) for _ in range(5)]
    assert codes(ok) == [200] * 5
    assert [r.headers["RateLimit-Remaining"] for r in ok] == ["4", "3", "2", "1", "0"]
    assert ok[0].headers["RateLimit-Limit"] == "5"
    blocked = pay(client)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "12"  # window full: wait into the next one
    assert blocked.json["retry_after_ms"] == 12_000


def test_enterprise_merchant_is_not_blocked_by_the_same_traffic(client):
    assert codes(pay(client, ENTERPRISE) for _ in range(6)) == [200] * 6


def test_merchants_and_endpoints_have_separate_counters(client):
    for _ in range(5):
        pay(client)
    assert pay(client).status_code == 429
    assert pay(client, "key_campus_books").status_code == 200  # another free merchant
    assert status(client).status_code == 200                    # another endpoint


def test_status_endpoint_uses_a_token_bucket(client, clock):
    assert codes(status(client) for _ in range(6)) == [200] * 5 + [429]  # burst of capacity 5
    clock.now += 1000                                                   # one token drips back
    assert codes(status(client) for _ in range(2)) == [200, 429]


def test_reports_quota_resets_with_the_window(client, clock):
    report = lambda: client.post("/v1/reports", headers={"X-Api-Key": FREE})
    assert codes(report() for _ in range(4)) == [200] * 3 + [429]
    clock.now += 60_000
    assert report().status_code == 200


# --- Live changes --------------------------------------------------------------------------

def test_policy_change_applies_to_the_next_request_with_fresh_counters(client):
    for _ in range(5):
        pay(client)
    assert pay(client).status_code == 429
    r = client.put("/admin/policies/free/payments", json={"limit": 2})
    assert r.json == {"algorithm": "sliding_window", "limit": 2, "window_ms": 10_000, "capacity": None}
    assert codes(pay(client) for _ in range(3)) == [200, 200, 429]  # new limiter starts empty


def test_switching_algorithm_drops_the_old_capacity(client):
    r = client.put("/admin/policies/free/status", json={"algorithm": "fixed_window"})
    assert r.json["algorithm"] == "fixed_window" and r.json["capacity"] is None
    policy = next(p for p in client.get("/admin/policies").json if (p["tier"], p["endpoint"]) == ("free", "status"))
    assert policy["algorithm"] == "fixed_window"


def test_upgrading_a_merchant_lifts_the_block(client):
    for _ in range(5):
        pay(client)
    assert pay(client).status_code == 429
    assert client.put("/admin/merchants/chai_corner", json={"tier": "growth"}).json["tier"] == "growth"
    assert pay(client).status_code == 200


@pytest.mark.parametrize("url, body, code", [
    ("/admin/policies/free/payments", {"limit": 0}, 400),
    ("/admin/policies/free/payments", {"limit": "5"}, 400),
    ("/admin/policies/free/payments", {"colour": "red"}, 400),
    ("/admin/policies/free/payments", {"algorithm": "magic"}, 400),
    ("/admin/policies/free/payments", {"algorithm": ["fixed_window"]}, 400),
    ("/admin/policies/free/payments", {"limit": True}, 400),
    ("/admin/policies/free/payments", {"capacity": 9}, 400),  # capacity is token bucket only
    ("/admin/policies/free/payments", [1, 2], 400),
    ("/admin/policies/gold/payments", {"limit": 5}, 404),
    ("/admin/policies/free/refunds", {"limit": 5}, 404),
    ("/admin/merchants/chai_corner", {"tier": "gold"}, 400),
    ("/admin/merchants/chai_corner", {"tier": ["growth"]}, 400),
    ("/admin/merchants/chai_corner", {}, 400),
    ("/admin/merchants/nobody", {"tier": "free"}, 404),
])
def test_bad_admin_requests_are_rejected_and_change_nothing(client, url, body, code):
    before = client.get("/admin/policies").json
    assert client.put(url, json=body).status_code == code
    assert client.get("/admin/policies").json == before


# --- Config is checked at startup -------------------------------------------------------------

def test_a_tier_missing_an_endpoint_fails_at_startup():
    policies = {"endpoints": {"payments": "sliding_window", "reports": "fixed_window"},
                "tiers": {"free": {"payments": {"limit": 5, "window_ms": 10_000}}}}
    with pytest.raises(ValueError, match="free"):
        Gateway([], policies)


def test_duplicate_merchants_fail_at_startup():
    policies = {"endpoints": {}, "tiers": {"free": {}}}
    twins = [{"id": "a", "api_key": "k1", "tier": "free"}, {"id": "a", "api_key": "k2", "tier": "free"}]
    with pytest.raises(ValueError, match="unique"):
        Gateway(twins, policies)
