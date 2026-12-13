'use strict';
// Every limiter: allow(clientId, nowMs) -> { allowed, retryAfterMs }
// Time is passed in, so tests and benchmarks need no real waiting.
// All values are integers (ms), so there is no floating-point drift.
// Each check-and-update is synchronous: no `await` between read and write.

class Limiter {
  constructor(limit, windowMs) {
    if (!(Number.isInteger(limit) && limit > 0 && Number.isInteger(windowMs) && windowMs > 0)) {
      throw new RangeError('limit and windowMs must be positive integers');
    }
    this.limit = limit;
    this.windowMs = windowMs;
    this.clients = new Map(); // never evicted; add a TTL for production
  }
}

const ok = () => ({ allowed: true, retryAfterMs: 0 });
const no = (retryAfterMs) => ({ allowed: false, retryAfterMs });

class FixedWindow extends Limiter {
  allow(id, now) {
    const start = now - (now % this.windowMs);
    let s = this.clients.get(id);
    if (!s || s.start !== start) this.clients.set(id, (s = { start, count: 0 }));
    if (s.count < this.limit) {
      s.count++;
      return ok();
    }
    return no(start + this.windowMs - now);
  }
}

class SlidingWindowCounter extends Limiter {
  allow(id, now) {
    const W = this.windowMs;
    const start = now - (now % W);
    let s = this.clients.get(id);
    if (!s) this.clients.set(id, (s = { start, curr: 0, prev: 0 }));
    if (s.start !== start) {
      s.prev = start - s.start === W ? s.curr : 0; // idle for a whole window => 0
      s.curr = 0;
      s.start = start;
    }
    const elapsed = now - start;
    // estimate = prev * (W - elapsed) / W + curr. Allow if estimate + 1 <= limit.
    // Multiplied through by W to stay in integers.
    if (s.prev * (W - elapsed) + (s.curr + 1) * W <= this.limit * W) {
      s.curr++;
      return ok();
    }
    const room = this.limit - s.curr - 1;
    if (room >= 0) return no(W - Math.floor((room * W) / s.prev) - elapsed);
    return no(W - elapsed + Math.ceil(W / this.limit)); // current window is full
  }
}

class TokenBucket extends Limiter {
  // Capacity = limit tokens, refill = limit tokens per window.
  // Stored as "credits": 1 token = windowMs credits, refill = limit credits per ms.
  allow(id, now) {
    const full = this.limit * this.windowMs;
    let s = this.clients.get(id);
    if (!s) this.clients.set(id, (s = { credits: full, last: now }));
    // Lazy refill: no timer, just add what accrued since the last request.
    const elapsed = Math.max(0, now - s.last);
    s.credits = Math.min(full, s.credits + elapsed * this.limit);
    s.last = Math.max(s.last, now);
    if (s.credits >= this.windowMs) {
      s.credits -= this.windowMs;
      return ok();
    }
    return no(Math.ceil((this.windowMs - s.credits) / this.limit));
  }
}

// Exact reference, O(limit) space per client. Used to judge the other three.
class SlidingWindowLog extends Limiter {
  allow(id, now) {
    let log = this.clients.get(id);
    if (!log) this.clients.set(id, (log = []));
    while (log.length && log[0] <= now - this.windowMs) log.shift();
    if (log.length < this.limit) {
      log.push(now);
      return ok();
    }
    return no(log[0] + this.windowMs - now);
  }
}

module.exports = { FixedWindow, SlidingWindowCounter, TokenBucket, SlidingWindowLog };
