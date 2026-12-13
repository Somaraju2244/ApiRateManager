'use strict';
const { simulate, spread } = require('../src/simulate');
const LIMIT = 5;
const W = 10_000;

const scenarios = {
  // The required test: 60 requests packed around the t=10s boundary
  'Boundary burst: 30 just before + 30 just after t=10s': [
    ...spread(9_500, 10_000, 30),
    ...spread(10_000, 10_500, 30),
  ],
  // Harder tests: where the "fixes" are not perfect
  'Burst at end of window, then steady flood': [
    ...spread(9_900, 10_000, 20),
    ...spread(10_000, 30_000, 200),
  ],
  'Steady flood from t=0 for 60s': spread(0, 60_000, 600),
};

console.log(`Limit: ${LIMIT} requests per ${W / 1000}s`);
for (const [title, times] of Object.entries(scenarios)) {
  console.log(`\n${title} (${times.length} requests)`);
  console.table(
    Object.fromEntries(
      simulate(times, LIMIT, W).map((r) => [
        r.name,
        {
          'total admitted': r.admitted,
          'peak in any 10s': r.peak,
          'excess over limit': r.excess,
          'excess %': r.excessPct,
        },
      ]),
    ),
  );
}
