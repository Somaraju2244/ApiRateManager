'use strict';
const L = require('./limiters');

const ALGORITHMS = {
  'Fixed Window': L.FixedWindow,
  'Sliding Window Counter': L.SlidingWindowCounter,
  'Token Bucket': L.TokenBucket,
  'Sliding Log (reference)': L.SlidingWindowLog,
};

// Most admitted requests inside any interval (t - windowMs, t].
function peakInAnyWindow(times, windowMs) {
  let peak = 0;
  for (let lo = 0, hi = 0; hi < times.length; hi++) {
    while (times[lo] <= times[hi] - windowMs) lo++;
    peak = Math.max(peak, hi - lo + 1);
  }
  return peak;
}

function simulate(timestamps, limit, windowMs) {
  return Object.entries(ALGORITHMS).map(([name, Algo]) => {
    const limiter = new Algo(limit, windowMs);
    const admitted = timestamps.filter((t) => limiter.allow('merchant', t).allowed);
    const peak = peakInAnyWindow(admitted, windowMs);
    const excess = Math.max(0, peak - limit);
    return { name, admitted: admitted.length, peak, excess, excessPct: (excess / limit) * 100 };
  });
}

// `count` requests evenly spread over [from, to)
const spread = (from, to, count) =>
  Array.from({ length: count }, (_, i) => from + Math.floor((i * (to - from)) / count));

module.exports = { simulate, spread, peakInAnyWindow };
