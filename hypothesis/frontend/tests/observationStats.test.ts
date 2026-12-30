import { assert, test } from "vitest"
import "../src/utils/prototypes"
import {
  formatDuration,
  retriedStrategy,
  retryStats,
  timingStats,
} from "../src/tyche/observationStats"
import { Observation } from "../src/types/dashboard"

function observation({ features = {}, timing = {} }): Observation {
  return Observation.fromJson({ arguments: {}, metadata: {}, features, timing })
}

const strategyCases: Array<[string, string | null]> = [
  [
    "Retried draw from integers().filter(lambda x: x > 0) to satisfy filter",
    "integers().filter(lambda x: x > 0)",
  ],
  [
    "Draw for recursive(...) exceeded max_leaves=4 and had to be retried",
    "recursive(...)",
  ],
  [
    "Draw for recursive(...) had fewer than min_leaves=2 and had to be retried",
    "recursive(...)",
  ],
  ["Retried draw from sampled_from(\n) to satisfy filter", "sampled_from(\n)"],
  ["Retried the request", null],
  ["target:score", null],
]

for (const [feature, expected] of strategyCases) {
  test(`retriedStrategy(${JSON.stringify(feature)})`, function () {
    assert.equal(retriedStrategy(feature), expected)
  })
}

test("retryStats", function () {
  const a = "Retried draw from a to satisfy filter"
  const b = "Retried draw from b to satisfy filter"
  const leaves = "Draw for b exceeded max_leaves=4 and had to be retried"
  const stats = retryStats([
    observation({ features: { [a]: "Not present", [b]: "Present", [leaves]: "" } }),
    observation({ features: { [a]: "Present", [b]: "Present" } }),
    observation({ features: { [a]: "Not present", event: "Present" } }),
    observation({}),
  ])
  assert.deepEqual(stats, [
    { strategy: "b", count: 2, proportion: 0.5 },
    { strategy: "a", count: 1, proportion: 0.25 },
  ])
  assert.deepEqual(retryStats([]), [])
})

test("timingStats", function () {
  const stats = timingStats([
    observation({ timing: { "execute:test": 1, "overall:gc": 0 } }),
    observation({ timing: { "execute:test": 3, "overall:gc": 0, "generate:x": 4 } }),
  ])
  assert.deepEqual(stats, [
    { name: "execute:test", proportion: 0.5, mean: 2, stddev: 1, max: 3 },
    { name: "generate:x", proportion: 0.5, mean: 4, stddev: 0, max: 4 },
  ])
  assert.deepEqual(timingStats([]), [])
  assert.deepEqual(timingStats([observation({ timing: { "overall:gc": 0 } })]), [])
})

const durationCases: Array<[number, string]> = [
  [2, "2.00 s"],
  [0.0123, "12.3 ms"],
  [0.0000456, "46 µs"],
]

for (const [seconds, expected] of durationCases) {
  test(`formatDuration(${seconds})`, function () {
    assert.equal(formatDuration(seconds), expected)
  })
}
