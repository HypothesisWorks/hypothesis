import "src/utils/prototypes"

import { Phase, Report, Status, StatusCounts } from "src/types/dashboard"
import { Test } from "src/types/test"
import { expect, test } from "vitest"

function report(
  elapsed_time: number,
  timestamp: number,
  { phase = Phase.GENERATE, valid = 0, worker_uuid = "worker" } = {},
): Report {
  const status_counts = StatusCounts.fromJson({ [Status.VALID]: valid })
  return new Report(
    elapsed_time,
    timestamp,
    status_counts,
    0,
    0,
    null,
    phase,
    worker_uuid,
  )
}

// add reports in the given order, computing the cached values after each one
function linearize(reports: Report[]): Test {
  const test = new Test("key", "nodeid", [], [], new Map(), null, new Map(), null)
  for (const r of reports) {
    test.add_report(r.worker_uuid, r)
    test.linear_elapsed_time(null)
    test.linear_status_counts(null)
  }
  return test
}

function permutations<T>(items: T[]): T[][] {
  if (items.length === 0) return [[]]
  return items.flatMap((item, i) =>
    permutations(items.toSpliced(i, 1)).map(rest => [item, ...rest]),
  )
}

test("add_report orders tied elapsed_time by timestamp", () => {
  const phases = [Phase.GENERATE, Phase.SHRINK, Phase.FAILED]
  const reports = phases.map((phase, i) => report(1, i, { phase }))
  for (const permutation of permutations(reports)) {
    const linear = linearize(permutation)
    expect(linear.linear_reports.map(r => r.phase)).toEqual(phases)
    expect(linear.linear_elapsed_time(null)).toEqual([1, 1, 1])
  }
})

test("add_report does not depend on the order in which reports arrive", () => {
  const reports = [
    report(1, 100, { valid: 10 }),
    report(2, 101, { valid: 20 }),
    // the clock went backwards, so timestamp_monotonic depends on every previous report
    report(4, 90, { valid: 40 }),
    report(5, 91, { valid: 50 }),
    // tied with the first report of the other worker
    report(1, 100, { valid: 5, worker_uuid: "worker_2" }),
  ]
  for (const permutation of permutations(reports)) {
    const linear = linearize(permutation)
    expect(linear.linear_reports.map(r => r.timestamp_monotonic)).toEqual([
      100, 100, 101, 103, 104,
    ])
    expect(linear.linear_reports.map(r => r.worker_uuid)).toEqual([
      "worker",
      "worker_2",
      "worker",
      "worker",
      "worker",
    ])
    expect(linear.linear_elapsed_time(null)).toEqual([1, 2, 3, 5, 6])
    expect(linear.linear_status_counts(null).map(c => c.sum())).toEqual([
      10, 15, 25, 45, 55,
    ])
    expect(linear.reports_by_worker.get("worker")).toEqual(
      linear.linear_reports.filter(r => r.worker_uuid === "worker"),
    )
  }
})
