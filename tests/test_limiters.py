import random
import threading

import pytest

from limiter.limiters import FixedWindow, SlidingWindowCounter, SlidingWindowLog, TokenBucket

ALL = [FixedWindow, SlidingWindowCounter, TokenBucket, SlidingWindowLog]


def run(algorithm, limit, window_s, times_s):
    """Decisions as a string: A = allowed, B = blocked."""
    limiter = algorithm(limit, window_s * 1000)
    return "".join("A" if limiter.allow("c", t * 1000).allowed else "B" for t in times_s)


# --- Examples from the assignment ------------------------------------------------------

def test_example_1_fixed_window():
    assert run(FixedWindow, 3, 5, [0, 1, 2, 3, 6, 7]) == "AAABAA"


def test_example_2_boundary_flaw_and_fix():
    assert run(FixedWindow, 3, 5, [3, 4, 5, 6]) == "AAAA"
    assert run(SlidingWindowCounter, 3, 5, [3, 4, 5, 6]) == "AAAB"


def test_exercise_limit_4_per_10s():
    times = [8, 9, 10, 11, 18, 19]
    assert run(FixedWindow, 4, 10, times) == "AAAAAA"
    assert run(SlidingWindowCounter, 4, 10, times) == "AAAAAB"  # estimate 2 * 0.1 + 3 + 1 > 4
    assert run(SlidingWindowLog, 4, 10, times) == "AAAAAA"      # exact: (9, 19] holds 3


# --- Algorithm behaviour ---------------------------------------------------------------

def test_token_bucket_refills_lazily_and_caps_at_capacity():
    assert run(TokenBucket, 2, 10, [0, 0, 0, 5, 5, 100, 100, 100]) == "AABABAAB"


def test_token_bucket_capacity_allows_a_bigger_burst():
    bucket = TokenBucket(1, 1000, capacity=5)  # 1 token per second, holds 5
    got = "".join("A" if bucket.allow("c", t).allowed else "B" for t in [0] * 6 + [1000, 1000])
    assert got == "AAAAABAB"


def test_clients_are_independent():
    limiter = FixedWindow(1, 1000)
    assert limiter.allow("a", 0).allowed
    assert limiter.allow("b", 0).allowed
    assert not limiter.allow("a", 0).allowed


@pytest.mark.parametrize("algorithm", ALL)
def test_remaining_counts_down(algorithm):
    limiter = algorithm(3, 1000)
    assert [limiter.allow("c", 0).remaining for _ in range(4)] == [2, 1, 0, 0]


@pytest.mark.parametrize("algorithm", ALL)
def test_bad_config_is_rejected(algorithm):
    for limit in (0, -1, 2.5, "5", True):
        with pytest.raises(ValueError):
            algorithm(limit, 1000)


# --- Same-instant requests (interview question 3) ---------------------------------------

@pytest.mark.parametrize("algorithm", ALL)
def test_same_millisecond_requests_never_exceed_the_limit(algorithm):
    limiter = algorithm(5, 10_000)
    assert sum(limiter.allow("c", 1234).allowed for _ in range(100)) == 5


@pytest.mark.parametrize("algorithm", ALL)
def test_50_threads_at_once_never_exceed_the_limit(algorithm):
    limiter, go, results = algorithm(5, 10_000), threading.Barrier(50), []

    def hit():
        go.wait()  # release all 50 threads at the same moment
        results.append(limiter.allow("c", 1234).allowed)

    threads = [threading.Thread(target=hit) for _ in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(results) == 5


@pytest.mark.parametrize("algorithm", ALL)
def test_a_late_stamped_request_never_resets_the_counters(algorithm):
    # Thread A reads the clock (999), thread B reads it (1000) and wins the lock.
    # A then arrives "in the past", just before the window edge.
    limiter = algorithm(2, 1000)
    got = [limiter.allow("c", t).allowed for t in [1000, 1000, 999, 1000, 1000]]
    assert got == [True, True, False, False, False]


@pytest.mark.parametrize("algorithm", ALL)
def test_eviction_with_a_late_time_keeps_a_full_client(algorithm):
    limiter = algorithm(2, 1000)
    limiter.allow("c", 1000)
    limiter.allow("c", 1000)
    assert limiter.evict_idle(999) == 0
    assert not limiter.allow("c", 1000).allowed


# --- Retry-After, inspect, eviction ------------------------------------------------------

@pytest.mark.parametrize("algorithm", ALL)
def test_retry_after_is_the_earliest_time_a_retry_succeeds(algorithm):
    seed, now, times = 7, 0, []

    def replay():  # a limiter that has seen every request except the latest
        limiter = algorithm(4, 1000)
        for t in times[:-1]:
            limiter.allow("c", t)
        return limiter

    for _ in range(300):
        seed = seed * 48271 % 2147483647
        now += seed % 400
        times.append(now)
        limiter = replay()
        d = limiter.allow("c", now)
        if d.allowed:
            continue
        assert limiter.allow("c", now + d.retry_after_ms).allowed, "retry_after too early"
        limiter = replay()
        limiter.allow("c", now)
        assert not limiter.allow("c", now + d.retry_after_ms - 1).allowed, "retry_after too late"


@pytest.mark.parametrize("algorithm", ALL)
def test_inspect_never_changes_state(algorithm):
    peeked, untouched = algorithm(3, 1000), algorithm(3, 1000)
    for t in [0, 100, 200, 300, 1500, 1600, 1700, 1800]:
        peeked.inspect("c", t + 999)  # peek into the future, then act in the present
        assert peeked.allow("c", t) == untouched.allow("c", t)


@pytest.mark.parametrize("algorithm", ALL)
def test_eviction_frees_memory_without_changing_any_decision(algorithm):
    evicting, keeping = algorithm(3, 1000), algorithm(3, 1000)
    rng, now, evicted = random.Random(1), 0, 0
    for _ in range(2000):
        now += rng.randrange(800)
        client = rng.choice("xyz")
        evicted += evicting.evict_idle(now)
        assert evicting.allow(client, now) == keeping.allow(client, now)
    assert evicted > 0
