'use strict';
const test = require('node:test');
const assert = require('node:assert');
const L = require('../src/limiters');

const run = (Algo, limit, windowSec, times) => {
  const limiter = new Algo(limit, windowSec * 1000);
  return times.map((t) => (limiter.allow('c', t * 1000).allowed ? 'A' : 'B')).join('');
};

test('Example 1: fixed window', () => {
  assert.equal(run(L.FixedWindow, 3, 5, [0, 1, 2, 3, 6, 7]), 'AAABAA');
});

test('Example 2: boundary flaw and fix', () => {
  assert.equal(run(L.FixedWindow, 3, 5, [3, 4, 5, 6]), 'AAAA');
  assert.equal(run(L.SlidingWindowCounter, 3, 5, [3, 4, 5, 6]), 'AAAB');
});

test('token bucket refills lazily and caps at capacity', () => {
  assert.equal(run(L.TokenBucket, 2, 10, [0, 0, 0, 5, 5, 100, 100, 100]), 'AABABAAB');
});

test('clients are independent', () => {
  const limiter = new L.FixedWindow(1, 1000);
  assert.ok(limiter.allow('a', 0).allowed);
  assert.ok(limiter.allow('b', 0).allowed);
  assert.ok(!limiter.allow('a', 0).allowed);
});

test('same-millisecond requests never exceed the limit', () => {
  for (const Algo of Object.values(L)) {
    const limiter = new Algo(5, 10_000);
    const allowed = Array.from({ length: 100 }, () => limiter.allow('c', 1234)).filter((r) => r.allowed);
    assert.equal(allowed.length, 5, Algo.name);
  }
});

test('retryAfterMs is the earliest time a retry succeeds', () => {
  for (const Algo of Object.values(L)) {
    let seed = 7;
    const rand = (n) => (seed = (seed * 48271) % 2147483647) % n;
    const times = [];
    let now = 0;
    for (let i = 0; i < 300; i++) {
      now += rand(400);
      times.push(now);
      const replay = () => {
        const l = new Algo(4, 1000);
        times.slice(0, -1).forEach((t) => l.allow('c', t));
        return l;
      };
      const l = replay();
      const r = l.allow('c', now);
      if (r.allowed) continue;
      assert.ok(l.allow('c', now + r.retryAfterMs).allowed, `${Algo.name} too early`);
      const l2 = replay();
      l2.allow('c', now);
      assert.ok(!l2.allow('c', now + r.retryAfterMs - 1).allowed, `${Algo.name} too late`);
    }
  }
});
