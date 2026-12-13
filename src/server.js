'use strict';
const path = require('node:path');
const express = require('express');
const { FixedWindow, SlidingWindowCounter, TokenBucket } = require('./limiters');
const { simulate, spread } = require('./simulate');

const LIMIT = 5;
const WINDOW_MS = 10_000;

// Demo only: the algorithm is in the URL so you can compare them side by side.
// A real gateway picks it in server config, never lets the caller choose.
const limiters = new Map([
  ['fixed', new FixedWindow(LIMIT, WINDOW_MS)],
  ['sliding', new SlidingWindowCounter(LIMIT, WINDOW_MS)],
  ['token', new TokenBucket(LIMIT, WINDOW_MS)],
]);

const app = express();
app.use(express.static(path.join(__dirname, '..', 'public')));

function rateLimit(req, res, next) {
  const limiter = limiters.get(req.params.algo);
  if (!limiter) return res.status(404).json({ error: 'unknown algorithm' });
  // Demo only: in production take the merchant from the authenticated API key.
  const merchant = req.get('X-Merchant-Id');
  if (!merchant) return res.status(400).json({ error: 'X-Merchant-Id header required' });
  const { allowed, retryAfterMs } = limiter.allow(merchant, Date.now());
  if (allowed) return next();
  res.set('Retry-After', String(Math.ceil(retryAfterMs / 1000)));
  res.status(429).json({ error: 'rate limit exceeded', retryAfterMs });
}

app.post('/api/:algo/pay', rateLimit, (req, res) => res.json({ status: 'payment accepted' }));

app.get('/api/benchmark', (req, res) => {
  const times = [...spread(9_500, 10_000, 30), ...spread(10_000, 10_500, 30)];
  res.json({ limit: LIMIT, requests: times.length, results: simulate(times, LIMIT, WINDOW_MS) });
});

const PORT = process.env.PORT || 3000;
app.listen(PORT, () => console.log(`Gateway on http://localhost:${PORT}`));
