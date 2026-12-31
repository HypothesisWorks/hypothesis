import "src/utils/prototypes"

import {
  Failure,
  FailureState,
  FatalFailure,
  Phase,
  Report,
  Status,
  StatusCounts,
  TestStatus,
} from "src/types/dashboard"
import { Test } from "src/types/test"
import { expect, test } from "vitest"

function report(
  elapsed_time: number,
  timestamp: number,
  { phase = Phase.GENERATE, valid = 0, behaviors = 0, worker_uuid = "worker" } = {},
): Report {
  const status_counts = StatusCounts.fromJson({ [Status.VALID]: valid })
  return new Report(
    elapsed_time,
    timestamp,
    status_counts,
    behaviors,
    behaviors,
    null,
    phase,
    worker_uuid,
  )
}

function from_workers(reports_by_worker: Map<string, Report[]>): Test {
  return new Test("key", "nodeid", [], [], new Map(), null, reports_by_worker, null)
}

// add reports in the given order, computing the cached values after each one
function linearize(reports: Report[]): Test {
  const test = from_workers(new Map())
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

test("rebuilding a test does not add replayed reports", () => {
  const behaviors = [0, 1, 2]
  const reports = [
    ...behaviors.map(b => report(b, 100 + b, { behaviors: b })),
    // this worker replays what the first one found
    ...behaviors.map(b =>
      report(b, 200 + b, {
        behaviors: b,
        phase: Phase.REPLAY,
        worker_uuid: "worker_2",
      }),
    ),
  ]
  const linear = linearize(reports)
  expect(linear.linear_reports.map(r => r.behaviors)).toEqual([0, 1, 2, 2])
  expect(from_workers(linear.reports_by_worker).linear_reports).toEqual(
    linear.linear_reports,
  )
})

// we rebuild the test each time we render its page
test("rebuilding a test is fast if the clock went backwards", { timeout: 2000 }, () => {
  const linear = from_workers(new Map())
  for (let i = 0; i < 3000; i++) {
    linear.add_report("worker", report(i, i < 1500 ? 10_000 + i : i))
  }
  from_workers(linear.reports_by_worker)
})

test("failures take priority over skips in the status", () => {
  const failure = (reason: string): [string, Failure] => [
    reason,
    new Failure(FailureState.SHRUNK, null as any),
  ]
  const status = (
    failures: Array<[string, Failure]>,
    fatal: FatalFailure | null = null,
  ) =>
    new Test("key", "nodeid", [], [], new Map(failures), fatal, new Map(), null).status
  const skip = failure("Skipped at test.py:1")
  const error = failure("ValueError at test.py:2")

  expect(status([skip])).toEqual(TestStatus.SKIPPED_DYNAMICALLY)
  expect(status([skip, error])).toEqual(TestStatus.FAILED)
  expect(status([skip], new FatalFailure(""))).toEqual(TestStatus.FAILED_FATALLY)
})
